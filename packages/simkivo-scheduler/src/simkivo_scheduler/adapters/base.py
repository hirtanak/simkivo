from __future__ import annotations

import re
import secrets
import shlex
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

import jinja2

from ..models import Capacity, JobSpec, JobState, JobStatus, SubmittedJob
from ..transport import Transport

_env = jinja2.Environment(
    loader=jinja2.PackageLoader("simkivo_scheduler", "templates"),
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=jinja2.StrictUndefined,
)
_env.filters["shquote"] = shlex.quote


class SchedulerAdapter(ABC):
    """Translates JobSpec into scheduler commands executed through a Transport."""

    kind: str
    template: str
    script_name = "job.sh"

    def __init__(self, transport: Transport, cluster_name: str, workdir_root: str, cfg: Any = None) -> None:
        self.transport = transport
        self.cluster_name = cluster_name
        self.workdir_root = workdir_root.rstrip("/")

    def resolve_workdir(self, spec: JobSpec) -> str:
        """Absolute workdir as given, else under workdir_root.

        Without an explicit workdir every submission gets a fresh directory: reusing one lets
        tools that skip already-done steps (e.g. OpenFOAM RunFunctions) report stale results.
        """
        if spec.workdir and spec.workdir.startswith("/"):
            return spec.workdir
        sub = spec.workdir or (
            f"{safe_name(spec.name)}-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        )
        return f"{self.workdir_root}/{sub}"

    def render(self, spec: JobSpec, workdir: str) -> str:
        return _env.get_template(self.template).render(
            job=spec, res=spec.resources, workdir=workdir, job_name=self.job_name(spec)
        )

    def job_name(self, spec: JobSpec) -> str:
        return safe_name(spec.name)

    async def prepare_workdir(self, spec: JobSpec) -> str:
        workdir = self.resolve_workdir(spec)
        # Resolve to an absolute path on the remote side (handles ~ and relative roots).
        q = shell_path(workdir)
        # A new directory is for the submitting account only; an existing one keeps its permissions.
        out = await self.transport.run(f"{{ [ -d {q} ] || {{ mkdir -p {q} && chmod 700 {q}; }}; }} "
                                       f"&& cd {q} && pwd")
        return out.stdout.strip().splitlines()[-1]

    async def submit(self, spec: JobSpec, workdir: str | None = None) -> SubmittedJob:
        workdir = workdir or await self.prepare_workdir(spec)
        script_path = f"{workdir}/{self.script_name}"
        await self.transport.write_text(script_path, self.render(spec, workdir), mode=0o755)
        out = await self.transport.run(
            f"cd {shlex.quote(workdir)} && {self.submit_command(self.script_name)}"
        )
        return SubmittedJob(
            job_id=self.parse_submit(out.stdout),
            cluster=self.cluster_name,
            workdir=workdir,
            script_path=script_path,
        )

    @abstractmethod
    def submit_command(self, script: str) -> str: ...

    @abstractmethod
    def parse_submit(self, stdout: str) -> str: ...

    @abstractmethod
    async def status(self, job_id: str) -> JobStatus: ...

    @abstractmethod
    async def cancel(self, job_id: str) -> None: ...

    async def _cancel(self, cmd: str, over: re.Pattern[str]) -> None:
        """Run a cancel command; `over` = its message for a job that has ended or is forgotten."""
        out = await self.transport.run(cmd, check=False)
        if out.returncode and not over.search(out.stderr + out.stdout):
            out.check(cmd)

    async def jobs_in_queue(self) -> int:
        """Jobs of anyone that are running or waiting for nodes (not those held for good)."""
        raise NotImplementedError(f"{self.kind} cannot list its queue here")

    async def capacity(self) -> Capacity:
        """The cluster's nodes, their free CPUs and the jobs waiting in its queue."""
        raise NotImplementedError(f"{self.kind} cannot read its capacity here")

    def array_element(self, array_id: str, index: int) -> str:
        """The job id of one element of a job array, as the scheduler names it."""
        raise NotImplementedError(f"{self.kind} has no job arrays here")

    async def head_node(self, job_id: str) -> str | None:
        """Host name of the first node a running job has, or None."""
        st = await self.status(job_id)
        return await self.first_host(st.nodes) if st.nodes else None

    async def first_host(self, nodes: str) -> str | None:
        return nodes.split(",")[0].strip() or None


def unknown_job(job_id: str, gone: bool, said: str = "") -> JobStatus:
    """A job without a state: forgotten by the scheduler, or the scheduler could not be asked."""
    said = (said.strip().splitlines() or [""])[-1][:300]
    return JobStatus(
        job_id=job_id, state=JobState.UNKNOWN, raw_state=said or None, reason="gone" if gone else "no_answer",
        detail="the scheduler does not know this job any more" if gone
        else "the scheduler does not answer" + (f": {said}" if said else ""))


def safe_name(name: str, max_len: int = 64) -> str:
    """Scheduler-safe job/dir name: starts with a letter, [A-Za-z0-9_-] only."""
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "job"
    if not s[0].isalpha():
        s = "j" + s
    return s[:max_len]


def shell_path(path: str) -> str:
    """Quote a path for the remote shell but keep a leading ~ expandable."""
    if path == "~" or path.startswith("~/"):
        rest = path[2:]
        return "~/" + shlex.quote(rest) if rest else "~"
    return shlex.quote(path)
