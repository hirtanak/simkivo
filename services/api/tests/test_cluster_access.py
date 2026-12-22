"""Per-user cluster access: open by default, restricted to members, managers, administrators."""

from conftest import FIXTURES, PASSWORD, LoggedInClient, add_user, wait_state

BOB = "bob"
SSH = {"scheduler": "slurm", "transport": {"type": "ssh", "host": "hpc.example", "user": "u"}}


def clients(make_client, tmp_path):
    """tester is an administrator, bob a member."""
    admin, fake = make_client(FIXTURES / "crashbox", admin=True)
    add_user(tmp_path / "data", BOB, PASSWORD)
    admin.__enter__()
    bob = LoggedInClient(admin.app, BOB, PASSWORD)
    bob.__enter__()
    return admin, bob, fake


def run_body(cluster="dev"):
    return {"product": "crashbox", "cluster": cluster, "params": {}, "label": "t"}


def test_clusters_are_open_until_restricted_then_only_members_see_them(make_client, tmp_path):
    admin, bob, _ = clients(make_client, tmp_path)
    listed = bob.get("/api/clusters").json()
    assert [(c["name"], c["role"], c["restricted"]) for c in listed] == [("dev", "user", False)]
    assert admin.get("/api/clusters").json()[0]["role"] == "admin"
    r = bob.post("/api/runs", json=run_body())
    assert r.status_code == 201, r.text
    old = r.json()["id"]
    wait_state(bob, old, {"COMPLETED", "FAILED", "ERROR"})

    r = admin.put("/api/clusters/dev/access", json={"restricted": True, "members": []})
    assert r.status_code == 200 and r.json() == {"restricted": True, "members": []}
    # bob's earlier run stays his; the cluster is gone for him
    assert bob.get(f"/api/runs/{old}").status_code == 200
    assert bob.get("/api/clusters").json() == []
    r = bob.post("/api/runs", json=run_body())
    assert r.status_code == 422 and "unknown cluster 'dev'" in r.json()["detail"]
    assert bob.get("/api/clusters/dev/state").status_code == 404
    assert bob.get("/api/clusters/dev/check").status_code == 404
    assert bob.get("/api/clusters/dev/access").status_code == 404
    assert bob.post("/api/terminal/tickets", json={"cluster": "dev"}).status_code in (403, 404)
    # retrying his old run needs the cluster too
    assert bob.post(f"/api/runs/{old}/restart", json={"mode": "retry"}).status_code == 422

    # a member of a group may use it, but not manage it
    admin.app.state.auth.set_groups(BOB, {"cfd"})
    admin.put("/api/clusters/dev/access",
              json={"restricted": True, "members": [{"type": "group", "principal": "cfd", "role": "user"}]})
    assert [c["role"] for c in bob.get("/api/clusters").json()] == ["user"]
    assert bob.post("/api/runs", json=run_body()).status_code == 201
    assert bob.get("/api/clusters/dev/access").status_code == 403
    assert bob.get("/api/clusters/dev/config").status_code == 403
    assert bob.post("/api/clusters/dev/start").status_code == 403
    assert bob.post("/api/clusters/dev/deploy-solvers").status_code == 403
    assert bob.put("/api/clusters/dev/access", json={"restricted": False}).status_code == 403


def test_a_manager_manages_the_cluster_but_cannot_add_or_remove_clusters(make_client, tmp_path):
    admin, bob, _ = clients(make_client, tmp_path)
    assert bob.post("/api/clusters", json={"name": "lab", "config": SSH}).status_code == 403
    assert admin.post("/api/clusters", json={"name": "lab", "config": SSH}).status_code == 201
    members = [{"type": "user", "principal": BOB, "role": "manager"}]
    assert admin.put("/api/clusters/lab/access", json={"restricted": True, "members": members}).status_code == 200
    assert [(c["name"], c["role"]) for c in bob.get("/api/clusters").json()] == [("dev", "user"), ("lab", "manager")]
    assert bob.get("/api/clusters/lab/config").status_code == 200
    r = bob.put("/api/clusters/lab", json={"name": "lab", "config": {**SSH, "description": "lab"}})
    assert r.status_code == 200, r.text
    # managers share the cluster, but cannot take themselves off it
    r = bob.put("/api/clusters/lab/access", json={"restricted": True, "members": [
        *members, {"type": "user", "principal": "tester", "role": "user"}]})
    assert r.status_code == 200 and len(r.json()["members"]) == 2
    r = bob.put("/api/clusters/lab/access", json={"restricted": True, "members": []})
    assert r.status_code == 422 and "no longer manage" in r.json()["detail"]
    assert bob.get("/api/clusters/lab/access").json()["members"][0]["principal"] == BOB  # unchanged
    assert bob.delete("/api/clusters/lab").status_code == 403
    # on an open cluster nobody but an administrator manages
    assert bob.put("/api/clusters/dev/access", json={"restricted": True}).status_code == 403

    # removing the cluster removes its rules: a new one of the same name starts open
    assert admin.delete("/api/clusters/lab").status_code == 204
    assert admin.post("/api/clusters", json={"name": "lab", "config": SSH}).status_code == 201
    assert admin.get("/api/clusters/lab/access").json() == {"restricted": False, "members": []}


def test_a_manager_cannot_change_where_commands_run(make_client, tmp_path):
    admin, bob, _ = clients(make_client, tmp_path)
    members = {"restricted": True, "members": [{"type": "user", "principal": BOB, "role": "manager"}]}
    for name, cfg in (("lab", SSH), ("here", {**SSH, "transport": {"type": "local"}})):
        assert admin.post("/api/clusters", json={"name": name, "config": cfg}).status_code == 201
        assert admin.put(f"/api/clusters/{name}/access", json=members).status_code == 200

    def put(client, name, **change):
        cfg = client.get(f"/api/clusters/{name}/config").json()["config"]
        return client.put(f"/api/clusters/{name}", json={"name": name, "config": {**cfg, **change}})

    ssh = SSH["transport"]
    for change in ({"transport": {"type": "local"}},  # commands on the Simkivo server
                   {"transport": {**ssh, "host": "other.example"}}, {"transport": {**ssh, "user": "root"}},
                   {"transport": {**ssh, "strict_host_key": False}},
                   {"provider": "cyclecloud", "cyclecloud": {"cluster_name": "c", "url": "https://evil.example",
                                                             "credentials_env": "SECRET"}},
                   {"provider": "parallelcluster", "parallelcluster": {"cluster_name": "c", "region": "r"}}):
        r = put(bob, "lab", **change)
        assert r.status_code == 403 and "only administrators" in r.json()["detail"], change
    assert admin.app.state.config.clusters["lab"].transport.host == "hpc.example"  # unchanged
    assert put(bob, "lab", setup=["module load x"], max_nodes=2).status_code == 200
    # a cluster on the server itself: its setup lines would run there too
    assert put(bob, "here", setup=["id"]).status_code == 403
    assert put(admin, "here", setup=["id"]).status_code == 200
    assert put(admin, "lab", transport={**ssh, "host": "other.example"}).status_code == 200


def test_cloud_servers_need_an_administrator(make_client, tmp_path):
    _, bob, _ = clients(make_client, tmp_path)
    body = {"kind": "azure-cyclecloud", "name": "s1", "spec": {}}
    assert bob.post("/api/cloud/servers", json=body).status_code == 403
    assert bob.post("/api/cloud/plan", json={**body, "what": "server"}).status_code == 403
    assert bob.post("/api/cloud/servers/s1/stop").status_code == 403
    assert bob.delete("/api/cloud/clusters/dev").status_code == 403


def test_a_study_trial_and_the_chat_see_only_usable_clusters(make_client, tmp_path):
    admin, bob, _ = clients(make_client, tmp_path)
    admin.put("/api/clusters/dev/access", json={"restricted": True, "members": []})
    st = bob.post("/api/studies", json={"name": "Box", "product": "crashbox"}).json()
    body = {"kind": "doe", "spec": {"n": 2, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2}, "cluster": "dev"}
    r = bob.post(f"/api/studies/{st['id']}/trials", json=body)
    assert r.status_code == 422 and "unknown cluster" in r.json()["detail"]
    assert admin.app.state.studies.trials(st["id"]) == []  # nothing was created

    from simkivo_api.chat import Toolbox, system_prompt
    runner = admin.app.state.runner
    tools = Toolbox(runner, BOB).tools
    assert tools["submit_run"].spec.parameters["properties"]["cluster"]["enum"] == []
    assert "- dev:" not in system_prompt(runner, owner=BOB)
    assert "- dev:" in system_prompt(runner, owner="tester")
