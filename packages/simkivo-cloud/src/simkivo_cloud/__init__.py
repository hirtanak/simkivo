"""Cloud cluster provisioning for Simkivo. Provisioners are plugins (`simkivo.cloud` entry
points), so a cloud whose extra is not installed is simply absent."""

from __future__ import annotations

from importlib.metadata import entry_points
from pathlib import Path

from .base import Check, CloudError, CloudProvisioner, Plan, PlanItem, Progress

__all__ = ["Check", "CloudError", "CloudProvisioner", "Plan", "PlanItem", "Progress",
           "available", "load"]


def available() -> list[str]:
    return sorted(ep.name for ep in entry_points(group="simkivo.cloud"))


def load(kind: str, workdir: Path) -> CloudProvisioner:
    eps = {ep.name: ep for ep in entry_points(group="simkivo.cloud")}
    if kind not in eps:
        raise CloudError(f"cloud provisioner {kind!r} is not installed (available: {available()})")
    return eps[kind].load()(workdir)
