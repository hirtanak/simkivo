"""clusters.yaml schema. Holds connection *references* only — never key material."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from .models import Resources


class SSHTransportConfig(BaseModel):
    type: Literal["ssh"] = "ssh"
    host: str
    user: str
    port: int = 22
    key_file: str | None = None  # None -> ssh-agent
    jump_host: str | None = None  # "user@bastion:22"
    known_hosts: str | None = None  # None -> ~/.ssh/known_hosts
    strict_host_key: bool = True


class LocalTransportConfig(BaseModel):
    type: Literal["local"] = "local"


TransportConfig = Annotated[
    SSHTransportConfig | LocalTransportConfig, Field(discriminator="type")
]


class CycleCloudConfig(BaseModel):
    url: str | None = None  # https://cyclecloud.example.com
    cluster_name: str
    credentials_env: str = "CYCLECLOUD_CREDENTIALS"  # "user:password" read from env at runtime
    verify_tls: bool = True  # CycleCloud installs default to a self-signed certificate
    start_timeout_s: int = 1800
    # SSH to the CycleCloud VM: status, start and stop run there (cycle_server / cyclecloud CLI)
    # instead of the REST API and a local CLI. Set by Simkivo's Azure provisioner.
    ssh: SSHTransportConfig | None = None


class ParallelClusterConfig(BaseModel):
    cluster_name: str
    region: str
    profile: str | None = None  # AWS CLI profile
    start_timeout_s: int = 1800


class KubeAccess(BaseModel):
    kubeconfig: str | None = None  # path on the submission host; None = kubectl's default
    context: str | None = None
    namespace: str | None = Field(None, pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")  # None = the context's


class KubernetesConfig(KubeAccess):
    """How jobs run in Kubernetes. kubectl and the kubeconfig are on the submission host (the
    cluster's SSH transport), which mounts the shared volume at the same path as the pods."""
    image: str = Field(min_length=1)  # OpenFOAM and Open MPI, see infra/k8s/solver-image
    image_pull_policy: Literal["IfNotPresent", "Always", "Never"] = "IfNotPresent"
    image_pull_secret: str | None = None
    pvc: str = Field(min_length=1)  # an existing ReadWriteMany claim in the namespace
    mount_path: str = Field(pattern=r"^/[^\s]+$")
    # owner of the files in the job directories; the pods run as this user, never as root
    run_as_user: int | None = Field(None, ge=1)
    run_as_group: int | None = Field(None, ge=0)
    # CPUs reserved per rank (per thread of a rank). Kubernetes counts hardware threads, so about 2
    # reserves a whole core on nodes with SMT; a little less (1.9) leaves the node's own pods room
    cpus_per_rank: float = Field(1, gt=0, le=8)
    node_selector: dict[str, str] = Field(default_factory=dict)
    tolerations: list[dict[str, Any]] = Field(default_factory=list)
    priority_class: str | None = None


class ClusterConfig(BaseModel):
    scheduler: Literal["slurm", "pbs", "kubernetes"]
    provider: Literal["onprem", "cyclecloud", "parallelcluster"] = "onprem"
    transport: TransportConfig
    workdir_root: str = "~/simkivo-jobs"
    defaults: Resources = Field(default_factory=Resources)
    description: str = ""
    # Job environment on this cluster. Solver wrappers live under solvers_root (copied there by
    # `simkivo deploy-solvers`); modules/setup/env are applied before every job's commands, e.g.
    # modules: [openmpi/4.1.5]   env: {OPENFOAM_ROOT: /apps/openfoam2606, SIMKIVO_MPIRUN_FLAGS: ""}
    solvers_root: str = "/opt/solvers"
    modules: list[str] = Field(default_factory=list)
    setup: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    # cores per node: runs with more ranks are spread over several nodes (None = no limit)
    max_tasks_per_node: int | None = None
    # ranks Simkivo runs on this cluster at once; more wait in Simkivo (QUEUED). None = no limit.
    # For a cluster shared with other work, e.g. a container on the machine that runs Simkivo
    max_simkivo_cores: int | None = Field(None, ge=1)
    # nodes one job can get (a cloud cluster's maximum compute nodes); with max_tasks_per_node,
    # runs needing more cores than that are refused before submission (None = not declared)
    max_nodes: int | None = Field(None, ge=1)
    # solvers installed on the cluster (None = not declared: any product may be submitted)
    solvers: list[str] | None = None
    # trials of several designs go as one job array; at most this many elements run at once
    # (None = as the scheduler allows), e.g. a cloud cluster's maximum compute nodes
    job_arrays: bool = True
    array_max_parallel: int | None = Field(None, ge=1)
    cyclecloud: CycleCloudConfig | None = None
    parallelcluster: ParallelClusterConfig | None = None
    # Optional per-core-hour price (USD) for cost display on cloud clusters.
    price_per_core_hour: float | None = None
    # Cloud clusters: stop the cluster after this many minutes without Simkivo runs (None = never)
    auto_stop_idle_minutes: int | None = Field(None, ge=5)
    kubernetes: KubernetesConfig | None = None

    @model_validator(mode="after")
    def _kubernetes(self) -> ClusterConfig:
        if self.scheduler != "kubernetes":
            return self
        if self.kubernetes is None:
            raise ValueError("scheduler kubernetes needs the kubernetes: section (image, pvc, mount_path)")
        root = self.kubernetes.mount_path.rstrip("/")
        for name in ("workdir_root", "solvers_root"):
            if not f"{getattr(self, name)}/".startswith(f"{root}/"):
                raise ValueError(f"{name} must be on the shared volume, under {root}")
        self.max_nodes = self.max_nodes or 1  # several nodes need the right to patch jobs, so not by default
        return self


class Config(BaseModel):
    clusters: dict[str, ClusterConfig]


DEFAULT_CONFIG_PATHS = (
    Path("clusters.yaml"),
    Path("~/.config/simkivo/clusters.yaml").expanduser(),
)


def load_config(path: str | Path | None = None) -> Config:
    candidates = [Path(path)] if path else [
        Path(p) for p in filter(None, [os.environ.get("SIMKIVO_CLUSTERS")])
    ] + list(DEFAULT_CONFIG_PATHS)
    for p in candidates:
        if p.expanduser().is_file():
            return Config.model_validate(yaml.safe_load(p.expanduser().read_text()) or {})
    raise FileNotFoundError(
        "clusters.yaml not found (tried: " + ", ".join(str(p) for p in candidates) + ")"
    )
