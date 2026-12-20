from .base import SchedulerAdapter, safe_name
from .kubernetes import KubernetesAdapter
from .pbs import PBSAdapter
from .slurm import SlurmAdapter

ADAPTERS: dict[str, type[SchedulerAdapter]] = {
    "slurm": SlurmAdapter,
    "pbs": PBSAdapter,
    "kubernetes": KubernetesAdapter,
}

__all__ = ["ADAPTERS", "KubernetesAdapter", "PBSAdapter", "SchedulerAdapter", "SlurmAdapter", "safe_name"]
