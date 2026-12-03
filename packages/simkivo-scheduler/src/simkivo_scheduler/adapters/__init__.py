from .base import SchedulerAdapter, safe_name
from .pbs import PBSAdapter
from .slurm import SlurmAdapter

ADAPTERS: dict[str, type[SchedulerAdapter]] = {
    "slurm": SlurmAdapter,
    "pbs": PBSAdapter,
}

__all__ = ["ADAPTERS", "PBSAdapter", "SchedulerAdapter", "SlurmAdapter", "safe_name"]
