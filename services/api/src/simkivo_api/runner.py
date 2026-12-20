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
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from simkivo_scheduler import Cluster, JobSpec, JobState, Resources
from simkivo_scheduler.config import Config
from sqlalchemy import select

from .db import Database, Run
from .events import Broker
from .products import PRODUCTS

log = logging.getLogger(__name__)
RESULT_ARCHIVE = "_simkivo_results.tgz"
WALLTIME = re.compile(r"^(\d+-)?\d{1,4}:[0-5]\d:[0-5]\d$")  # [D-]HH:MM:SS
FAILURE_TEXT = {
    "walltime": "stopped at the wall-clock limit ({walltime})",
    "memory": "ran out of memory",
    "node_fail": "a compute node failed",
    "preempted": "was preempted by the scheduler",
    "nodes": "did not get all of its nodes in time",
    # still queued, but the scheduler says it can never run: cancelled instead of waiting forever
    "unsatisfiable": "can never start: {ntasks} ranks need more cores or nodes than the cluster "
                     "has, so it was cancelled",
}


def _pack(archive: Path, cases: list[Path]) -> None:
    """The cases of a job array as d0, d1, ... in one archive."""
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tar:
        for i, case in enumerate(cases):
            tar.add(case, arcname=f"d{i}")



def write_field(product, res_dir: Path, options: dict) -> bool:
    """results/field.npz from the product's surface field (field surrogates); False if none."""
    arrays = product.field(res_dir, options)
    if not arrays:
        return False
    np.savez_compressed(res_dir / "field.npz", **arrays)
    return True

class Runner:
    def __init__(self, db: Database, config: Config, data_dir: Path, broker: Broker,
                 cluster_factory: Callable[[str], Cluster] | None = None,
                 poll_seconds: float = 5.0) -> None:
        self.db, self.config, self.data_dir, self.broker = db, config, data_dir, broker
        self.poll_seconds = poll_seconds
        self.refetch_delay = min(15.0, poll_seconds * 3)  # tests poll fast, so they wait little
        # cloud clusters: async (cluster name) -> problems of nodes that do not come up (set by
        # the app); checked while a run waits longer than node_watch_after seconds
        self.node_check: Callable[[str], Awaitable[list[str]]] | None = None
        self.node_watch_after, self.node_watch_every = 600.0, 120.0
        self._clusters: dict[str, Cluster] = {}
        self._factory = cluster_factory or (lambda name: Cluster.from_config(config, name))
        self._tasks: dict[str, asyncio.Task] = {}
        self._arrays: dict[asyncio.Task, list[str]] = {}  # job-array task -> its runs
        self._build_slots = asyncio.Semaphore(2)
        # (user, cluster) -> may the user run on it (set by the app; None = everyone may)
        self.may_use: Callable[[str, str], bool] | None = None

    # -- helpers -------------------------------------------------------------------------

    def cluster(self, name: str) -> Cluster:
        if name not in self._clusters:
            self._clusters[name] = self._factory(name)
        return self._clusters[name]

    def forget(self, name: str) -> None:
        """Drop the cached connection to a cluster whose settings changed or that was removed."""
        cluster = self._clusters.pop(name, None)
        if cluster is not None:
            try:
                asyncio.get_running_loop().create_task(cluster.close())
            except RuntimeError:  # no loop (CLI, tests): the transport is closed with the process
                pass

    def clusters_for(self, owner: str) -> list[str]:
        """The clusters the user may run on."""
        return [n for n in self.config.clusters if self.may_use is None or self.may_use(owner, n)]

    def require_cluster(self, owner: str, cluster: str) -> None:
        """ValueError unless the cluster exists and the user may run on it (one they may not
        use is reported like an unknown one)."""
        if cluster not in self.config.clusters or (self.may_use is not None
                                                   and not self.may_use(owner, cluster)):
            raise ValueError(f"unknown cluster {cluster!r} (known: {', '.join(self.clusters_for(owner))})")

    def run_dir(self, run_id: str) -> Path:
        return self.data_dir / "runs" / run_id

    def _set(self, run_id: str, **fields) -> Run:
        run = self.db.update(run_id, **fields)
        self.broker.publish({"type": "run", "run": _public(run)})
        return run

    # -- lifecycle -----------------------------------------------------------------------

    def create(self, owner: str, product: str, cluster: str, params: dict, options: dict,
               ntasks: int = 4, label: str = "", study_id: str | None = None,
               trial_id: str | None = None, walltime: str | None = None,
               restart_of: str | None = None, restart_mode: str | None = None,
               start: bool = True) -> Run:
        """Validate and queue a run. Raises ValueError / pydantic.ValidationError. With
        start=False the run waits for start_array (several runs as one job array)."""
        p = PRODUCTS.get(product)
        if p is None:
            raise ValueError(f"unknown product {product!r} (known: {', '.join(PRODUCTS)})")
        self.require_cluster(owner, cluster)
        if not 1 <= ntasks <= 4096:
            raise ValueError("ntasks must be between 1 and 4096")
        have = self.config.clusters[cluster].solvers
        if have is not None and PRODUCTS[product].solver not in have:
            raise ValueError(f"cluster {cluster!r} has no {PRODUCTS[product].solver} "
                             f"(installed: {', '.join(have) or 'none'})")
        self.check_ranks(cluster, ntasks)
        if walltime and not WALLTIME.match(walltime):
            raise ValueError(f"walltime {walltime!r}: use HH:MM:SS (or D-HH:MM:SS)")
        run = self.db.add(Run(
            owner_id=owner, product=product, cluster=cluster, ntasks=ntasks,
            params=p.params.model_validate(params).model_dump(),
            options=p.options.model_validate(options).model_dump(),
            label=label or product, state="building", study_id=study_id, trial_id=trial_id,
            walltime=walltime or None, restart_of=restart_of, restart_mode=restart_mode))
        if start:
            self.start(run)
        self.broker.publish({"type": "run", "run": _public(run)})
        return run

    def check_ranks(self, cluster: str, ntasks: int) -> None:
        """Refuse a rank count the cluster can never run (ValueError), before anything is
        submitted: a job asking for more cores than the cluster has waits in the queue forever."""
        cfg = self.config.clusters[cluster]
        per = cfg.max_tasks_per_node
        if per and ntasks > per and Resources.spread(ntasks, per).nodes > -(-ntasks // per):
            # every node runs the same number of ranks: 7 on 4-core nodes would take 7 nodes
            lo, hi = ntasks // per * per, -(-ntasks // per) * per
            raise ValueError(f"{ntasks} ranks do not split evenly over the {per}-core nodes of "
                             f"{cluster}: use for example {lo} or {hi}")
        if per and cfg.max_nodes and Resources.spread(ntasks, per).nodes > cfg.max_nodes:
            raise ValueError(f"{ntasks} ranks need more cores than {cluster} has "
                             f"({cfg.max_nodes} nodes x {per} cores = {cfg.max_nodes * per}): "
                             f"use at most {cfg.max_nodes * per} ranks")

    def uses_arrays(self, cluster: str, n: int, ntasks: int) -> bool:
        cfg = self.config.clusters[cluster]
        if cfg.scheduler == "kubernetes" and Resources.spread(ntasks, cfg.max_tasks_per_node).nodes > 1:
            return False  # an element of an Indexed Job is one pod, on one node
        return n >= 2 and cfg.job_arrays and cfg.scheduler in ("slurm", "pbs", "kubernetes")

    def start_array(self, run_ids: list[str]) -> None:
        """Build the runs' cases and submit them as one job array (same product, cluster,
        ranks and wall time: the runs of one trial). Each run is then followed on its own."""
        task = asyncio.create_task(self._array_lifecycle(run_ids), name=f"array-{run_ids[0]}")
        for rid in run_ids:  # cancel() before submission reaches the shared task's runs this way
            self._tasks[rid] = task
        self._arrays[task] = list(run_ids)

    def restart(self, run_id: str, mode: str = "retry", walltime: str | None = None) -> Run:
        """A new run from a finished one: `retry` builds a fresh case and job directory;
        `resume` submits the same job again in the old directory, where the product's script
        continues from its last checkpoint. Study and trial carry over."""
        old = self.db.get(run_id)
        if old is None:
            raise KeyError(run_id)
        if not old.is_terminal:
            raise ValueError("the run is still active; cancel it first")
        if mode not in ("retry", "resume"):
            raise ValueError("mode must be retry or resume")
        if walltime and not WALLTIME.match(walltime):
            raise ValueError(f"walltime {walltime!r}: use HH:MM:SS (or D-HH:MM:SS)")
        walltime = walltime or old.walltime
        depth, r = 1, old
        while r.restart_of and (r := self.db.get(r.restart_of)) is not None:
            depth += 1
        label = f"{re.sub(r' · (retry|resume) \d+$', '', old.label)} · {mode} {depth}"
        if mode == "retry":
            return self.create(old.owner_id, old.product, old.cluster, old.params, old.options,
                               old.ntasks, label, old.study_id, old.trial_id, walltime,
                               restart_of=old.id, restart_mode="retry")
        product = PRODUCTS[old.product]
        if not product.resumable:
            raise ValueError(f"{product.title} cannot continue a stopped job; retry it instead")
        if old.state == "COMPLETED":
            raise ValueError("the run completed; there is nothing to continue")
        if not (old.workdir and old.job_id and old.build_info.get("command")):
            raise ValueError("the run never reached the cluster; retry it instead")
        if any(r.workdir == old.workdir for r in self.db.active()):
            raise ValueError("another run is already working in this job directory")
        with self.db.session() as s:
            later = s.scalars(select(Run).where(Run.restart_of == old.id,
                                                Run.restart_mode == "resume")).first()
        if later is not None:
            raise ValueError(f"this run was already continued as {later.label!r}; "
                             "resume that run instead")
        run = self.db.add(Run(
            owner_id=old.owner_id, product=old.product, cluster=old.cluster, ntasks=old.ntasks,
            params=old.params, options=old.options, label=label, state="submitting",
            study_id=old.study_id, trial_id=old.trial_id, walltime=walltime,
            restart_of=old.id, restart_mode="resume", workdir=old.workdir,
            build_info=old.build_info))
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

    async def _lifecycle(self, run_id: str, prebuilt: tuple[Path, dict] | None = None) -> None:
        try:
            run = self.db.get(run_id)
            product = PRODUCTS[run.product]
            cluster = self.cluster(run.cluster)
            if prebuilt is not None:
                (inputs, info), workdir = prebuilt, None
            elif run.restart_mode == "resume":
                # same directory and command: the script picks up its last checkpoint
                info, workdir, inputs = run.build_info, run.workdir, None
                await self._keep_previous_output(run, cluster)
            else:
                inputs = self.run_dir(run_id) / "case"
                async with self._build_slots:
                    info = await self._build(product.build_args(inputs, run.params, run.options))
                run = self._set(run_id, state="submitting", build_info=info)
                workdir = None

            spec = JobSpec(name=f"{run.product}-{run_id}", workdir=workdir,
                           resources=Resources.spread(
                               run.ntasks, self.config.clusters[run.cluster].max_tasks_per_node,
                               walltime=run.walltime or product.walltime),
                           commands=[info["command"]])
            if self.config.clusters[run.cluster].provider != "onprem":
                # submit() starts a stopped cloud cluster first, which can take minutes
                self._set(run_id, state="CONFIGURING")
            job = await cluster.submit(spec, inputs=inputs)
            self._set(run_id, state="PENDING", job_id=job.job_id, workdir=job.workdir)
            await self._monitor_and_fetch(run_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("run %s failed", run_id)
            self._set(run_id, state="ERROR", error=f"{type(e).__name__}: {e}\n"
                      + "".join(traceback.format_exc(limit=3)))

    async def _array_lifecycle(self, run_ids: list[str]) -> None:
        pending = list(run_ids)
        try:
            first = self.db.get(run_ids[0])
            product, cluster = PRODUCTS[first.product], self.cluster(first.cluster)

            async def build(rid: str) -> tuple[str, Path, dict] | None:
                run = self.db.get(rid)
                inputs = self.run_dir(rid) / "case"
                try:
                    async with self._build_slots:
                        info = await self._build(product.build_args(inputs, run.params, run.options))
                except Exception as e:  # noqa: BLE001 - one bad design does not stop the others
                    self._set(rid, state="ERROR", error=f"{type(e).__name__}: {e}")
                    pending.remove(rid)
                    return None
                if self.db.get(rid).state == "CANCELLED":  # cancelled while it was built
                    pending.remove(rid)
                    return None
                self._set(rid, state="submitting", build_info=info)
                return rid, inputs, info

            built = [b for b in await asyncio.gather(*(build(r) for r in run_ids)) if b]
            if not built:
                return
            if len(built) == 1:  # the others failed or were cancelled: an ordinary job
                rid = built[0][0]
                pending.clear()
                self._tasks[rid] = asyncio.create_task(self._lifecycle(rid, prebuilt=built[0][1:]))
                return
            commands = {info["command"] for _, _, info in built}
            if len(commands) == 1:
                cmds = list(commands)
            else:  # different commands per design: chosen by the element's index
                cmds = ['case "$SIMKIVO_ARRAY_INDEX" in']
                cmds += [f"  {i}) {info['command']} ;;" for i, (_, _, info) in enumerate(built)]
                cmds += ["esac"]
            archive = self.run_dir(run_ids[0]) / "cases.tar.gz"
            await asyncio.to_thread(_pack, archive, [inputs for _, inputs, _ in built])
            cfg = self.config.clusters[first.cluster]
            spec = JobSpec(name=f"{first.product}-{first.trial_id or first.id}",
                           resources=Resources.spread(first.ntasks, cfg.max_tasks_per_node,
                                                      walltime=first.walltime or product.walltime),
                           commands=cmds, array_size=len(built),
                           array_max_parallel=cfg.array_max_parallel)
            if cfg.provider != "onprem":
                for rid, _, _ in built:
                    self._set(rid, state="CONFIGURING")
            job = await cluster.submit(spec, inputs=archive)
            archive.unlink(missing_ok=True)
            for i, (rid, _, _) in enumerate(built):
                element = cluster.adapter.array_element(job.job_id, i)
                cancelled = self.db.get(rid).state == "CANCELLED"  # during the submission
                self._set(rid, job_id=element, workdir=f"{job.workdir}/d{i}",
                          **({} if cancelled else {"state": "PENDING"}))
                pending.remove(rid)
                if cancelled:
                    await cluster.cancel(element)
                    continue
                self._tasks[rid] = asyncio.create_task(self._monitor_and_fetch(rid), name=f"run-{rid}")
            log.info("job array %s: %d runs on %s", job.job_id, len(built), first.cluster)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("job array of %s failed", run_ids)
            for rid in pending:
                self._set(rid, state="ERROR", error=f"{type(e).__name__}: {e}\n"
                          + "".join(traceback.format_exc(limit=3)))
        finally:
            self._arrays.pop(asyncio.current_task(), None)

    async def _keep_previous_output(self, run: Run, cluster: Cluster) -> None:
        """PBS writes job.out under a fixed name: keep the stopped job's log before resuming."""
        prev = self.db.get(run.restart_of) if run.restart_of else None
        if prev and prev.job_id:
            name = f"job-{re.sub(r'[^A-Za-z0-9]', '', prev.job_id.split('.')[0])}.out"
            wd = shlex.quote(run.workdir)
            await cluster.transport.run(f"cd {wd} && if [ -f job.out ]; then mv job.out {name}; fi",
                                        check=False)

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
                notice = {"notice": None} if st.state == JobState.RUNNING else {"notice": st.detail} if st.detail else {}
                self._set(run_id, state=st.state.value, **notice)

        product = PRODUCTS[run.product]
        poller = (asyncio.create_task(self._poll_progress(run_id))
                  if product.progress_cmd and product.progress else None)
        watcher = (asyncio.create_task(self._watch_nodes(run_id))
                   if self.node_check and self.config.clusters[run.cluster].provider != "onprem"
                   else None)
        try:
            try:
                st = await cluster.wait(run.job_id, poll=self.poll_seconds, on_change=on_change)
            finally:
                for t in (poller, watcher):
                    if t:
                        t.cancel()
            if st.state == JobState.CANCELLED:
                self._set(run_id, state="CANCELLED", notice=None)
                return
            if not st.state.is_terminal and st.reason == "unsatisfiable":
                # the scheduler will never start it (more cores or nodes than the cluster has)
                await cluster.cancel(run.job_id)
                self._set(run_id, state="FAILED", notice=None, failure="unsatisfiable",
                          error=f"scheduler state {st.raw_state}: the job "
                          + FAILURE_TEXT["unsatisfiable"].format(ntasks=run.ntasks)
                          + ". Submit it again with fewer ranks (ntasks).")
                return
            self._set(run_id, state="fetching")
            res_dir = await self._fetch(run, cluster)
            product = PRODUCTS[run.product]
            kpis = product.kpis(res_dir, run.options, run.params)
            if st.state == JobState.COMPLETED and kpis.get("normal_termination") is False:
                # files written by compute nodes over NFS can reach the scheduler after the job
                # is reported done (seen on CycleCloud): look once more before calling it failed
                await asyncio.sleep(self.refetch_delay)
                res_dir = await self._fetch(run, cluster)
                kpis = product.kpis(res_dir, run.options, run.params)
            if usage := job_usage(res_dir, run.ntasks,
                                  self.config.clusters[run.cluster].price_per_core_hour, run.job_id):
                kpis["_usage"] = usage
            # charts and 3D views are extras: a broken or missing result file costs the view,
            # not the run (its state comes from the solver and the KPIs)
            try:
                (res_dir / "series.json").write_text(json.dumps(product.series(res_dir, run.options)))
            except Exception:
                log.warning("run %s: charts not available", run_id, exc_info=True)
                kpis["_warnings"] = [*kpis.get("_warnings", []), "charts could not be built"]
            try:
                await asyncio.to_thread(self._write_meshes, run, res_dir)
            except Exception:
                log.warning("run %s: 3D view not available", run_id, exc_info=True)
                kpis["_warnings"] = [*kpis.get("_warnings", []), "3D view could not be built"]
            if product.field and st.state == JobState.COMPLETED:
                try:
                    await asyncio.to_thread(write_field, product, res_dir, run.options)
                except Exception:
                    log.warning("run %s: surface field not saved", run_id, exc_info=True)
            final = st.state.value
            if st.state == JobState.COMPLETED and kpis.get("normal_termination") is False:
                final = "FAILED"
            error = None
            if final != "COMPLETED":
                error = f"scheduler state {st.raw_state}"
                if st.reason in FAILURE_TEXT:
                    walltime = run.walltime or product.walltime
                    error += ": the job " + FAILURE_TEXT[st.reason].format(walltime=walltime)
                    if st.reason == "walltime":
                        error += (". Continue it with a longer walltime (resume)." if product.resumable
                                  else ". Retry it with a longer walltime.")
            self._set(run_id, state=final, kpis=kpis, error=error, notice=None,
                      failure=st.reason if final != "COMPLETED" else None)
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

    async def _watch_nodes(self, run_id: str) -> None:
        """While a cloud run waits for its nodes, say which ones fail to set up (CycleCloud
        retries such a node for ever and the job just stays pending)."""
        await asyncio.sleep(self.node_watch_after)
        while True:
            run = self.db.get(run_id)
            if run.state not in ("PENDING", "CONFIGURING"):
                if run.notice:
                    self._set(run_id, notice=None)
                return
            try:
                problems = await self.node_check(run.cluster)
            except Exception:  # a hint only; the run goes on
                log.warning("run %s: node check failed", run_id, exc_info=True)
                problems = []
            notice = ("Cluster nodes are not coming up: " + "; ".join(problems))[:500] if problems else None
            if notice != run.notice:
                self._set(run_id, notice=notice)
            await asyncio.sleep(self.node_watch_every)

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
            task = self._tasks[run.id]
            if task not in self._arrays:  # a job array's task builds the others too: it skips this one
                task.cancel()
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


def job_usage(res_dir: Path, ntasks: int, price_per_core_hour: float | None,
              job_id: str | None = None) -> dict | None:
    """Wall time and core-hours of the job from the start/end stamps of the job script, and the
    cost estimate when the cluster has a price. Covers the job only: cloud head nodes and node
    boot time are not included. A resumed run's directory also holds the earlier jobs' logs:
    only this job's log counts (Slurm: job-<id>.out; PBS: job.out, earlier ones renamed)."""
    stamps: dict[str, datetime] = {}
    logs = sorted(res_dir.glob("job*.out"))
    if job_id and len(logs) > 1:
        jid = job_id.split(".")[0]
        logs = [f for f in logs if f.name == f"job-{jid}.out"] or [f for f in logs if f.name == "job.out"] or logs
    for out in logs:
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
