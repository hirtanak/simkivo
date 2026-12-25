from __future__ import annotations

import json
import re
import shlex
import time

from ..models import Capacity, JobSpec, JobState, JobStatus, NodeLoad
from .base import SchedulerAdapter, safe_name, unknown_job

# OpenPBS job_state letters (qstat -f)
_STATE_MAP = {
    "Q": JobState.PENDING,
    "H": JobState.PENDING,
    "W": JobState.PENDING,
    "T": JobState.PENDING,
    "S": JobState.PENDING,
    "U": JobState.PENDING,
    "B": JobState.RUNNING,
    "R": JobState.RUNNING,
    "E": JobState.RUNNING,  # exiting
    "X": JobState.COMPLETED,  # finished subjob
}

# Exit_status values PBS sets itself (see PBS Professional Reference Guide, "Job Exit Status")
_EXIT_DELETED = {-3, 271}  # qdel before run / SIGTERM from qdel (256 + 15)


# negative Exit_status = the server killed the job for exceeding a resource limit
_EXIT_REASONS = {-29: "walltime", -28: "memory", -27: "memory"}


def map_finished(exit_status: int | None) -> JobState:
    if exit_status == 0:
        return JobState.COMPLETED
    if exit_status in _EXIT_DELETED:
        return JobState.CANCELLED
    return JobState.FAILED


_GONE = re.compile(r"Unknown Job Id", re.IGNORECASE)
_OVER = re.compile(r"Unknown Job Id|Job has finished", re.IGNORECASE)


class PBSAdapter(SchedulerAdapter):
    """OpenPBS / PBS Professional. Requires `job_history_enable=True` to see finished jobs."""

    kind = "pbs"
    template = "pbs.sh.j2"

    def job_name(self, spec: JobSpec) -> str:
        # PBS limits job names (15 chars on older releases) and needs a leading letter.
        return safe_name(spec.name, max_len=15)

    def submit_command(self, script: str) -> str:
        return f"qsub {shlex.quote(script)}"

    def parse_submit(self, stdout: str) -> str:
        # "123.server-hostname" — keep the full id, qstat/qdel accept it as-is.
        return stdout.strip().splitlines()[-1].strip()

    async def first_host(self, nodes: str) -> str | None:
        return first_exec_host(nodes)

    def array_element(self, array_id: str, index: int) -> str:
        # qsub prints "123[].server" for an array; its subjobs are "123[4].server"
        return array_id.replace("[]", f"[{index}]", 1)

    ARRAY_TTL_S = 3.0  # the runs of one array share one qstat call per poll

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._arrays: dict[str, tuple[float, str]] = {}

    async def status(self, job_id: str) -> JobStatus:
        if re.search(r"\[\d+\]", job_id):  # a subjob: all subjobs of the array in one qstat
            array_id = re.sub(r"\[\d+\]", "[]", job_id, count=1)
            now = time.monotonic()
            hit = self._arrays.get(array_id)
            if not hit or now - hit[0] >= self.ARRAY_TTL_S:
                out = await self.transport.run(f"qstat -t -fx -F json {shlex.quote(array_id)}", check=False)
                hit = (now, out.stdout if out.returncode == 0 else "")
                self._arrays[array_id] = hit
            if hit[1].strip() and job_id in json.loads(hit[1]).get("Jobs", {}):
                return parse_qstat_json(job_id, hit[1])
        out = await self.transport.run(f"qstat -fx -F json {shlex.quote(job_id)}", check=False)
        if out.returncode != 0 or not out.stdout.strip():
            return unknown_job(job_id, bool(_GONE.search(out.stderr)), out.stderr)
        return parse_qstat_json(job_id, out.stdout)

    async def jobs_in_queue(self) -> int:
        # begun array, exiting, queued, running, moving, waiting for its start time; not held
        out = await self.transport.run("qselect -s BEQRTW")
        return sum(1 for ln in out.stdout.splitlines() if ln.strip())

    async def capacity(self) -> Capacity:
        nodes = parse_pbsnodes((await self.transport.run("pbsnodes -aF json")).stdout)
        out = await self.transport.run("qselect -s Q")
        return Capacity(nodes=nodes, pending_jobs=sum(1 for ln in out.stdout.splitlines() if ln.strip()))

    async def cancel(self, job_id: str) -> None:
        await self._cancel(f"qdel {shlex.quote(job_id)}", _OVER)


_NODE_DOWN = re.compile(r"down|offline|unknown|stale|unresolvable|sleep|provisioning|maintenance")


def parse_pbsnodes(text: str) -> list[NodeLoad]:
    """`pbsnodes -aF json` -> nodes (a node is usable unless down, offline or the like)."""
    data = json.loads(text[text.index("{"):]) if "{" in text else {}
    out = []
    for name, n in (data.get("nodes") or {}).items():
        state = str(n.get("state", ""))
        cpus = float((n.get("resources_available") or {}).get("ncpus") or 0)
        used = float((n.get("resources_assigned") or {}).get("ncpus") or 0)
        up = not _NODE_DOWN.search(state)
        out.append(NodeLoad(name=name, up=up, cpus=cpus, free_cpus=max(0.0, cpus - used) if up else 0, state=state))
    return out


def first_exec_host(exec_host: str) -> str | None:
    """"ip-0A280106/0*4+ip-0A280105/0*4" -> "ip-0A280106"."""
    return exec_host.split("+")[0].split("/")[0].strip() or None


def parse_qstat_json(job_id: str, text: str) -> JobStatus:
    jobs = json.loads(text).get("Jobs", {})
    # qstat keys by the full id; match on numeric prefix if the caller passed a short id.
    info = jobs.get(job_id) or next(
        (v for k, v in jobs.items() if k.split(".")[0] == job_id.split(".")[0]), None
    )
    if info is None:
        return unknown_job(job_id, gone=True)  # the server answered, without this job
    raw = info.get("job_state", "")
    exit_status = info.get("Exit_status")
    exit_code = int(exit_status) if exit_status is not None else None
    state = map_finished(exit_code) if raw == "F" else _STATE_MAP.get(raw, JobState.UNKNOWN)
    return JobStatus(
        job_id=job_id,
        state=state,
        raw_state=raw,
        exit_code=exit_code,
        nodes=info.get("exec_host"),
        reason=(_EXIT_REASONS.get(exit_code) if state == JobState.FAILED
                # PBS: comment "Can Never Run: Insufficient amount of resource: ncpus ..."
                else "unsatisfiable" if state == JobState.PENDING
                and str(info.get("comment", "")).startswith("Can Never Run") else None),
    )
