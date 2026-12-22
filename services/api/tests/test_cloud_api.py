import time
from typing import ClassVar

import pytest
from simkivo_cloud import Check, CloudProvisioner, Plan, PlanItem

LOCAL = {"scheduler": "slurm", "provider": "onprem", "transport": {"type": "local"}}


class FakeProvisioner(CloudProvisioner):
    kind, title = "fake", "Fake cloud"
    fail_cluster = False
    warmed: ClassVar[list] = []

    async def warm(self, region):
        FakeProvisioner.warmed.append(region)

    def schema(self, what):
        return {"type": "object", "properties": {"size": {"type": "string"}}}

    async def preflight(self, spec, name=None):
        return [Check("login", True, "ok"), Check("quota", spec.get("size") != "huge", "x")]

    async def plan(self, what, spec, server=None, name=None):
        return Plan(what, f"{what} plan", items=[PlanItem("vm", "small", 2, 0.5)])

    async def create_server(self, name, spec, progress):
        await progress("deploy", "running", "")
        await progress("deploy", "done", "ip 192.0.2.10")
        return {"name": name, "region": "test", "resource_group": f"rg-{name}"}

    async def create_cluster(self, server, name, spec, progress):
        await progress("start", "running", "")
        if self.fail_cluster:
            raise RuntimeError("boom with secret-ish detail")
        await progress("start", "done", "")
        return {"config": LOCAL, "cloud": {"kind": self.kind, "server": server["name"],
                                           "cluster_name": name}}

    async def delete_cluster(self, server, cloud, progress):
        await progress("delete", "done", "")

    async def delete_server(self, server, progress):
        await progress("group", "done", "deleted")

    async def stop_server(self, server, progress):
        await progress("stop", "done", "deallocated")


DEPLOYED: list = []
FAIL_DEPLOY: list = []


@pytest.fixture(autouse=True)
def fake_deploy(monkeypatch):
    """Solver deployment is the scheduler package's (tested there); here only that it is called."""
    async def deploy(cluster, source, opencourant=False, log=print, calculix=False, su2=False):
        if FAIL_DEPLOY:
            raise FileNotFoundError("solvers/openfoam not found")
        DEPLOYED.append((source.name, opencourant))
    DEPLOYED.clear()
    FAIL_DEPLOY.clear()
    monkeypatch.setattr("simkivo_api.cloud.deploy_solvers", deploy)


def wait_op(client, op_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        op = client.get(f"/api/operations/{op_id}").json()
        if op["state"] != "running":
            return op
        time.sleep(0.05)
    raise AssertionError("operation did not finish")


def loader(kind, workdir):
    if kind != "fake":
        from simkivo_cloud import CloudError
        raise CloudError(f"cloud provisioner {kind!r} is not installed")
    return FakeProvisioner(workdir)


def test_server_and_cluster_lifecycle(make_client, monkeypatch):
    monkeypatch.setattr("simkivo_api.cloud.CloudService.kinds", staticmethod(lambda: ["fake"]))
    client, _ = make_client(None, cloud_loader=loader, admin=True)
    with client:
        info = client.get("/api/cloud").json()
        assert info["provisioners"][0]["kind"] == "fake" and info["servers"] == []
        assert FakeProvisioner.warmed == ["japaneast"]  # slow lookups start when the page opens
        checks = client.post("/api/cloud/preflight", json={"kind": "fake", "spec": {"size": "huge"}}).json()
        assert [c["ok"] for c in checks] == [True, False]
        plan = client.post("/api/cloud/plan", json={"kind": "fake", "what": "server"}).json()
        assert plan["hourly_usd"] == 1.0
        assert client.post("/api/cloud/plan", json={"kind": "nope"}).status_code == 422

        op = client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab", "spec": {}}).json()
        op = wait_op(client, op["id"])
        assert op["state"] == "succeeded" and op["steps"][0]["detail"] == "ip 192.0.2.10"
        assert client.get("/api/cloud").json()["servers"][0]["state"] == "ready"
        dup = client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab", "spec": {}})
        assert dup.status_code == 422

        op = client.post("/api/cloud/servers/lab/clusters", json={"name": "lab-slurm", "spec": {}}).json()
        op = wait_op(client, op["id"])
        # the solvers are deployed as the last step, once the cluster is registered
        assert op["state"] == "succeeded" and op["steps"][-1]["step"] == "solvers"
        assert DEPLOYED == [("solvers", True)]
        cfg = client.get("/api/clusters/lab-slurm/config").json()
        assert cfg["source"] == "db" and cfg["cloud"]["server"] == "lab"
        # the server cannot go while it has clusters
        r = client.delete("/api/cloud/servers/lab")
        assert r.status_code == 422 and "lab-slurm" in r.json()["detail"]
        # on-premises clusters have no power actions
        assert client.post("/api/clusters/lab-slurm/stop").status_code == 422

        op = client.delete("/api/cloud/clusters/lab-slurm").json()
        assert wait_op(client, op["id"])["state"] == "succeeded"
        assert "lab-slurm" not in [c["name"] for c in client.get("/api/clusters").json()]
        assert client.delete("/api/cloud/clusters/dev").status_code == 422  # not a cloud cluster
        op = client.delete("/api/cloud/servers/lab").json()
        assert wait_op(client, op["id"])["state"] == "succeeded"
        assert client.get("/api/cloud").json()["servers"] == []
        assert [o["action"] for o in client.get("/api/operations").json()][:2] == [
            "delete_server", "delete_cluster"]


def test_failed_operation_keeps_details_in_the_log(make_client, monkeypatch):
    FakeProvisioner.fail_cluster = True
    try:
        client, _ = make_client(None, cloud_loader=loader, admin=True)
        with client:
            op = client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab", "spec": {}}).json()
            wait_op(client, op["id"])
            op = client.post("/api/cloud/servers/lab/clusters", json={"name": "c2", "spec": {}}).json()
            op = wait_op(client, op["id"])
            assert op["state"] == "failed" and op["error"] == "RuntimeError: see the API log"
            assert op["steps"][-1]["state"] == "running"  # where it stopped
            assert "c2" not in client.app.state.config.clusters
    finally:
        FakeProvisioner.fail_cluster = False


def test_restart_marks_running_operations_interrupted(make_client):
    client, _ = make_client(None, cloud_loader=loader, admin=True)
    with client:
        from simkivo_api.cloud import Operation
        with client.app.state.db.session() as s:
            s.add(Operation(id="op1", owner_id="tester", action="create_server", target="x",
                            state="running", steps=[]))
            s.commit()
    client2, _ = make_client(None, cloud_loader=loader, admin=True)
    with client2:
        op = client2.get("/api/operations/op1").json()
        assert op["state"] == "interrupted" and "restarted" in op["error"]


def test_stopping_a_server_stops_its_clusters_first(make_client):
    client, _ = make_client(None, cloud_loader=loader, admin=True)
    with client:
        op = client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab", "spec": {}}).json()
        wait_op(client, op["id"])
        op = client.post("/api/cloud/servers/lab/clusters", json={"name": "c1", "spec": {}}).json()
        wait_op(client, op["id"])
        op = wait_op(client, client.post("/api/cloud/servers/lab/stop").json()["id"])
        assert op["state"] == "succeeded"
        assert [s["step"] for s in op["steps"]] == ["stop c1", "stop"]
        assert client.post("/api/cloud/servers/nope/stop").status_code == 404


def test_deploy_solvers_operation(make_client):
    client, _ = make_client(None, cloud_loader=loader, admin=True)
    with client:
        op = client.post("/api/clusters/dev/deploy-solvers", json={"opencourant": False}).json()
        op = wait_op(client, op["id"])
        assert op["state"] == "succeeded" and op["action"] == "deploy_solvers"
        assert [s["step"] for s in op["steps"]] == ["solvers"]  # on-premises: no start step
        assert DEPLOYED == [("solvers", False)]
        assert client.post("/api/clusters/nope/deploy-solvers").status_code == 404

        # a failed automatic deployment leaves the new cluster usable and says how to retry
        op = client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab", "spec": {}}).json()
        wait_op(client, op["id"])
        FAIL_DEPLOY.append(True)
        op = client.post("/api/cloud/servers/lab/clusters", json={"name": "broken", "spec": {}}).json()
        op = wait_op(client, op["id"])
        assert op["state"] == "succeeded" and op["steps"][-1]["state"] == "failed"
        assert "Deploy solvers" in op["steps"][-1]["detail"]
        assert "broken" in client.app.state.config.clusters
        op = wait_op(client, client.post("/api/clusters/broken/deploy-solvers").json()["id"])
        assert op["state"] == "failed" and "not found" in op["error"]


def test_node_image_operation_updates_the_server(make_client):
    async def build_image(self, server, progress):
        await progress("capture", "done", "ubuntu22-simkivo 1.1")
        return {"node_image": "/galleries/g/images/ubuntu22-simkivo/versions/1.1"}
    FakeProvisioner.build_image = build_image
    try:
        client, _ = make_client(None, cloud_loader=loader, admin=True)
        with client:
            wait_op(client, client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab",
                                                                    "spec": {}}).json()["id"])
            op = wait_op(client, client.post("/api/cloud/servers/lab/node-image").json()["id"])
            assert op["state"] == "succeeded" and op["action"] == "build_image"
            rec = client.get("/api/cloud").json()["servers"][0]["record"]
            assert rec["node_image"].endswith("/versions/1.1") and rec["resource_group"] == "rg-lab"
    finally:
        del FakeProvisioner.build_image


def test_a_waiting_cloud_run_says_which_nodes_fail(make_client, monkeypatch):
    from conftest import FIXTURES, wait_state
    from simkivo_scheduler import JobState, JobStatus

    async def node_problems(self, server, cloud):
        return ["lab-htc-1: cluster-init stage 'configure' for project 'simkivo' failed"]
    FakeProvisioner.node_problems = node_problems
    try:
        client, fake = make_client(FIXTURES / "crashbox", cloud_loader=loader, admin=True)
        with client:
            runner = client.app.state.runner
            runner.node_watch_after, runner.node_watch_every = 0.0, 0.05
            seen, notices = [], []

            async def slow_wait(job_id, poll=5.0, timeout=None, on_change=None, **_):
                on_change(JobStatus(job_id=job_id, state=JobState.PENDING))
                for _ in range(100):  # stays pending until the notice shows
                    await __import__("asyncio").sleep(0.05)
                    run = runner.db.get(seen[0]) if seen else None
                    if run and run.notice:
                        notices.append(run.notice)
                        break
                return JobStatus(job_id=job_id, state=JobState.COMPLETED, raw_state="COMPLETED")
            fake.wait = slow_wait
            wait_op(client, client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab",
                                                                    "spec": {}}).json()["id"])
            wait_op(client, client.post("/api/cloud/servers/lab/clusters",
                                        json={"name": "c1", "spec": {}}).json()["id"])
            client.app.state.config.clusters["c1"].provider = "cyclecloud"
            r = client.post("/api/runs", json={"product": "crashbox", "cluster": "c1",
                                               "params": {"thickness": 1.8}})
            seen.append(r.json()["id"])
            run = wait_state(client, seen[0], {"COMPLETED", "FAILED", "ERROR"})
            assert notices and notices[0].startswith("Cluster nodes are not coming up: lab-htc-1")
            assert run["state"] == "COMPLETED" and run["notice"] is None  # gone once it ran
    finally:
        del FakeProvisioner.node_problems


def test_server_with_clusters_and_their_plan_before_it_exists(make_client):
    async def cluster_disks(self, server, name):
        return [{"name": "scheduler-X-sched", "diskSizeGB": 64, "diskState": "Unattached",
                 "sku": {"name": "StandardSSD_LRS"}}]
    FakeProvisioner.cluster_disks = cluster_disks
    try:
        client, _ = make_client(None, cloud_loader=loader, admin=True)
        with client:
            plan = client.post("/api/cloud/plan", json={"kind": "fake", "what": "cluster", "spec": {},
                                                        "server_spec": {"region": "japaneast", "name": "lab"}})
            assert plan.status_code == 200 and plan.json()["hourly_usd"] == 1.0
            body = {"kind": "fake", "name": "lab", "spec": {},
                    "clusters": [{"name": "lab-slurm", "spec": {"scheduler": "slurm"}},
                                 {"name": "lab-pbs", "spec": {"scheduler": "pbs"}}]}
            dup = client.post("/api/cloud/servers", json={**body, "clusters": body["clusters"][:1] * 2})
            assert dup.status_code == 422
            op = wait_op(client, client.post("/api/cloud/servers", json=body).json()["id"])
            assert [s["step"] for s in op["steps"]][-2:] == ["cluster lab-slurm", "cluster lab-pbs"]
            for _ in range(100):
                ops = client.get("/api/operations").json()
                creates = [o for o in ops if o["action"] == "create_cluster"]
                if len(creates) == 2 and all(o["state"] != "running" for o in creates):
                    break
                time.sleep(0.05)
            assert {o["target"] for o in creates} == {"lab-slurm", "lab-pbs"}
            assert all(o["state"] == "succeeded" for o in creates)
            disks = client.get("/api/clusters/lab-slurm/disks").json()
            assert disks == [{"name": "scheduler-X-sched", "size_gb": 64, "state": "Unattached",
                              "sku": "StandardSSD_LRS"}]
            assert client.get("/api/clusters/dev/disks").json() == []
    finally:
        del FakeProvisioner.cluster_disks
