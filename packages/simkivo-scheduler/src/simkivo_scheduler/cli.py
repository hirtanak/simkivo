"""simkivo CLI: submit / status / wait / cancel / render against clusters.yaml."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .check import deploy_solvers, diagnose
from .cluster import Cluster
from .config import load_config
from .models import JobSpec, JobState, Resources


def _spec_from_args(a: argparse.Namespace) -> JobSpec:
    res = {k: v for k, v in {
        "nodes": a.nodes, "ntasks_per_node": a.ntasks, "cpus_per_task": a.cpus,
        "walltime": a.walltime, "queue": a.queue,
    }.items() if v is not None}
    env = dict(kv.split("=", 1) for kv in a.env)
    commands = [" ".join(a.command)] if a.command else []
    if a.script:
        commands.append(Path(a.script).read_text())
    if not commands:
        sys.exit("nothing to run: give a command after `--` or --script FILE")
    return JobSpec(name=a.name, workdir=a.workdir, commands=commands,
                   resources=Resources(**res), env=env, setup=a.setup)


async def _run(a: argparse.Namespace) -> int:
    config = load_config(a.config)
    if a.cmd == "clusters":
        for name, c in config.clusters.items():
            host = getattr(c.transport, "host", "local")
            print(f"{name:20} {c.scheduler:6} {c.provider:16} {host}  {c.description}")
        return 0

    cluster = Cluster.from_config(config, a.cluster)
    try:
        if a.cmd == "render":
            spec = cluster.with_defaults(_spec_from_args(a))
            print(cluster.adapter.render(spec, cluster.adapter.resolve_workdir(spec)))
        elif a.cmd == "check":
            items = await diagnose(cluster)
            if a.json:
                print(json.dumps([i.to_dict() for i in items]))
            else:
                for i in items:
                    print(f"{_MARK[i.status]} {i.name:16} {i.detail}")
            return 1 if any(i.status == "fail" for i in items) else 0
        elif a.cmd == "deploy-solvers":
            await deploy_solvers(cluster, Path(a.source), opencourant=a.opencourant)
        elif a.cmd == "cluster-status":
            print(json.dumps(await cluster.provider.detail(), default=str))
        elif a.cmd == "cluster-start":
            await cluster.provider.ensure_ready()
            print(f"{a.cluster}: READY")
        elif a.cmd == "cluster-stop":
            await cluster.provider.stop()
            print(f"{a.cluster}: stop requested")
        elif a.cmd == "submit":
            job = await cluster.submit(_spec_from_args(a), Path(a.inputs) if a.inputs else None)
            print(json.dumps(job.model_dump()) if a.json else f"{job.job_id}\t{job.workdir}")
            if a.wait:
                st = await cluster.wait(job.job_id, poll=a.poll, on_change=_print_state)
                return 0 if st.state == JobState.COMPLETED else 1
        elif a.cmd == "status":
            st = await cluster.status(a.job_id)
            print(json.dumps(st.model_dump()) if a.json else f"{st.job_id}\t{st.state}\t{st.raw_state}")
        elif a.cmd == "wait":
            st = await cluster.wait(a.job_id, poll=a.poll, timeout=a.timeout, on_change=_print_state)
            return 0 if st.state == JobState.COMPLETED else 1
        elif a.cmd == "cancel":
            await cluster.cancel(a.job_id)
        elif a.cmd == "tail":
            print(await cluster.tail(a.path, a.lines), end="")
    finally:
        await cluster.close()
    return 0


_MARK = {"ok": "[ok]  ", "warn": "[warn]", "fail": "[FAIL]", "skip": "[skip]"}


def _print_state(st) -> None:
    print(f"[{st.job_id}] {st.state} ({st.raw_state})", file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="simkivo")
    p.add_argument("--config", help="clusters.yaml (default: ./clusters.yaml, $SIMKIVO_CLUSTERS, "
                   "~/.config/simkivo/clusters.yaml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("clusters", help="list configured clusters")

    def job_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("cluster")
        sp.add_argument("--name", default="simkivo-job")
        sp.add_argument("--workdir")
        sp.add_argument("--nodes", type=int)
        sp.add_argument("--ntasks", type=int, help="tasks (MPI ranks) per node")
        sp.add_argument("--cpus", type=int, help="cpus per task")
        sp.add_argument("--walltime")
        sp.add_argument("--queue")
        sp.add_argument("--env", action="append", default=[], metavar="K=V")
        sp.add_argument("--setup", action="append", default=[], help="line run before commands")
        sp.add_argument("--script", help="file whose contents are appended as commands")

    job_args(sub.add_parser("render", help="print the job script without submitting"))
    s = sub.add_parser("submit", help="submit a job")
    job_args(s)
    s.add_argument("--inputs", help="local file/dir uploaded into the job workdir")
    s.add_argument("--wait", action="store_true")
    s.add_argument("--poll", type=float, default=5.0)
    s.add_argument("--json", action="store_true")

    c = sub.add_parser("check", help="diagnose: connection, scheduler, queue, workdir, solvers, MPI")
    c.add_argument("cluster")
    c.add_argument("--json", action="store_true")
    d = sub.add_parser("deploy-solvers", help="copy the solver wrappers to the cluster's "
                       "solvers_root")
    d.add_argument("cluster")
    d.add_argument("--source", default="solvers", help="local solvers/ directory")
    d.add_argument("--opencourant", action="store_true",
                   help="also download and install OpenCourant on the cluster")
    for name, help_ in (("cluster-status", "cloud cluster state (provider)"),
                        ("cluster-start", "start a stopped cloud cluster and wait"),
                        ("cluster-stop", "stop a cloud cluster's compute fleet")):
        sub.add_parser(name, help=help_).add_argument("cluster")
    for name in ("status", "wait", "cancel"):
        sp = sub.add_parser(name)
        sp.add_argument("cluster")
        sp.add_argument("job_id")
        if name == "status":
            sp.add_argument("--json", action="store_true")
        if name == "wait":
            sp.add_argument("--poll", type=float, default=5.0)
            sp.add_argument("--timeout", type=float)
    t = sub.add_parser("tail", help="tail a remote file")
    t.add_argument("cluster")
    t.add_argument("path")
    t.add_argument("-n", "--lines", type=int, default=50)
    return p


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Everything after `--` is the job command, untouched by option parsing.
    command: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1:]
    a = build_parser().parse_args(argv)
    a.command = command
    sys.exit(asyncio.run(_run(a)))


if __name__ == "__main__":
    main()
