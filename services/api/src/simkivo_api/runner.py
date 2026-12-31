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
import time
import traceback
import zlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from simkivo_scheduler import Cluster, JobSpec, JobState, Resources
from simkivo_scheduler.adapters.base import shell_path
from simkivo_scheduler.config import Config
from simkivo_scheduler.transport import CONNECTION_ERRORS, TransportError
from sqlalchemy import select

from .db import Database, Run
from .events import Broker
from .placement import Admission, Placer, is_auto
from .products import PRODUCTS
from .result_cache import ResultCache, case_key

log = logging.getLogger(__name__)
RESULT_ARCHIVE = "_simkivo_results.tgz"
NO_DIR, NO_RESULTS = 64, 65  # exit codes of the command that packs them
NOT_A_JOB_DIR = 66  # exit code of the command that deletes a job directory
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


def delete_command(workdir: str, root: str) -> str:
    """Shell command that deletes a job directory: only one below the cluster's job root (links
    resolved) that holds a job script. An element of a job array (<job>/d3) takes the array's
    directory with it when it was the last one."""
    wd = shlex.quote(workdir)
    job = '"${d%/*}"' if re.search(r"/d\d+$", workdir) else '"$d"'
    return (f"[ -e {wd} ] || exit 0; d=$(cd {wd} && pwd -P) && root=$(cd {shell_path(root)} && pwd -P) || exit 1; "
            f"job={job}; "
            f'case "$job" in "$root"/?*) ;; *) exit {NOT_A_JOB_DIR} ;; esac; '
            f'[ -f "$job/job.sh" ] || exit {NOT_A_JOB_DIR}; cd / && rm -rf -- "$d" || exit 1; '
            'if [ "$job" != "$d" ] && [ -z "$(ls -d "$job"/d[0-9]* 2>/dev/null)" ]; then rm -rf -- "$job"; fi')


class LostCluster(RuntimeError):
    """The cluster has not answered for so long that the run is no longer followed."""


class FetchError(RuntimeError):
    """The job ended, but its results could not be copied here."""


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
        # a cluster that does not answer: how long a job is still followed, and the pauses between
        # attempts to copy its results. After that the run ends as ERROR and refetch() takes it up again
        self.lost_after = 24 * 3600.0
        self.fetch_delays = (5.0, 15.0, 45.0, 135.0, 300.0, 600.0)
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
        # results of identical cases reused instead of computed (off unless SIMKIVO_RESULT_CACHE)
        self.result_cache: ResultCache | None = ResultCache.from_env()
        self._cache_keys: dict[str, str] = {}  # run id -> its case key, until it is stored
        # Simkivo's core limit per cluster (max_simkivo_cores) and the choice of cluster for "auto"
        self.admission = Admission(db, config)
        self.placer = Placer(self)
        # a run placed by "auto" that has not started after this long moves once to a cluster
        # that can start it now (0 = never)
        self.move_after_s = 600.0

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
        if run.is_terminal:  # its ranks are free: runs waiting for Simkivo's limit look again
            self.admission.notify()
        return run

    # -- lifecycle -----------------------------------------------------------------------

    def create(self, owner: str, product: str, cluster: str, params: dict, options: dict,
               ntasks: int = 4, label: str = "", study_id: str | None = None,
               trial_id: str | None = None, walltime: str | None = None,
               restart_of: str | None = None, restart_mode: str | None = None,
               start: bool = True, placement: dict | None = None) -> Run:
        """Validate and queue a run. Raises ValueError / pydantic.ValidationError. With
        start=False the run waits for start_array (several runs as one job array)."""
        p = PRODUCTS.get(product)
        if p is None:
            raise ValueError(f"unknown product {product!r} (known: {', '.join(PRODUCTS)})")
        if is_auto(cluster):
            cluster, placement = self.placer.choose(owner, product, ntasks, cluster)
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
        params = p.params.model_validate(params).model_dump()
        options = p.options.model_validate(options).model_dump()
        p.require_mesher(options)
        run = self.db.add(Run(
            owner_id=owner, product=product, cluster=cluster, ntasks=ntasks, params=params, options=options,
            label=label or product, state="building", study_id=study_id, trial_id=trial_id,
            walltime=walltime or None, restart_of=restart_of, restart_mode=restart_mode,
            placement=placement))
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
            return self.create(old.owner_id, old.product, old.cluster, old.params, PRODUCTS[old.product].stored(old.options),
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
            elif run.state == "building":
                self._set(run.id, state="ERROR", error="interrupted before submission")
            elif run.state == "QUEUED":  # waited for Simkivo's limit: built again and queued again
                self.start(run)
            else:
                names = " or ".join(f"{run.product}-{i}" for i in (run.id, run.trial_id) if i)
                self._set(run.id, state="ERROR", error="interrupted during submission: if a job named "
                          f"{names} is on the cluster, cancel it there")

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
                run = await self._to_build(run_id)
                if await self._from_cache(run_id):
                    return
                async with self._build_slots:
                    info = await self._build(product.build_args(inputs, run.params, run.options))
                if key := self._cache_keys.get(run_id):
                    info["cache_key"] = key
                run = self._set(run_id, state="submitting", build_info=info)
                workdir = None
            if self._cancelled(run_id):  # during the steps above; a cancelled build stops by itself
                return

            if not await self.admission.acquire(run.cluster, [run_id], run.ntasks, self._set, self._cancelled):
                return
            reserved = run.ntasks
            spec = JobSpec(name=f"{run.product}-{run_id}", workdir=workdir,
                           resources=Resources.spread(
                               run.ntasks, self.config.clusters[run.cluster].max_tasks_per_node,
                               walltime=run.walltime or product.walltime),
                           commands=[info["command"]])
            if self.config.clusters[run.cluster].provider != "onprem":
                # submit() starts a stopped cloud cluster first, which can take minutes
                self._set(run_id, state="CONFIGURING")
            try:
                job = await cluster.submit(spec, inputs=inputs)
                submitted = await self._submitted(run_id, cluster, job.job_id, job.workdir)
            finally:
                self.admission.release(run.cluster, reserved)
            if submitted:
                await self._monitor_and_fetch(run_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("run %s failed", run_id)
            if self._cancelled(run_id):
                return
            self._set(run_id, state="ERROR", error=f"{type(e).__name__}: {e}\n"
                      + "".join(traceback.format_exc(limit=3)))

    async def _to_build(self, run_id: str) -> Run:
        """The run whose case is built next, with its options written out as they were meant when it was
        stored (a run queued by an earlier version may lack some). Fails when their mesher is not
        available here: it is never replaced. A case already on its cluster does not come here."""
        run = self.db.get(run_id)
        product = PRODUCTS[run.product]
        options = product.stored(run.options)
        if options != run.options:
            run = self._set(run_id, options=options)
        await asyncio.to_thread(product.require_mesher, options)
        return run

    async def _from_cache(self, run_id: str) -> bool:
        """Look the case up in the result cache before it is built: on a hit the run ends with the
        cached result (True). On a miss the key is kept to store the result when the run ends."""
        if self.result_cache is None:
            return False
        run = self.db.get(run_id)
        key = await asyncio.to_thread(case_key, run.product, run.cluster, run.params, run.options)
        self._cache_keys[run_id] = key
        entry = self.result_cache.get(key)
        if entry is None:
            return False
        fields = await asyncio.to_thread(self.result_cache.apply, entry, self.run_dir(run_id) / "results")
        self._set(run_id, build_info=entry.build_info, **fields)
        log.info("run %s: result reused from run %s", run_id, entry.run_id)
        return True

    def _cancelled(self, run_id: str) -> bool:
        """Cancelled (and maybe deleted since) while its task was still at work."""
        run = self.db.get(run_id)
        return run is None or run.state == "CANCELLED"

    async def _submitted(self, run_id: str, cluster: Cluster, job_id: str, workdir: str) -> bool:
        """Record a run's new job. False if the run was cancelled during the submission: the
        job is then cancelled on the cluster."""
        if not self._cancelled(run_id):
            self._set(run_id, state="PENDING", job_id=job_id, workdir=workdir)
            return True
        if self.db.get(run_id) is not None:
            self._set(run_id, job_id=job_id, workdir=workdir)
        try:
            await cluster.cancel(job_id)
        except Exception as e:
            log.exception("run %s: job %s was not cancelled", run_id, job_id)
            if self.db.get(run_id) is not None:
                self._set(run_id, error=f"job {job_id} was submitted and could not be cancelled ({e}): "
                          "cancel it on the cluster")
        return False

    async def _array_lifecycle(self, run_ids: list[str]) -> None:
        pending = list(run_ids)
        try:
            first = self.db.get(run_ids[0])
            product, cluster = PRODUCTS[first.product], self.cluster(first.cluster)

            async def build(rid: str) -> tuple[str, Path, dict] | None:
                inputs = self.run_dir(rid) / "case"
                try:
                    run = await self._to_build(rid)
                    if await self._from_cache(rid):  # an identical case was computed before
                        pending.remove(rid)
                        return None
                    async with self._build_slots:
                        info = await self._build(product.build_args(inputs, run.params, run.options))
                except Exception as e:  # noqa: BLE001 - one bad design does not stop the others
                    self._set(rid, state="ERROR", error=f"{type(e).__name__}: {e}")
                    pending.remove(rid)
                    return None
                if self._cancelled(rid):  # cancelled while it was built
                    pending.remove(rid)
                    return None
                if key := self._cache_keys.get(rid):
                    info["cache_key"] = key
                self._set(rid, state="submitting", build_info=info)
                return rid, inputs, info

            built = [b for b in await asyncio.gather(*(build(r) for r in run_ids)) if b]
            for rid, _, _ in built:
                if self._cancelled(rid):  # after its own case was built, while others still were
                    pending.remove(rid)
            built = [b for b in built if b[0] in pending]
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
            ids = [rid for rid, _, _ in built]
            parallel = await self.admission.acquire(first.cluster, ids, first.ntasks, self._set, self._cancelled)
            if not parallel:
                return
            limit = cfg.array_max_parallel
            if parallel < len(built):  # Simkivo's limit on the cluster lets only some run at once
                limit = min(parallel, limit) if limit else parallel
            spec = JobSpec(name=f"{first.product}-{first.trial_id or first.id}",
                           resources=Resources.spread(first.ntasks, cfg.max_tasks_per_node,
                                                      walltime=first.walltime or product.walltime),
                           commands=cmds, array_size=len(built), array_max_parallel=limit)
            if cfg.provider != "onprem":
                for rid, _, _ in built:
                    self._set(rid, state="CONFIGURING")
            try:
                job = await cluster.submit(spec, inputs=archive)
                archive.unlink(missing_ok=True)
                for i, (rid, _, info) in enumerate(built):
                    element = cluster.adapter.array_element(job.job_id, i)
                    pending.remove(rid)
                    # counted against Simkivo's limit up to the array's parallel elements
                    self._set(rid, build_info={**info, "array": {"job": job.job_id, "parallel": limit}})
                    if not await self._submitted(rid, cluster, element, f"{job.workdir}/d{i}"):
                        continue
                    self._tasks[rid] = asyncio.create_task(self._monitor_and_fetch(rid), name=f"run-{rid}")
            finally:
                self.admission.release(first.cluster, parallel * first.ntasks)
            log.info("job array %s: %d runs on %s", job.job_id, len(built), first.cluster)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("job array of %s failed", run_ids)
            for rid in pending:
                if self._cancelled(rid):
                    continue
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

    async def _monitor_and_fetch(self, run_id: str, **wait) -> None:
        run = self.db.get(run_id)
        try:
            cluster = self.cluster(run.cluster)
        except KeyError as e:  # removed from clusters.yaml while the server was down
            self._set(run_id, state="ERROR", error=str(e.args[0]))
            return
        lost_since: float | None = None
        noted = False  # the notice shown is from here, not from _watch_nodes

        def on_change(st) -> None:
            nonlocal lost_since, noted
            lost_since = None
            if not st.state.is_terminal:
                notice = {"notice": st.detail} if st.detail else \
                    {"notice": None} if noted or st.state == JobState.RUNNING else {}
                noted = bool(st.detail)
                self._set(run_id, state=st.state.value, **notice)

        def on_error(e: Exception) -> None:
            nonlocal lost_since, noted
            now = time.monotonic()
            if lost_since is None:
                lost_since = now
                log.warning("run %s: %s does not answer: %s", run_id, run.cluster, e)
                noted = True
                self._set(run_id, notice=f"The cluster does not answer; the job may go on there. Trying again. ({e})"[:500])
            elif now - lost_since > self.lost_after:
                raise LostCluster(f"{run.cluster} has not answered for {self.lost_after / 3600:.0f} hours ({e}). "
                                  f"Job {run.job_id} may still be there: fetch the results when it answers again.") from e

        product = PRODUCTS[run.product]
        poller = (asyncio.create_task(self._poll_progress(run_id))
                  if product.progress_cmd and product.progress else None)
        watcher = (asyncio.create_task(self._watch_nodes(run_id))
                   if self.node_check and self.config.clusters[run.cluster].provider != "onprem"
                   else None)
        try:
            try:
                st = await cluster.wait(run.job_id, poll=self.poll_seconds, on_change=on_change,
                                        on_error=on_error, **wait)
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
            self._set(run_id, state="fetching", notice=None)
            res_dir = await self._fetch(run, cluster)
            product = PRODUCTS[run.product]
            # reading results takes seconds when they are large: in a thread, or every request waits
            kpis = await asyncio.to_thread(product.kpis, res_dir, run.options, run.params)
            if st.state == JobState.COMPLETED and kpis.get("normal_termination") is False:
                # files written by compute nodes over NFS can reach the scheduler after the job
                # is reported done (seen on CycleCloud): look once more before calling it failed
                await asyncio.sleep(self.refetch_delay)
                res_dir = await self._fetch(run, cluster)
                kpis = await asyncio.to_thread(product.kpis, res_dir, run.options, run.params)
            if usage := await asyncio.to_thread(
                    job_usage, res_dir, run.ntasks,
                    self.config.clusters[run.cluster].price_per_core_hour, run.job_id):
                kpis["_usage"] = usage
            # charts and 3D views are extras: a broken or missing result file costs the view,
            # not the run (its state comes from the solver and the KPIs)
            try:
                await asyncio.to_thread(self._write_series, run, res_dir)
            except Exception:
                log.warning("run %s: charts not available", run_id, exc_info=True)
                kpis["_warnings"] = [*kpis.get("_warnings", []), "charts could not be built"]
            try:
                await asyncio.to_thread(self._write_meshes, run, res_dir)
            except Exception:
                log.warning("run %s: 3D view not available", run_id, exc_info=True)
                kpis["_warnings"] = [*kpis.get("_warnings", []), "3D view could not be built"]
            if product.field and (st.state == JobState.COMPLETED or st.reason == "gone"):
                try:
                    await asyncio.to_thread(write_field, product, res_dir, run.options)
                except Exception:
                    log.warning("run %s: surface field not saved", run_id, exc_info=True)
            final = st.state.value
            if st.reason == "gone":  # nobody says how it ended: the job script's last line does
                final = "COMPLETED" if await asyncio.to_thread(job_finished, res_dir, run.job_id) \
                    and kpis.get("normal_termination") is not False else "FAILED"
            if st.state == JobState.COMPLETED and kpis.get("normal_termination") is False:
                final = "FAILED"
            error = None
            if final != "COMPLETED":
                error = f"scheduler state {st.raw_state}" if st.reason != "gone" else \
                    f"the scheduler does not know job {run.job_id} any more, and its log does not show a normal end"
                if st.reason in FAILURE_TEXT:
                    walltime = run.walltime or product.walltime
                    error += ": the job " + FAILURE_TEXT[st.reason].format(walltime=walltime)
                    if st.reason == "walltime":
                        error += (". Continue it with a longer walltime (resume)." if product.resumable
                                  else ". Retry it with a longer walltime.")
            done = self._set(run_id, state=final, kpis=kpis, error=error, notice=None,
                             failure=st.reason if final != "COMPLETED" else None)
            key = (done.build_info or {}).get("cache_key") or self._cache_keys.pop(run_id, None)
            if self.result_cache is not None and key:
                try:
                    await asyncio.to_thread(self.result_cache.put, key, done, res_dir)
                except Exception:
                    log.warning("run %s: result not stored in the cache", run_id, exc_info=True)
        except Exception as e:
            log.exception("monitor %s failed", run_id)
            known = {LostCluster: "lost", FetchError: "fetch"}.get(type(e))
            self._set(run_id, state="ERROR", notice=None, failure=known,
                      error=str(e) if known else f"{type(e).__name__}: {e}")

    async def _fetch(self, run: Run, cluster: Cluster) -> Path:
        """The product's result files in results/ (empty if the job wrote none). A copy that fails
        is tried again; FetchError when it keeps failing, with the earlier results left in place."""
        for wait in (*self.fetch_delays, None):
            try:
                return await self._transfer(run, cluster)
            except (*CONNECTION_ERRORS, tarfile.TarError, EOFError, zlib.error) as e:
                log.warning("run %s: results not copied: %s", run.id, e)
                if wait is None:
                    raise FetchError(f"the job has ended, but its results could not be copied from {run.cluster} "
                                     f"({e}). They are in {run.workdir} there: fetch them again.") from e
                self._set(run.id, notice=f"The results could not be copied yet; trying again. ({e})"[:500])
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def _transfer(self, run: Run, cluster: Cluster) -> Path:
        """Pack the product's result files remotely and copy one archive back."""
        patterns = " ".join(PRODUCTS[run.product].results)
        cmd = (f"cd {shlex.quote(run.workdir)} || exit {NO_DIR}; files=$(ls -d {patterns} 2>/dev/null); "
               f'[ -n "$files" ] || exit {NO_RESULTS}; tar czf {RESULT_ARCHIVE} $files')
        out = await cluster.transport.run(cmd, check=False)
        if out.returncode == NO_DIR:
            raise TransportError(f"the job directory {run.workdir} is not there")
        if out.returncode not in (0, 1, NO_RESULTS):  # tar's 1: a file changed while it was read
            raise TransportError(f"packing them failed ({out.returncode}): {out.stderr.strip()[-300:]}")
        res_dir = self.run_dir(run.id) / "results"
        new, archive = res_dir.with_name("results.new"), res_dir.with_name(RESULT_ARCHIVE)

        def unpack() -> None:
            if archive.exists():
                with tarfile.open(archive) as tar:
                    tar.extractall(new, filter="data")
            shutil.rmtree(res_dir, ignore_errors=True)
            new.rename(res_dir)
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir(parents=True)
        archive.unlink(missing_ok=True)  # left by a server that was stopped
        try:
            if out.returncode == NO_RESULTS:  # the job died before it wrote anything
                log.warning("run %s: no result files", run.id)
            else:
                await cluster.transport.get(f"{run.workdir}/{RESULT_ARCHIVE}", archive)
            await asyncio.to_thread(unpack)
        finally:
            archive.unlink(missing_ok=True)
            shutil.rmtree(new, ignore_errors=True)
        return res_dir

    @staticmethod
    def _write_series(run: Run, res_dir: Path) -> None:
        series = PRODUCTS[run.product].series(res_dir, run.options)
        (res_dir / "series.json").write_text(json.dumps(series))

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

    def refetch(self, run_id: str) -> Run:
        """Take up the job of a run that ended as FAILED or ERROR again: follow it if it still
        runs, then copy its results and evaluate them. Nothing is submitted."""
        run = self.db.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.state not in ("FAILED", "ERROR"):
            raise ValueError("only a run that ended as FAILED or ERROR can fetch its results again")
        if not (run.job_id and run.workdir):
            raise ValueError("the run never reached the cluster; retry it instead")
        if run.cluster not in self.config.clusters:
            raise ValueError(f"cluster {run.cluster!r} is no longer connected")
        with self.db.session() as s:
            if s.scalars(select(Run).where(Run.restart_of == run.id, Run.restart_mode == "resume")).first():
                raise ValueError("this run was continued in the same job directory; its results are in the newer run")
        run = self._set(run_id, state="fetching", error=None, failure=None, notice=None, finished_at=None)
        self._tasks[run_id] = asyncio.create_task(self._monitor_and_fetch(run_id, gone_after=0.0),
                                                  name=f"run-{run_id}")
        return run

    async def move_waiting(self) -> list[dict]:
        """Runs placed by "auto" that still wait (QUEUED in Simkivo or PENDING on the cluster)
        after move_after_s go, once, to a cluster that can start them now: the job is cancelled
        and the case built and submitted again there. Runs of a job array stay (one job)."""
        if not self.move_after_s:
            return []
        moved, now = [], datetime.now(UTC)
        in_arrays = {rid for ids in self._arrays.values() for rid in ids}
        for r in self.db.active():
            pl = r.placement
            if not pl or pl.get("moved") or r.state not in ("QUEUED", "PENDING") or r.id in in_arrays \
                    or (r.build_info or {}).get("array"):
                continue
            created = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=UTC)
            waited = (now - created).total_seconds()
            if waited < self.move_after_s:
                continue
            try:
                name, new = self.placer.choose(r.owner_id, r.product, r.ntasks, pl["requested"])
            except ValueError:
                continue
            if name == r.cluster or not new["candidates"][name]["fits_now"]:
                continue
            old = self.cluster(r.cluster)
            if r.job_id:
                try:  # it may have started since the last poll
                    still = (await old.status(r.job_id)).state == JobState.PENDING
                except Exception:
                    log.info("run %s: job state unknown, not moved", r.id, exc_info=True)
                    still = False
                if not still:
                    continue
            task = self._tasks.pop(r.id, None)
            if task is not None:
                task.cancel()
            if r.job_id:
                try:
                    await old.cancel(r.job_id)
                except Exception:
                    log.warning("run %s: job %s not cancelled, not moved", r.id, r.job_id, exc_info=True)
                    self._tasks[r.id] = asyncio.create_task(self._monitor_and_fetch(r.id), name=f"run-{r.id}")
                    continue
            record = {**new, "moved": {"from": r.cluster, "job": r.job_id, "at": now.isoformat(),
                                       "waited_s": round(waited)}}
            log.info("run %s: moved from %s to %s after %d s", r.id, r.cluster, name, waited)
            run = self._set(r.id, cluster=name, job_id=None, workdir=None, state="building", notice=None,
                            placement=record)
            self.start(run)
            moved.append({"run_id": r.id, "from": record["moved"]["from"], "to": name})
        return moved

    async def delete_job_dir(self, run: Run) -> bool:
        """Delete a finished run's job directory on the cluster. False if it has none, or another run
        (a resume) uses it. ValueError where it must not be deleted; TransportError if it could not."""
        if not (run.workdir and run.job_id):
            return False
        with self.db.session() as s:
            if s.scalars(select(Run).where(Run.cluster == run.cluster, Run.workdir == run.workdir,
                                           Run.id != run.id)).first() is not None:
                return False
        if run.cluster not in self.config.clusters:
            raise ValueError(f"cluster {run.cluster!r} is no longer connected; its files cannot be deleted from here")
        cluster = self.cluster(run.cluster)
        # a run that ended as ERROR or CANCELLED here may have a job that still writes there
        st = await cluster.status(run.job_id)
        if st.reason == "no_answer":
            raise TransportError(st.detail or "the scheduler does not answer")
        if not st.state.is_terminal and st.reason != "gone":
            raise ValueError(f"job {run.job_id} is still {st.state.value} on {run.cluster}; its files are kept")
        out = await cluster.transport.run(
            delete_command(run.workdir, self.config.clusters[run.cluster].workdir_root), check=False)
        if out.returncode == NOT_A_JOB_DIR:
            raise ValueError(f"{run.workdir} is not a job directory under this cluster's job root; delete it by hand")
        if out.returncode:
            raise TransportError(f"deleting {run.workdir} failed: {out.stderr.strip()[-300:] or out.returncode}")
        log.info("run %s: deleted %s on %s", run.id, run.workdir, run.cluster)
        return True

    async def cancel(self, run_id: str) -> Run:
        run = self.db.get(run_id)
        if run.job_id and not run.is_terminal:
            await self.cluster(run.cluster).cancel(run.job_id)
        elif not run.job_id and not run.is_terminal and run.id in self._tasks:
            task = self._tasks[run.id]
            # a job array's task builds the others too: it skips this one. During a submission the
            # job may exist already: the task goes on until it has the job's id, then cancels the job
            if task not in self._arrays and run.state == "building":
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
    # {KPI: why it must not order designs or decide a limit}
    d["uncertain"] = PRODUCTS[run.product].uncertain(run.kpis or {}) if run.state == "COMPLETED" and run.product in PRODUCTS else {}
    return d


_STAMP = re.compile(r"^\[simkivo\] (start|end) (\S+)", re.MULTILINE)


def _job_logs(res_dir: Path, job_id: str | None) -> list[Path]:
    """The logs of this job. A resumed run's directory also holds the earlier jobs' logs
    (Slurm: job-<id>.out; PBS: job.out, earlier ones renamed)."""
    logs = sorted(res_dir.glob("job*.out"))
    if job_id and len(logs) > 1:
        jid = job_id.split(".")[0]
        logs = [f for f in logs if f.name == f"job-{jid}.out"] or [f for f in logs if f.name == "job.out"] or logs
    return logs


def job_finished(res_dir: Path, job_id: str | None) -> bool:
    """The job script reached its last line: it stops at the first command that fails."""
    return any(kind == "end" for f in _job_logs(res_dir, job_id)
               for kind, _ in _STAMP.findall(f.read_text(errors="replace")))


def job_usage(res_dir: Path, ntasks: int, price_per_core_hour: float | None,
              job_id: str | None = None) -> dict | None:
    """Wall time and core-hours of the job from the start/end stamps of the job script, and the
    cost estimate when the cluster has a price. Covers the job only: cloud head nodes and node
    boot time are not included."""
    stamps: dict[str, datetime] = {}
    for out in _job_logs(res_dir, job_id):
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
