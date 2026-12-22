"""Provider-neutral interface for creating and managing cloud HPC clusters.

A provisioner manages two kinds of resources:

- a *server*: the cloud cluster manager (an Azure CycleCloud VM, an AWS ParallelCluster setup)
  with its network, storage and identity;
- *clusters* on that server: a scheduler (Slurm, OpenPBS) with node arrays that grow on demand.

Everything that changes the cloud takes a validated spec, is described by `plan()` first (resources
and their hourly prices, for the user to approve), and reports its progress step by step through a
`Progress` callback, because it runs for minutes. Secrets (admin password, SSH key) are written to
`workdir` (owner-only files) and never returned or logged.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

# (step id, state, detail) -> None; state: running | done | failed | skipped
Progress = Callable[[str, str, str], Awaitable[None]]


class CloudError(RuntimeError):
    """A cloud operation failed; the message is safe to show (no secrets)."""


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""


@dataclass
class PlanItem:
    """One billable resource of a plan."""

    resource: str  # e.g. "CycleCloud server VM"
    sku: str  # e.g. "Standard_D4s_v3"
    count: float = 1
    unit_price: float | None = None  # USD per hour (None = unknown)
    unit: str = "hour"
    note: str = ""

    @property
    def hourly(self) -> float | None:
        return None if self.unit_price is None or self.unit != "hour" else self.unit_price * self.count


@dataclass
class Plan:
    what: Literal["server", "cluster"]
    summary: str
    items: list[PlanItem] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def hourly_usd(self) -> float | None:
        prices = [i.hourly for i in self.items if i.unit == "hour"]
        return None if any(p is None for p in prices) else round(sum(prices), 4)

    def to_dict(self) -> dict[str, Any]:
        return {"what": self.what, "summary": self.summary, "steps": self.steps,
                "warnings": self.warnings, "hourly_usd": self.hourly_usd,
                "items": [{"resource": i.resource, "sku": i.sku, "count": i.count,
                           "unit_price": i.unit_price, "unit": i.unit, "hourly": i.hourly,
                           "note": i.note} for i in self.items]}


class CloudProvisioner(ABC):
    """One cloud. Implementations register under the `simkivo.cloud` entry point group."""

    kind: str  # e.g. "azure-cyclecloud"
    title: str
    # can give people their own Linux accounts (no sudo) on a cluster's nodes: the *_account methods
    node_accounts: bool = False

    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir  # per-server folders with secrets live under here

    def server_dir(self, name: str) -> Path:
        d = self.workdir / name
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        return d

    @abstractmethod
    def schema(self, what: Literal["server", "cluster"]) -> dict[str, Any]:
        """JSON Schema of the inputs, for the dashboard's form."""

    @abstractmethod
    async def preflight(self, spec: dict[str, Any], name: str | None = None) -> list[Check]:
        """Read-only checks before a server named `name` is created (login, permissions, quota,
        terms, free names)."""

    @abstractmethod
    async def plan(self, what: Literal["server", "cluster"], spec: dict[str, Any],
                   server: dict[str, Any] | None = None, name: str | None = None) -> Plan: ...

    async def accounts(self) -> list[dict[str, Any]]:
        """Cloud accounts / subscriptions the server's login can use (id, name, default)."""
        return []

    @abstractmethod
    async def create_server(self, name: str, spec: dict[str, Any], progress: Progress) -> dict[str, Any]:
        """Create and initialise the server; returns its record (no secrets)."""

    @abstractmethod
    async def create_cluster(self, server: dict[str, Any], name: str, spec: dict[str, Any],
                             progress: Progress) -> dict[str, Any]:
        """Create and start a cluster; returns {"config": <clusters.yaml entry>, "cloud": {...}}."""

    @abstractmethod
    async def delete_cluster(self, server: dict[str, Any], cloud: dict[str, Any],
                             progress: Progress) -> None: ...

    async def server_power(self, server: dict[str, Any]) -> str:
        return "unknown"

    async def start_server(self, server: dict[str, Any], progress: Progress) -> None:
        raise CloudError(f"{self.title} servers cannot be started from Simkivo")

    async def stop_server(self, server: dict[str, Any], progress: Progress) -> None:
        raise CloudError(f"{self.title} servers cannot be stopped from Simkivo")

    async def build_image(self, server: dict[str, Any], progress: Progress) -> dict[str, Any]:
        """Build a node image with the solvers' software preinstalled; returns fields to merge
        into the server record (e.g. {"node_image": ...})."""
        raise CloudError(f"{self.title} cannot build node images")

    async def cluster_disks(self, server: dict[str, Any], name: str) -> list[dict[str, Any]]:
        """The disks a cluster keeps (read only), e.g. while it is stopped."""
        return []

    async def trust_host(self, server: dict[str, Any], host: str, known_hosts: Path) -> None:
        """Record the host key of a node reached through the server (before SSH to it)."""

    async def node_problems(self, server: dict[str, Any], cloud: dict[str, Any]) -> list[str]:
        """Nodes of a cluster whose software setup failed or keeps failing, one line each."""
        return []

    async def account_names(self, server: dict[str, Any]) -> set[str]:
        """Account names the server already has (lower case), whoever made them."""
        raise CloudError(f"{self.title} has no accounts for people on its nodes")

    async def allow_account(self, server: dict[str, Any], cloud: dict[str, Any], user: str,
                            public_key: str) -> None:
        """Let `user` log in to the nodes of this one cluster with the key, without sudo.
        Safe to repeat; the nodes may take a minute or two to follow."""
        raise CloudError(f"{self.title} has no accounts for people on its nodes")

    async def end_account(self, server: dict[str, Any], cloud: dict[str, Any], user: str) -> None:
        """Undo `allow_account` for this cluster and end the sessions still open. Safe to repeat."""
        raise CloudError(f"{self.title} has no accounts for people on its nodes")

    async def retire_account(self, server: dict[str, Any], user: str) -> None:
        """The person left: their key is removed; the name is never used again. Safe to repeat."""
        raise CloudError(f"{self.title} has no accounts for people on its nodes")

    @abstractmethod
    async def delete_server(self, server: dict[str, Any], progress: Progress) -> None:
        """Remove the server and everything created with it."""
