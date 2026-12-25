"""Scheduler-independent job model."""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class JobState(StrEnum):
    PENDING = "PENDING"
    # Cloud clusters (CycleCloud / ParallelCluster) spend minutes booting nodes.
    CONFIGURING = "CONFIGURING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"

    @property
    def is_terminal(self) -> bool:
        return self in (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED)


class Resources(BaseModel):
    nodes: int = Field(1, ge=1)
    ntasks_per_node: int = Field(1, ge=1)
    cpus_per_task: int = Field(1, ge=1)
    walltime: str = "01:00:00"
    queue: str | None = None
    memory: str | None = None
    account: str | None = Field(None, pattern=r"^[\w.+@:-]+$")  # project charged: sbatch -A, qsub -A
    # further directives of the site, one per line as in a job script, e.g. "--qos=long" (Slurm)
    # or "-l place=scatter:excl" (PBS)
    options: list[str] = Field(default_factory=list)

    @field_validator("options")
    @classmethod
    def _one_directive_each(cls, v: list[str]) -> list[str]:
        bad = [o for o in v if not re.fullmatch(r"-[^\r\n]*", o)]
        if bad:
            raise ValueError(f"scheduler options start with '-' and are one line each: {bad}")
        return v

    @property
    def total_tasks(self) -> int:
        return self.nodes * self.ntasks_per_node

    @classmethod
    def spread(cls, ntasks: int, max_per_node: int | None, **kw) -> Resources:
        """`ntasks` MPI ranks on as few nodes as fit `max_per_node` each, the same number on
        every node (10 ranks on 4-core nodes: 5 nodes x 2)."""
        if not max_per_node or ntasks <= max_per_node:
            return cls(nodes=1, ntasks_per_node=ntasks, **kw)
        nodes = -(-ntasks // max_per_node)
        while ntasks % nodes:
            nodes += 1
        return cls(nodes=nodes, ntasks_per_node=ntasks // nodes, **kw)


class JobSpec(BaseModel):
    """What to run. `workdir` is relative to the cluster's workdir_root unless absolute."""

    name: str
    commands: list[str]
    workdir: str | None = None
    resources: Resources = Field(default_factory=Resources)
    env: dict[str, str] = Field(default_factory=dict)
    modules: list[str] = Field(default_factory=list)
    setup: list[str] = Field(default_factory=list)
    # job array: elements 0..array_size-1, each in its own subdirectory d<index> of the job
    # directory (its case), at most array_max_parallel running at once
    array_size: int | None = Field(None, ge=2)
    array_max_parallel: int | None = Field(None, ge=1)

    @field_validator("env")
    @classmethod
    def _env_names(cls, v: dict[str, str]) -> dict[str, str]:
        bad = [k for k in v if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)]
        if bad:
            raise ValueError(f"invalid environment variable names: {bad}")
        return v


class JobStatus(BaseModel):
    job_id: str
    state: JobState
    raw_state: str | None = None
    exit_code: int | None = None
    nodes: str | None = None
    # why a FAILED job ended, when the scheduler says: walltime | memory | node_fail | preempted |
    # nodes (Kubernetes: only some of its nodes became free);
    # for a queued job, unsatisfiable = the scheduler says it can never start (too many cores);
    # UNKNOWN: gone = the scheduler answers and does not know the job (forgotten after it ended),
    # no_answer = the scheduler could not be asked
    reason: str | None = None
    # what a queued job is waiting for, in the scheduler's words (Kubernetes: no node fits, image)
    detail: str | None = None


class SubmittedJob(BaseModel):
    job_id: str
    cluster: str
    workdir: str
    script_path: str


class NodeLoad(BaseModel):
    """One node as the scheduler sees it: usable or not, its CPUs and how many are free."""
    name: str
    up: bool
    cpus: float
    free_cpus: float
    state: str = ""  # the scheduler's word for it (idle, mixed, down, drain, free, Ready, ...)


class Capacity(BaseModel):
    """What a cluster can take now: its nodes and the jobs waiting in its queue (anyone's).
    `complete` is False when part of the picture could not be read (e.g. no right to list
    Kubernetes nodes: the nodes then come from the cluster's settings)."""
    nodes: list[NodeLoad] = Field(default_factory=list)
    pending_jobs: int | None = None
    complete: bool = True
    note: str = ""

    @property
    def nodes_up(self) -> int:
        return sum(n.up for n in self.nodes)

    @property
    def cpus_total(self) -> float:
        return sum(n.cpus for n in self.nodes if n.up)

    @property
    def cpus_free(self) -> float:
        return sum(n.free_cpus for n in self.nodes if n.up)

    def free_ranks(self, cpus_per_rank: float = 1.0, per_node: int | None = None) -> list[int]:
        """MPI ranks each usable node can start now (largest first)."""
        out = []
        for n in self.nodes:
            if n.up:
                r = int(n.free_cpus / cpus_per_rank + 1e-9)
                out.append(min(r, per_node) if per_node else r)
        return sorted(out, reverse=True)

    def fits(self, ntasks: int, cpus_per_rank: float = 1.0, per_node: int | None = None) -> bool:
        """Could a job of `ntasks` ranks start now? Ranks go on as few nodes as possible, the
        same number on each (as Resources.spread lays them out)."""
        free = self.free_ranks(cpus_per_rank, per_node)
        if not free:
            return False
        per = per_node or max(free)
        if ntasks <= per:
            return free[0] >= ntasks
        nodes = -(-ntasks // per)
        each = -(-ntasks // nodes)
        return sum(f >= each for f in free) >= nodes
