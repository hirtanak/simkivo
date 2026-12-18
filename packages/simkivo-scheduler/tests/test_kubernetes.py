import asyncio
import json

import pytest
from pydantic import ValidationError
from simkivo_scheduler import Cluster, ClusterConfig, JobSpec, JobState, Resources
from simkivo_scheduler.adapters.kubernetes import expand_indexes, memory_mb, memory_quantity
from simkivo_scheduler.check import diagnose
from simkivo_scheduler.config import KubeAccess, LocalTransportConfig
from simkivo_scheduler.discover import probe
from simkivo_scheduler.transport import CommandResult
from test_adapters import FakeTransport, ok

CONFIG = {
    "scheduler": "kubernetes", "transport": {"type": "local"},
    "workdir_root": "/shared/jobs", "solvers_root": "/shared/solvers", "max_tasks_per_node": 8,
    "kubernetes": {"kubeconfig": "~/.kube/sim.yaml", "namespace": "sim", "image": "registry.example.com/solver:1",
                   "pvc": "shared", "mount_path": "/shared", "run_as_user": 1000, "run_as_group": 1000,
                   "cpus_per_rank": 1.9, "node_selector": {"pool": "hpc"}},
}
K = "kubectl --request-timeout=30s --kubeconfig ~/.kube/sim.yaml"


def cluster(transport, **more) -> Cluster:
    return Cluster("k", ClusterConfig.model_validate(CONFIG | more), transport=transport)


def submit(spec: JobSpec) -> tuple[dict, FakeTransport]:
    t = FakeTransport([("pwd", ok("/shared/jobs/j1\n")), ("create -f", ok("job.batch/crash-box-abc123\n"))])
    job = asyncio.run(cluster(t).submit(spec))
    assert job.job_id == "crash-box-abc123"
    return json.loads(t.files["/shared/jobs/j1/job.json"]), t


def test_job_manifest():
    m, t = submit(JobSpec(name="Crash_Box #1", commands=["true"], env={"A": "it's"}, resources=Resources(
        ntasks_per_node=8, walltime="01:30:00", memory="8gb")))
    assert any(c.startswith("cd /shared/jobs/j1 && " + K + " -n sim create -f job.json") for c in t.commands)
    assert m["metadata"]["name"].startswith("crash-box-1-")
    job, pod = m["spec"], m["spec"]["template"]["spec"]
    assert job["backoffLimit"] == 0 and "completions" not in job and pod["restartPolicy"] == "Never"
    assert pod["activeDeadlineSeconds"] == 5400 and "activeDeadlineSeconds" not in job
    c = pod["containers"][0]
    assert c["resources"] == {"requests": {"cpu": "15200m", "memory": "8Gi"}, "limits": {"cpu": "15200m", "memory": "8Gi"}}
    assert c["command"] == ["/bin/bash", "/shared/jobs/j1/job.sh"]
    assert pod["volumes"][0]["persistentVolumeClaim"] == {"claimName": "shared"}
    assert pod["nodeSelector"] == {"pool": "hpc"}
    # an unprivileged pod without access to the API
    assert pod["securityContext"]["runAsUser"] == 1000 and pod["securityContext"]["runAsNonRoot"]
    assert c["securityContext"] == {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    assert pod["automountServiceAccountToken"] is False
    script = t.files["/shared/jobs/j1/job.sh"]
    assert "cd /shared/jobs/j1 || exit 1" in script and "export A='it'\"'\"'s'" in script
    assert "export SIMKIVO_NPROCS=8" in script and "export SIMKIVO_SOLVERS=/shared/solvers" in script


def test_job_array():
    m, t = submit(JobSpec(name="doe", commands=["true"], array_size=5, array_max_parallel=2))
    job = m["spec"]
    assert (job["completionMode"], job["completions"], job["parallelism"]) == ("Indexed", 5, 2)
    assert job["backoffLimitPerIndex"] == 0 and job["maxFailedIndexes"] == 5 and "backoffLimit" not in job
    assert 'cd /shared/jobs/j1/"d${JOB_COMPLETION_INDEX}" || exit 1' in t.files["/shared/jobs/j1/job.sh"]


def test_one_node_only():
    with pytest.raises(ValueError, match="one node"):
        submit(JobSpec(name="x", commands=[], resources=Resources(nodes=2, ntasks_per_node=8)))


def test_config_rules():
    assert ClusterConfig.model_validate(CONFIG).max_nodes == 1
    for bad, why in [({"kubernetes": None}, "needs the kubernetes"), ({"workdir_root": "~/jobs"}, "workdir_root must be"),
                     ({"solvers_root": "/shared2/s"}, "solvers_root must be"), ({"max_nodes": 2}, "one node")]:
        with pytest.raises(ValidationError, match=why):
            ClusterConfig.model_validate(CONFIG | bad)
    with pytest.raises(ValidationError):  # never root
        ClusterConfig.model_validate(CONFIG | {"kubernetes": CONFIG["kubernetes"] | {"run_as_user": 0}})


def pod(phase="Pending", index=None, created="2026-01-01T00:00:00Z", **status) -> dict:
    meta = {"name": "p", "creationTimestamp": created}
    if index is not None:
        meta["annotations"] = {"batch.kubernetes.io/job-completion-index": str(index)}
    return {"metadata": meta, "spec": {"nodeName": "n1"} if phase != "Pending" else {},
            "status": {"phase": phase, **status}}


def ended(reason, code):
    return {"containerStatuses": [{"state": {"terminated": {"reason": reason, "exitCode": code}}}]}


SCHEDULED = [{"type": "PodScheduled", "status": "True"}]


def job(cpu="15200m", **status) -> dict:
    return {"metadata": {"annotations": {"simkivo/workdir": "/shared/jobs/j1"}}, "status": status,
            "spec": {"template": {"spec": {"containers": [{"resources": {"requests": {"cpu": cpu}}}]}}}}


def status(job_, pods, job_id="j", nodes=None):
    body = (json.dumps(job_) if job_ else "") + "\n__pods__\n" + json.dumps({"items": pods})
    rules = [("get job", ok(body))]
    rules += [("get nodes", ok(json.dumps({"items": [{"status": {"allocatable": {"cpu": c}}} for c in nodes]})))] if nodes else []
    return asyncio.run(cluster(FakeTransport(rules)).status(job_id))


@pytest.mark.parametrize(("pod_", "state", "reason"), [
    (pod(), JobState.PENDING, None),
    (pod(conditions=SCHEDULED, containerStatuses=[{"state": {"waiting": {"reason": "ContainerCreating"}}}]),
     JobState.CONFIGURING, None),
    (pod("Running"), JobState.RUNNING, None),
    (pod("Succeeded", **ended("Completed", 0)), JobState.COMPLETED, None),
    (pod("Failed", **ended("Error", 3)), JobState.FAILED, None),
    (pod("Failed", **ended("OOMKilled", 137)), JobState.FAILED, "memory"),
    (pod("Failed", reason="DeadlineExceeded"), JobState.FAILED, "walltime"),
    (pod("Failed", conditions=[{"type": "DisruptionTarget", "status": "True", "reason": "DeletionByTaintManager"}]),
     JobState.FAILED, "node_fail"),
    (pod("Failed", conditions=[{"type": "DisruptionTarget", "status": "True", "reason": "PreemptionByScheduler"}]),
     JobState.FAILED, "preempted"),
])
def test_pod_states(pod_, state, reason):
    st = status(job(), [pod_])
    assert (st.state, st.reason) == (state, reason)


def test_waiting_says_why():
    closed = pod(conditions=[{"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                              "message": "0/2 nodes are available: 2 node(s) were unschedulable. preemption: 0/2 nodes are available."}])
    st = status(job(), [closed], nodes=["16"])
    assert st.state == JobState.PENDING and st.reason is None and st.detail.endswith("2 node(s) were unschedulable.")
    assert status(job("30"), [closed], nodes=["16", "16"]).reason == "unsatisfiable"
    assert status(job("30"), [closed]).reason is None  # the account may not list nodes
    st = status(job(), [pod(conditions=SCHEDULED, containerStatuses=[
        {"state": {"waiting": {"reason": "ImagePullBackOff", "message": "not found"}}}])])
    assert st.state == JobState.CONFIGURING and st.detail == "ImagePullBackOff: not found"


def test_job_without_pod():
    cond = lambda t, r=None: [{"type": t, "status": "True", "reason": r}]
    assert status(job(), []).state == JobState.PENDING
    assert status(job(conditions=cond("Complete")), []).state == JobState.COMPLETED
    st = status(job(conditions=cond("Failed", "BackoffLimitExceeded")), [])
    assert (st.state, st.reason) == (JobState.FAILED, "node_fail")
    assert status(None, []).state == JobState.CANCELLED


def test_api_down_is_not_the_end_of_a_job():
    t = FakeTransport([("get job", CommandResult(1, "", "connection refused"))])
    assert asyncio.run(cluster(t).status("j")).state == JobState.UNKNOWN


def test_array_elements():
    pods = [pod("Running", 1), pod("Failed", 2, **ended("Error", 1))]
    arr = job(completedIndexes="0,3-4")
    assert [status(arr, pods, f"j:{i}").state.value for i in range(6)] == [
        "COMPLETED", "RUNNING", "FAILED", "COMPLETED", "COMPLETED", "PENDING"]
    assert expand_indexes("0,3-5") == {0, 3, 4, 5} and expand_indexes("") == set()


def test_cancel():
    t = FakeTransport([("get job", ok(json.dumps(job()) + "\n__pods__\n" + json.dumps({"items": [pod("Running", 2)]})))])
    c = cluster(t)

    async def go():
        await c.cancel("j")
        await c.cancel("k:2")
        return await c.status("j"), await c.status("k:2"), await c.status("k:1")
    states = [s.state for s in asyncio.run(go())]
    assert states == [JobState.CANCELLED, JobState.CANCELLED, JobState.PENDING]
    assert any("delete job j " in c for c in t.commands)
    assert not any("delete job k" in c for c in t.commands)  # the other elements go on
    assert "touch /shared/jobs/j1/d2/.simkivo-cancelled" in t.commands
    assert any("delete pod -l" in c and "job-completion-index=2" in c for c in t.commands)


def test_quantities():
    assert [memory_quantity(m) for m in ("8gb", "8G", "500M", "16Gi")] == ["8Gi", "8Gi", "500Mi", "16Gi"]
    assert memory_mb("8Gi") == 8192 and memory_mb("1048576Ki") == 1024
    with pytest.raises(ValueError, match="memory"):
        memory_quantity("lots")


# --- discovery ------------------------------------------------------------------------------

VIEW = {"current-context": "lab", "contexts": [{"name": "lab", "context": {"cluster": "c", "namespace": "sim"}}],
        "clusters": [{"name": "c", "cluster": {"server": "https://k:6443"}}]}


def node(cpu, ready="True", **spec):
    return {"spec": spec, "status": {"conditions": [{"type": "Ready", "status": ready}],
                                     "allocatable": {"cpu": cpu, "memory": "62914560Ki"}, "nodeInfo": {"architecture": "amd64"}}}


def kube_rules(view=VIEW, nodes=None, can="yes", modes=("ReadWriteMany",)):
    return [("echo has:", ok("__simkivo_discover__\nlogin1\nx86_64\nRocky Linux 9\nhas:sbatch\nhas:sinfo\nhas:kubectl\n")),
            ("config view", ok(json.dumps(view))),
            ("version -o json", ok(json.dumps({"serverVersion": {"gitVersion": "v1.37.4"}}))),
            ("auth can-i delete pods", ok(can + "\n")), ("auth can-i", ok("yes\n")),
            ("get pvc", ok(json.dumps({"items": [{"metadata": {"name": "shared"}, "status": {"phase": "Bound"},
                                                  "spec": {"accessModes": list(modes)}}]}))),
            ("get nodes", ok(json.dumps({"items": [node("16")] if nodes is None else list(nodes)}))), ("id -u", ok("1000\n1000\n")),
            ("df -h", ok("nfs 100G 1G 99G 1% /shared"))]


def find(rules, access=None):
    return asyncio.run(probe(LocalTransportConfig(), "kubernetes", transport=FakeTransport(rules), access=access))


def test_discover():
    closed = node("8", unschedulable=True)
    control = node("2", taints=[{"key": "cp", "effect": "NoSchedule"}])
    d = find(kube_rules(nodes=[node("16"), closed, control, node("4", ready="Unknown")]))["discovery"]
    assert d["schedulers"] == ["slurm", "kubernetes"] and d["version"] == "Kubernetes v1.37.4" and not d["warnings"]
    k = d["kubernetes"]
    assert (k["context"], k["namespace"], k["claims"], k["nodes"], k["cpus_per_node"]) == ("lab", "sim", ["shared"], 1, 16)
    assert (k["memory_mb"], k["arch"], k["uid"]) == (61440, "amd64", 1000)


def test_discover_problems():
    d = find(kube_rules(nodes=[], can="no", modes=["ReadWriteOnce"]))["discovery"]
    assert len(d["warnings"]) == 3 and d["kubernetes"]["denied"] == ["delete pods"]
    insecure = VIEW | {"clusters": [{"name": "c", "cluster": {"insecure-skip-tls-verify": True}}]}
    assert "certificate" in find(kube_rules(view=insecure))["error"]
    assert "no context 'x'" in find(kube_rules(), KubeAccess(context="x"))["error"]
    r = find(kube_rules(view={"contexts": None}))
    assert "no current context" in r["error"] and r["schedulers"] == ["slurm", "kubernetes"]


def test_diagnose():
    items = {i.name: i for i in asyncio.run(diagnose(cluster(FakeTransport(kube_rules()))))}
    assert {n: i.status for n, i in items.items()} == {
        "ssh": "ok", "scheduler": "ok", "nodes": "ok", "shared volume": "ok", "workdir": "ok",
        "solver wrappers": "ok", "image": "skip"}
    items = {i.name: i.status for i in asyncio.run(diagnose(cluster(FakeTransport(kube_rules(nodes=[], modes=[])))))}
    assert items["nodes"] == "warn" and items["shared volume"] == "fail"
