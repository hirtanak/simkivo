import json
from pathlib import Path

import pytest
from simkivo_scheduler import Cluster, ClusterConfig, JobSpec, JobState, Resources
from simkivo_scheduler.adapters.base import safe_name, shell_path
from simkivo_scheduler.adapters.pbs import parse_qstat_json
from simkivo_scheduler.adapters.slurm import failure_reason, map_state, parse_exit_code
from simkivo_scheduler.transport import CommandResult, Transport


class FakeTransport(Transport):
    """Records commands; answers from a list of (substring, CommandResult) rules."""

    def __init__(self, rules: list[tuple[str, CommandResult]] | None = None) -> None:
        self.rules = rules or []
        self.commands: list[str] = []
        self.files: dict[str, str] = {}

    async def run(self, cmd: str, check: bool = True) -> CommandResult:
        self.commands.append(cmd)
        for needle, res in self.rules:
            if needle in cmd:
                return res.check(cmd) if check else res
        return CommandResult(0, "", "")

    async def write_text(self, remote_path, content, mode=0o644):
        self.files[remote_path] = content

    async def put(self, local_path: Path, remote_path: str):
        self.files[remote_path] = "<put>"

    async def get(self, remote_path, local_path):
        pass


def ok(out: str) -> CommandResult:
    return CommandResult(0, out, "")


def make_cluster(scheduler: str, transport: FakeTransport) -> Cluster:
    cfg = ClusterConfig.model_validate({
        "scheduler": scheduler,
        "transport": {"type": "local"},
        "workdir_root": "/scratch/u/jobs",
        "defaults": {"queue": "debug", "walltime": "00:30:00"},
    })
    return Cluster("test", cfg, transport=transport)


SPEC = JobSpec(
    name="motorBike run#1",
    commands=["mpirun -np $SIMKIVO_NPROCS simpleFoam -parallel"],
    resources=Resources(nodes=2, ntasks_per_node=4),
    env={"FOAM_SIGFPE": "0", "MSG": "it's quoted"},
    setup=["source /opt/openfoam/etc/bashrc"],
)


def test_safe_name_and_shell_path():
    assert safe_name("motorBike run#1") == "motorBike_run_1"
    assert safe_name("123abc") == "j123abc"
    assert safe_name("averyveryverylongname", 15) == "averyveryverylo"
    assert shell_path("~/jobs/a b") == "~/'jobs/a b'"
    assert shell_path("/x y") == "'/x y'"


def test_env_name_validation():
    with pytest.raises(ValueError):
        JobSpec(name="x", commands=["true"], env={"BAD NAME": "1"})


async def test_slurm_submit_renders_and_parses():
    t = FakeTransport([("pwd", ok("/scratch/u/jobs/motorBike_run_1\n")),
                       ("sbatch", ok("4242;simkivo-dev\n"))])
    job = await make_cluster("slurm", t).submit(SPEC.model_copy(update={"workdir": "motorBike_run_1"}))
    assert job.job_id == "4242"
    assert job.workdir == "/scratch/u/jobs/motorBike_run_1"
    script = t.files["/scratch/u/jobs/motorBike_run_1/job.sh"]
    assert "#SBATCH --nodes=2" in script
    assert "#SBATCH --ntasks-per-node=4" in script
    assert "#SBATCH --partition=debug" in script  # from cluster defaults
    assert "#SBATCH --time=00:30:00" in script
    assert "export SIMKIVO_NPROCS=8" in script
    assert "export MSG='it'\"'\"'s quoted'" in script
    assert "source /opt/openfoam/etc/bashrc" in script
    assert script.index("source /opt") < script.index("mpirun")
    assert any(c.startswith("cd /scratch/u/jobs/motorBike_run_1 && sbatch") for c in t.commands)


async def test_slurm_status_scontrol_then_sacct():
    line = ("JobId=7 JobName=x UserId=u(1000) JobState=COMPLETED Reason=None "
            "ExitCode=0:0 NodeList=slurm-dev BatchHost=slurm-dev")
    st = await make_cluster("slurm", FakeTransport([("scontrol", ok(line))])).status("7")
    assert (st.state, st.exit_code, st.nodes) == (JobState.COMPLETED, 0, "slurm-dev")

    t = FakeTransport([("scontrol", CommandResult(1, "", "Invalid job id")),
                       ("sacct", ok("CANCELLED by 1000|0:15|n1\n"))])
    st = await make_cluster("slurm", t).status("8")
    assert (st.state, st.exit_code) == (JobState.CANCELLED, 143)


def test_slurm_state_mapping():
    assert map_state("CONFIGURING") == JobState.CONFIGURING
    assert map_state("TIMEOUT") == JobState.FAILED
    assert map_state("RUNNING+") == JobState.RUNNING
    assert map_state("") == JobState.UNKNOWN
    assert parse_exit_code("2:0") == 2
    assert failure_reason("TIMEOUT") == "walltime" and failure_reason("OUT_OF_MEMORY") == "memory"
    assert failure_reason("FAILED") is None and failure_reason(None) is None


async def test_pbs_submit_renders_and_parses():
    t = FakeTransport([("pwd", ok("/scratch/u/jobs/motorBike_run_1\n")),
                       ("qsub", ok("123.pbs-dev\n"))])
    job = await make_cluster("pbs", t).submit(SPEC.model_copy(update={"workdir": "motorBike_run_1"}))
    assert job.job_id == "123.pbs-dev"
    script = t.files["/scratch/u/jobs/motorBike_run_1/job.sh"]
    assert "#PBS -N motorBike_run_1" in script
    assert "#PBS -l select=2:ncpus=4:mpiprocs=4:ompthreads=1\n" in script
    assert "#PBS -q debug" in script
    # 2 nodes: MPI builds without PBS support get the allocated hosts from the node file
    assert 'SIMKIVO_MPIRUN_FLAGS="--hostfile ${PBS_NODEFILE} ${SIMKIVO_MPIRUN_FLAGS-}"' in script


@pytest.mark.parametrize("state,exit_status,expected,reason", [
    ("Q", None, JobState.PENDING, None),
    ("R", None, JobState.RUNNING, None),
    ("F", 0, JobState.COMPLETED, None),
    ("F", 1, JobState.FAILED, None),
    ("F", 271, JobState.CANCELLED, None),
    ("F", -29, JobState.FAILED, "walltime"),
])
def test_pbs_qstat_json(state, exit_status, expected, reason):
    info = {"job_state": state, "exec_host": "pbs-dev/0*4"}
    if exit_status is not None:
        info["Exit_status"] = exit_status
    st = parse_qstat_json("123", json.dumps({"Jobs": {"123.pbs-dev": info}}))
    assert (st.state, st.reason) == (expected, reason)


async def test_wait_until_terminal():
    states = iter(["PENDING", "RUNNING", "COMPLETED"])

    class Seq(FakeTransport):
        async def run(self, cmd, check=True):
            return ok(f"JobId=1 JobState={next(states)} ExitCode=0:0")

    seen = []
    st = await make_cluster("slurm", Seq()).wait("1", poll=0, on_change=lambda s: seen.append(s.state))
    assert st.state == JobState.COMPLETED
    assert seen == [JobState.PENDING, JobState.RUNNING, JobState.COMPLETED]


def test_default_workdir_is_unique_per_submission():
    c = make_cluster("slurm", FakeTransport())
    spec = JobSpec(name="ahmed 35", commands=["true"])
    a, b = c.adapter.resolve_workdir(spec), c.adapter.resolve_workdir(spec)
    assert a != b and a.startswith("/scratch/u/jobs/ahmed_35-")
    assert c.adapter.resolve_workdir(spec.model_copy(update={"workdir": "/abs/x"})) == "/abs/x"


async def test_local_transport_does_not_wait_on_stdin():
    import asyncio

    from simkivo_scheduler.transport import LocalTransport
    # `cat` with no file reads stdin; with stdin closed it returns immediately
    out = await asyncio.wait_for(LocalTransport().run("cat", check=False), 5)
    assert out.returncode == 0 and out.stdout == ""


def test_ranks_are_spread_evenly_over_nodes():
    from simkivo_scheduler.models import Resources

    def split(n, m):
        r = Resources.spread(n, m)
        return r.nodes, r.ntasks_per_node

    assert split(4, None) == (1, 4) and split(4, 8) == (1, 4)
    assert split(8, 4) == (2, 4) and split(10, 4) == (5, 2) and split(7, 4) == (7, 1)
    assert Resources.spread(8, 4, walltime="00:10:00").total_tasks == 8


async def test_deploy_skips_a_read_only_solvers_root(tmp_path):
    from simkivo_scheduler.check import deploy_solvers
    t = FakeTransport([("pwd", ok("/opt/solvers\n")), ("test -w", CommandResult(1, "", ""))])
    lines = []
    await deploy_solvers(make_cluster("slurm", t), tmp_path, log=lines.append)
    assert "read-only" in lines[-1] and not any("rm -rf" in c for c in t.commands)


async def test_head_node_of_a_running_job():
    from simkivo_scheduler.adapters.pbs import first_exec_host
    assert first_exec_host("ip-0A280106/0*4+ip-0A280105/0*4") == "ip-0A280106"
    t = FakeTransport([("scontrol show job", ok("JobId=7 JobState=RUNNING NodeList=htc-[1-2] ExitCode=0:0\n")),
                       ("scontrol show hostnames", ok("htc-1\nhtc-2\n"))])
    assert await make_cluster("slurm", t).adapter.head_node("7") == "htc-1"
