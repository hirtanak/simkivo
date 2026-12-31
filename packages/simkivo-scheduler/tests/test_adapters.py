import json
import os
from pathlib import Path

import pytest
from simkivo_scheduler import Cluster, ClusterConfig, JobSpec, JobState, Resources
from simkivo_scheduler.adapters.base import safe_name, shell_path
from simkivo_scheduler.adapters.pbs import parse_qstat_json
from simkivo_scheduler.adapters.slurm import failure_reason, map_state, parse_exit_code
from simkivo_scheduler.transport import CommandResult, Transport, TransportError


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


async def test_jobs_that_can_never_start():
    line = "JobId=9 JobState=PENDING Reason=PartitionConfig ExitCode=0:0 NodeList=(null)"
    st = await make_cluster("slurm", FakeTransport([("scontrol", ok(line))])).wait("9", poll=0)
    assert (st.state, st.reason) == (JobState.PENDING, "unsatisfiable")
    line = "JobId=9 JobState=PENDING Reason=Resources ExitCode=0:0 NodeList=(null)"
    st = await make_cluster("slurm", FakeTransport([("scontrol", ok(line))])).status("9")
    assert st.reason is None  # waits for nodes that exist: an ordinary queue

    info = {"job_state": "Q", "comment": "Can Never Run: Insufficient amount of resource: ncpus "
            "(R: 16 A: 4 T: 4)"}
    st = parse_qstat_json("123", json.dumps({"Jobs": {"123.pbs-dev": info}}))
    assert (st.state, st.reason) == (JobState.PENDING, "unsatisfiable")
    info["comment"] = "Not Running: Insufficient amount of resource: ncpus"
    assert parse_qstat_json("123", json.dumps({"Jobs": {"123.pbs-dev": info}})).reason is None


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


async def test_deployed_solvers_are_readable_for_every_account(tmp_path):
    from simkivo_scheduler.check import DEPLOY_DIRS, MARKER, deploy_solvers
    from simkivo_scheduler.transport import LocalTransport
    source, root = tmp_path / "source", tmp_path / "apps" / "solvers"
    old = os.umask(0o077)  # a strict umask on both sides, as on the machine where this happened
    try:
        for d in DEPLOY_DIRS:
            (source / d).mkdir(parents=True)
            (source / d / "run.sh").write_text("#!/bin/bash\n")
            (source / d / "notes.txt").write_text("x")
        (source / "calculix" / "install.sh").write_text(
            '#!/bin/bash\nmkdir -p "$SIMKIVO_SOLVERS/dist/ccx" && echo ccx > "$SIMKIVO_SOLVERS/dist/ccx/ccx"\n')
        (root / "dist" / "old").mkdir(parents=True)  # installed by an earlier version
        cluster = make_cluster("slurm", LocalTransport())
        cluster.cfg.solvers_root = str(root)
        lines = []
        await deploy_solvers(cluster, source, calculix=True, log=lines.append)
        assert not any("WARNING" in ln for ln in lines)
        assert root.stat().st_mode & 0o777 == 0o700  # an existing root keeps its mode

        cluster.cfg.solvers_root = str(tmp_path / "new" / "solvers")
        await deploy_solvers(cluster, source, log=lines.append)
        assert (tmp_path / "new" / "solvers").stat().st_mode & 0o777 == 0o755
    finally:
        os.umask(old)
    mode = {p.relative_to(root).as_posix(): p.stat().st_mode & 0o777 for p in root.rglob("*")}
    assert mode["openfoam"] == mode["openfoam/run.sh"] == mode["dist"] == mode["dist/old"] == mode["dist/ccx"] == 0o755
    assert mode["openfoam/notes.txt"] == mode["dist/ccx/ccx"] == mode[MARKER] == 0o644


async def test_head_node_of_a_running_job():
    from simkivo_scheduler.adapters.pbs import first_exec_host
    assert first_exec_host("ip-0A280106/0*4+ip-0A280105/0*4") == "ip-0A280106"
    t = FakeTransport([("scontrol show job", ok("JobId=7 JobState=RUNNING NodeList=htc-[1-2] ExitCode=0:0\n")),
                       ("scontrol show hostnames", ok("htc-1\nhtc-2\n"))])
    assert await make_cluster("slurm", t).adapter.head_node("7") == "htc-1"


@pytest.mark.parametrize("kind", ["slurm", "pbs"])
async def test_job_array_scripts(kind):
    t = FakeTransport([("pwd", ok("/scratch/u/jobs/trial\n")),
                       ("sbatch" if kind == "slurm" else "qsub",
                        ok("123\n" if kind == "slurm" else "123[].pbs-dev\n"))])
    c = make_cluster(kind, t)
    spec = SPEC.model_copy(update={"workdir": "trial", "array_size": 3, "array_max_parallel": 2})
    job = await c.submit(spec)
    script = t.files["/scratch/u/jobs/trial/job.sh"]
    if kind == "slurm":
        assert "#SBATCH --array=0-2%2\n" in script
        assert "#SBATCH --output=/scratch/u/jobs/trial/d%a/job-%A_%a.out" in script
        assert """cd /scratch/u/jobs/trial/"d${SLURM_ARRAY_TASK_ID}"\n""" in script
        assert c.adapter.array_element(job.job_id, 2) == "123_2"
    else:
        assert "#PBS -J 0-2\n" in script and "#PBS -W max_run_subjobs=2\n" in script
        assert "#PBS -o /scratch/u/jobs/trial/d^array_index^/job.out" in script
        assert """cd /scratch/u/jobs/trial/"d${PBS_ARRAY_INDEX}"\n""" in script
        assert c.adapter.array_element(job.job_id, 2) == "123[2].pbs-dev"
    # a single job is unchanged
    t2 = FakeTransport([("pwd", ok("/w\n")), ("sbatch" if kind == "slurm" else "qsub", ok("9\n"))])
    await make_cluster(kind, t2).submit(SPEC.model_copy(update={"workdir": "x"}))
    assert "array" not in t2.files["/w/job.sh"].lower().replace("job_array", "")


async def test_array_elements_share_one_status_query():
    from simkivo_scheduler.adapters.slurm import expand_task_ids
    assert expand_task_ids("3-5%2") == [3, 4, 5] and expand_task_ids("1,4-5") == [1, 4, 5]
    lines = ("JobId=78 ArrayJobId=77 ArrayTaskId=0 JobState=COMPLETED ExitCode=0:0 NodeList=n1\n"
             "JobId=79 ArrayJobId=77 ArrayTaskId=1 JobState=RUNNING ExitCode=0:0 NodeList=n2\n"
             "JobId=77 ArrayJobId=77 ArrayTaskId=2-3%2 JobState=PENDING ExitCode=0:0 NodeList=(null)\n")
    t = FakeTransport([("scontrol show job -o 77", ok(lines))])
    a = make_cluster("slurm", t).adapter
    states = [(await a.status(f"77_{i}")).state for i in range(4)]
    assert states == [JobState.COMPLETED, JobState.RUNNING, JobState.PENDING, JobState.PENDING]
    assert sum("scontrol" in c for c in t.commands) == 1

    sub = {"Jobs": {"8[].pbs-dev": {"job_state": "B"},
                    "8[0].pbs-dev": {"job_state": "F", "Exit_status": 0},
                    "8[1].pbs-dev": {"job_state": "R"}}}
    t = FakeTransport([("qstat -t -fx -F json", ok(json.dumps(sub)))])
    a = make_cluster("pbs", t).adapter
    assert (await a.status("8[0].pbs-dev")).state == JobState.COMPLETED
    assert (await a.status("8[1].pbs-dev")).state == JobState.RUNNING
    assert sum("qstat" in c for c in t.commands) == 1


async def test_jobs_in_queue_of_anyone_but_not_those_held():
    t = FakeTransport([("squeue", ok("RUNNING|None\nPENDING|Resources\nPENDING|(Priority)\n"
                                     "PENDING|JobHeldUser\nPENDING|DependencyNeverSatisfied\n"))])
    assert await make_cluster("slurm", t).adapter.jobs_in_queue() == 3
    t = FakeTransport([("qselect", ok("12.server\n13.server\n"))])
    assert await make_cluster("pbs", t).adapter.jobs_in_queue() == 2
    with pytest.raises(Exception, match="slurmctld"):  # no answer is not "no jobs"
        await make_cluster("slurm", FakeTransport([("squeue", CommandResult(1, "", "slurmctld down"))])
                           ).adapter.jobs_in_queue()


# --- jobs the scheduler forgot, clusters that do not answer -------------------------------------

def err(text: str, code: int = 1) -> CommandResult:
    return CommandResult(code, "", text)


@pytest.mark.parametrize("kind,rules,reason", [
    ("slurm", [("scontrol", err("slurm_load_jobs error: Invalid job id specified")),
               ("sacct", err("Slurm accounting storage is disabled"))], "gone"),
    ("slurm", [("scontrol", CommandResult(1, "Job 9 not found\n", ""))], "gone"),
    ("slurm", [("scontrol", err("slurm_load_jobs error: Unable to contact slurm controller (connect failure)")),
               ("sacct", err("sacct: error: slurmdbd: Connection refused"))], "no_answer"),
    ("slurm", [("scontrol", err("bash: scontrol: command not found", 127))], "no_answer"),
    ("pbs", [("qstat", err("qstat: Unknown Job Id 9.srv", 153))], "gone"),
    ("pbs", [("qstat", err("qstat: cannot connect to server srv (errno=111)", 111))], "no_answer"),
])
async def test_a_forgotten_job_differs_from_a_scheduler_that_does_not_answer(kind, rules, reason):
    st = await make_cluster(kind, FakeTransport(rules)).status("9.srv" if kind == "pbs" else "9")
    assert (st.state, st.reason) == (JobState.UNKNOWN, reason)


@pytest.mark.parametrize("kind,said", [
    ("slurm", "scancel: error: Kill job error on job id 9: Invalid job id specified"),
    ("pbs", "qdel: Unknown Job Id 9"), ("pbs", "qdel: Job has finished 9")])
async def test_cancelling_a_job_that_is_over_is_no_error(kind, said):
    await make_cluster(kind, FakeTransport([("", err(said))])).cancel("9")
    with pytest.raises(TransportError, match="Unauthorized"):
        await make_cluster(kind, FakeTransport([("", err("Unauthorized Request"))])).cancel("9")


class Script(FakeTransport):
    """Answers each scontrol call with the next entry (an exception is raised); the last one stays."""

    def __init__(self, *answers) -> None:
        super().__init__()
        self.answers = list(answers)

    async def run(self, cmd, check=True):
        if "scontrol" not in cmd:
            return CommandResult(0, "", "")
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


GONE = err("slurm_load_jobs error: Invalid job id specified")


async def test_wait_goes_on_over_lost_connections():
    down = err("slurm_load_jobs error: Unable to contact slurm controller")
    answers = [ok("JobId=9 JobState=RUNNING"), TransportError("ssh failed"), OSError("reset"), down,
               ok("JobId=9 JobState=RUNNING"), ok("JobId=9 JobState=COMPLETED ExitCode=0:0")]
    errors, seen = [], []
    st = await make_cluster("slurm", Script(*answers)).wait(
        "9", poll=0, on_change=lambda s: seen.append(s.state), on_error=errors.append)
    assert st.state == JobState.COMPLETED and len(errors) == 3
    assert "Unable to contact" in str(errors[-1])
    # told again once it answers, so the caller can drop its warning
    assert seen == [JobState.RUNNING, JobState.RUNNING, JobState.COMPLETED]
    with pytest.raises(TransportError):  # without on_error (command line) the failure is raised
        await make_cluster("slurm", Script(*answers)).wait("9", poll=0)


async def test_wait_ends_for_a_forgotten_job_after_a_grace_period():
    st = await make_cluster("slurm", Script(GONE)).wait("9", poll=0.01, gone_after=0.05)
    assert (st.state, st.reason) == (JobState.UNKNOWN, "gone")
    # a scheduler that knows it again in time (it was restarting) goes on as before
    back = Script(GONE, GONE, ok("JobId=9 JobState=RUNNING"), ok("JobId=9 JobState=COMPLETED ExitCode=0:0"))
    assert (await make_cluster("slurm", back).wait("9", poll=0, gone_after=30)).state == JobState.COMPLETED
