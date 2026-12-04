import time
from typing import ClassVar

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
    client, _ = make_client(None, cloud_loader=loader)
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
        assert wait_op(client, op["id"])["state"] == "succeeded"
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
        client, _ = make_client(None, cloud_loader=loader)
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
    client, _ = make_client(None, cloud_loader=loader)
    with client:
        from simkivo_api.cloud import Operation
        with client.app.state.db.session() as s:
            s.add(Operation(id="op1", owner_id="tester", action="create_server", target="x",
                            state="running", steps=[]))
            s.commit()
    client2, _ = make_client(None, cloud_loader=loader)
    with client2:
        op = client2.get("/api/operations/op1").json()
        assert op["state"] == "interrupted" and "restarted" in op["error"]


def test_stopping_a_server_stops_its_clusters_first(make_client):
    client, _ = make_client(None, cloud_loader=loader)
    with client:
        op = client.post("/api/cloud/servers", json={"kind": "fake", "name": "lab", "spec": {}}).json()
        wait_op(client, op["id"])
        op = client.post("/api/cloud/servers/lab/clusters", json={"name": "c1", "spec": {}}).json()
        wait_op(client, op["id"])
        op = wait_op(client, client.post("/api/cloud/servers/lab/stop").json()["id"])
        assert op["state"] == "succeeded"
        assert [s["step"] for s in op["steps"]] == ["stop c1", "stop"]
        assert client.post("/api/cloud/servers/nope/stop").status_code == 404
