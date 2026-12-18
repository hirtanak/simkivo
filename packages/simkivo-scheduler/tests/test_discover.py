import asyncio
import json

import asyncssh
import pytest
from pydantic import ValidationError
from simkivo_scheduler import Cluster, ClusterConfig, JobSpec, Resources
from simkivo_scheduler.check import parse_test_job, run_test_job
from simkivo_scheduler.config import LocalTransportConfig, SSHTransportConfig
from simkivo_scheduler.discover import (
    parse_modules,
    parse_pbs,
    parse_sinfo,
    probe,
    trust_host,
    walltime_seconds,
)
from simkivo_scheduler.transport import CommandResult
from test_adapters import FakeTransport, ok


@pytest.mark.parametrize(("text", "seconds"), [
    ("1-02:00:00", 93600), ("24:00:00", 86400), ("30:00", 1800), ("45", 2700), ("2-12", 216000),
    ("infinite", None), ("", None), (None, None)])
def test_walltime(text, seconds):
    assert walltime_seconds(text) == seconds


def test_sinfo_queues():
    rows = ("compute*|up|2|16|58990|infinite|1:8:2|idle\n"     # hardware threads: 8 cores, not 16
            "big|up|3|64|256000|1-00:00:00|2:32:1|mixed\n"
            "big|up|1|48+|192000+|1-00:00:00|2:24:1|allocated\n"  # the smaller node decides
            "old|down|0|0|0|30:00|0:0:0|n/a\n"
            "flat|up|4|12|7933|2:00:00|12:1:1|idle\n")
    q = {x.name: x for x in parse_sinfo(rows)}
    assert q["compute"].default and q["compute"].cores_per_node == 8 and q["compute"].cpus_per_node == 16
    assert (q["big"].nodes, q["big"].cores_per_node, q["big"].memory_mb) == (4, 48, 192000)
    assert q["big"].max_walltime_s == 86400 and q["compute"].max_walltime_s is None
    assert not q["old"].up and q["old"].nodes == 0 and q["old"].cores_per_node is None
    assert q["flat"].cores_per_node == 12


def _pbs(history="True"):
    queues = {"Queue": {
        "workq": {"queue_type": "Execution", "enabled": "True", "started": "True"},
        "gpu": {"queue_type": "Execution", "enabled": "True", "started": "False",
                "resources_max": {"walltime": "12:00:00"}},
        "route": {"queue_type": "Route", "enabled": "True", "started": "True"}}}
    nodes = {"nodes": {
        "n1[0]": {"state": "free", "resources_available": {"host": "n1", "ncpus": 24, "mem": "64gb"}},
        "n1[1]": {"state": "free", "resources_available": {"host": "n1", "ncpus": 24, "mem": "64gb"}},
        "n2": {"state": "job-busy", "resources_available": {"host": "n2", "ncpus": 64, "mem": "8124256kb"}},
        "n3": {"state": "down,offline", "resources_available": {"host": "n3", "ncpus": 4}},
        "g1": {"state": "free", "queue": "gpu", "resources_available": {"host": "g1", "ncpus": 32}}}}
    server = {"Server": {"pbs": {"default_queue": "workq", "job_history_enable": history}}}
    return json.dumps(queues), json.dumps(nodes), json.dumps(server)


def test_pbs_queues():
    queues, warnings = parse_pbs(*_pbs())
    q = {x.name: x for x in queues}
    # the vnodes of a host count together; down hosts and hosts of other queues do not count
    assert q["workq"].default and (q["workq"].nodes, q["workq"].cores_per_node) == (2, 48)
    assert q["workq"].memory_mb == 7933
    assert (q["gpu"].nodes, q["gpu"].cores_per_node, q["gpu"].up) == (3, 32, False)
    assert q["gpu"].max_walltime_s == 43200 and q["route"].nodes is None
    assert warnings == []
    assert "job_history_enable" in parse_pbs(*_pbs(history="False"))[1][0]


def test_modules():
    text = ("/usr/share/modulefiles:\nmpi/openmpi-x86_64\nopenmpi/4.1.5(default)\ngcc/12\nmpi/\n"
            "OpenFOAM/v2606\nbash: line 1: module: command not found\n")
    assert parse_modules(text) == ["OpenFOAM/v2606", "mpi/openmpi-x86_64", "openmpi/4.1.5"]


def test_probe_reports_the_scheduler_found():
    def rules(has):
        return [("os-release", ok(f"motd\n__simkivo_discover__\nlogin1\nx86_64\nRocky Linux 9\n{has}")),
                ("sinfo --version", ok("__simkivo_discover__\nslurm 24.05.1\n")),
                ("sinfo -h", ok("__simkivo_discover__\ncompute*|up|2|16|58990|infinite|1:8:2|idle\n")),
                ("sacctmgr", ok("__simkivo_discover__\nproj1\nproj1\n"))]

    def run(has, scheduler=None):
        return asyncio.run(probe(LocalTransportConfig(), scheduler, transport=FakeTransport(rules(has))))
    d = run("has:sbatch\nhas:sinfo\nhas:qsub\nhas:pbsnodes\n")["discovery"]  # Slurm's PBS wrappers
    assert (d["scheduler"], d["version"], d["host"], d["accounts"]) == ("slurm", "slurm 24.05.1", "login1", ["proj1"])
    assert d["schedulers"] == ["slurm"]
    assert "has Slurm, not PBS" in run("has:sbatch\nhas:sinfo\n", "pbs")["error"]
    assert "neither Slurm" in run("")["error"]


def test_unknown_host_key_is_confirmed_by_fingerprint(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    other = asyncssh.generate_private_key("ssh-ed25519")
    user = asyncssh.generate_private_key("ssh-ed25519")
    user.write_private_key(tmp_path / "id")
    (tmp_path / "auth").write_bytes(user.export_public_key())
    known = tmp_path / "ssh" / "known_hosts"

    async def go():
        srv = await asyncssh.listen("127.0.0.1", 0, server_host_keys=[key], authorized_client_keys=str(tmp_path / "auth"),
                                    process_factory=lambda p: p.exit(0))
        port = srv.get_port()
        cfg = SSHTransportConfig(host="127.0.0.1", port=port, user="u", key_file=str(tmp_path / "id"),
                                 known_hosts=str(known))
        try:
            r = await probe(cfg)  # no known_hosts file at all
            assert r["status"] == "host_key" and r["host_key"]["fingerprint"] == key.get_fingerprint()
            assert not r["host_key"]["changed"] and not known.exists()
            with pytest.raises(ValueError, match="another key"):
                await trust_host(cfg, other.get_fingerprint())
            known.parent.mkdir()
            known.write_text("# no newline at the end")
            await trust_host(cfg, key.get_fingerprint())
            assert known.read_text().splitlines()[1].startswith(f"[127.0.0.1]:{port} ssh-ed25519 ")
            assert "neither Slurm" in (await probe(cfg))["error"]  # logged in
            with pytest.raises(ValueError, match="already known"):
                await trust_host(cfg, key.get_fingerprint())
            # a different key on record is never replaced
            pub = other.export_public_key().decode()
            known.write_text(f"[127.0.0.1]:{port} {pub}")
            assert (await probe(cfg))["host_key"]["changed"]
            with pytest.raises(ValueError, match="different key"):
                await trust_host(cfg, key.get_fingerprint())
            assert known.read_text() == f"[127.0.0.1]:{port} {pub}"
        finally:
            srv.close()
        r = await probe(cfg)
        assert r["status"] == "error" and "Nothing listens" in r["hint"]
    asyncio.run(go())


def _cluster(scheduler, rules=(), **cfg):
    t = FakeTransport([("pwd", ok("/scratch/w\n")), *rules])
    return Cluster("c", ClusterConfig.model_validate({
        "scheduler": scheduler, "transport": {"type": "local"}, **cfg}), transport=t), t


@pytest.mark.parametrize(("scheduler", "account", "option"), [
    ("slurm", "#SBATCH --account=proj-1", "#SBATCH --qos=long"), ("pbs", "#PBS -A proj-1", "#PBS -l place=excl")])
def test_account_and_options_reach_the_job_script(scheduler, account, option):
    opt = option.split(" ", 1)[1]
    c, _ = _cluster(scheduler, defaults={"queue": "q", "account": "proj-1", "options": [opt]})
    spec = c.with_defaults(JobSpec(name="j", commands=["true"], resources=Resources(nodes=1)))
    script = c.adapter.render(spec, "/w")
    assert account in script.splitlines() and option in script.splitlines()
    # directives count only before the first command
    assert script.index(option) < script.index("set -eo pipefail")


@pytest.mark.parametrize("scheduler", ["slurm", "pbs"])
def test_module_is_defined_before_it_is_used(scheduler):
    c, _ = _cluster(scheduler, modules=["openmpi"])
    script = c.adapter.render(c.with_defaults(JobSpec(name="j", commands=["true"])), "/w")
    assert script.index("/etc/profile.d/modules.sh") < script.index("module load openmpi")
    c, _ = _cluster(scheduler)
    assert "profile.d" not in c.adapter.render(c.with_defaults(JobSpec(name="j", commands=["true"])), "/w")


@pytest.mark.parametrize("bad", [{"options": ["qos=long"]}, {"options": ["--qos=a\nrm -rf x"]}, {"account": "a b"}])
def test_bad_scheduler_options(bad):
    with pytest.raises(ValidationError):
        Resources(**bad)


OUT = "@node n1\n@mpi mpirun (Open MPI) 4.1.1\n@rank n1\n@rank n1\n@rank n2\n@rank n2\n@openfoam v2606\n@opencourant ok\n@end\n"


def test_test_job():
    done = ok("JobId=7 JobState=COMPLETED ExitCode=0:0 NodeList=n[1-2]")
    c, t = _cluster("slurm", [("sbatch", ok("7\n")), ("scontrol", done), ("cat ", ok(OUT))],
                    max_tasks_per_node=8, max_nodes=4)
    items = asyncio.run(run_test_job(c, poll=0))
    assert [i.status for i in items] == ["ok"] * 4
    script = t.files["/scratch/w/job.sh"]
    assert "--nodes=2" in script and "--ntasks-per-node=2" in script
    assert t.commands[-1] == "rm -rf /scratch/w"
    # failed: the reason is shown and the directory kept
    failed = ok("JobId=7 JobState=FAILED ExitCode=1:0")
    c, t = _cluster("slurm", [("sbatch", ok("7\n")), ("scontrol", failed), ("cat ", CommandResult(1, "", ""))])
    items = asyncio.run(run_test_job(c, poll=0))
    assert len(items) == 1 and "no output" in items[0].detail and not any("rm -rf" in x for x in t.commands)
    # never starts: cancelled
    never = ok("JobId=7 JobState=PENDING Reason=PartitionConfig")
    c, t = _cluster("slurm", [("sbatch", ok("7\n")), ("scontrol", never)])
    assert asyncio.run(run_test_job(c, poll=0))[0].status == "fail" and "scancel 7" in t.commands


def test_test_job_mpi_on_one_node_only():
    items = {i.name: i for i in parse_test_job("@mpi x\n@rank n1\n@rank n1\n@rank n1\n@rank n1\n@end", 2, 4)}
    assert items["mpi"].status == "fail" and "1 of 2 nodes" in items["mpi"].detail
    assert items["openfoam"].status == items["opencourant"].status == "warn"
