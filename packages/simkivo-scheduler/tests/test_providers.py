import asyncio
import json

import httpx
import pytest
from simkivo_scheduler import Cluster, ClusterConfig, JobSpec
from simkivo_scheduler import providers as prov
from simkivo_scheduler.check import diagnose
from simkivo_scheduler.providers import (
    ClusterState,
    CycleCloudProvider,
    ParallelClusterProvider,
    ProviderError,
)
from simkivo_scheduler.transport import CommandResult
from test_adapters import FakeTransport, ok


def cfg(**kw) -> ClusterConfig:
    return ClusterConfig.model_validate({"scheduler": "slurm", "transport": {"type": "local"}, **kw})


def describe(status="CREATE_COMPLETE", fleet="RUNNING", head="running") -> dict:
    return {"clusterStatus": status, "computeFleetStatus": fleet, "version": "3.13.0",
            "headNode": {"state": head, "publicIpAddress": "13.0.0.1"}}


@pytest.fixture
def pcluster(monkeypatch):
    """Fake `pcluster`: describe-cluster answers from a queue; other calls are recorded."""
    calls, answers = [], []

    async def fake_cli(*args, env=None):
        calls.append((args, env))
        if args[1] == "describe-cluster":
            return json.dumps(answers.pop(0) if len(answers) > 1 else answers[0])
        return "{}"

    monkeypatch.setattr(prov, "run_cli", fake_cli)
    p = ParallelClusterProvider("aws", cfg(provider="parallelcluster", parallelcluster={
        "cluster_name": "simkivo", "region": "ap-northeast-1", "profile": "dev"}))
    p.poll_s = 0
    return p, calls, answers


def test_parallelcluster_states(pcluster):
    p, calls, answers = pcluster
    for d, want in [(describe(), ClusterState.READY),
                    (describe(fleet="STOPPED"), ClusterState.STOPPED),
                    (describe(fleet="START_REQUESTED"), ClusterState.STARTING),
                    (describe(status="CREATE_IN_PROGRESS"), ClusterState.STARTING),
                    (describe(status="DELETE_IN_PROGRESS"), ClusterState.STOPPING),
                    (describe(head="stopped"), ClusterState.STOPPED),
                    (describe(status="CREATE_FAILED"), ClusterState.UNKNOWN)]:
        answers[:] = [d]
        assert asyncio.run(p.state()) == want, d
    args, env = calls[0]
    assert args[:2] == ("pcluster", "describe-cluster")
    assert "--cluster-name" in args and "simkivo" in args and "ap-northeast-1" in args
    assert env == {"AWS_PROFILE": "dev"}


def test_parallelcluster_starts_stopped_fleet_and_waits(pcluster):
    p, calls, answers = pcluster
    answers[:] = [describe(fleet="STOPPED"), describe(fleet="STARTING"), describe()]
    asyncio.run(p.ensure_ready())
    updates = [a for a, _ in calls if a[1] == "update-compute-fleet"]
    assert len(updates) == 1 and "START_REQUESTED" in updates[0]


def test_parallelcluster_ready_is_noop_and_head_node_stopped_fails(pcluster):
    p, calls, answers = pcluster
    answers[:] = [describe()]
    asyncio.run(p.ensure_ready())
    assert all(a[1] == "describe-cluster" for a, _ in calls)
    answers[:] = [describe(head="stopped")]
    with pytest.raises(ProviderError, match="head node is stopped"):
        asyncio.run(p.ensure_ready())


def test_parallelcluster_start_that_does_not_take_fails(pcluster):
    p, _, answers = pcluster
    p.poll_s = 0.001
    answers[:] = [describe(fleet="STOPPED")]  # stays stopped
    with pytest.raises(ProviderError, match="after the start request"):
        asyncio.run(p.ensure_ready())


def test_provider_config_section_required():
    with pytest.raises(ValueError, match="parallelcluster"):
        Cluster("aws", cfg(provider="parallelcluster"))


def cyclecloud(monkeypatch, states: list[str], status_code=200):
    monkeypatch.setenv("CC_CRED", "admin:secret")
    seen = {"requests": [], "cli": []}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["requests"].append(request)
        st = states.pop(0) if len(states) > 1 else states[0]
        return httpx.Response(status_code, json={"state": st, "targetState": "Started",
                                                 "nodearrays": [{"name": "hpc", "maxCoreCount": 960}]})

    real = httpx.AsyncClient

    def client(**kw):
        kw.pop("verify", None)
        return real(transport=httpx.MockTransport(handler), **kw)

    async def fake_cli(*args, env=None):
        seen["cli"].append(args)
        return ""

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(prov, "run_cli", fake_cli)
    p = CycleCloudProvider("az", cfg(provider="cyclecloud", cyclecloud={
        "url": "https://cc.example.com/", "cluster_name": "simkivo-slurm",
        "credentials_env": "CC_CRED"}))
    p.poll_s = 0
    return p, seen


def test_cyclecloud_status_and_start(monkeypatch):
    p, seen = cyclecloud(monkeypatch, ["Terminated", "Starting", "Started"])
    asyncio.run(p.ensure_ready())
    req = seen["requests"][0]
    assert str(req.url) == "https://cc.example.com/clusters/simkivo-slurm/status?nodes=false"
    assert req.headers["authorization"].startswith("Basic ")
    assert seen["cli"] == [("cyclecloud", "start_cluster", "simkivo-slurm")]
    d = asyncio.run(p.detail())
    assert d["state"] == ClusterState.READY and d["nodearrays"][0]["max_core_count"] == 960


def test_cyclecloud_errors(monkeypatch):
    p, _ = cyclecloud(monkeypatch, ["Started"], status_code=401)
    with pytest.raises(ProviderError, match="HTTP 401"):
        asyncio.run(p.state())
    monkeypatch.delenv("CC_CRED")
    with pytest.raises(ProviderError, match="CC_CRED=user:password"):
        asyncio.run(p.state())


def test_cluster_job_environment_is_merged():
    c = Cluster("site", cfg(solvers_root="~/simkivo-solvers", modules=["openmpi/4.1.5"],
                            setup=["source /etc/site.sh"],
                            env={"SIMKIVO_MPIRUN_FLAGS": "", "OPENFOAM_ROOT": "/apps/of"}))
    spec = c.with_defaults(JobSpec(name="j", commands=["run"], env={"OPENFOAM_ROOT": "/mine"},
                                   modules=["openmpi/4.1.5", "gcc"], setup=["echo hi"]))
    assert spec.env == {"SIMKIVO_MPIRUN_FLAGS": "", "OPENFOAM_ROOT": "/mine"}
    assert spec.modules == ["openmpi/4.1.5", "gcc"]
    assert spec.setup == ["export SIMKIVO_SOLVERS=~/simkivo-solvers", "source /etc/site.sh",
                          "echo hi"]
    script = c.adapter.render(spec, "/w")
    assert "export SIMKIVO_MPIRUN_FLAGS=''" in script
    assert script.index("module load gcc") < script.index("export SIMKIVO_SOLVERS")


def test_diagnose_reports_each_item():
    t = FakeTransport([
        ("hostname", ok("login1\nx86_64\n/home/u\n")),
        # before "command -v": the OpenFOAM check also uses command -v
        ("WM_PROJECT_VERSION", ok("__simkivo_check__\nv2606\n/a\n/b\n/c\n/d\n")),
        ("command -v", ok("")),
        ("sinfo", ok("hpc*|up|16|120|idle\n")),
        ("mktemp", ok("/dev/sda1 1T 200G 800G 20% /scratch\n")),
        ("ls \"$SIMKIVO_SOLVERS\"/openfoam", ok("__simkivo_check__\n")),
        ("mpirun --version", ok("site banner\n__simkivo_check__\nmpirun (Open MPI) 5.0.3\n")),
        ("OPENCOURANT_HOME", CommandResult(2, "__simkivo_check__\n", "No such file")),
    ])
    c = Cluster("site", cfg(defaults={"queue": "hpc"}), transport=t)
    items = {i.name: i for i in asyncio.run(diagnose(c))}
    assert items["ssh"].status == "ok" and "x86_64" in items["ssh"].detail
    assert items["queue"].status == "ok" and "hpc* 16x120cpu" in items["queue"].detail
    assert items["workdir"].detail.endswith("800G free")
    assert items["openfoam"].detail == "v2606"
    assert items["mpi"].status == "warn" and "5.0.3" in items["mpi"].detail
    assert items["opencourant"].status == "warn"
    assert "provider" not in items  # on-prem


def test_diagnose_stops_after_ssh_failure_and_flags_missing_queue():
    from simkivo_scheduler.transport import TransportError

    class Down(FakeTransport):
        async def run(self, cmd, check=True):
            raise TransportError("ssh u@h:22 failed: timeout")

    items = asyncio.run(diagnose(Cluster("x", cfg(), transport=Down())))
    assert [(i.name, i.status) for i in items] == [("ssh", "fail")]

    t = FakeTransport([("hostname", ok("h\nx\n/h\n")), ("sinfo", ok("debug*|up|1|8|idle\n"))])
    items = {i.name: i for i in asyncio.run(
        diagnose(Cluster("x", cfg(defaults={"queue": "hpc"}), transport=t)))}
    assert items["queue"].status == "fail" and "'hpc' not in" in items["queue"].detail


def test_cyclecloud_ssh_start_waits_for_the_head_node_and_renews_its_host_key(monkeypatch, tmp_path):
    """Seen in Azure: the cluster is Started minutes before the scheduler node, and the started
    scheduler is a new VM with the same address and a new host key."""
    kh = tmp_path / "known_hosts"
    kh.write_text("198.51.100.7 ssh-ed25519 CCVM\n10.40.1.4 ssh-ed25519 OLDKEY\n")
    c = ClusterConfig.model_validate({
        "scheduler": "slurm", "provider": "cyclecloud",
        "transport": {"type": "ssh", "host": "10.40.1.4", "user": "cycleadmin", "known_hosts": str(kh),
                      "jump_host": "cycleadmin@198.51.100.7:22"},
        "cyclecloud": {"cluster_name": "lab-slurm",
                       "ssh": {"type": "ssh", "host": "198.51.100.7", "user": "cycleadmin"}}})
    p = prov.CycleCloudProvider("lab-slurm", c)
    p.poll_s = 0
    cluster = iter(["Terminated", "Started", "Started", "Started"])
    head = iter(["Booting", "Started"])
    sent = []

    async def remote(cmd):
        sent.append(cmd)
        if "FROM Cloud.Cluster" in cmd:
            return json.dumps([{"State": next(cluster), "TargetState": "Started"}])
        if "FROM Cloud.Node" in cmd:
            return json.dumps([{"Name": "scheduler", "State": next(head)}])
        if "ssh-keyscan" in cmd:
            return "10.40.1.4 ssh-ed25519 NEWKEY\n"
        return ""
    monkeypatch.setattr(p, "_remote", remote)
    asyncio.run(p.ensure_ready())
    assert any("start_cluster lab-slurm" in s for s in sent)
    assert sum("FROM Cloud.Node" in s for s in sent) == 2  # waited for the scheduler node
    assert kh.read_text() == "198.51.100.7 ssh-ed25519 CCVM\n10.40.1.4 ssh-ed25519 NEWKEY\n"
    assert oct(kh.stat().st_mode & 0o777) == "0o600"
