"""Cluster readiness checks and solver deployment.

`diagnose()` answers "will a job from this platform run here?" before the first real submission:
connection, scheduler, queue, work directory, solver wrappers, OpenFOAM, MPI, OpenCourant. The
solver checks run on the login node in the job environment (cluster modules / setup / env), which
is close to, but not the same as, a compute node; a short test job settles the rest.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import asdict, dataclass
from pathlib import Path

from .adapters.base import shell_path
from .cluster import Cluster
from .models import JobSpec
from .providers import ClusterState, ProviderError
from .transport import TransportError

_MARK = "__simkivo_check__"


@dataclass
class CheckItem:
    name: str
    status: str  # "ok" | "warn" | "fail" | "skip"
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def job_env_prelude(cluster: Cluster) -> str:
    """The shell lines a job runs before its commands (see the job templates)."""
    spec = cluster.with_defaults(JobSpec(name="check", commands=[]))
    lines = [f"export {k}={shlex.quote(v)}" for k, v in spec.env.items()]
    lines += [f"module load {m}" for m in spec.modules]
    return "\n".join(lines + spec.setup)


async def diagnose(cluster: Cluster) -> list[CheckItem]:
    items: list[CheckItem] = []
    cfg = cluster.cfg

    # 1. provider (cloud clusters): do not start anything, only report
    if cfg.provider != "onprem":
        try:
            d = await cluster.provider.detail()
            st = d.pop("state")
            items.append(CheckItem("provider", "ok" if st == ClusterState.READY else "warn",
                                   f"{cfg.provider}: {st} " + ", ".join(
                                       f"{k}={v}" for k, v in d.items() if v not in (None, []))))
        except (ProviderError, ValueError) as e:
            items.append(CheckItem("provider", "fail", str(e)))

    # 2. connection
    try:
        out = await cluster.transport.run("hostname; uname -m; echo $HOME", check=True)
        host, arch, home = (out.stdout.strip().splitlines() + ["", "", ""])[:3]
        items.append(CheckItem("ssh", "ok", f"{host} ({arch}), home {home}"))
    except TransportError as e:
        items.append(CheckItem("ssh", "fail", str(e).splitlines()[0]))
        return items  # nothing else can be checked

    run = cluster.transport.run

    # 3. scheduler commands and the default queue
    cmds = {"slurm": ("sbatch", "squeue", "sacct"), "pbs": ("qsub", "qstat", "qdel")}[cfg.scheduler]
    out = await run(" ; ".join(f"command -v {c} >/dev/null || echo {c}" for c in cmds), check=False)
    missing = out.stdout.split()
    items.append(CheckItem("scheduler", "fail" if missing else "ok",
                           f"missing: {' '.join(missing)}" if missing
                           else f"{cfg.scheduler}: {', '.join(cmds)} found"))
    queue = cfg.defaults.queue
    if cfg.scheduler == "slurm":
        out = await run("sinfo -h -o '%P|%a|%D|%c|%t'", check=False)
        rows = [r.split("|") for r in out.stdout.split()]
        names = [r[0].rstrip("*") for r in rows]
        summary = ", ".join(f"{r[0]} {r[2]}x{r[3]}cpu {r[4]}" for r in rows[:6])
    else:
        out = await run("qstat -Q", check=False)
        names = [ln.split()[0] for ln in out.stdout.splitlines()[2:] if ln.strip()]
        summary = ", ".join(names[:6])
    if not names:
        items.append(CheckItem("queue", "fail", (out.stderr or "no queues listed").strip()[:200]))
    elif queue and queue not in names:
        items.append(CheckItem("queue", "fail", f"default queue '{queue}' not in: {summary}"))
    else:
        items.append(CheckItem("queue", "ok", (f"default '{queue}'; " if queue else "") + summary))

    # 4. work directory
    wd = shell_path(cfg.workdir_root)
    out = await run(f"mkdir -p {wd} && t=$(mktemp -p {wd}) && rm -f \"$t\" && "
                    f"df -h {wd} | tail -1", check=False)
    df = out.stdout.split()
    items.append(CheckItem("workdir", "ok", f"{cfg.workdir_root}: {df[3]} free") if
                 out.returncode == 0 and len(df) > 3 else
                 CheckItem("workdir", "fail", f"{cfg.workdir_root} not writable: "
                           f"{out.stderr.strip()[:200]}"))

    # 5. solvers, in the job environment
    prelude = job_env_prelude(cluster)
    root = '"$SIMKIVO_SOLVERS"'

    async def in_job_env(script: str):
        # site setup lines may print; keep only what the check itself writes
        out = await run(f"{prelude}\necho {_MARK}\n{script}", check=False)
        out.stdout = out.stdout.split(f"{_MARK}\n", 1)[-1]
        return out

    out = await in_job_env(f"ls {root}/openfoam/env.sh {root}/opencourant/run.sh")
    items.append(CheckItem("solver wrappers", "ok" if out.returncode == 0 else "fail",
                           cfg.solvers_root if out.returncode == 0 else
                           f"not found under {cfg.solvers_root}: run `simkivo deploy-solvers "
                           f"{cluster.name}`"))
    have_wrappers = out.returncode == 0

    if have_wrappers:
        out = await in_job_env(f". {root}/openfoam/env.sh && echo \"$WM_PROJECT_VERSION\" && "
                               "command -v simpleFoam interFoam pimpleFoam snappyHexMesh")
        lines = out.stdout.split()
        ok = out.returncode == 0 and len(lines) >= 5
        items.append(CheckItem("openfoam", "ok" if ok else "fail",
                               lines[0] if ok else (out.stderr.strip().splitlines() or
                                                          ["solvers not on PATH"])[-1][:200]))
    else:
        items.append(CheckItem("openfoam", "skip", "solver wrappers missing"))

    out = await in_job_env("mpirun --version 2>&1 | head -1")
    m = re.search(r"Open MPI\)? ([\d.]+)", out.stdout)
    if out.returncode or not out.stdout.strip():
        items.append(CheckItem("mpi", "fail", "mpirun not found (add an MPI module)"))
    elif m and m.group(1).startswith("4.1."):
        items.append(CheckItem("mpi", "ok", out.stdout.strip()))
    else:
        items.append(CheckItem("mpi", "warn", f"{out.stdout.strip()}: the OpenCourant MPI build is "
                               "verified with Open MPI 4.1.x only (4.1.6 crashes)"))

    if have_wrappers:
        out = await in_job_env(f". {root}/opencourant/env.sh && "
                               "ls \"$OPENCOURANT_HOME/exec/starter_${OC_ARCH}_gf\" "
                               "\"$OPENCOURANT_HOME/exec/engine_${OC_ARCH}_gf_ompi\"")
        items.append(CheckItem("opencourant", "ok" if out.returncode == 0 else "warn",
                               "starter / engine found" if out.returncode == 0 else
                               "binaries not installed: `simkivo deploy-solvers "
                               f"{cluster.name} --opencourant` (crash products only)"))
    else:
        items.append(CheckItem("opencourant", "skip", "solver wrappers missing"))
    return items


# solver directories copied to the cluster (binaries and sample models are not)
DEPLOY_DIRS = ("openfoam", "opencourant")
MARKER = ".simkivo-solvers"  # in solvers_root: fingerprint of the wrappers deployed there


def solvers_fingerprint(source: Path, dirs: tuple[str, ...] = DEPLOY_DIRS) -> str:
    """Hash of the solver wrappers (file names and contents), to tell whether a cluster has the
    current ones (`simkivo-api doctor`)."""
    h = hashlib.sha256()
    for d in dirs:
        base = source / d
        for f in sorted(p for p in base.rglob("*") if p.is_file()) if base.is_dir() else ():
            h.update(str(f.relative_to(source)).encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:16]


async def deploy_solvers(cluster: Cluster, source: Path, opencourant: bool = False,
                         log=print) -> None:
    """Copy the solver wrappers to cluster.cfg.solvers_root; optionally install OpenCourant there
    (downloaded on the cluster for its own CPU architecture)."""
    root = cluster.cfg.solvers_root
    out = await cluster.transport.run(f"mkdir -p {shell_path(root)} && cd {shell_path(root)} && pwd")
    abs_root = out.stdout.strip().splitlines()[-1]
    if (await cluster.transport.run(f"test -w {shlex.quote(abs_root)}", check=False)).returncode:
        # e.g. the dev clusters mount the repository's solvers/ read-only: already up to date
        log(f"{cluster.name}:{abs_root} is read-only (mounted?): nothing copied")
        return
    for d in DEPLOY_DIRS:
        src = source / d
        if not src.is_dir():
            raise FileNotFoundError(f"{src} not found (run from the repository root or pass "
                                    "--source)")
        await cluster.transport.run(f"rm -rf {shlex.quote(f'{abs_root}/{d}')}")
        await cluster.transport.put(src, f"{abs_root}/{d}")
        log(f"copied {src} -> {cluster.name}:{abs_root}/{d}")
    await cluster.transport.run(f"chmod +x {shlex.quote(abs_root)}/*/*.sh")
    await cluster.transport.run(f"echo {solvers_fingerprint(source)} > "
                                f"{shlex.quote(f'{abs_root}/{MARKER}')}")
    if opencourant:
        log("installing OpenCourant on the cluster (download ~100 MB)...")
        out = await cluster.transport.run(
            f"SIMKIVO_SOLVERS={shlex.quote(abs_root)} {shlex.quote(abs_root)}/opencourant/install.sh",
            check=False)
        log(out.stdout.strip())
        if out.returncode:
            raise TransportError(f"OpenCourant install failed: {out.stderr.strip()[-500:]}")

