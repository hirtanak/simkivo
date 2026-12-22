"""Azure CycleCloud provisioner.

Server: a resource group per server holding the network, the CycleCloud VM (Marketplace image,
system-assigned identity), its public IP (HTTPS and SSH from the user's address only) and a storage
account for the CycleCloud locker (`server.bicep`). The identity gets Contributor, Storage Account
Contributor and Storage Blob Data Contributor on the subscription, as in Microsoft's CycleCloud
Workspace for Slurm. CycleCloud is then set up over SSH with the same script that workspace uses
(`cyclecloud_install.py`, pinned to a release and checked by SHA-256): admin user, terms, the
subscription as the default account (managed identity), the locker. The admin password is sent
on the SSH session's stdin; it never appears in the template, the VM metadata or Simkivo's logs.

Clusters are created from the templates that ship with the server (Slurm, OpenPBS), placed in the
server's resource group, and reached over SSH through the CycleCloud VM as jump host.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import shlex
import shutil
import string
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from ..base import Check, CloudError, CloudProvisioner, Plan, PlanItem, Progress
from . import node_users
from .az import az as _az
from .az import vm_hourly_usd

log = logging.getLogger(__name__)

CCWS_TAG = "2026.11.25"
CC_INSTALL_URL = ("https://raw.githubusercontent.com/Azure/cyclecloud-slurm-workspace/"
                  f"{CCWS_TAG}/bicep/files-to-load/cyclecloud_install.py")
CC_INSTALL_SHA256 = "b943b1709d8a59a4b3e4ffaf9952bf0e653447614456c26ef570e6237446ec3d"
IMAGE_URN = "azurecyclecloud:azure-cyclecloud:cyclecloud8-gen2"
# CycleCloud on plain Ubuntu 22.04 (the default image): the official package from
# packages.microsoft.com ("stable" channel; signed key), then cyclecloud_install.py configures it.
# Its own install path cannot be used: it writes a broken apt line and asks for a codename channel.
UBUNTU_INSTALL = """set -euo pipefail
cloud-init status --wait >/dev/null 2>&1 || true
if [ ! -x /opt/cycle_server/cycle_server ]; then
  export DEBIAN_FRONTEND=noninteractive
  curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor --yes -o /usr/share/keyrings/microsoft.gpg
  echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/cyclecloud stable main" > /etc/apt/sources.list.d/cyclecloud.list
  apt-get update -q
  apt-get install -y -q openjdk-8-jre-headless unzip python3-venv cyclecloud8
fi
"""
ROLES = ("Contributor", "Storage Account Contributor", "Storage Blob Data Contributor")
BICEP = Path(__file__).with_name("server.bicep")
NAME = re.compile(r"^[a-z][a-z0-9-]{1,20}$")
SKU_TTL_S = 24 * 3600
# "auto" sizes, most preferred first: AMD before Intel, newest generation first (v5 at least
# where offered); the first one offered to the subscription with enough quota is used
CANDIDATES = {
    "server": ["Standard_D2as_v7", "Standard_D2as_v6", "Standard_D2as_v5",
               "Standard_D2s_v6", "Standard_D2s_v5", "Standard_D2s_v3"],
    "scheduler": ["Standard_D4as_v7", "Standard_D4as_v6", "Standard_D4as_v5",
                  "Standard_D4s_v6", "Standard_D4s_v5", "Standard_D4s_v3"],
    "compute": ["Standard_F4as_v7", "Standard_F4as_v6", "Standard_D4as_v7", "Standard_D4as_v6",
                "Standard_D4as_v5", "Standard_D4s_v6", "Standard_D4s_v5", "Standard_F4s_v2"],
}
_SKUS: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_SKU_LOCKS: dict[str, asyncio.Lock] = {}


class ServerSpec(BaseModel):
    subscription_id: str | None = Field(None, title="Subscription (blank: the Azure CLI default)",
                                        pattern=r"^[0-9a-fA-F-]{36}$")
    resource_group: str | None = Field(None, title="Resource group (blank: simkivo-<name>-rg)",
                                       pattern=r"^[-\w.()]{1,89}[-\w()]$")
    region: str = Field("japaneast", title="Azure region")
    vm_size: str = Field("auto", title="CycleCloud VM size (auto: AMD newest first)")
    admin_user: str = Field("cycleadmin", pattern=r"^[a-z][a-z0-9_]{2,30}$",
                            title="Admin user (CycleCloud and SSH)")
    allowed_ip: str | None = Field(None, title="Your public IP or CIDR (blank: detect)",
                                   pattern=r"^\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?$")
    image: Literal["ubuntu", "marketplace"] = Field(
        "ubuntu", title="CycleCloud VM image: Ubuntu 22.04 with CycleCloud installed (OS disk only) "
                        "or the Marketplace image (adds its 512 GB data disk)")
    os_disk_gb: int = Field(128, ge=64, le=1024, title="OS disk size (GB)")
    image_version: str = Field("latest", title="Marketplace image version (image = marketplace)")
    vnet_cidr: str = "10.40.0.0/16"
    cyclecloud_subnet_cidr: str = "10.40.0.0/24"
    compute_subnet_cidr: str = "10.40.1.0/24"


class ClusterSpec(BaseModel):
    scheduler: Literal["slurm", "pbs"] = Field("slurm", title="Scheduler")
    scheduler_vm_size: str = Field("auto", title="Scheduler VM size (auto: AMD newest first)")
    compute_vm_size: str = Field("auto", title="Compute VM size (auto: AMD newest first)")
    max_compute_nodes: int = Field(2, ge=1, le=100, title="Maximum compute nodes")
    spot: bool = Field(True, title="Spot compute nodes (much cheaper, can be evicted)")
    os: Literal["ubuntu22", "ubuntu22-hpc", "ubuntu24-hpc", "alma8-hpc", "alma9-hpc", "rocky9",
                "custom"] | None = Field(
        None, title="Node OS (blank: Ubuntu 22.04 for Slurm, AlmaLinux 8 HPC for OpenPBS; the HPC "
                    "images are for InfiniBand sizes and get no OpenFOAM)")
    image: str | None = Field(None, title="Image URN when OS is custom (publisher:offer:sku:version)")
    idle_stop_minutes: int | None = Field(60, ge=10, title="Stop the cluster after this many idle minutes")
    # the templates' own defaults are large (up to 1 TB); kept small unless asked
    install_openfoam: bool = Field(True, title="Install OpenFOAM v2606 and Open MPI on every node "
                                   "(plain Ubuntu nodes; adds a few minutes to a node's first boot)")
    prebuilt_image: bool = Field(True, title="Use the server's node image (OpenFOAM preinstalled: "
                                 "nodes start minutes sooner) when one has been built")
    sched_disk_gb: int = Field(64, ge=32, le=4096, title="Scheduler data disk (GB, /sched)")
    shared_disk_gb: int = Field(128, ge=32, le=32768, title="Shared home disk (GB, /shared)")


# Node OS choices: Azure HPC images (MPI stacks preinstalled as environment modules) and
# RHEL-compatible ones. Images from third-party publishers carry Marketplace terms.
NODE_IMAGES: dict[str, tuple[str, bool]] = {  # os -> (image URN, has Marketplace terms)
    # plain Ubuntu, as on the dev clusters: OpenFOAM's packages and the OS Open MPI install cleanly
    "ubuntu22": ("Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:latest", False),
    "ubuntu22-hpc": ("microsoft-dsvm:ubuntu-hpc:2204:latest", False),
    "ubuntu24-hpc": ("microsoft-dsvm:ubuntu-hpc:2404:latest", False),
    "alma8-hpc": ("almalinux:almalinux-hpc:8_10-hpc-gen2:latest", True),
    "alma9-hpc": ("almalinux:almalinux-hpc:9-hpc-gen2:latest", True),
    "rocky9": ("resf:rockylinux-x86_64:9-base:latest", True),
}


def node_os(c: ClusterSpec) -> str:
    """The node OS, defaulted per scheduler. CycleCloud's OpenPBS project installs with yum,
    so OpenPBS needs a RHEL-compatible OS."""
    os_ = c.os or ("alma8-hpc" if c.scheduler == "pbs" else "ubuntu22")
    if c.scheduler == "pbs" and os_.startswith("ubuntu"):
        raise CloudError("OpenPBS on CycleCloud installs with yum: choose a RHEL-compatible node "
                         "OS (alma8-hpc, alma9-hpc, rocky9)")
    return os_


def cluster_image(server: dict[str, Any] | None, c: ClusterSpec) -> str:
    """The image the cluster's nodes boot: the server's prebuilt node image (Ubuntu 22.04 with
    OpenFOAM, built by `build_image`) when there is one and the cluster uses plain Ubuntu 22.04."""
    built = (server or {}).get("node_image")
    if built and c.prebuilt_image and node_os(c) == "ubuntu22":
        return built
    return node_image(c)[0]


def node_image(c: ClusterSpec) -> tuple[str, bool | None]:
    """(image URN, has terms; None = unknown for a custom image)."""
    if node_os(c) == "custom":
        if not c.image or c.image.count(":") != 3:
            raise CloudError("a custom node OS needs an image URN publisher:offer:sku:version")
        return c.image, None
    return NODE_IMAGES[node_os(c)]


# CycleCloud cluster-init project that prepares every node for Simkivo's solvers: OpenFOAM v2606
# from openfoam.com (as on the dev clusters), which brings the OS Open MPI. Only plain Ubuntu:
# RHEL-family nodes have no package, and on the Azure HPC images (detected by HPC-X in /opt) the
# OS Open MPI's libraries (libucx0) replace the DOCA OFED stack, which breaks InfiniBand and can
# kill the node's setup.
PROJECT_VERSION = "1.0.5"
IMAGE_DEFINITION = "ubuntu22-simkivo"  # gallery image with the cluster-init software baked in
PROJECT_INI = f"""[project]
name = simkivo
version = {PROJECT_VERSION}
type = application
"""
# The Slurm project (4.x) runs its installer with the system Python 3.11's pip; the Azure HPC images
# have it, plain Ubuntu 22.04 has no pip for 3.11 (and Debian disables ensurepip). Runs first.
PYTHON_INIT = """#!/bin/bash
# simkivo cluster-init: pip for Python 3.11, needed by CycleCloud's Slurm project on plain Ubuntu
set -euo pipefail
. /etc/os-release
[ "$ID" = ubuntu ] && [ "$VERSION_ID" = 22.04 ] || exit 0
if ! python3.11 -m pip --version >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  dpkg --configure -a
  apt-get update -q
  apt-get install -y -q python3.11 python3.11-venv
  curl -fsSL https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py
  python3.11 /tmp/get-pip.py -q --root-user-action=ignore
  rm -f /tmp/get-pip.py
fi
"""
# setfacl gives a person's own terminal account read access to their runs; plain Ubuntu lacks it.
# Never fails the node: without it terminals still open, in the home directory.
ACL_INIT = """#!/bin/bash
# simkivo cluster-init: POSIX ACL tools on Ubuntu nodes
. /etc/os-release
[ "$ID" = ubuntu ] && ! command -v setfacl >/dev/null || exit 0
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -q acl || { apt-get update -q && apt-get install -y -q acl; } \\
  || echo "simkivo: could not install acl"
exit 0
"""
OPENFOAM_INIT = """#!/bin/bash
# simkivo cluster-init: OpenFOAM v2606 + Open MPI on Ubuntu nodes
set -euo pipefail
. /etc/os-release
if [ "$ID" != ubuntu ]; then
  echo "simkivo: no OpenFOAM package for $ID; skipped"
  exit 0
fi
if compgen -G "/opt/hpcx-*" >/dev/null; then
  echo "simkivo: Azure HPC image: OpenFOAM's Open MPI would replace its InfiniBand stack; skipped"
  exit 0
fi
if [ ! -d /usr/lib/openfoam/openfoam2606 ]; then
  export DEBIAN_FRONTEND=noninteractive
  install -d /etc/apt/keyrings
  curl -fsSL https://dl.openfoam.com/pubkey.gpg | gpg --dearmor --yes -o /etc/apt/keyrings/openfoam.gpg
  echo "deb [signed-by=/etc/apt/keyrings/openfoam.gpg] https://dl.openfoam.com/repos/deb $VERSION_CODENAME main" \\
    > /etc/apt/sources.list.d/openfoam.list
  apt-get update -q
  dpkg --configure -a  # an interrupted earlier attempt would block apt (and CycleCloud's own installs)
  # named explicitly: an image may mark them as provided by another package, and without the real
  # ones the "mpi" alternative is missing and libhdf5-openmpi-dev fails to configure
  apt-get install -y -q --no-install-recommends openmpi-bin libopenmpi-dev openfoam2606-default
fi
"""


# mpirun starts OpenCourant, also on one node. The HPC images bring their own (HPC-X).
MPI_INIT = """#!/bin/bash
# simkivo cluster-init: Open MPI of the OS on plain Ubuntu nodes
set -euo pipefail
. /etc/os-release
[ "$ID" = ubuntu ] || exit 0
if compgen -G "/opt/hpcx-*" >/dev/null || command -v mpirun >/dev/null; then exit 0; fi
export DEBIAN_FRONTEND=noninteractive
dpkg --configure -a
apt-get update -q
apt-get install -y -q --no-install-recommends openmpi-bin libopenmpi-dev
"""

# spec -> its scripts. Every node needs the "base" ones, whatever solvers it gets.
_BASE_SCRIPTS = {"05-python.sh": PYTHON_INIT, "06-acl.sh": ACL_INIT, "07-openmpi.sh": MPI_INIT}
PROJECT_SPECS = {"base": _BASE_SCRIPTS, "default": {**_BASE_SCRIPTS, "10-openfoam.sh": OPENFOAM_INIT}}


def cluster_init(openfoam: bool = True) -> dict[str, Any]:
    """ClusterInitSpecs parameter value that runs the simkivo project on a node array."""
    spec = "default" if openfoam else "base"
    key = f"simkivo:{spec}:{PROJECT_VERSION}"
    # before the templates' own projects (Slurm needs the pip from 05-python.sh)
    return {key: {"Order": 1000, "Spec": spec, "Name": key, "Project": "simkivo",
                  "Locker": "azure-storage", "Version": PROJECT_VERSION}}


Az = Callable[..., Awaitable[Any]]


def _password() -> str:
    """16+ characters with all four classes (CycleCloud wants three of four)."""
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(20))
    return core + secrets.choice(string.ascii_uppercase) + secrets.choice(string.digits) + "#a"


class AzureCycleCloud(CloudProvisioner):
    kind = "azure-cyclecloud"
    title = "Azure CycleCloud"
    node_accounts = True

    def __init__(self, workdir: Path, az: Az = _az, connect: Callable[..., Any] | None = None,
                 http: httpx.AsyncClient | None = None) -> None:
        super().__init__(workdir)
        self.az, self.http = az, http
        self._connect = connect or self._ssh
        # the subscription every az call of this instance goes to (set by _use); an instance
        # serves one request or operation, so one server's subscription at a time
        self.sub: str | None = None

    async def _a(self, *args: str, **kw: Any) -> Any:
        """az with this instance's subscription made explicit (not the CLI default of the moment);
        tenant-level commands take none."""
        if self.sub and args[0] != "ad" and args[:2] != ("account", "list"):
            args = (*args, "--subscription", self.sub)
        return await self.az(*args, **kw)

    async def _use(self, subscription_id: str | None) -> dict[str, Any]:
        """Bind to a subscription (None: the CLI default) and return its account record."""
        self.sub = None
        acct = await self.az("account", "show", *(["--subscription", subscription_id]
                                                  if subscription_id else []))
        if acct.get("state", "Enabled") != "Enabled":
            raise CloudError(f"subscription \"{acct['name']}\" is {acct['state']}")
        self.sub = acct["id"]
        return acct

    @staticmethod
    def resource_group(name: str, spec: ServerSpec) -> str:
        return spec.resource_group or f"simkivo-{name}-rg"

    async def accounts(self) -> list[dict[str, Any]]:
        """Subscriptions the Azure CLI login can use, for the wizard to choose from."""
        rows = await self.az("account", "list")
        return [{"id": r["id"], "name": r["name"], "default": bool(r.get("isDefault")),
                 "state": r.get("state", "")} for r in rows]

    # -- helpers ------------------------------------------------------------------------

    @staticmethod
    def _ssh(**kw: Any) -> Any:
        from simkivo_scheduler.transport import SSHTransport

        return SSHTransport(**kw)

    def _secrets(self, name: str) -> dict[str, str]:
        f = self.server_dir(name) / "secrets.json"
        if not f.exists():
            raise CloudError(f"secrets of server {name!r} are missing ({f})")
        return json.loads(f.read_text())

    def _cc(self, server: dict[str, Any]) -> Any:
        """SSH session on the CycleCloud VM as the admin user."""
        d = self.server_dir(server["name"])
        return self._connect(host=server["public_ip"], user=server["admin_user"],
                             key_file=str(d / "id_rsa"), known_hosts=str(d / "known_hosts"))

    async def _my_ip(self) -> str:
        client = self.http or httpx.AsyncClient(timeout=10)
        try:
            r = await client.get("https://api.ipify.org")
            r.raise_for_status()
            ip = r.text.strip()
        except httpx.HTTPError as e:
            raise CloudError("could not detect your public IP; enter it in the form") from e
        finally:
            if self.http is None:
                await client.aclose()
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
            raise CloudError(f"unexpected public IP answer {ip!r}; enter it in the form")
        return ip

    async def skus(self, region: str) -> list[dict[str, Any]]:
        """The region's VM sizes. Azure takes about 45 s to list them, so the list is kept for a
        day (memory and `workdir/_cache`); `warm()` fetches it ahead of the first check."""
        # offered sizes and restrictions differ per subscription
        key = f"{(self.sub or 'default')[:8]}-{region}"
        f = self.workdir / "_cache" / f"skus-v2-{key}.json"
        mem = _SKUS.get(key)
        if mem and time.time() - mem[0] < SKU_TTL_S:
            return mem[1]
        async with _SKU_LOCKS.setdefault(key, asyncio.Lock()):
            mem = _SKUS.get(key)
            if mem and time.time() - mem[0] < SKU_TTL_S:
                return mem[1]
            if f.exists() and time.time() - f.stat().st_mtime < SKU_TTL_S:
                data = json.loads(f.read_text())
            else:
                raw = await self._a("vm", "list-skus", "-l", region, "--resource-type",
                                    "virtualMachines", timeout=600)
                def cap(x: dict, name: str, default: str = "") -> str:
                    return next((c["value"] for c in x.get("capabilities") or []
                                 if c["name"] == name), default)
                data = [{"name": x["name"], "family": x.get("family", ""),
                         "restricted": bool(x.get("restrictions")),
                         "vcpus": int(cap(x, "vCPUs", "0")),
                         # "NVMe" alone: the VM must be created with the NVMe disk controller
                         "controllers": cap(x, "DiskControllerTypes", "SCSI")} for x in raw]
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(data))
            _SKUS[key] = (time.time(), data)
            return data

    async def warm(self, region: str) -> None:
        try:
            await self._use(None)
            await self.skus(region)
        except CloudError:
            pass  # the check reports it when it runs

    async def _families(self, region: str, sizes: set[str]) -> dict[str, tuple[str, int]]:
        """size -> (quota family, vCPUs), for sizes offered to this subscription in the region"""
        return {x["name"]: (x["family"], x["vcpus"]) for x in await self.skus(region)
                if x["name"] in sizes and not x["restricted"]}

    async def pick_size(self, region: str, role: str, wanted: str, count: int = 1,
                        spot: bool = False) -> tuple[str, str]:
        """(size, why). `wanted` other than "auto" is used as given."""
        if wanted != "auto":
            return wanted, "as entered"
        skus = {x["name"]: x for x in await self.skus(region) if not x["restricted"]}
        usage = {u["name"]["value"].lower(): u for u in await self._a("vm", "list-usage", "-l", region)}

        def free(family: str) -> int:
            u = usage.get(family.lower())
            return int(u["limit"]) - int(u["currentValue"]) if u else 0
        tried = []
        for i, size in enumerate(CANDIDATES[role]):
            sku = skus.get(size)
            if sku is None:
                tried.append(f"{size}: not offered")
                continue
            need = sku["vcpus"] * count
            pool = "lowPriorityCores" if spot else sku["family"]
            if free(pool) < need:
                tried.append(f"{size}: {pool} quota {free(pool)} < {need}")
                continue
            if spot and await vm_hourly_usd(region, size, spot=True, client=self.http) is None:
                tried.append(f"{size}: no Spot price")
                continue
            amd = "AMD" if re.search(r"\d+a", size) else "Intel"
            why = f"{amd}, first choice" if i == 0 else f"{amd}; skipped " + "; ".join(tried)
            return size, why
        raise CloudError(f"no {role} VM size fits in {region}: " + "; ".join(tried))

    async def _server_spec(self, spec: dict[str, Any]) -> tuple[ServerSpec, dict[str, str]]:
        s = ServerSpec.model_validate(spec)
        size, why = await self.pick_size(s.region, "server", s.vm_size)
        return s.model_copy(update={"vm_size": size}), {size: why}

    async def _cluster_spec(self, region: str, spec: dict[str, Any]) -> tuple[ClusterSpec, dict[str, str]]:
        c = ClusterSpec.model_validate(spec)
        (sched, w1), (node, w2) = await asyncio.gather(
            self.pick_size(region, "scheduler", c.scheduler_vm_size),
            self.pick_size(region, "compute", c.compute_vm_size, c.max_compute_nodes, c.spot))
        return (c.model_copy(update={"scheduler_vm_size": sched, "compute_vm_size": node}),
                {sched: w1, node: w2})

    async def controller(self, region: str, size: str) -> str:
        sku = next((x for x in await self.skus(region) if x["name"] == size), None)
        return "NVMe" if sku and sku["controllers"].replace(" ", "") == "NVMe" else "SCSI"

    # -- interface ----------------------------------------------------------------------

    def schema(self, what: Literal["server", "cluster"]) -> dict[str, Any]:
        return (ServerSpec if what == "server" else ClusterSpec).model_json_schema()

    async def preflight(self, spec: dict[str, Any], name: str | None = None) -> list[Check]:
        s = ServerSpec.model_validate(spec)
        try:
            acct = await self._use(s.subscription_id)
        except CloudError as e:
            return [Check("Azure subscription", False, str(e),
                          "run `az login` on the Simkivo server, or pick another subscription")]
        sub = acct["id"]
        checks: list[Check] = [Check("Azure subscription", True,
                                     f"\"{acct['name']}\" ({sub}), signed in as {acct['user']['name']}")]
        if name:
            rg = self.resource_group(name, s)
            exists = (await self._a("group", "exists", "-n", rg, parse=False)).strip() == "true"
            checks.append(Check(f"Resource group {rg}", not exists,
                                "already exists" if exists else "will be created for this server only",
                                "choose another name: Simkivo does not mix its resources with "
                                "existing ones" if exists else ""))
        try:
            s, why = await self._server_spec(spec)
            checks.append(Check(f"VM size {s.vm_size}", True, why[s.vm_size]))
        except CloudError as e:
            checks.append(Check("VM size", False, str(e), "pick another size or request quota"))

        async def roles() -> Check:
            me = await self._a("ad", "signed-in-user", "show", "--query", "id", "-o", "tsv",
                               parse=False)
            names = await self._a("role", "assignment", "list", "--assignee", me.strip(),
                                  "--scope", f"/subscriptions/{sub}", "--include-inherited",
                                  "--query", "[].roleDefinitionName")
            ok = bool({"Owner", "User Access Administrator"} & set(names))
            return Check("Permission to assign roles", ok, ", ".join(sorted(set(names))) or "no roles",
                         "" if ok else "needs Owner or User Access Administrator on the subscription")

        async def provider(ns: str) -> Check:
            state = (await self._a("provider", "show", "-n", ns, "--query", "registrationState",
                                   "-o", "tsv", parse=False)).strip()
            return Check(f"Resource provider {ns}", state == "Registered", state,
                         "" if state == "Registered" else f"az provider register -n {ns}")

        async def terms() -> Check:
            t = await self._a("vm", "image", "terms", "show", "--urn", f"{IMAGE_URN}:latest")
            return Check("CycleCloud Marketplace terms", bool(t.get("accepted")),
                         "accepted" if t.get("accepted") else "not accepted yet",
                         "" if t.get("accepted") else "accepted during creation")

        async def quota() -> Check:
            fam, usage = await asyncio.gather(self._families(s.region, {s.vm_size}),
                                              self._a("vm", "list-usage", "-l", s.region))
            if s.vm_size not in fam:
                return Check("VM size", False, f"{s.vm_size} not offered in {s.region}")
            family, vcpus = fam[s.vm_size]
            q = next((u for u in usage if u["name"]["value"].lower() == family.lower()), None)
            free = int(q["limit"]) - int(q["currentValue"]) if q else 0
            return Check(f"Quota for {s.vm_size} ({family})", free >= vcpus,
                         f"{free} of {q['limit'] if q else 0} vCPU free, needs {vcpus}",
                         "" if free >= vcpus else "request more quota or pick another size")

        # independent az calls run side by side (each takes several seconds)
        checks += await asyncio.gather(
            roles(), *(provider(ns) for ns in ("Microsoft.Compute", "Microsoft.Network",
                                               "Microsoft.Storage")), terms(), quota())
        return checks

    async def plan(self, what: Literal["server", "cluster"], spec: dict[str, Any],
                   server: dict[str, Any] | None = None, name: str | None = None) -> Plan:
        if what == "server":
            acct = await self._use(ServerSpec.model_validate(spec).subscription_id)
            s, why = await self._server_spec(spec)
            price = await vm_hourly_usd(s.region, s.vm_size, client=self.http)
            rg = self.resource_group(name or "<name>", s)
            return Plan("server", f"Azure CycleCloud server in {s.region}, resource group {rg}, "
                        f"subscription \"{acct['name']}\" ({acct['id']})", items=[
                PlanItem("CycleCloud server VM", s.vm_size, 1, price, note=why[s.vm_size]),
                (PlanItem("Disks (OS + CycleCloud data, Standard SSD)", "StandardSSD_LRS", 2, None,
                          "month", "128 GB OS and the image's 512 GB data disk")
                 if s.image == "marketplace" else
                 PlanItem(f"OS disk (Standard SSD, {s.os_disk_gb} GB)", "StandardSSD_LRS", 1, None,
                          "month", "about 10 USD per month")),
                PlanItem("Public IP (Standard, static)", "Standard", 1, None, "month",
                         "about 4 USD per month"),
                PlanItem("Storage account (CycleCloud locker)", "Standard_LRS", 1, None, "month",
                         "cents per month for cluster-init files"),
            ], steps=[
                (f"create the resource group {rg} (tags managed-by=simkivo, simkivo-server) and "
                "an SSH key and admin password (stored on the Simkivo server only)"),
                "accept the CycleCloud Marketplace terms if needed",
                "deploy the network, storage account and CycleCloud VM (Bicep)",
                ("give the VM's identity Contributor, Storage Account Contributor and Storage Blob "
                "Data Contributor on the subscription"),
                (f"set up CycleCloud over SSH (admin user, account, locker); clusters it creates "
                f"also go into {rg}"),
            ], warnings=[
                ("The CycleCloud VM's identity can change any resource in the subscription "
                "(the layout Microsoft uses for CycleCloud Workspace for Slurm)."),
                f"HTTPS and SSH of the CycleCloud VM are open only to {s.allowed_ip or 'your current public IP'}.",
                "The VM runs (and costs) until you stop or delete the server.",
            ])
        region = (server or {}).get("region", "japaneast")
        await self._use((server or {}).get("subscription_id"))  # the server's, never the default
        c, why = await self._cluster_spec(region, spec)
        sched, node, warnings = await asyncio.gather(
            vm_hourly_usd(region, c.scheduler_vm_size, client=self.http),
            vm_hourly_usd(region, c.compute_vm_size, spot=c.spot, client=self.http),
            self._quota_warnings(region, c))
        return Plan("cluster", f"{'Slurm' if c.scheduler == 'slurm' else 'OpenPBS'} cluster "
                    f"on {(server or {}).get('name', '?')}", items=[
            PlanItem("Scheduler node (also the shared NFS home)", c.scheduler_vm_size, 1, sched,
                     note=why[c.scheduler_vm_size]),
            PlanItem(f"Compute nodes, only while jobs run (up to {c.max_compute_nodes})",
                     c.compute_vm_size + (" Spot" if c.spot else ""), c.max_compute_nodes, node,
                     note="started and stopped by the scheduler's autoscaling; "
                     + why[c.compute_vm_size]),
            PlanItem("Scheduler disks: /sched and /shared (Standard SSD)",
                     f"{c.sched_disk_gb} GB + {c.shared_disk_gb} GB", 1, None, "month",
                     "kept while the cluster exists, deleted with it"),
        ], steps=[
            *([(f"nodes boot the server's node image ({(server or {}).get('node_image_version')}, "
                "OpenFOAM preinstalled)")] if cluster_image(server, c) == (server or {}).get("node_image")
              else []),
            f"create the cluster from the {c.scheduler} template on the CycleCloud server",
            "start it and wait for the scheduler node",
            "register it in Simkivo (SSH through the CycleCloud VM)",
        ], warnings=warnings + ([("OpenFOAM is installed only on plain Ubuntu nodes (ubuntu22): this "
                                  "cluster runs OpenCourant only.")]
                                if c.install_openfoam and node_os(c) != "ubuntu22"
                                else []) + ([(f"The node image {node_image(c)[0]} has Azure Marketplace terms; "
                                 "creating the cluster accepts them for the subscription.")]
                                if node_image(c)[1] else []) + ([] if c.idle_stop_minutes else [
            "Without idle stop, the scheduler node runs until you stop the cluster."]))

    async def _quota_warnings(self, region: str, c: ClusterSpec) -> list[str]:
        fam, usage_list = await asyncio.gather(
            self._families(region, {c.scheduler_vm_size, c.compute_vm_size}),
            self._a("vm", "list-usage", "-l", region))
        missing = [x for x in (c.scheduler_vm_size, c.compute_vm_size) if x not in fam]
        if missing:
            return [f"{', '.join(missing)} is not offered to this subscription in {region}."]
        need: dict[str, int] = {}
        need[fam[c.scheduler_vm_size][0]] = fam[c.scheduler_vm_size][1]
        if c.spot:
            need["lowPriorityCores"] = fam[c.compute_vm_size][1] * c.max_compute_nodes
        else:
            f, v = fam[c.compute_vm_size]
            need[f] = need.get(f, 0) + v * c.max_compute_nodes
        usage = {u["name"]["value"].lower(): u for u in usage_list}
        out = []
        for family, vcpus in need.items():
            u = usage.get(family.lower())
            free = int(u["limit"]) - int(u["currentValue"]) if u else 0
            if free < vcpus:
                out.append(f"Quota: {family} has {free} vCPU free in {region}; this cluster can "
                           f"use up to {vcpus}. Lower the node count or request more quota.")
        return out

    # -- server -------------------------------------------------------------------------

    async def create_server(self, name: str, spec: dict[str, Any], progress: Progress) -> dict[str, Any]:
        if not NAME.match(name):
            raise CloudError("server names: lower-case letters, digits and '-', 2-21 characters")
        acct = await self._use(ServerSpec.model_validate(spec).subscription_id)
        sub = acct["id"]
        s, _ = await self._server_spec(spec)
        d = self.server_dir(name)
        rg = self.resource_group(name, s)
        tags = ["managed-by=simkivo", f"simkivo-server={name}"]
        if (await self._a("group", "exists", "-n", rg, parse=False)).strip() == "true":
            raise CloudError(f"resource group {rg} already exists; choose another name")

        await progress("secrets", "running", "new SSH key and admin password for this server")
        # never reused: whatever an earlier server of the same name left behind is discarded
        # (the resource group check above guarantees that server no longer exists)
        for f in ("id_rsa", "id_rsa.pub", "known_hosts", "secrets.json", "server.json"):
            (d / f).unlink(missing_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        # PEM: the CycleCloud CLI's Python cannot read the new OpenSSH format
        proc = await asyncio.create_subprocess_exec(
            "ssh-keygen", "-q", "-m", "PEM", "-t", "rsa", "-b", "4096", "-N", "",
            "-C", f"simkivo-{name}-{stamp}", "-f", str(d / "id_rsa"))
        if await proc.wait():
            raise CloudError("ssh-keygen failed")
        sec = d / "secrets.json"
        sec.touch(mode=0o600)
        sec.write_text(json.dumps({"admin_password": _password()}))
        sec.chmod(0o600)
        (d / "id_rsa").chmod(0o600)
        pubkey = (d / "id_rsa.pub").read_text().strip()
        await progress("secrets", "done", f"stored under the data directory (cloud/{name}/)")

        allowed = s.allowed_ip or await self._my_ip()

        await progress("group", "running", rg)
        await self._a("group", "create", "-n", rg, "-l", s.region, "--tags", *tags)
        await progress("group", "done", rg)

        if s.image == "marketplace":
            await progress("terms", "running", IMAGE_URN)
            terms = await self._a("vm", "image", "terms", "show", "--urn", f"{IMAGE_URN}:latest")
            if not terms.get("accepted"):
                await self._a("vm", "image", "terms", "accept", "--urn", f"{IMAGE_URN}:latest")
            await progress("terms", "done", "accepted")

        await progress("deploy", "running", "network, storage, VM (about 5 minutes)")
        storage = ("skv" + re.sub(r"[^a-z0-9]", "", name) + secrets.token_hex(3))[:24]
        dep = await self._a(
            "deployment", "group", "create", "-g", rg, "-n", "simkivo-server",
            "--template-file", str(BICEP), "--parameters",
            f"name={name}", f"vmSize={s.vm_size}", f"adminUser={s.admin_user}",
            f"sshPublicKey={pubkey}", f"allowedSourceIp={allowed}", f"imageVersion={s.image_version}",
            f"vnetCidr={s.vnet_cidr}", f"cyclecloudSubnetCidr={s.cyclecloud_subnet_cidr}",
            f"computeSubnetCidr={s.compute_subnet_cidr}", f"storageName={storage}",
            f"diskControllerType={await self.controller(s.region, s.vm_size)}",
            f"image={s.image}", f"osDiskSizeGB={s.os_disk_gb}")
        out = {k: v["value"] for k, v in dep["properties"]["outputs"].items()}
        record = {"name": name, "kind": self.kind, "region": s.region, "resource_group": rg,
                  "subscription_id": sub, "subscription_name": acct["name"],
                  "admin_user": s.admin_user,
                  "public_ip": out["publicIp"], "private_ip": out["privateIp"],
                  "vm_name": out["vmName"], "storage": out["storageName"],
                  "principal_id": out["principalId"], "compute_subnet_id": out["computeSubnetId"],
                  "compute_subnet_cidr": s.compute_subnet_cidr,
                  "allowed_ip": allowed, "url": f"https://{out['publicIp']}/", "image": s.image,
                  "created_at": datetime.now(UTC).isoformat()}
        (d / "server.json").write_text(json.dumps(record, indent=1))
        await progress("deploy", "done", f"public IP {out['publicIp']}")

        await progress("roles", "running", ", ".join(ROLES))
        for role in ROLES:
            for attempt in range(10):  # a new identity takes a while to reach Entra ID
                try:
                    await self._a("role", "assignment", "create", "--assignee-object-id",
                                  out["principalId"], "--assignee-principal-type", "ServicePrincipal",
                                  "--role", role, "--scope", f"/subscriptions/{sub}")
                    break
                except CloudError as e:
                    if attempt == 9 or "does not exist" not in str(e) and "PrincipalNotFound" not in str(e):
                        raise
                    await asyncio.sleep(15)
        await progress("roles", "done", "subscription scope")

        await progress("ssh", "running", f"{s.admin_user}@{out['publicIp']}")
        await self._trust_host(out["publicIp"], d / "known_hosts")
        await progress("ssh", "done", "host key recorded")

        await self._setup_cyclecloud(record, pubkey, progress)
        record["state"] = "ready"
        (d / "server.json").write_text(json.dumps(record, indent=1))
        return record

    async def _trust_host(self, host: str, known_hosts: Path, tries: int = 40) -> None:
        """First contact: record the VM's host key (it was just created by us)."""
        for _ in range(tries):
            proc = await asyncio.create_subprocess_exec(
                "ssh-keyscan", "-T", "5", "-t", "ed25519,rsa", host,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await proc.communicate()
            if out.strip():
                known_hosts.write_text(out.decode())
                known_hosts.chmod(0o600)
                return
            await asyncio.sleep(15)
        raise CloudError(f"SSH on {host} did not answer")

    async def _fetch_installer(self) -> str:
        client = self.http or httpx.AsyncClient(timeout=60)
        try:
            r = await client.get(CC_INSTALL_URL)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise CloudError(f"downloading cyclecloud_install.py failed: {e}") from e
        finally:
            if self.http is None:
                await client.aclose()
        if hashlib.sha256(r.content).hexdigest() != CC_INSTALL_SHA256:
            raise CloudError("cyclecloud_install.py does not match its pinned SHA-256")
        return r.text

    async def _setup_cyclecloud(self, server: dict[str, Any], pubkey: str, progress: Progress) -> None:
        password = self._secrets(server["name"])["admin_password"]
        user = server["admin_user"]
        script = await self._fetch_installer()
        t = self._cc(server)
        try:
            await progress("install", "running", "CycleCloud setup (account, locker; about 5 minutes)")
            if server.get("image", "ubuntu") == "ubuntu":
                await progress("install", "running", "installing CycleCloud from packages.microsoft.com")
                r = await t.run("sudo bash -s", check=False, input=UBUNTU_INSTALL)
                if r.returncode:
                    raise CloudError("installing CycleCloud failed: " + (r.stderr or r.stdout)[-600:])
            await t.write_text("/tmp/simkivo_cc_install.py", script, mode=0o700)
            args = " ".join(shlex.quote(a) for a in (
                "--acceptTerms", "--acceptMarketplaceTerms", "--useManagedIdentity",
                f"--username={user}", f"--publickey={pubkey}",
                f"--storageAccount={server['storage']}",
                # cluster nodes go into the server's resource group, not a generated one
                f"--resourceGroup={server['resource_group']}", "--webServerPort=80",
                "--webServerSslPort=443"))
            # the password goes through stdin; the script itself only takes it as an argument
            # $(cat) is expanded by the login shell from stdin, so the password never sits in
            # a file or in Simkivo's command lines
            r = await t.run(f"sudo python3 /tmp/simkivo_cc_install.py {args} "
                            "--password=\"$(cat)\" > /tmp/simkivo_cc_install.log 2>&1; "
                            "rc=$?; rm -f /tmp/simkivo_cc_install.py; exit $rc",
                            check=False, input=password)
            if r.returncode:
                tail = (await t.run("tail -n 20 /tmp/simkivo_cc_install.log", check=False)).stdout
                raise CloudError("CycleCloud setup failed:\n" + tail.replace(password, "***"))
            await progress("install", "done", "CycleCloud set up")

            await progress("cli", "running", "cyclecloud initialize")
            r = await t.run(f"cyclecloud initialize --batch --force --url=https://localhost "
                            f"--verify-ssl=false --username={shlex.quote(user)} "
                            "--password=\"$(cat)\" >/dev/null && cyclecloud show_cluster >/dev/null",
                            check=False, input=password)
            if r.returncode:
                raise CloudError("cyclecloud initialize failed: " + r.stderr.replace(password, "***")[-400:])
            await progress("cli", "done", "CLI ready for the admin user")

            await progress("locker", "running", "storage locker")
            for _ in range(40):
                r = await t.run("sudo /opt/cycle_server/cycle_server execute --format json "
                                "'SELECT State FROM Cloud.Locker WHERE Name==\"azure-storage\"'",
                                check=False)
                try:
                    if any(x.get("State") == "Created" for x in json.loads(r.stdout or "[]")):
                        break
                except json.JSONDecodeError:
                    pass
                await asyncio.sleep(15)
            else:
                raise CloudError("the CycleCloud storage locker was not created")
            await progress("locker", "done", "azure-storage")
        finally:
            await t.close()

    async def delete_server(self, server: dict[str, Any], progress: Progress) -> None:
        acct = await self._use(server.get("subscription_id"))  # where it was created
        await progress("roles", "running", "remove the identity's role assignments")
        if server.get("principal_id"):
            await self._a("role", "assignment", "delete", "--assignee", server["principal_id"],
                          "--scope", f"/subscriptions/{acct['id']}", parse=False)
        await progress("roles", "done", "")
        await progress("group", "running", f"delete {server['resource_group']} (several minutes)")
        await self._a("group", "delete", "-n", server["resource_group"], "--yes", parse=False,
                      timeout=3600)
        await progress("group", "done", "deleted")
        # the key and password were for this server only
        shutil.rmtree(self.server_dir(server["name"]), ignore_errors=True)

    # -- server power -------------------------------------------------------------------

    async def server_power(self, server: dict[str, Any]) -> str:
        """The CycleCloud VM's power state: running, deallocated, stopped, starting, ..."""
        await self._use(server.get("subscription_id"))
        view = await self._a("vm", "get-instance-view", "-g", server["resource_group"],
                             "-n", server["vm_name"], "--query", "instanceView.statuses[].code")
        return next((c.split("/", 1)[1] for c in view or [] if c.startswith("PowerState/")), "unknown")

    async def ensure_running(self, server: dict[str, Any]) -> None:
        """Clear message instead of an SSH timeout when the CycleCloud VM is not running."""
        if not server.get("vm_name"):
            return
        state = await self.server_power(server)
        if state != "running":
            what = "stopped (deallocated)" if state == "deallocated" else state
            raise CloudError(f"the CycleCloud VM {server['vm_name']} is {what}. Start the server "
                             "on the Clusters page and try again.")

    async def start_server(self, server: dict[str, Any], progress: Progress) -> None:
        await self._use(server.get("subscription_id"))
        await progress("start", "running", server["vm_name"])
        await self._a("vm", "start", "-g", server["resource_group"], "-n", server["vm_name"],
                      parse=False)
        for _ in range(36):  # SSH answers once the VM has booted; CycleCloud a little later
            t = self._cc(server)
            try:
                r = await t.run("sudo /opt/cycle_server/cycle_server status", check=False)
                if "running" in r.stdout:
                    break
            except Exception:  # noqa: BLE001 - still booting
                await asyncio.sleep(0)
            finally:
                await t.close()
            await asyncio.sleep(10)
        else:
            raise CloudError("the CycleCloud VM started but CycleCloud did not come up in 6 minutes")
        await progress("start", "done", "CycleCloud running")

    async def stop_server(self, server: dict[str, Any], progress: Progress) -> None:
        await self._use(server.get("subscription_id"))
        await progress("stop", "running", f"deallocate {server['vm_name']}")
        await self._a("vm", "deallocate", "-g", server["resource_group"], "-n", server["vm_name"],
                      parse=False)
        await progress("stop", "done", "deallocated: only the disks are billed")

    # -- clusters -----------------------------------------------------------------------

    async def _template(self, t: Any, scheduler: str) -> str:
        r = await t.run("sudo /opt/cycle_server/cycle_server execute --format json "
                        "'SELECT ClusterName FROM Cloud.Cluster WHERE IsTemplate==true'")
        names = [x["ClusterName"] for x in json.loads(r.stdout or "[]")]
        pat = re.compile(r"^slurm" if scheduler == "slurm" else r"pbs", re.IGNORECASE)
        found = sorted((n for n in names if pat.search(n)), reverse=True)
        if not found:
            raise CloudError(f"no {scheduler} template on the CycleCloud server (found: {names})")
        return found[0]  # newest version first

    @staticmethod
    def partition(c: ClusterSpec) -> str | None:
        """Slurm partition the jobs go to: the shipped template (4.x) offers Spot only in `htc`;
        `hpc` uses regular VMs. OpenPBS: its default queue."""
        if c.scheduler != "slurm":
            return None
        return "htc" if c.spot else "hpc"

    def _cluster_params(self, server: dict[str, Any], c: ClusterSpec, vcpus: int) -> dict[str, Any]:
        """Parameters of the templates shipped with CycleCloud 8.11 (slurm_template_4.x,
        pbspro_template_2.x), as listed by Cloud.ClusterParameter on the server."""
        image = cluster_image(server, c)
        common = {"Credentials": "azure", "Region": server["region"],
                  "SubnetId": server["compute_subnet_id"], "Autoscale": True,
                  "UseBuiltinShared": True, "NumberLoginNodes": 0,
                  "SchedulerImageName": image,
                  "UseBuiltinSched": True, "SchedFilesystemSize": c.sched_disk_gb,
                  "FilesystemSize": c.shared_disk_gb}
        init = cluster_init(c.install_openfoam)
        if c.scheduler == "slurm":
            part = "HTC" if c.spot else "HPC"
            other = "HPC" if c.spot else "HTC"
            return {**common, "SchedulerMachineType": c.scheduler_vm_size,
                    "SchedulerClusterInitSpecs": init, f"{part}ClusterInitSpecs": init,
                    "LoginImageName": image,
                    f"{part}MachineType": c.compute_vm_size, f"{part}ImageName": image,
                    f"Max{part}ExecuteNodeCount": c.max_compute_nodes,
                    **({"HTCUseLowPrio": True} if c.spot else {}),
                    f"Max{other}ExecuteNodeCount": 0, "MaxGPUExecuteNodeCount": 0,
                    "EnableDynamicPartition": False}
        return {**common, "serverMachineType": c.scheduler_vm_size,
                "serverClusterInitSpecs": init, "ExecuteClusterInitSpecs": init,
                "ExecuteMachineType": c.compute_vm_size, "ImageName": image,
                "MaxExecuteCoreCount": c.max_compute_nodes * max(vcpus, 1),
                "UseLowPrio": c.spot}

    async def create_cluster(self, server: dict[str, Any], name: str, spec: dict[str, Any],
                             progress: Progress) -> dict[str, Any]:
        if not NAME.match(name):
            raise CloudError("cluster names: lower-case letters, digits and '-', 2-21 characters")
        await self._use(server.get("subscription_id"))
        await self.ensure_running(server)
        c, _ = await self._cluster_spec(server["region"], spec)
        image, terms = node_image(c)
        if terms:  # third-party node image: accept its terms once for the subscription
            await progress("terms", "running", image)
            t_ = await self._a("vm", "image", "terms", "show", "--urn", image)
            if not t_.get("accepted"):
                await self._a("vm", "image", "terms", "accept", "--urn", image)
            await progress("terms", "done", "accepted")
        d = self.server_dir(server["name"])
        t = self._cc(server)
        try:
            await progress("template", "running", c.scheduler)
            template = await self._template(t, c.scheduler)
            await progress("template", "done", template)

            await progress("project", "running", "cluster-init: node setup"
                           + (" and OpenFOAM v2606" if c.install_openfoam else ""))
            await self._upload_project(t)
            await progress("project", "done", f"simkivo {PROJECT_VERSION} in the locker")
            await progress("create", "running", name)
            exists = await t.run("sudo /opt/cycle_server/cycle_server execute --format json "
                                 + shlex.quote('SELECT ClusterName, IsTemplate FROM Cloud.Cluster '
                                               f'WHERE ClusterName=="{name}"'), check=False)
            params = f"/tmp/simkivo_{name}_params.json"
            vcpus = (await self._families(server["region"], {c.compute_vm_size})
                     ).get(c.compute_vm_size, ("", 0))[1]
            # IsTemplate is undefined on a cluster, so a condition on it in the query matches nothing
            if any(not r.get("IsTemplate") for r in json.loads(exists.stdout or "[]")):
                # a retry after an interruption: the cluster is already defined, keep it
                await progress("create", "done", "already defined; kept")
            else:
                await t.write_text(params, json.dumps(self._cluster_params(server, c, vcpus)),
                                   mode=0o600)
                await t.run(f"cyclecloud create_cluster {shlex.quote(template)} {shlex.quote(name)} "
                            f"-p {params} --force && rm -f {params}")
                await progress("create", "done", "")

            await progress("start", "running", "scheduler node (5-15 minutes)")
            await t.run(f"cyclecloud start_cluster {shlex.quote(name)}")
            sched_ip = None
            failing_since = None  # first poll that found the node's setup failing
            for i in range(90):
                r = await t.run(f"cyclecloud show_nodes --cluster={shlex.quote(name)} --format=json",
                                check=False)
                try:
                    nodes = json.loads(r.stdout or "[]")
                except json.JSONDecodeError:
                    nodes = []
                # Slurm calls the head node "scheduler", OpenPBS "server"; the address is in
                # the node's Instance record (CycleCloud 8.11 show_nodes JSON)
                sched = next((n for n in nodes if n.get("Name") in ("scheduler", "server")), None)
                if sched and sched.get("State") == "Failed":
                    raise CloudError("the scheduler node failed: "
                                     f"{str(sched.get('StatusMessage') or '')[:300]}")
                if sched and sched.get("State") != "Started":
                    # a failed software installation keeps the node in "Installation" and
                    # retrying; CycleCloud marks it on the node record
                    q = ("SELECT Status, StatusMessage FROM Cloud.Node WHERE ClusterName==\""
                         f"{name}\" && Name==\"{sched['Name']}\"")
                    r2 = await t.run("sudo /opt/cycle_server/cycle_server execute --format json "
                                     + shlex.quote(q), check=False)
                    try:
                        rec = (json.loads(r2.stdout or "[]") or [{}])[0]
                    except json.JSONDecodeError:
                        rec = {}
                    if rec.get("Status") in ("Failed", "Error"):
                        raise CloudError(f"the {sched['Name']} node failed to install its software: "
                                         f"{str(rec.get('StatusMessage') or '')[:300]} (see "
                                         "/opt/cycle/jetpack/logs/jetpack.log on the node)")
                    # while jetpack retries a failing setup, CycleCloud only says "Awaiting
                    # software installation": after 8 minutes, read the node's own log
                    ip = (sched.get("Instance") or {}).get("PrivateIp")
                    if ip and i >= 24 and i % 3 == 0:
                        err = await self._setup_error(server, ip, d / "known_hosts")
                        if not err:
                            failing_since = None
                        else:
                            failing_since = i if failing_since is None else failing_since
                            await progress("start", "running", f"node setup retrying: {err}")
                            if i - failing_since >= 30:  # 10 minutes of the same failure
                                raise CloudError(
                                    f"the {sched['Name']} node's software setup keeps failing: "
                                    f"{err} (details in /opt/cycle/jetpack/logs/ on {ip})")
                if sched and sched.get("State") == "Started":
                    sched_ip = (sched.get("Instance") or {}).get("PrivateIp")
                    if sched_ip:
                        break
                await asyncio.sleep(20)
            if not sched_ip:
                raise CloudError("the scheduler node did not become ready in 30 minutes")
            await progress("start", "done", f"scheduler {sched_ip}")
        finally:
            await t.close()

        await progress("register", "running", "SSH through the CycleCloud VM")
        fam = await self._families(server["region"], {c.compute_vm_size})
        vcpus = fam.get(c.compute_vm_size, ("", 0))[1] or None
        price = await vm_hourly_usd(server["region"], c.compute_vm_size, spot=c.spot, client=self.http)
        config = {
            "scheduler": c.scheduler, "provider": "cyclecloud",
            "description": f"Azure CycleCloud {c.scheduler} on {server['name']} ({server['region']})",
            "transport": {"type": "ssh", "host": sched_ip, "user": server["admin_user"],
                          "key_file": str(d / "id_rsa"), "known_hosts": str(d / "known_hosts"),
                          "jump_host": f"{server['admin_user']}@{server['public_ip']}:22"},
            "workdir_root": "~/simkivo-jobs", "solvers_root": "~/simkivo-solvers",
            **({"defaults": {"queue": self.partition(c)}} if self.partition(c) else {}),
            "max_tasks_per_node": vcpus,
            # a trial's job array runs at most as many designs at once as there are nodes
            "array_max_parallel": c.max_compute_nodes,
            # runs needing more cores than all compute nodes together are refused up front
            "max_nodes": c.max_compute_nodes,
            "solvers": ["opencourant", *(["openfoam"] if c.install_openfoam and node_os(c) == "ubuntu22"
                                         else [])],
            "price_per_core_hour": round(price / vcpus, 6) if price and vcpus else None,
            "auto_stop_idle_minutes": c.idle_stop_minutes,
            # MPI over the compute subnet only: every node also has docker0 (172.17.0.1), and Open
            # MPI's TCP transport mixes the nodes up through it (the job hangs)
            "env": {"SIMKIVO_MPIRUN_FLAGS": " ".join(
                f"--mca {k}_tcp_if_include {server.get('compute_subnet_cidr', ServerSpec().compute_subnet_cidr)}"
                for k in ("btl", "oob"))},
            # plain Ubuntu nodes get the OS Open MPI (and have no modules); otherwise HPC-X (Open MPI 4.1.9,
            # verified with OpenCourant on 2 nodes; the images' mpi/openmpi 5.0.9 misses hwloc 2
            # on AlmaLinux 8)
            **({} if node_os(c) == "ubuntu22"
               else {"modules": ["mpi/hpcx"]}),
            "cyclecloud": {"cluster_name": name, "url": server["url"],
                           "ssh": {"type": "ssh", "host": server["public_ip"],
                                   "user": server["admin_user"], "key_file": str(d / "id_rsa"),
                                   "known_hosts": str(d / "known_hosts")}},
        }
        await self._trust_node(server, sched_ip, d / "known_hosts")
        await progress("register", "done", f"{c.scheduler} at {sched_ip}")
        return {"config": config, "cloud": {"kind": self.kind, "server": server["name"],
                                            "cluster_name": name, "template": template,
                                            "spec": c.model_dump()}}

    @staticmethod
    async def _cluster_state(t: Any, name: str) -> str | None:
        r = await t.run("sudo /opt/cycle_server/cycle_server execute --format json "
                        f"'SELECT State FROM Cloud.Cluster WHERE ClusterName==\"{name}\"'", check=False)
        try:
            rows = json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            return "unknown"
        return rows[0].get("State") if rows else None

    @staticmethod
    async def _nodes(t: Any, name: str) -> list[dict[str, Any]]:
        r = await t.run(f"cyclecloud show_nodes --cluster={shlex.quote(name)} --format=json", check=False)
        try:
            return json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            return []

    async def _upload_project(self, t: Any) -> None:
        """Write the simkivo cluster-init project on the CycleCloud VM and upload it to the
        storage locker (same version, same files: safe to repeat)."""
        root = "simkivo-cluster-init"
        dirs = {spec: f"{root}/specs/{spec}/cluster-init/scripts" for spec in PROJECT_SPECS}
        await t.run("mkdir -p " + " ".join(dirs.values()))
        await t.write_text(f"{root}/project.ini", PROJECT_INI)
        for spec, scripts in PROJECT_SPECS.items():
            for name, text in scripts.items():
                await t.write_text(f"{dirs[spec]}/{name}", text, mode=0o755)
        r = await t.run(f"cd {root} && cyclecloud project upload azure-storage", check=False)
        if r.returncode:
            raise CloudError("uploading the cluster-init project failed: "
                             + (r.stderr or r.stdout)[-400:])

    async def _setup_error(self, server: dict[str, Any], host: str, known_hosts: Path) -> str | None:
        """The last cluster-init failure in a node's jetpack log if its latest converge failed,
        else None (read over SSH through the CycleCloud VM; None when it cannot be read)."""
        log = "/opt/cycle/jetpack/logs/jetpack.log"
        try:
            await self._trust_node(server, host, known_hosts)
            t = self._node(server, host)
            try:
                r = await t.run(f"sudo grep -E 'Converge (failed|complete)|ERROR +cluster-init stage' "
                                f"{log} | tail -2", check=False)
            finally:
                await t.close()
        except Exception:  # noqa: BLE001 - the node may not accept SSH yet
            return None
        lines = r.stdout.strip().splitlines()
        if not lines or "Converge failed" not in lines[-1]:
            return None
        stage = next((ln for ln in lines if "cluster-init stage" in ln), "")
        m = re.search(r"cluster-init stage .*", stage)
        return (m.group(0) if m else "cluster-init failed")[:300]

    async def trust_host(self, server: dict[str, Any], host: str, known_hosts: Path) -> None:
        await self._trust_node(server, host, known_hosts)

    async def _trust_node(self, server: dict[str, Any], host: str, known_hosts: Path) -> None:
        """Record a cluster node's host key, read through the CycleCloud VM."""
        t = self._cc(server)
        try:
            r = await t.run(f"ssh-keyscan -T 10 -t ed25519,rsa {shlex.quote(host)} 2>/dev/null")
        finally:
            await t.close()
        if not r.stdout.strip():
            raise CloudError(f"could not read the host key of {host}")
        # Azure reuses private addresses: an older node's key for this IP is dropped
        kept = [ln for ln in (known_hosts.read_text().splitlines() if known_hosts.exists() else [])
                if ln.split(" ", 1)[0] != host]
        known_hosts.write_text("\n".join(kept + r.stdout.strip().splitlines()) + "\n")
        known_hosts.chmod(0o600)

    # people's own accounts on the nodes -----------------------------------------------------

    async def account_names(self, server: dict[str, Any]) -> set[str]:
        await self._use(server.get("subscription_id"))
        await self.ensure_running(server)
        t = self._cc(server)
        try:
            return await node_users.names(t)
        finally:
            await t.close()

    async def allow_account(self, server: dict[str, Any], cloud: dict[str, Any], user: str,
                            public_key: str) -> None:
        await self._use(server.get("subscription_id"))
        await self.ensure_running(server)
        t = self._cc(server)
        try:
            await node_users.ensure(t, user, public_key)
            await node_users.grant(t, cloud["cluster_name"], user)
        finally:
            await t.close()

    async def end_account(self, server: dict[str, Any], cloud: dict[str, Any], user: str) -> None:
        await self._use(server.get("subscription_id"))
        await self.ensure_running(server)
        t = self._cc(server)
        try:
            await node_users.revoke(t, cloud["cluster_name"], user)
            nodes = await self._nodes(t, cloud["cluster_name"])
        finally:
            await t.close()
        known_hosts = self.server_dir(server["name"]) / "known_hosts"
        hosts = [(str(n.get("Name")), ip) for n in nodes if n.get("State") == "Started"
                 and (ip := (n.get("Instance") or {}).get("PrivateIp"))]
        heads = [h for h in hosts if h[0] in ("scheduler", "server")]
        for _, ip in hosts:  # one after the other: they share the known_hosts file
            await self._trust_node(server, ip, known_hosts)

        async def on(ip: str, command: str) -> str | None:
            node = self._node(server, ip)
            try:
                r = await node.run(command, check=False)
                return (r.stderr or r.stdout).strip()[-200:] or "failed" if r.returncode else None
            except Exception as e:  # noqa: BLE001 - reported with the other nodes' results
                return str(e)[:200]
            finally:
                await node.close()
        # closed everywhere, then no jobs, then no processes: nothing left can start the next
        for command, where in ((node_users.closed_command(user), hosts),
                               (node_users.cancel_jobs_command(user), heads),
                               (node_users.end_processes_command(user), hosts)):
            results = await asyncio.gather(*(on(ip, command) for _, ip in where))
            if bad := [f"{name}: {why}" for (name, _), why in zip(where, results, strict=True) if why]:
                raise CloudError(f"{user} may still have sessions or jobs on " + "; ".join(bad))

    async def retire_account(self, server: dict[str, Any], user: str) -> None:
        await self._use(server.get("subscription_id"))
        await self.ensure_running(server)
        t = self._cc(server)
        try:
            await node_users.retire(t, user)
        finally:
            await t.close()

    # node image ---------------------------------------------------------------------------

    def gallery(self, server: dict[str, Any]) -> str:
        return "simkivo_" + server["name"].replace("-", "_")

    async def build_image(self, server: dict[str, Any], progress: Progress) -> dict[str, Any]:
        """Bake the cluster-init software (pip for Python 3.11, OpenFOAM v2606, Open MPI) into an
        Ubuntu 22.04 image in an Azure Compute Gallery in the server's resource group, so new
        nodes skip the minutes of package installs at every boot. Returns {"node_image": id}."""
        await self._use(server.get("subscription_id"))
        await self.ensure_running(server)
        rg, region, gal = server["resource_group"], server["region"], self.gallery(server)
        d = self.server_dir(server["name"])
        tags = ["managed-by=simkivo", f"simkivo-server={server['name']}"]
        vm = f"{server['name']}-imgbuild"
        version = time.strftime("1.%Y%m%d.%H%M%S", time.gmtime())
        await progress("gallery", "running", gal)
        await self._a("sig", "create", "-g", rg, "--gallery-name", gal, "-l", region, "--tags", *tags)
        await self._a("sig", "image-definition", "create", "-g", rg, "--gallery-name", gal,
                      "--gallery-image-definition", IMAGE_DEFINITION, "--publisher", "simkivo",
                      "--offer", IMAGE_DEFINITION, "--sku", "1", "--os-type", "Linux",
                      "--os-state", "Generalized", "--hyper-v-generation", "V2",
                      "--features", "DiskControllerTypes=SCSI,NVMe", "--tags", *tags)
        await progress("gallery", "done", f"{gal}/{IMAGE_DEFINITION}")
        size, _ = await self.pick_size(region, "server", "auto")
        try:
            await progress("vm", "running", f"build VM {vm} ({size}, no public IP)")
            out = await self._a(
                "vm", "create", "-g", rg, "-n", vm, "-l", region, "--image", NODE_IMAGES["ubuntu22"][0],
                "--size", size, "--subnet", server["compute_subnet_id"], "--public-ip-address", "",
                "--nsg", "", "--admin-username", server["admin_user"],
                "--ssh-key-values", (d / "id_rsa.pub").read_text().strip(),
                "--disk-controller-type", await self.controller(region, size),
                "--os-disk-delete-option", "Delete", "--nic-delete-option", "Delete", "--tags", *tags)
            ip = out["privateIpAddress"]
            await progress("vm", "done", ip)

            await progress("install", "running", "pip, OpenFOAM v2606, Open MPI (about 5 minutes)")
            await self._trust_node(server, ip, d / "known_hosts")
            t = self._node(server, ip)
            try:
                for script in PROJECT_SPECS["default"].values():
                    await t.run("sudo bash -s", input=script)
                await t.run("test -d /usr/lib/openfoam/openfoam2606 && python3.11 -m pip --version")
                # generalize: the admin user and host keys go; the SSH session ends with it
                await t.run("sudo waagent -deprovision+user -force", check=False)
            finally:
                await t.close()
            await progress("install", "done", "")

            await progress("capture", "running", "generalize and store the image (10-20 minutes)")
            await self._a("vm", "deallocate", "-g", rg, "-n", vm)
            await self._a("vm", "generalize", "-g", rg, "-n", vm, parse=False)
            vm_id = (await self._a("vm", "show", "-g", rg, "-n", vm))["id"]
            ver = await self._a("sig", "image-version", "create", "-g", rg, "--gallery-name", gal,
                                "--gallery-image-definition", IMAGE_DEFINITION,
                                "--gallery-image-version", version, "--virtual-machine", vm_id,
                                "--target-regions", region, "--replica-count", "1", "--tags", *tags,
                                timeout=3600)
            await progress("capture", "done", f"{IMAGE_DEFINITION} {version}")
        finally:
            await progress("cleanup", "running", vm)
            try:
                await self._a("vm", "delete", "-g", rg, "-n", vm, "--yes", parse=False)
                await progress("cleanup", "done", "build VM, its disk and NIC deleted")
            except CloudError as e:
                await progress("cleanup", "failed", str(e)[:200])
        return {"node_image": ver["id"], "node_image_version": version}

    def _node(self, server: dict[str, Any], host: str) -> Any:
        """SSH session on a VM of the compute subnet, through the CycleCloud VM."""
        d = self.server_dir(server["name"])
        return self._connect(host=host, user=server["admin_user"], key_file=str(d / "id_rsa"),
                             known_hosts=str(d / "known_hosts"),
                             jump_host=f"{server['admin_user']}@{server['public_ip']}:22")

    async def node_problems(self, server: dict[str, Any], cloud: dict[str, Any]) -> list[str]:
        """Nodes of a cluster whose software setup failed or keeps failing (one line each)."""
        await self._use(server.get("subscription_id"))
        t = self._cc(server)
        try:
            r = await t.run(f"cyclecloud show_nodes --cluster={shlex.quote(cloud['cluster_name'])} "
                            "--format=json", check=False)
        finally:
            await t.close()
        try:
            nodes = json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            return []
        out = []
        for n in nodes:
            ip = (n.get("Instance") or {}).get("PrivateIp")
            if n.get("State") == "Failed":
                out.append(f"{n.get('Name')}: {str(n.get('StatusMessage') or 'failed')[:200]}")
            elif n.get("State") == "Installation" and ip:
                err = await self._setup_error(server, ip, self.server_dir(server["name"]) / "known_hosts")
                if err:
                    out.append(f"{n.get('Name')}: {err}")
        return out

    async def delete_cluster(self, server: dict[str, Any], cloud: dict[str, Any],
                             progress: Progress) -> None:
        name = cloud["cluster_name"]
        await self.ensure_running(server)
        t = self._cc(server)
        try:
            await progress("terminate", "running", name)
            state = await self._cluster_state(t, name)
            # a second terminate while CycleCloud is still terminating (Stop, then Delete) left a
            # node stuck in Termination in testing: only ask when it is not under way already
            if state not in ("Termination", "Terminated", "Off", None):
                await t.run(f"cyclecloud terminate_cluster {shlex.quote(name)}", check=False)
            gone_since = None  # first poll at which Azure had no VM of the cluster left
            for i in range(90):
                state = await self._cluster_state(t, name)
                if state in ("Terminated", "Off", None):
                    break
                nodes = await self._nodes(t, name)
                left = [n["Name"] for n in nodes if n.get("State") not in ("Terminated", "Off")]
                await progress("terminate", "running", f"{state}: waiting for {', '.join(left) or 'nodes'}")
                vms = await self._a("vm", "list", "-g", server["resource_group"], "--query",
                                    f"[?tags.ClusterName=='{name}'].name")
                if vms:
                    gone_since = None
                elif gone_since is None:
                    gone_since = i
                elif i - gone_since >= 6 and left:
                    # CycleCloud keeps waiting for VMs that no longer exist: drop their records
                    for n in left:
                        await t.run(f"cyclecloud remove_node {shlex.quote(name)} {shlex.quote(n)} "
                                    "--force", check=False)
                    await progress("terminate", "running", f"removed stale node records: {', '.join(left)}")
                await asyncio.sleep(20)
            else:
                raise CloudError(f"{name} did not terminate in 30 minutes; see the CycleCloud UI")
            await progress("terminate", "done", "")
            await progress("delete", "running", name)
            await t.run(f"cyclecloud delete_cluster {shlex.quote(name)} --force", check=False)
            await progress("delete", "done", "")
        finally:
            await t.close()
        await self._delete_leftover_disks(server, name, progress)

    # a disk still detaching from its terminated VM is waited for this long
    DETACH_WAIT_S = 5 * 60

    async def cluster_disks(self, server: dict[str, Any], name: str) -> list[dict[str, Any]]:
        """The cluster's managed disks as Azure lists them (read only): CycleCloud tags them with
        the cluster's name. Persistent volumes (sched, shared) stay while the cluster is stopped
        and are attached again when it starts."""
        await self._use(server.get("subscription_id"))
        disks = await self._a("disk", "list", "-g", server["resource_group"])
        return [d for d in disks or [] if (d.get("tags") or {}).get("ClusterName") == name
                or str((d.get("tags") or {}).get("CycleCloudCluster", "")).endswith(f"/clusters/{name}")]

    async def _delete_leftover_disks(self, server: dict[str, Any], name: str,
                                     progress: Progress) -> None:
        """CycleCloud (8.11) never deletes a cluster's persistent volumes (sched, shared): not
        with delete_cluster, not with remove_node, and the templates fix Persistent = True; it
        keeps no record of them afterwards. So once CycleCloud has deleted the cluster, they are
        deleted as Azure resources: only unattached disks tagged with this cluster, and the
        progress and the log say why. A disk still detaching is waited for; one that stays
        attached is never deleted."""
        await progress("disks", "running", "the disks CycleCloud keeps (sched, shared)")
        mine, waited = await self.cluster_disks(server, name), 0.0
        while any(d.get("diskState") not in ("Unattached", None) for d in mine) \
                and waited < self.DETACH_WAIT_S:
            await progress("disks", "running", "waiting for the disks to detach")
            await asyncio.sleep(20)
            waited += 20
            mine = await self.cluster_disks(server, name)
        attached = [d["name"] for d in mine if d.get("diskState") not in ("Unattached", None)]
        if attached:
            raise CloudError(f"disks of {name} are still attached: {', '.join(attached)}; "
                             "nothing was deleted (see the CycleCloud UI)")
        for d in mine:
            log.info("deleting disk %s of cluster %s from Azure: CycleCloud keeps persistent "
                     "volumes", d["name"], name)
            await self._a("disk", "delete", "-g", server["resource_group"], "-n", d["name"],
                          "--yes", parse=False)
        total = sum(int(d.get("diskSizeGB") or 0) for d in mine)
        await progress("disks", "done",
                       f"CycleCloud does not delete persistent disks: deleted {len(mine)} "
                       f"({total} GB) from Azure" if mine else "no disks left")
