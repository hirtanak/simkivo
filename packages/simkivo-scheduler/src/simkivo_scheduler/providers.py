"""Cluster lifecycle (start/stop/readiness), separate from job submission.

On-prem clusters are always up. Cloud clusters keep a head node running and grow compute nodes on
demand through the scheduler, so "ready" means: the head node is up and the compute fleet may be
started. `Cluster.submit()` calls `ensure_ready()` first, which starts a stopped cloud cluster
and waits for it.

- ParallelCluster (AWS, v3): the `pcluster` CLI (`pip install aws-parallelcluster`), with AWS
  credentials from the usual chain (profile, env, SSO). Only the compute fleet is started or
  stopped; a stopped head node is reported, not started (that is an EC2 action).
- CycleCloud (Azure): cluster status over the REST API (`GET /clusters/{name}/status`) with HTTP
  basic auth from the environment variable named in the config; start/terminate through the
  `cyclecloud` CLI, which keeps its own credentials (`cyclecloud initialize`).

Credentials never live in clusters.yaml.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path
from typing import ClassVar

from .config import ClusterConfig


class ClusterState(StrEnum):
    READY = "READY"
    STARTING = "STARTING"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    UNKNOWN = "UNKNOWN"


class ProviderError(RuntimeError):
    pass


async def run_cli(*args: str, env: dict[str, str] | None = None) -> str:
    """Run a local CLI and return stdout; raise ProviderError with stderr on failure."""
    if shutil.which(args[0]) is None:
        raise ProviderError(f"`{args[0]}` not found on this machine (PATH)")
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env={**os.environ, **(env or {})},
    )
    out, err = await proc.communicate()
    if proc.returncode:
        raise ProviderError(f"{' '.join(args[:2])} failed ({proc.returncode}): "
                            f"{(err or out).decode().strip()[:500]}")
    return out.decode()


class ClusterProvider(ABC):
    poll_s = 20.0

    def __init__(self, name: str, cfg: ClusterConfig) -> None:
        self.name, self.cfg = name, cfg

    @abstractmethod
    async def state(self) -> ClusterState: ...

    async def detail(self) -> dict:
        """Provider-specific status for display (head node, fleet, ...)."""
        return {"state": await self.state()}

    async def ensure_ready(self) -> None:
        """Start the cluster if it is stopped. No-op for clusters that are always up."""

    async def stop(self) -> None:
        raise ProviderError(f"{type(self).__name__} cannot be stopped")

    async def _wait_ready(self, timeout_s: float) -> None:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        while (st := await self.state()) != ClusterState.READY:
            elapsed = loop.time() - t0
            # a stopped cluster may take a few polls to show the start request; after that it
            # did not take (or the cluster went down again)
            if st in (ClusterState.STOPPED, ClusterState.UNKNOWN) and elapsed > 3 * self.poll_s:
                raise ProviderError(f"cluster {self.name} is {st} after the start request")
            if elapsed > timeout_s:
                raise ProviderError(f"cluster {self.name} still {st} after {timeout_s:.0f} s")
            await asyncio.sleep(self.poll_s)


class OnPremProvider(ClusterProvider):
    async def state(self) -> ClusterState:
        return ClusterState.READY


class ParallelClusterProvider(ClusterProvider):
    """AWS ParallelCluster v3 via `pcluster describe-cluster` / `update-compute-fleet`."""

    # clusterStatus of a usable cluster; *_IN_PROGRESS = being created/updated
    _OK: ClassVar[frozenset[str]] = frozenset({"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_FAILED"})  # UPDATE_FAILED rolls back
    _FLEET: ClassVar[dict[str, ClusterState]] = {
        "RUNNING": ClusterState.READY, "ENABLED": ClusterState.READY,  # ENABLED = AWS Batch
        "START_REQUESTED": ClusterState.STARTING, "STARTING": ClusterState.STARTING,
        "STOP_REQUESTED": ClusterState.STOPPING, "STOPPING": ClusterState.STOPPING,
        "STOPPED": ClusterState.STOPPED, "DISABLED": ClusterState.STOPPED,
    }

    def __init__(self, name: str, cfg: ClusterConfig) -> None:
        super().__init__(name, cfg)
        if cfg.parallelcluster is None:
            raise ValueError(f"cluster {name}: provider parallelcluster needs a "
                             "`parallelcluster:` section (cluster_name, region)")
        self.pc = cfg.parallelcluster

    async def _pcluster(self, *args: str) -> dict:
        out = await run_cli(
            "pcluster", *args, "--cluster-name", self.pc.cluster_name, "--region", self.pc.region,
            env={"AWS_PROFILE": self.pc.profile} if self.pc.profile else None)
        return json.loads(out or "{}")

    async def detail(self) -> dict:
        d = await self._pcluster("describe-cluster")
        head = d.get("headNode") or {}
        return {"state": self._state(d), "cluster_status": d.get("clusterStatus"),
                "fleet_status": d.get("computeFleetStatus"), "head_node": head.get("state"),
                "head_node_ip": head.get("publicIpAddress") or head.get("privateIpAddress"),
                "version": d.get("version")}

    def _state(self, d: dict) -> ClusterState:
        status = d.get("clusterStatus", "")
        if status.endswith("_IN_PROGRESS"):
            return ClusterState.STARTING if status.startswith(("CREATE", "UPDATE")) \
                else ClusterState.STOPPING
        if status not in self._OK:
            return ClusterState.UNKNOWN
        if (d.get("headNode") or {}).get("state", "running") != "running":
            return ClusterState.STOPPED
        return self._FLEET.get(d.get("computeFleetStatus", ""), ClusterState.UNKNOWN)

    async def state(self) -> ClusterState:
        return self._state(await self._pcluster("describe-cluster"))

    async def ensure_ready(self) -> None:
        d = await self._pcluster("describe-cluster")
        st = self._state(d)
        if st == ClusterState.READY:
            return
        head = (d.get("headNode") or {}).get("state", "running")
        if head != "running":
            raise ProviderError(f"cluster {self.name}: head node is {head}; start it in EC2 "
                                "(pcluster only starts and stops the compute fleet)")
        if st in (ClusterState.STOPPED, ClusterState.STOPPING):
            await self._pcluster("update-compute-fleet", "--status", "START_REQUESTED")
        elif st == ClusterState.UNKNOWN:
            raise ProviderError(f"cluster {self.name}: status {d.get('clusterStatus')} / "
                                f"fleet {d.get('computeFleetStatus')}")
        await self._wait_ready(self.pc.start_timeout_s)

    async def stop(self) -> None:
        await self._pcluster("update-compute-fleet", "--status", "STOP_REQUESTED")


class CycleCloudProvider(ClusterProvider):
    """Azure CycleCloud: REST `GET /clusters/{name}/status`; `cyclecloud start_cluster` /
    `terminate_cluster` (terminate removes the nodes but keeps the cluster definition).

    With `cyclecloud.ssh` (clusters created by Simkivo), all three run on the CycleCloud VM over
    SSH instead: the state from CycleCloud's datastore, start and terminate with its CLI. No
    password is needed then."""

    _STATES: ClassVar[dict[str, ClusterState]] = {
        "started": ClusterState.READY,
        "starting": ClusterState.STARTING, "activating": ClusterState.STARTING,
        "validating": ClusterState.STARTING,
        "terminating": ClusterState.STOPPING, "deactivating": ClusterState.STOPPING,
        "terminated": ClusterState.STOPPED, "off": ClusterState.STOPPED,
    }

    def __init__(self, name: str, cfg: ClusterConfig) -> None:
        super().__init__(name, cfg)
        if cfg.cyclecloud is None or (cfg.cyclecloud.url is None and cfg.cyclecloud.ssh is None):
            raise ValueError(f"cluster {name}: provider cyclecloud needs a `cyclecloud:` "
                             "section (cluster_name and url, or ssh)")
        self.cc = cfg.cyclecloud

    async def _remote(self, cmd: str) -> str:
        from .transport import SSHTransport, TransportError

        s = self.cc.ssh
        t = SSHTransport(host=s.host, user=s.user, port=s.port, key_file=s.key_file,
                         jump_host=s.jump_host, known_hosts=s.known_hosts,
                         strict_host_key=s.strict_host_key)
        try:
            return (await t.run(cmd)).stdout
        except TransportError as e:
            raise ProviderError(f"CycleCloud VM {s.host}: {e}") from e
        finally:
            await t.close()

    async def _status(self) -> dict:
        if self.cc.ssh is not None:
            q = ("SELECT State, TargetState FROM Cloud.Cluster WHERE ClusterName==\""
                 + self.cc.cluster_name + "\"")
            out = await self._remote("sudo /opt/cycle_server/cycle_server execute --format json "
                                     + shlex.quote(q))
            rows = json.loads(out or "[]")
            if not rows:
                raise ProviderError(f"CycleCloud has no cluster {self.cc.cluster_name!r}")
            d = {"state": rows[0].get("State"), "targetState": rows[0].get("TargetState")}
            if str(d["state"]).lower() == "started":
                # the cluster is "Started" minutes before its head node can take jobs (Slurm
                # calls it scheduler, OpenPBS server)
                q = ("SELECT Name, State FROM Cloud.Node WHERE ClusterName==\"" + self.cc.cluster_name
                     + "\" && (Name==\"scheduler\" || Name==\"server\")")
                out = await self._remote("sudo /opt/cycle_server/cycle_server execute --format json "
                                         + shlex.quote(q))
                head = (json.loads(out or "[]") or [{}])[0]
                d["head_node"] = head.get("State")
                if head and head.get("State") != "Started":
                    d["state"] = "Starting"
            return d
        import httpx

        cred = os.environ.get(self.cc.credentials_env, "")
        if ":" not in cred:
            raise ProviderError(f"set {self.cc.credentials_env}=user:password for the "
                                "CycleCloud REST API")
        user, password = cred.split(":", 1)
        url = f"{self.cc.url.rstrip('/')}/clusters/{self.cc.cluster_name}/status"
        try:
            async with httpx.AsyncClient(auth=(user, password), verify=self.cc.verify_tls,
                                         timeout=30) as client:
                r = await client.get(url, params={"nodes": "false"})
        except httpx.HTTPError as e:
            raise ProviderError(f"CycleCloud {url}: {e}") from e
        if r.status_code != 200:
            raise ProviderError(f"CycleCloud {url}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    def _state(self, d: dict) -> ClusterState:
        return self._STATES.get(str(d.get("state", "")).lower(), ClusterState.UNKNOWN)

    async def state(self) -> ClusterState:
        return self._state(await self._status())

    async def detail(self) -> dict:
        d = await self._status()
        return {"state": self._state(d), "cluster_state": d.get("state"),
                "target_state": d.get("targetState"),
                "nodearrays": [{"name": a.get("name"), "max_core_count": a.get("maxCoreCount")}
                               for a in d.get("nodearrays") or []]}

    async def ensure_ready(self) -> None:
        st = await self.state()
        if st == ClusterState.READY:
            return
        if st in (ClusterState.STOPPED, ClusterState.STOPPING):
            await self._cli("start_cluster")
        elif st == ClusterState.UNKNOWN:
            raise ProviderError(f"cluster {self.name}: unexpected CycleCloud state")
        await self._wait_ready(self.cc.start_timeout_s)
        await self._refresh_host_key()

    async def _refresh_host_key(self) -> None:
        """A started cluster has a new head node VM: same private address, new host key. Read
        it through the CycleCloud VM (as when the cluster was created) and replace the old one
        in the cluster's known_hosts, or SSH to it would be refused."""
        t = self.cfg.transport
        if self.cc.ssh is None or getattr(t, "type", None) != "ssh" or not t.known_hosts:
            return
        keys = await self._remote(f"ssh-keyscan -T 10 -t ed25519,rsa {shlex.quote(t.host)} 2>/dev/null")
        if not keys.strip():
            raise ProviderError(f"could not read the host key of {t.host} after the start")
        path = Path(t.known_hosts).expanduser()
        kept = [ln for ln in (path.read_text().splitlines() if path.exists() else [])
                if ln.split(" ", 1)[0] != t.host]
        path.write_text("\n".join(kept + keys.strip().splitlines()) + "\n")
        path.chmod(0o600)

    async def stop(self) -> None:
        await self._cli("terminate_cluster")

    async def _cli(self, verb: str) -> None:
        if self.cc.ssh is not None:
            await self._remote(f"cyclecloud {verb} {shlex.quote(self.cc.cluster_name)}")
        else:
            await run_cli("cyclecloud", verb, self.cc.cluster_name)


PROVIDERS: dict[str, type[ClusterProvider]] = {
    "onprem": OnPremProvider,
    "cyclecloud": CycleCloudProvider,
    "parallelcluster": ParallelClusterProvider,
}
