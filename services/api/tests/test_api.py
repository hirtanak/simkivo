import base64

import numpy as np
from conftest import FIXTURES, wait_state
from simkivo_scheduler import JobState


def test_products_and_clusters(make_client):
    client, _ = make_client(None)
    with client:
        names = {p["name"]: p for p in client.get("/api/products").json()}
        assert {"crashbox", "ahmed"} <= set(names)
        assert "thickness" in names["crashbox"]["params_schema"]["properties"]
        assert client.get("/api/clusters").json()[0]["name"] == "dev"


def test_validation_errors_are_422(make_client):
    client, _ = make_client(None)
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev",
                                           "params": {"thickness": -1}})
        assert r.status_code == 422
        assert client.post("/api/runs", json={"product": "x", "cluster": "dev"}).status_code == 422


def test_crashbox_run_end_to_end(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "ntasks": 2,
                                           "params": {"thickness": 1.8}, "label": "t1.8"})
        assert r.status_code == 201
        run = wait_state(client, r.json()["id"], {"COMPLETED", "FAILED", "ERROR"})
        assert run["state"] == "COMPLETED", run["error"]
        spec, files = fake.submitted[0]
        assert "CRASHBOX_0000.rad" in files and spec.resources.ntasks_per_node == 2
        assert spec.resources.walltime == "02:00:00"  # product default, not the cluster's 30 min
        assert run["kpis"]["normal_termination"] is True
        assert run["created_at"].endswith("+00:00")  # explicit UTC for the browser
        assert run["kpis"]["absorbed_energy_J"] > 2000

        s = client.get(f"/api/runs/{run['id']}/series").json()
        assert len(s["force_kN"]) == len(s["displacement_mm"]) > 10

        m = client.get(f"/api/runs/{run['id']}/mesh").json()
        assert len(m["frames"]) == 2 and "Plastic strain" in m["fields"]
        idx = np.frombuffer(base64.b64decode(m["indices"]), "<u4")
        pos = np.frombuffer(base64.b64decode(m["frames"][0]["positions"]), "<f4")
        assert idx.max() < len(pos) // 3 and len(idx) % 3 == 0
        # rigid walls (PART 2, +-100 mm planes) are not part of the tube mesh
        xyz = pos.reshape(-1, 3)[np.unique(idx)]
        assert np.abs(xyz[:, 0]).max() < 40

        assert client.get(f"/api/runs/{run['id']}/log").json()["text"]
        assert [x["id"] for x in client.get("/api/runs").json()] == [run["id"]]
        assert client.delete(f"/api/runs/{run['id']}").status_code == 204
        assert client.get(f"/api/runs/{run['id']}").status_code == 404


def test_cancelled_job_skips_fetch(make_client):
    client, _ = make_client(None, final=JobState.CANCELLED)
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"})
        run = wait_state(client, r.json()["id"], {"CANCELLED", "ERROR"})
        assert run["state"] == "CANCELLED"
        assert client.get(f"/api/runs/{run['id']}/mesh").status_code == 404


def test_missing_results_end_in_error_not_crash(make_client, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    client, _ = make_client(empty)
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"})
        run = wait_state(client, r.json()["id"], {"COMPLETED", "FAILED", "ERROR"})
        # no engine output -> treated as failed, with a reason
        assert run["state"] == "FAILED" and run["error"]



def test_job_usage_and_cost(tmp_path):
    from simkivo_api.runner import job_usage

    (tmp_path / "job-7.out").write_text(
        "[simkivo] start 2026-12-02T23:30:28+00:00 on n1 nprocs=8\n...\n"
        "[simkivo] end 2026-12-03T01:00:28+00:00\n")
    assert job_usage(tmp_path, 8, 0.05) == {"wall_s": 5400.0, "core_hours": 12.0,
                                            "price_per_core_hour": 0.05, "cost_usd": 0.6}
    assert job_usage(tmp_path, 8, None) == {"wall_s": 5400.0, "core_hours": 12.0}
    (tmp_path / "job-7.out").write_text("[simkivo] start 2026-12-02T23:30:28+00:00\n")  # killed
    assert job_usage(tmp_path, 8, 0.05) is None


def test_cluster_state_on_prem(make_client):
    c, _ = make_client(None)
    with c:
        assert c.get("/api/clusters/dev/state").json() == {"state": "READY"}
        assert c.get("/api/clusters/nope/check").status_code == 404


def test_cluster_state_error_hides_provider_details(make_client):
    from simkivo_scheduler.providers import ProviderError

    class Broken:
        async def detail(self):
            raise ProviderError("pcluster failed: https://internal.example/endpoint account 123456789012")

    c, fake = make_client(None)
    fake.provider = Broken()
    with c:
        body = c.get("/api/clusters/dev/state").json()
    assert body["state"] == "UNKNOWN"
    assert "internal.example" not in body["error"] and "123456789012" not in body["error"]
    assert "simkivo cluster-status dev" in body["error"]


def test_engine_log_late_over_nfs_is_fetched_again(make_client, tmp_path):
    """The scheduler reports the job done before a compute node's last file is visible to it."""
    import shutil
    late = tmp_path / "late"
    shutil.copytree(FIXTURES / "crashbox", late)
    engine = next(late.glob("*_0001.out"))
    full = engine.read_text()
    engine.unlink()
    client, fake = make_client(late)
    orig = fake.transport.get
    calls = []

    async def get(remote, local):
        calls.append(remote)
        if len(calls) == 2:  # it has arrived by the second look
            engine.write_text(full)
        await orig(remote, local)
    fake.transport.get = get
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev",
                                           "params": {"thickness": 1.8}})
        run = wait_state(client, r.json()["id"], {"COMPLETED", "FAILED", "ERROR"})
        assert run["state"] == "COMPLETED", run["error"]
        assert len(calls) == 2 and run["kpis"]["normal_termination"] is True


def test_ranks_must_split_evenly_over_the_nodes(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        client.app.state.config.clusters["dev"].max_tasks_per_node = 4
        body = {"product": "crashbox", "cluster": "dev", "params": {"thickness": 1.8}}
        r = client.post("/api/runs", json={**body, "ntasks": 7})
        assert r.status_code == 422 and "use for example 4 or 8" in r.json()["detail"]
        r = client.post("/api/runs", json={**body, "ntasks": 8})
        assert r.status_code == 201
        wait_state(client, r.json()["id"], {"COMPLETED", "FAILED", "ERROR"})
        res = fake.submitted[0][0].resources
        assert (res.nodes, res.ntasks_per_node) == (2, 4)


def test_ranks_beyond_the_cluster_are_refused(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        cfg = client.app.state.config.clusters["dev"]
        cfg.max_tasks_per_node, cfg.max_nodes = 4, 2
        body = {"product": "crashbox", "cluster": "dev", "params": {"thickness": 1.8}}
        r = client.post("/api/runs", json={**body, "ntasks": 16})
        assert r.status_code == 422 and "use at most 8 ranks" in r.json()["detail"]
        assert not fake.submitted


def test_a_job_the_scheduler_can_never_start_is_cancelled(make_client):
    client, fake = make_client(None, final=JobState.PENDING, reason="unsatisfiable")
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "ntasks": 16,
                                           "params": {"thickness": 1.8}})
        run = wait_state(client, r.json()["id"], {"COMPLETED", "FAILED", "ERROR"})
        assert run["state"] == "FAILED" and "can never start: 16 ranks" in run["error"]
        assert fake.cancelled == ["42"]


def test_a_product_needs_its_solver_on_the_cluster(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        client.app.state.config.clusters["dev"].solvers = ["opencourant"]
        r = client.post("/api/runs", json={"product": "ahmed", "cluster": "dev"})
        assert r.status_code == 422 and "has no openfoam (installed: opencourant)" in r.json()["detail"]
        assert client.get("/api/clusters").json()[0]["solvers"] == ["opencourant"]
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev",
                                           "params": {"thickness": 1.8}})
        assert r.status_code == 201


def test_events_of_a_shared_study_reach_its_readers():
    import asyncio

    from simkivo_api.events import Broker

    async def main():
        b = Broker()
        b.readers = lambda sid: {"alice", "bob"} if sid == "s1" else {"carol"}
        got = {u: [] for u in ("bob", "dave")}

        async def listen(u):
            async for chunk in b.stream(owner=u, heartbeat=5):
                if chunk.startswith("data:"):
                    got[u].append(chunk)
        tasks = [asyncio.create_task(listen(u)) for u in got]
        await asyncio.sleep(0.01)
        b.publish({"type": "run", "run": {"id": "r1", "owner_id": "alice", "study_id": "s1"}})
        b.publish({"type": "run", "run": {"id": "r2", "owner_id": "alice", "study_id": "s2"}})
        b.publish({"type": "run", "run": {"id": "r3", "owner_id": "alice", "study_id": None}})
        await asyncio.sleep(0.01)
        for t in tasks:
            t.cancel()
        return got
    got = asyncio.run(main())
    assert len(got["bob"]) == 1 and '"r1"' in got["bob"][0]
    assert got["dave"] == []
