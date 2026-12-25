"""Facade: one object per configured cluster = transport + scheduler adapter + provider."""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Callable
from pathlib import Path

from .adapters import ADAPTERS, SchedulerAdapter
from .adapters.base import shell_path
from .config import ClusterConfig, Config, SSHTransportConfig
from .models import Capacity, JobSpec, JobStatus, SubmittedJob
from .providers import PROVIDERS, ClusterProvider
from .transport import CONNECTION_ERRORS, LocalTransport, SSHTransport, Transport, TransportError

GONE_AFTER_S = 120.0  # a scheduler that just restarted may not know its jobs for a moment
MAX_BACKOFF_S = 60.0


def make_transport(cfg: ClusterConfig) -> Transport:
    t = cfg.transport
    if isinstance(t, SSHTransportConfig):
        return SSHTransport(
            host=t.host, user=t.user, port=t.port, key_file=t.key_file,
            jump_host=t.jump_host, known_hosts=t.known_hosts,
            strict_host_key=t.strict_host_key,
        )
    return LocalTransport()


class Cluster:
    def __init__(self, name: str, cfg: ClusterConfig, transport: Transport | None = None) -> None:
        self.name, self.cfg = name, cfg
        self.transport = transport or make_transport(cfg)
        self.adapter: SchedulerAdapter = ADAPTERS[cfg.scheduler](
            self.transport, name, cfg.workdir_root, cfg
        )
        self.provider: ClusterProvider = PROVIDERS[cfg.provider](name, cfg)

    @classmethod
    def from_config(cls, config: Config, name: str) -> Cluster:
        if name not in config.clusters:
            raise KeyError(f"unknown cluster '{name}' (known: {', '.join(config.clusters)})")
        return cls(name, config.clusters[name])

    def with_defaults(self, spec: JobSpec) -> JobSpec:
        """Fill unset resource fields (queue etc.) from the cluster defaults and put the cluster's
        job environment (solver root, modules, setup lines, env) in front of the spec's own."""
        merged = self.cfg.defaults.model_dump() | spec.resources.model_dump(exclude_unset=True)
        return spec.model_copy(update={
            "resources": type(spec.resources)(**merged),
            "env": self.cfg.env | spec.env,
            "modules": self.cfg.modules + [m for m in spec.modules if m not in self.cfg.modules],
            "setup": [f"export SIMKIVO_SOLVERS={shell_path(self.cfg.solvers_root)}",
                      *self.cfg.setup, *spec.setup],
        })

    async def submit(self, spec: JobSpec, inputs: Path | None = None) -> SubmittedJob:
        await self.provider.ensure_ready()
        spec = self.with_defaults(spec)
        workdir = await self.adapter.prepare_workdir(spec)
        if inputs is not None and inputs.is_file() and inputs.name.endswith(".tar.gz"):
            # many cases (a job array) travel as one archive, unpacked in the job directory
            remote = f"{workdir}/{inputs.name}"
            await self.transport.put(inputs, remote)
            await self.transport.run(f"cd {shlex.quote(workdir)} && tar xzf {shlex.quote(inputs.name)}"
                                     f" && rm -f {shlex.quote(inputs.name)}")
        elif inputs is not None:
            await self.upload(inputs, workdir)
        return await self.adapter.submit(spec, workdir)

    async def upload(self, local: Path, remote_dir: str) -> None:
        """Copy a local case directory's *contents* into remote_dir."""
        if local.is_dir():
            for child in sorted(local.iterdir()):
                await self.transport.put(child, f"{remote_dir}/{child.name}")
        else:
            await self.transport.put(local, f"{remote_dir}/{local.name}")

    async def download(self, remote_dir: str, local: Path) -> None:
        await self.transport.get(remote_dir, local)

    async def status(self, job_id: str) -> JobStatus:
        return await self.adapter.status(job_id)

    async def cancel(self, job_id: str) -> None:
        await self.adapter.cancel(job_id)

    async def capacity(self) -> Capacity:
        return await self.adapter.capacity()

    async def installed_solvers(self) -> list[str]:
        """The solver packages in the solvers root (dist/<name>-<version>), e.g. su2-8.5.0."""
        out = await self.transport.run(f"ls -1 {shell_path(self.cfg.solvers_root)}/dist 2>/dev/null; true")
        return sorted(ln.strip() for ln in out.stdout.splitlines() if ln.strip() and not ln.startswith("."))

    async def wait(self, job_id: str, poll: float = 5.0, timeout: float | None = None,
                   on_change=None, on_error: Callable[[Exception], None] | None = None,
                   gone_after: float = GONE_AFTER_S) -> JobStatus:
        """Follow a job until it ends, can never start (`unsatisfiable`), or the scheduler has not
        known it for `gone_after` seconds (`gone`: it ended, how is not known here).

        A cluster that does not answer says nothing about the job: with `on_error` the wait goes on,
        asking less often; `on_error` gets each failure and may raise to give up. Without it the
        failure is raised."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout if timeout else None
        last = gone_since = None
        failures = 0
        while True:
            try:
                st = await self.status(job_id)
                if st.reason == "no_answer" and on_error:
                    raise TransportError(st.detail or "the scheduler does not answer")
            except (*CONNECTION_ERRORS, ValueError) as e:  # ValueError: a cut-off answer
                if on_error is None:
                    raise
                on_error(e)
                failures += 1
                last = gone_since = None  # tell on_change when it answers again
                if deadline and loop.time() > deadline:
                    raise TimeoutError(f"job {job_id}: the cluster did not answer within {timeout}s") from e
                await asyncio.sleep(max(poll, min(poll * 2 ** min(failures, 10), MAX_BACKOFF_S)))
                continue
            failures = 0
            if on_change and (st.state, st.detail) != last:
                on_change(st)
                last = (st.state, st.detail)
            # a queued job the scheduler can never start: the caller decides (cancel, report)
            if st.state.is_terminal or st.reason == "unsatisfiable":
                return st
            if st.reason == "gone":
                gone_since = loop.time() if gone_since is None else gone_since
                if loop.time() - gone_since >= gone_after:
                    return st
            else:
                gone_since = None
            if deadline and loop.time() > deadline:
                raise TimeoutError(f"job {job_id} still {st.state} after {timeout}s"
                                   + (f" ({st.detail})" if st.detail else ""))
            await asyncio.sleep(poll)

    async def tail(self, path: str, lines: int = 50) -> str:
        out = await self.transport.run(f"tail -n {int(lines)} {shell_path(path)}", check=False)
        return out.stdout

    async def close(self) -> None:
        await self.transport.close()
