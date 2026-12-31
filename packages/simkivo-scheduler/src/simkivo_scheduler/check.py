"""Cluster readiness checks and solver deployment.

`diagnose()` answers "will a job from this platform run here?" before the first real submission:
connection, scheduler, queue, work directory, solver wrappers, OpenFOAM, MPI, OpenCourant. The
solver checks run on the login node in the job environment (cluster modules / setup / env), which
is close to, but not the same as, a compute node: some login nodes have neither MPI nor the solvers.
`run_test_job()` settles the rest with a small job on the compute nodes.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shlex
from dataclasses import asdict, dataclass
from pathlib import Path

from .adapters.base import shell_path
from .cluster import Cluster
from .discover import DiscoverError, discover_kubernetes
from .models import JobSpec, JobState, Resources
from .providers import ClusterState, ProviderError
from .transport import TransportError

_MARK = "__simkivo_check__"
_LOGIN_ONLY = "on the login node; run a test job to check the compute nodes"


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


async def _diagnose_queue(cluster: Cluster) -> list[CheckItem]:
    cfg, run = cluster.cfg, cluster.transport.run
    items: list[CheckItem] = []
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
    return items


async def _diagnose_kubernetes(cluster: Cluster) -> list[CheckItem]:
    k = cluster.cfg.kubernetes
    out = await cluster.transport.run("command -v kubectl", check=False)
    if out.returncode:
        return [CheckItem("scheduler", "fail", "kubectl is not on the PATH of the submission host")]
    try:
        version, info, _ = await discover_kubernetes(cluster.transport, k)
    except (DiscoverError, ValueError) as e:
        return [CheckItem("scheduler", "fail", str(e))]
    items = [CheckItem("scheduler", "fail" if info.denied else "ok",
                       f"{version}, namespace {info.namespace}"
                       + (f": the account may not {', '.join(info.denied)}" if info.denied else ""))]
    if (cluster.cfg.max_nodes or 1) > 1 and not info.multi_node:
        items.append(CheckItem("several nodes", "fail", "the account may not patch jobs, which starting a job over "
                               "several nodes takes: apply the current infra/k8s/simkivo.yaml, or set one node per job"))
    if info.nodes is None:
        items.append(CheckItem("nodes", "skip", "the account may not list nodes"))
    elif not info.nodes:
        items.append(CheckItem("nodes", "warn", "no node is Ready and open for jobs: jobs will wait"))
    else:
        items.append(CheckItem("nodes", "ok", f"{info.nodes} ready, {info.cpus_per_node} CPUs, "
                               f"{info.memory_mb // 1024} GB ({info.arch})"))
    found = k.pvc in info.claims
    items.append(CheckItem("shared volume", "ok" if found else "fail", f"claim {k.pvc} at {k.mount_path}" if found
                           else f"no bound ReadWriteMany claim {k.pvc!r} in namespace {info.namespace}"))
    return items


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
    if cfg.scheduler == "kubernetes":
        items += await _diagnose_kubernetes(cluster)
    else:
        items += await _diagnose_queue(cluster)

    # 4. work directory
    wd = shell_path(cfg.workdir_root)
    out = await run(f"mkdir -p {wd} && t=$(mktemp -p {wd}) && rm -f \"$t\" && "
                    f"df -h {wd} | tail -1", check=False)
    df = out.stdout.split()
    items.append(CheckItem("workdir", "ok", f"{cfg.workdir_root}: {df[3]} free") if
                 out.returncode == 0 and len(df) > 3 else
                 CheckItem("workdir", "fail", f"{cfg.workdir_root} not writable: "
                           f"{out.stderr.strip()[:200]}"))

    if cfg.scheduler == "kubernetes":
        # OpenFOAM and MPI are in the image; the wrappers and OpenCourant on the shared volume
        root = shell_path(cfg.solvers_root)
        out = await run(f"ls {root}/openfoam/env.sh {root}/opencourant/run.sh", check=False)
        items.append(CheckItem("solver wrappers", "ok" if out.returncode == 0 else "fail",
                               cfg.solvers_root if out.returncode == 0 else f"not found under {cfg.solvers_root}: "
                               f"run `simkivo deploy-solvers {cluster.name}`"))
        items.append(CheckItem("image", "skip", f"{cfg.kubernetes.image}: run a test job to check OpenFOAM and MPI"))
        return items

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
        why = (out.stderr.strip().splitlines() or ["solvers not on PATH"])[-1][:200]
        items.append(CheckItem("openfoam", "ok" if ok else "warn",
                               lines[0] if ok else f"{why} ({_LOGIN_ONLY})"))
    else:
        items.append(CheckItem("openfoam", "skip", "solver wrappers missing"))

    out = await in_job_env("mpirun --version 2>&1 | head -1")
    m = re.search(r"Open MPI\)? ([\d.]+)", out.stdout)
    if out.returncode or not m and "version" not in out.stdout.lower():
        items.append(CheckItem("mpi", "warn", f"mpirun not found: add an MPI module ({_LOGIN_ONLY})"))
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


TEST_SCRIPT = r"""
echo "@node $(hostname)"
echo "@mpi $(mpirun --version 2>&1 | head -1)"
{ mpirun ${SIMKIVO_MPIRUN_FLAGS---oversubscribe} -np "$SIMKIVO_NPROCS" hostname 2>mpi.err || echo "@mpifail $(tail -n 1 mpi.err)"; } \
  | sed 's/^\([^@]\)/@rank \1/'
( . "$SIMKIVO_SOLVERS/openfoam/env.sh" && command -v simpleFoam snappyHexMesh >/dev/null && echo "@openfoam $WM_PROJECT_VERSION" ) || true
( . "$SIMKIVO_SOLVERS/opencourant/env.sh" && test -x "$OPENCOURANT_HOME/exec/starter_${OC_ARCH}_gf" \
  && ! ldd "$OPENCOURANT_HOME/exec/engine_${OC_ARCH}_gf_ompi" | grep "not found" >&2 && echo "@opencourant ok" ) || true
echo "@end"
""".strip()


async def run_test_job(cluster: Cluster, nodes: int | None = None, timeout: float = 900,
                       poll: float = 3.0, on_state=None) -> list[CheckItem]:
    """Submit a job of at most 5 minutes and report what the compute nodes have: the shared job
    directory, MPI across `nodes` (default: 2 if the cluster allows them), OpenFOAM, OpenCourant.
    A job still queued after `timeout` is cancelled."""
    cfg = cluster.cfg
    nodes = nodes or min(cfg.max_nodes or 1, 2)
    per_node = min(cfg.max_tasks_per_node or 1, 2)
    job = await cluster.submit(JobSpec(name="simkivo-test", commands=[TEST_SCRIPT], resources=Resources(
        nodes=nodes, ntasks_per_node=per_node, walltime="00:05:00")))
    try:
        st = await cluster.wait(job.job_id, poll=poll, timeout=timeout, on_change=on_state)
    except TimeoutError as e:
        await cluster.cancel(job.job_id)
        return [CheckItem("test job", "fail", f"{e}; cancelled")]
    except asyncio.CancelledError:
        await asyncio.shield(cluster.cancel(job.job_id))
        raise
    if st.reason == "unsatisfiable":
        await cluster.cancel(job.job_id)
        return [CheckItem("test job", "fail", f"the scheduler can never start job {job.job_id} "
                          f"({nodes} x {per_node} tasks): check the queue and the node limits; cancelled")]
    # the file system of the login node may show the job's output a little later
    q = shlex.quote(job.workdir)
    for _ in range(10):
        text = (await cluster.transport.run(f"cat {q}/job*.out", check=False)).stdout
        if "@end" in text or st.state != JobState.COMPLETED:
            break
        await asyncio.sleep(2)
    if st.state != JobState.COMPLETED or "@end" not in text:
        last = " / ".join(text.strip().splitlines()[-3:])[:300]
        return [CheckItem("test job", "fail", f"job {job.job_id} {st.raw_state or st.state}"
                          + (f", exit code {st.exit_code}" if st.exit_code else "")
                          + (f": {last}" if last else f": no output in {job.workdir} (is it on a file "
                             "system the compute nodes share?)"))]
    items = parse_test_job(text, nodes, nodes * per_node)
    items.insert(0, CheckItem("test job", "ok", f"job {job.job_id} ran in {job.workdir}"))
    if all(i.status != "fail" for i in items):
        await cluster.transport.run(f"rm -rf {q}", check=False)  # made for this job only
    return items


def parse_test_job(text: str, nodes: int, ntasks: int) -> list[CheckItem]:
    found: dict[str, list[str]] = {}
    for ln in text.splitlines():
        if m := re.match(r"@(\w+) ?(.*)", ln):
            found.setdefault(m.group(1), []).append(m.group(2).strip())
    ranks = found.get("rank", [])
    hosts = sorted(set(ranks))
    mpi = (found.get("mpi") or [""])[0]
    if len(ranks) == ntasks and len(hosts) == nodes:
        items = [CheckItem("mpi", "ok", f"{ntasks} ranks on {', '.join(hosts)}; {mpi}")]
    else:
        why = (found.get("mpifail") or [""])[0] or f"{len(ranks)} of {ntasks} ranks on {len(hosts)} of {nodes} nodes"
        items = [CheckItem("mpi", "fail", f"{why}; {mpi}"[:300])]
    of = found.get("openfoam")
    items.append(CheckItem("openfoam", "ok" if of else "warn", of[0] if of else
                           "not found on the compute node: set OPENFOAM_ROOT (flow products only)"))
    oc = found.get("opencourant")
    items.append(CheckItem("opencourant", "ok" if oc else "warn", "starter / engine found" if oc else
                           "not usable on the compute node: deploy the solvers (crash products only)"))
    return items


# solver directories copied to the cluster (binaries and sample models are not)
DEPLOY_DIRS = ("openfoam", "opencourant", "calculix", "su2")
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
                         log=print, calculix: bool = False, su2: bool = False) -> None:
    """Copy the solver wrappers to cluster.cfg.solvers_root; optionally install OpenCourant,
    CalculiX and SU2 there (downloaded on the cluster for its own CPU architecture)."""
    root = cluster.cfg.solvers_root
    # The solvers are for every account of the cluster (people start them from their own terminal
    # account), whatever the modes of the local checkout and the umask of the login: a directory
    # made here is readable for all, and so is what is copied. An existing root keeps its mode.
    out = await cluster.transport.run(f"umask 022 && mkdir -p {shell_path(root)} && cd {shell_path(root)} && pwd")
    abs_root = out.stdout.strip().splitlines()[-1]
    if (await cluster.transport.run(f"test -w {shlex.quote(abs_root)}", check=False)).returncode:
        # e.g. the dev clusters mount the repository's solvers/ read-only: already up to date
        log(f"{cluster.name}:{abs_root} is read-only (mounted?): nothing copied")
        if skipped := [n for n, on in (("OpenCourant", opencourant), ("CalculiX", calculix), ("SU2", su2)) if on]:
            log(f"NOT installed: {', '.join(skipped)}. Run the install.sh of each where the directory is writable "
                f"(for the dev clusters: in a container of the same image with solvers/ mounted read-write)")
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
    await _readable_for_all(cluster, abs_root, (*DEPLOY_DIRS, MARKER), log)
    if opencourant:
        log("installing OpenCourant on the cluster (download ~100 MB)...")
        out = await cluster.transport.run(
            f"umask 022; SIMKIVO_SOLVERS={shlex.quote(abs_root)} {shlex.quote(abs_root)}/opencourant/install.sh",
            check=False)
        log(out.stdout.strip())
        if out.returncode:
            raise TransportError(f"OpenCourant install failed: {out.stderr.strip()[-500:]}")
    if calculix:
        log("installing CalculiX with Python, numpy and scipy on the cluster (download ~400 MB)...")
        out = await cluster.transport.run(
            f"umask 022; SIMKIVO_SOLVERS={shlex.quote(abs_root)} {shlex.quote(abs_root)}/calculix/install.sh",
            check=False)
        log(out.stdout.strip())
        if out.returncode:
            raise TransportError(f"CalculiX install failed: {out.stderr.strip()[-500:]}")
    if su2:
        log("installing SU2 with Python, numpy, scipy and Open MPI on the cluster (download ~700 MB)...")
        out = await cluster.transport.run(
            f"umask 022; SIMKIVO_SOLVERS={shlex.quote(abs_root)} {shlex.quote(abs_root)}/su2/install.sh", check=False)
        log(out.stdout.strip())
        if out.returncode:
            raise TransportError(f"SU2 install failed: {out.stderr.strip()[-500:]}")
    if opencourant or calculix or su2:
        await _readable_for_all(cluster, abs_root, ("dist",), log)  # also what an earlier install left


async def _readable_for_all(cluster: Cluster, abs_root: str, names: tuple[str, ...], log) -> None:
    paths = " ".join(shlex.quote(f"{abs_root}/{n}") for n in names)
    out = await cluster.transport.run(f"chmod -R a+rX {paths}", check=False)
    if out.returncode:  # e.g. files of another account: the solvers work for this login all the same
        log(f"WARNING: other accounts may not be able to read the solvers: {out.stderr.strip()[-300:]}")

