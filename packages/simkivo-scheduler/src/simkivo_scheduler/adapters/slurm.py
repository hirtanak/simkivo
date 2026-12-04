from __future__ import annotations

import re
import shlex

from ..models import JobState, JobStatus
from .base import SchedulerAdapter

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


def failure_reason(raw: str | None) -> str | None:
    return _REASONS.get(raw.split()[0].rstrip("+").upper()) if raw else None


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


class SlurmAdapter(SchedulerAdapter):
    kind = "slurm"
    template = "slurm.sh.j2"

    def submit_command(self, script: str) -> str:
        return f"sbatch --parsable {shlex.quote(script)}"

    def parse_submit(self, stdout: str) -> str:
        # --parsable: "<jobid>" or "<jobid>;<cluster>"
        line = stdout.strip().splitlines()[-1]
        return line.split(";")[0].strip()

    async def status(self, job_id: str) -> JobStatus:
        jid = shlex.quote(job_id)
        # scontrol works without accounting (slurmdbd) as long as the job is within MinJobAge.
        out = await self.transport.run(f"scontrol show job -o {jid}", check=False)
        if out.returncode == 0 and "JobState=" in out.stdout:
            f = parse_scontrol(out.stdout)
            raw = f.get("JobState", "")
            return JobStatus(
                job_id=job_id,
                state=map_state(raw),
                raw_state=raw,
                exit_code=parse_exit_code(f.get("ExitCode")),
                nodes=f.get("NodeList") if f.get("NodeList") not in (None, "(null)") else None,
                reason=failure_reason(raw),
            )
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
        return JobStatus(job_id=job_id, state=JobState.UNKNOWN)

    async def first_host(self, nodes: str) -> str | None:
        """Slurm node lists are compressed ("htc-[1-2]"): scontrol expands them."""
        out = await self.transport.run(f"scontrol show hostnames {shlex.quote(nodes)}", check=False)
        return next((ln.strip() for ln in out.stdout.splitlines() if ln.strip()), None)

    async def cancel(self, job_id: str) -> None:
        await self.transport.run(f"scancel {shlex.quote(job_id)}")
