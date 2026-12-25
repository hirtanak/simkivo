from __future__ import annotations

import re
import shlex
import time

from ..models import Capacity, JobState, JobStatus, NodeLoad
from .base import SchedulerAdapter, unknown_job

# https://slurm.schedmd.com/squeue.html#SECTION_JOB-STATE-CODES
_STATE_MAP = {
    "PENDING": JobState.PENDING,
    "REQUEUED": JobState.PENDING,
    "REQUEUE_HOLD": JobState.PENDING,
    "SUSPENDED": JobState.PENDING,
    "CONFIGURING": JobState.CONFIGURING,
    "RUNNING": JobState.RUNNING,
    "COMPLETING": JobState.RUNNING,
    "STAGE_OUT": JobState.RUNNING,
    "COMPLETED": JobState.COMPLETED,
    "CANCELLED": JobState.CANCELLED,
    "FAILED": JobState.FAILED,
    "TIMEOUT": JobState.FAILED,
    "NODE_FAIL": JobState.FAILED,
    "OUT_OF_MEMORY": JobState.FAILED,
    "BOOT_FAIL": JobState.FAILED,
    "DEADLINE": JobState.FAILED,
    "PREEMPTED": JobState.FAILED,
}


_REASONS = {"TIMEOUT": "walltime", "DEADLINE": "walltime", "OUT_OF_MEMORY": "memory",
            "NODE_FAIL": "node_fail", "BOOT_FAIL": "node_fail", "PREEMPTED": "preempted"}


# pending reasons that never clear on their own: the job asks for more than the partition has
# (PartitionConfig: e.g. more CPUs than any node; BadConstraints: features no node has)
_NEVER_RUNS = {"PartitionConfig", "BadConstraints"}


# pending jobs that start only after somebody acts: they are no reason to keep nodes running
_WAITS_FOR_SOMEBODY = _NEVER_RUNS | {
    "JobHeldUser", "JobHeldAdmin", "DependencyNeverSatisfied", "PartitionNodeLimit",
    "PartitionTimeLimit", "launch failed requeued held"}


# scontrol for a job slurmctld has forgotten (MinJobAge after its end); sbatch gave it, so it ended
_GONE = re.compile(r"Invalid job id|^Job \S+ not found", re.MULTILINE)
_OVER = re.compile(r"Invalid job id|already completing or completed")


def failure_reason(raw: str | None) -> str | None:
    return _REASONS.get(raw.split()[0].rstrip("+").upper()) if raw else None


def pending_reason(raw: str | None, why: str | None) -> str | None:
    return "unsatisfiable" if map_state(raw or "") == JobState.PENDING and why in _NEVER_RUNS else None


def map_state(raw: str) -> JobState:
    # sacct prints e.g. "CANCELLED by 1000"
    return _STATE_MAP.get(raw.split()[0].rstrip("+").upper(), JobState.UNKNOWN) if raw else JobState.UNKNOWN


def parse_exit_code(value: str | None) -> int | None:
    # "0:0" = exitcode:signal
    if not value:
        return None
    code, _, sig = value.partition(":")
    try:
        return int(code) if not sig or int(sig) == 0 else 128 + int(sig)
    except ValueError:
        return None


def parse_scontrol(line: str) -> dict[str, str]:
    # `scontrol show job -o` = one line of Key=Value pairs (values have no spaces except a few
    # free-text fields we don't use).
    return dict(m.groups() for m in re.finditer(r"(\w+)=(\S*)", line))


def expand_task_ids(spec: str) -> list[int]:
    """ "4" | "3-7%2" | "1,3,5-6" -> task indices."""
    out: list[int] = []
    for part in spec.split("%")[0].split(","):
        a, _, b = part.partition("-")
        if a.isdigit():
            out += range(int(a), int(b) + 1) if b.isdigit() else [int(a)]
    return out


# one row per node and partition: name | state | CPUs allocated/idle/other/total
SINFO_NODES = "sinfo -h -N -o '%N|%T|%C'"
# states in which a node runs jobs; a suffix (* not responding, ! / # / % power changes, @ reboot)
# other than ~ (powered off, boots for a job) means it does not
_RUNS_JOBS = {"idle", "mixed", "allocated", "completing", "planned"}


def parse_sinfo_nodes(text: str) -> list[NodeLoad]:
    out: dict[str, NodeLoad] = {}
    for line in text.splitlines():
        f = line.strip().split("|")
        if len(f) < 3 or not f[0] or f[0] in out:
            continue
        state = f[1].strip().lower()
        cpus = [int(x) if x.isdigit() else 0 for x in f[2].split("/")]
        if len(cpus) != 4:
            continue
        up = state.rstrip("~") in _RUNS_JOBS
        out[f[0]] = NodeLoad(name=f[0], up=up, cpus=cpus[3], free_cpus=cpus[1] if up else 0, state=state)
    return list(out.values())


class SlurmAdapter(SchedulerAdapter):
    kind = "slurm"
    template = "slurm.sh.j2"

    def submit_command(self, script: str) -> str:
        return f"sbatch --parsable {shlex.quote(script)}"

    def parse_submit(self, stdout: str) -> str:
        # --parsable: "<jobid>" or "<jobid>;<cluster>"
        line = stdout.strip().splitlines()[-1]
        return line.split(";")[0].strip()

    ARRAY_TTL_S = 3.0  # the runs of one array share one scontrol call per poll

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._arrays: dict[str, tuple[float, dict[int, dict[str, str]]]] = {}

    async def _array_tasks(self, array_id: str) -> dict[int, dict[str, str]]:
        """Every task of a job array from one `scontrol show job -o <array id>`: running and
        finished tasks have a line each, pending ones share one ("ArrayTaskId=3-7%2")."""
        now = time.monotonic()
        hit = self._arrays.get(array_id)
        if hit and now - hit[0] < self.ARRAY_TTL_S:
            return hit[1]
        out = await self.transport.run(f"scontrol show job -o {shlex.quote(array_id)}", check=False)
        tasks: dict[int, dict[str, str]] = {}
        for line in out.stdout.splitlines() if out.returncode == 0 else []:
            f = parse_scontrol(line)
            for i in expand_task_ids(f.get("ArrayTaskId", "")):
                tasks[i] = f
        self._arrays[array_id] = (now, tasks)
        return tasks

    @staticmethod
    def _from_fields(job_id: str, f: dict[str, str]) -> JobStatus:
        raw = f.get("JobState", "")
        return JobStatus(
            job_id=job_id,
            state=map_state(raw),
            raw_state=raw,
            exit_code=parse_exit_code(f.get("ExitCode")),
            nodes=f.get("NodeList") if f.get("NodeList") not in (None, "(null)") else None,
            reason=failure_reason(raw) or pending_reason(raw, f.get("Reason")),
        )

    async def status(self, job_id: str) -> JobStatus:
        if m := re.fullmatch(r"(\d+)_(\d+)", job_id):  # an element of a job array
            f = (await self._array_tasks(m.group(1))).get(int(m.group(2)))
            if f and "JobState" in f:
                return self._from_fields(job_id, f)
        jid = shlex.quote(job_id)
        # scontrol works without accounting (slurmdbd) as long as the job is within MinJobAge.
        out = await self.transport.run(f"scontrol show job -o {jid}", check=False)
        if out.returncode == 0 and "JobState=" in out.stdout:
            return self._from_fields(job_id, parse_scontrol(out.stdout))
        said = out.stderr + out.stdout
        gone = out.returncode != 0 and bool(_GONE.search(said))
        # Fallback to accounting for jobs purged from slurmctld memory.
        out = await self.transport.run(
            f"sacct -n -X -P -j {jid} -o State,ExitCode,NodeList", check=False
        )
        line = next((ln for ln in out.stdout.splitlines() if ln.strip()), "")
        if out.returncode == 0 and line:
            raw, exit_code, nodes = (line.split("|") + ["", "", ""])[:3]
            return JobStatus(
                job_id=job_id,
                state=map_state(raw),
                raw_state=raw,
                exit_code=parse_exit_code(exit_code),
                nodes=nodes or None,
                reason=failure_reason(raw),
            )
        return unknown_job(job_id, gone, said)

    async def jobs_in_queue(self) -> int:
        out = await self.transport.run("squeue -a -h -o '%T|%r'")
        rows = [ln.strip().partition("|") for ln in out.stdout.splitlines() if ln.strip()]
        return sum(1 for state, _, why in rows
                   if not (state == "PENDING" and why.strip("()") in _WAITS_FOR_SOMEBODY))

    async def capacity(self) -> Capacity:
        nodes = parse_sinfo_nodes((await self.transport.run(SINFO_NODES)).stdout)
        out = await self.transport.run("squeue -a -h -t PD -o '%r'")
        pending = sum(1 for ln in out.stdout.splitlines()
                      if ln.strip() and ln.strip().strip("()") not in _WAITS_FOR_SOMEBODY)
        return Capacity(nodes=nodes, pending_jobs=pending)

    def array_element(self, array_id: str, index: int) -> str:
        return f"{array_id}_{index}"  # "123" -> "123_4"

    async def first_host(self, nodes: str) -> str | None:
        """Slurm node lists are compressed ("htc-[1-2]"): scontrol expands them."""
        out = await self.transport.run(f"scontrol show hostnames {shlex.quote(nodes)}", check=False)
        return next((ln.strip() for ln in out.stdout.splitlines() if ln.strip()), None)

    async def cancel(self, job_id: str) -> None:
        await self._cancel(f"scancel {shlex.quote(job_id)}", _OVER)
