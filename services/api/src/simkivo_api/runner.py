"""Run lifecycle: build case -> submit -> monitor -> fetch results -> KPIs / series / mesh."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import shutil
import sys
import tarfile
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from simkivo_scheduler import Cluster, JobSpec, JobState, Resources
from simkivo_scheduler.config import Config

from .db import Database, Run
from .events import Broker
from .products import PRODUCTS

log = logging.getLogger(__name__)
RESULT_ARCHIVE = "_simkivo_results.tgz"


class Runner:
    def __init__(self, db: Database, config: Config, data_dir: Path, broker: Broker,
                 cluster_factory: Callable[[str], Cluster] | None = None,
                 poll_seconds: float = 5.0) -> None:
        self.db, self.config, self.data_dir, self.broker = db, config, data_dir, broker
        self.poll_seconds = poll_seconds
        self._clusters: dict[str, Cluster] = {}
        self._factory = cluster_factory or (lambda name: Cluster.from_config(config, name))
        self._tasks: dict[str, asyncio.Task] = {}
        self._build_slots = asyncio.Semaphore(2)

    # -- helpers -------------------------------------------------------------------------

    def cluster(self, name: str) -> Cluster:
        if name not in self._clusters:
            self._clusters[name] = self._factory(name)
        return self._clusters[name]

    def run_dir(self, run_id: str) -> Path:
        return self.data_dir / "runs" / run_id

    def _set(self, run_id: str, **fields) -> Run:
        run = self.db.update(run_id, **fields)
        self.broker.publish({"type": "run", "run": _public(run)})
        return run

    # -- lifecycle -----------------------------------------------------------------------

    def create(self, owner: str, product: str, cluster: str, params: dict, options: dict,
               ntasks: int = 4, label: str = "", study_id: str | None = None,
               trial_id: str | None = None) -> Run:
        """Validate and queue a run. Raises ValueError / pydantic.ValidationError."""
        p = PRODUCTS.get(product)
        if p is None:
            raise ValueError(f"unknown product {product!r} (known: {', '.join(PRODUCTS)})")
        if cluster not in self.config.clusters:
            raise ValueError(f"unknown cluster {cluster!r} (known: {', '.join(self.config.clusters)})")
        if not 1 <= ntasks <= 4096:
            raise ValueError("ntasks must be between 1 and 4096")
        run = self.db.add(Run(
            owner_id=owner, product=product, cluster=cluster, ntasks=ntasks,
            params=p.params.model_validate(params).model_dump(),
            options=p.options.model_validate(options).model_dump(),
            label=label or product, state="building", study_id=study_id, trial_id=trial_id))
        self.start(run)
        self.broker.publish({"type": "run", "run": _public(run)})
        return run

    def start(self, run: Run) -> None:
        self._tasks[run.id] = asyncio.create_task(self._lifecycle(run.id), name=f"run-{run.id}")

    def resume_all(self) -> None:
        """After a restart: keep monitoring submitted jobs; builds in flight are lost."""
        for run in self.db.active():
            if run.job_id:
                self._tasks[run.id] = asyncio.create_task(self._monitor_and_fetch(run.id))
            else:
                self._set(run.id, state="ERROR", error="interrupted before submission")

    async def _lifecycle(self, run_id: str) -> None:
        try:
            run = self.db.get(run_id)
            product = PRODUCTS[run.product]
            case = self.run_dir(run_id) / "case"
            async with self._build_slots:
                info = await self._build(product.build_args(case, run.params, run.options))
            run = self._set(run_id, state="submitting", build_info=info)

            spec = JobSpec(name=f"{run.product}-{run_id}",
                           resources=Resources(ntasks_per_node=run.ntasks,
                                               walltime=product.walltime),
                           commands=[info["command"]])
            cluster = self.cluster(run.cluster)
            if self.config.clusters[run.cluster].provider != "onprem":
                # submit() starts a stopped cloud cluster first, which can take minutes
                self._set(run_id, state="CONFIGURING")
            job = await cluster.submit(spec, inputs=case)
            self._set(run_id, state="PENDING", job_id=job.job_id, workdir=job.workdir)
            await self._monitor_and_fetch(run_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("run %s failed", run_id)
            self._set(run_id, state="ERROR", error=f"{type(e).__name__}: {e}\n"
                      + "".join(traceback.format_exc(limit=3)))

    async def _build(self, args: list[str]) -> dict:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "simkivo_model.cli", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"case build failed ({proc.returncode}): "
                               f"{err.decode(errors='replace').strip()[-2000:]}")
        return json.loads(out)

    async def _monitor_and_fetch(self, run_id: str) -> None:
        run = self.db.get(run_id)
        cluster = self.cluster(run.cluster)

        def on_change(st) -> None:
            if not st.state.is_terminal:
                self._set(run_id, state=st.state.value)

        product = PRODUCTS[run.product]
        poller = (asyncio.create_task(self._poll_progress(run_id))
                  if product.progress_cmd and product.progress else None)
        try:
            try:
                st = await cluster.wait(run.job_id, poll=self.poll_seconds, on_change=on_change)
            finally:
                if poller:
                    poller.cancel()
            if st.state == JobState.CANCELLED:
                self._set(run_id, state="CANCELLED")
                return
            self._set(run_id, state="fetching")
            res_dir = await self._fetch(run, cluster)
            product = PRODUCTS[run.product]
            kpis = product.kpis(res_dir, run.options, run.params)
            if usage := job_usage(res_dir, run.ntasks,
                                  self.config.clusters[run.cluster].price_per_core_hour):
                kpis["_usage"] = usage
            (res_dir / "series.json").write_text(json.dumps(product.series(res_dir, run.options)))
            await asyncio.to_thread(self._write_meshes, run, res_dir)
            final = st.state.value
            if st.state == JobState.COMPLETED and kpis.get("normal_termination") is False:
                final = "FAILED"
            self._set(run_id, state=final, kpis=kpis,
                      error=None if final == "COMPLETED" else f"scheduler state {st.raw_state}")
        except Exception as e:
            log.exception("monitor %s failed", run_id)
            self._set(run_id, state="ERROR", error=f"{type(e).__name__}: {e}")

    async def _fetch(self, run: Run, cluster: Cluster) -> Path:
        """Pack the product's result files remotely and copy one archive back."""
        patterns = " ".join(PRODUCTS[run.product].results)
        wd = shlex.quote(run.workdir)
        await cluster.transport.run(
            f"cd {wd} && files=$(ls -d {patterns} 2>/dev/null); "
            f"tar czf {RESULT_ARCHIVE} $files", check=False)
        res_dir = self.run_dir(run.id) / "results"
        shutil.rmtree(res_dir, ignore_errors=True)
        res_dir.mkdir(parents=True)
        archive = res_dir / RESULT_ARCHIVE
        try:
            await cluster.transport.get(f"{run.workdir}/{RESULT_ARCHIVE}", archive)
        except Exception:  # noqa: BLE001 - nothing to fetch (job died before writing output)
            log.warning("run %s: no result archive", run.id)
            return res_dir
        with tarfile.open(archive) as tar:
            tar.extractall(res_dir, filter="data")
        archive.unlink()
        return res_dir

    def _write_meshes(self, run: Run, res_dir: Path) -> None:
        """One JSON per 3D view; views.json lists them (the first is the default)."""
        product = PRODUCTS[run.product]
        views = product.meshes(res_dir, run.options) if product.meshes else {}
        names = []
        for i, (name, mesh) in enumerate(views.items()):
            if not mesh.get("frames"):
                continue
            (res_dir / f"mesh_{i}.json").write_text(json.dumps(mesh))
            names.append({"name": name, "file": f"mesh_{i}.json"})
        (res_dir / "views.json").write_text(json.dumps(names))
        if names:  # keep /mesh (no view) working for the default view
            (res_dir / "mesh.json").write_text((res_dir / names[0]["file"]).read_text())

    async def _poll_progress(self, run_id: str, every: float = 30.0) -> None:
        """While the job runs, read the product's progress from the cluster: fraction done,
        ETA and a live history so the dashboard can plot a run that takes hours."""
        product = PRODUCTS[self.db.get(run_id).product]
        while True:
            await asyncio.sleep(every)
            run = self.db.get(run_id)
            if run is None or run.state != "RUNNING" or not run.workdir:
                continue
            try:
                out = await asyncio.wait_for(self.cluster(run.cluster).transport.run(
                    f"cd {shlex.quote(run.workdir)} && {{ {product.progress_cmd}; }}", check=False), 25)
                prev = (run.kpis or {}).get("_progress", {})
                prog, series = product.progress(out.stdout, run.options, run.params, prev)
            except Exception as e:  # noqa: BLE001 - progress is best effort
                log.warning("progress %s: %s", run_id, e)
                continue
            if series:
                res_dir = self.run_dir(run_id) / "results"
                res_dir.mkdir(parents=True, exist_ok=True)
                (res_dir / "series.json").write_text(json.dumps(series))
                prog["series_points"] = len(next(iter(series.values()), []))
            self._set(run_id, kpis={**(run.kpis or {}), "_progress": prog})

    async def cancel(self, run_id: str) -> Run:
        run = self.db.get(run_id)
        if run.job_id and not run.is_terminal:
            await self.cluster(run.cluster).cancel(run.job_id)
        elif not run.job_id and run.id in self._tasks:
            self._tasks[run.id].cancel()
            return self._set(run_id, state="CANCELLED")
        return run

    async def tail(self, run_id: str, lines: int = 80) -> str:
        run = self.db.get(run_id)
        local = sorted((self.run_dir(run_id) / "results").glob("job*.out"))
        if local:
            return "\n".join(local[-1].read_text(errors="replace").splitlines()[-lines:])
        if not run.workdir:
            return ""
        cmd = (f"cd {shlex.quote(run.workdir)} && f=$(ls -t job*.out 2>/dev/null | head -1); "
               f'[ -n "$f" ] && tail -n {int(lines)} "$f"')
        try:
            out = await asyncio.wait_for(self.cluster(run.cluster).transport.run(cmd, check=False), 15)
        except TimeoutError:
            return "(log unavailable: cluster did not answer in 15 s)"
        return out.stdout

    async def close(self) -> None:
        for t in self._tasks.values():
            t.cancel()
        for c in self._clusters.values():
            await c.close()


def _public(run: Run) -> dict:
    d = run.to_dict()
    for k in ("created_at", "updated_at", "finished_at"):
        v = d[k]
        if v is not None and v.tzinfo is None:  # SQLite drops tzinfo; values are stored in UTC
            v = v.replace(tzinfo=UTC)
        d[k] = v.isoformat() if v else None
    return d


_STAMP = re.compile(r"^\[simkivo\] (start|end) (\S+)", re.MULTILINE)


def job_usage(res_dir: Path, ntasks: int, price_per_core_hour: float | None) -> dict | None:
    """Wall time and core-hours of the job from the start/end stamps of the job script, and the
    cost estimate when the cluster has a price. Covers the job only: cloud head nodes and node
    boot time are not included."""
    stamps: dict[str, datetime] = {}
    for out in sorted(res_dir.glob("job*.out")):
        for kind, ts in _STAMP.findall(out.read_text(errors="replace")):
            try:
                stamps[kind] = datetime.fromisoformat(ts)
            except ValueError:
                pass
    if len(stamps) < 2:
        return None
    wall = max(0.0, (stamps["end"] - stamps["start"]).total_seconds())
    usage = {"wall_s": round(wall, 1), "core_hours": round(wall / 3600 * ntasks, 3)}
    if price_per_core_hour is not None:
        usage["price_per_core_hour"] = price_per_core_hour
        usage["cost_usd"] = round(usage["core_hours"] * price_per_core_hour, 4)
    return usage
