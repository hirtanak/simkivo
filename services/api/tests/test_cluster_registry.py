from simkivo_api.main import create_app

SSH = {"scheduler": "slurm", "transport": {"type": "ssh", "host": "10.0.0.5", "user": "hpc",
                                           "key_file": "~/.ssh/id_test"}}


def test_add_update_delete_and_reload(make_client, tmp_path):
    client, _ = make_client(None, admin=True)
    with client:
        r = client.post("/api/clusters", json={"name": "azure-hpc", "config": SSH})
        assert r.status_code == 201, r.text
        clusters = {c["name"]: c for c in client.get("/api/clusters").json()}
        assert clusters["azure-hpc"]["source"] == "db" and clusters["dev"]["source"] == "yaml"
        cfg = client.get("/api/clusters/azure-hpc/config").json()
        assert cfg["config"]["transport"]["host"] == "10.0.0.5" and cfg["cloud"] is None

        # usable right away: a run can target it (validation passes the cluster check)
        assert "azure-hpc" in client.app.state.runner.config.clusters
        changed = {**SSH, "description": "after", "max_tasks_per_node": 4}
        assert client.put("/api/clusters/azure-hpc", json={"name": "azure-hpc", "config": changed}).status_code == 200
        assert client.app.state.config.clusters["azure-hpc"].max_tasks_per_node == 4

    # a restart reads it back from the database
    from conftest import FakeCluster
    from simkivo_api.runner import Runner
    fake = FakeCluster(None)
    app = create_app(tmp_path / "data", str(tmp_path / "clusters.yaml"),
                     runner_factory=lambda db, config, d, b: Runner(db, config, d, b,
                                                                    cluster_factory=lambda n: fake))
    from conftest import LoggedInClient
    with LoggedInClient(app) as c2:
        names = [c["name"] for c in c2.get("/api/clusters").json()]
        assert names == ["dev", "azure-hpc"]
        assert c2.app.state.config.clusters["azure-hpc"].description == "after"
        assert c2.delete("/api/clusters/azure-hpc").status_code == 204
        assert [c["name"] for c in c2.get("/api/clusters").json()] == ["dev"]


def test_rules(make_client):
    client, _ = make_client(None, admin=True)
    with client:
        bad_name = client.post("/api/clusters", json={"name": "Azure_HPC", "config": SSH})
        assert bad_name.status_code == 422
        outside = {**SSH, "transport": {**SSH["transport"], "key_file": "/etc/passwd"}}
        r = client.post("/api/clusters", json={"name": "x1", "config": outside})
        assert r.status_code == 422 and "inside ~/.ssh" in r.json()["detail"]
        assert client.post("/api/clusters", json={"name": "x2", "config": {"scheduler": "lsf"}}).status_code == 422
        # clusters.yaml entries are read-only here
        assert client.delete("/api/clusters/dev").status_code == 422
        assert client.post("/api/clusters", json={"name": "dev", "config": SSH}).status_code == 422
        assert client.get("/api/clusters/nope/config").status_code == 404


def test_busy_cluster_cannot_change(make_client):
    client, _ = make_client(None, admin=True)
    with client:
        client.post("/api/clusters", json={"name": "c1", "config": {"scheduler": "slurm",
                                                                     "transport": {"type": "local"}}})
        from simkivo_api.db import Run
        run = client.app.state.db.add(Run(owner_id="tester", product="crashbox", cluster="c1",
                                          label="x", params={}, options={}, state="RUNNING",
                                          kpis={}, build_info={}))
        r = client.delete("/api/clusters/c1")
        assert r.status_code == 422 and "queued or running" in r.json()["detail"]
        client.app.state.db.update(run.id, state="COMPLETED")
        assert client.delete("/api/clusters/c1").status_code == 204
