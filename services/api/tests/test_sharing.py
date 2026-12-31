import pytest
from conftest import FIXTURES, PASSWORD, LoggedInClient, wait_state

BOB = "bob"


def setup(make_client, tmp_path):
    from conftest import add_user
    owner, _ = make_client(FIXTURES / "crashbox")
    add_user(tmp_path / "data", BOB, PASSWORD)
    owner.__enter__()
    bob = LoggedInClient(owner.app, BOB, PASSWORD)
    bob.__enter__()
    st = owner.post("/api/studies", json={"name": "Box", "product": "crashbox"}).json()
    body = {"kind": "doe", "spec": {"n": 2, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2}, "cluster": "dev"}
    runs = owner.post(f"/api/studies/{st['id']}/trials", json=body).json()["runs"]
    for r in runs:
        wait_state(owner, r["id"], {"COMPLETED", "FAILED", "ERROR"})
    return owner, bob, st, runs, body


def test_a_study_is_private_until_shared_and_a_viewer_only_reads(make_client, tmp_path):
    owner, bob, st, runs, body = setup(make_client, tmp_path)
    sid, rid = st["id"], runs[0]["id"]
    assert bob.get("/api/studies").json() == []
    assert bob.get(f"/api/studies/{sid}").status_code == 404
    assert bob.get(f"/api/runs/{rid}").status_code == 404
    assert bob.get(f"/api/runs?study_id={sid}").json() == []

    r = owner.put(f"/api/studies/{sid}/members",
                  json={"members": [{"type": "user", "principal": BOB, "role": "viewer"}]})
    assert r.status_code == 200 and r.json() == [{"type": "user", "principal": BOB, "role": "viewer"}]
    listed = bob.get("/api/studies").json()
    assert [(x["id"], x["role"], x["owner_id"]) for x in listed] == [(sid, "viewer", "tester")]
    assert bob.get(f"/api/studies/{sid}").json()["role"] == "viewer"
    assert len(bob.get(f"/api/runs?study_id={sid}").json()) == 2
    assert bob.get(f"/api/runs/{rid}").status_code == 200
    assert bob.get(f"/api/runs/{rid}/series").status_code == 200
    # a viewer changes nothing
    r = bob.post(f"/api/studies/{sid}/trials/preview", json=body)
    assert r.status_code == 403 and "viewer" in r.json()["detail"]
    assert bob.post(f"/api/runs/{rid}/restart", json={"mode": "retry"}).status_code == 403
    assert bob.delete(f"/api/runs/{rid}").status_code == 403
    assert bob.patch(f"/api/studies/{sid}", json={"description": "x"}).status_code == 403
    assert bob.put(f"/api/studies/{sid}/members", json={"members": []}).status_code == 403
    # bob's own run list is unchanged: shared runs show under the study
    assert bob.get("/api/runs").json() == []

    owner.put(f"/api/studies/{sid}/members", json={"members": []})  # unshared again
    assert bob.get(f"/api/studies/{sid}").status_code == 404
    assert bob.get(f"/api/runs/{rid}").status_code == 404


def test_a_group_editor_adds_trials_that_count_in_the_study(make_client, tmp_path):
    owner, bob, st, runs, body = setup(make_client, tmp_path)
    sid = st["id"]
    owner.app.state.auth.set_groups(BOB, {"cfd-team"})
    owner.put(f"/api/studies/{sid}/members",
              json={"members": [{"type": "group", "principal": "cfd-team", "role": "editor"}]})
    assert bob.get(f"/api/studies/{sid}").json()["role"] == "editor"
    r = bob.post(f"/api/studies/{sid}/trials", json=body)
    assert r.status_code == 201, r.text
    new = r.json()["runs"]
    assert all(x["owner_id"] == BOB for x in new)  # the editor runs them
    for x in new:
        wait_state(bob, x["id"], {"COMPLETED", "FAILED", "ERROR"})
    # the owner sees everyone's runs in the study, and the budget counts them all
    assert len(owner.get(f"/api/runs?study_id={sid}").json()) == 4
    assert owner.get(f"/api/studies/{sid}").json()["budget"]["runs"] == 4
    # an editor may retry a run of the study, but not delete the owner's runs, change the
    # budget, share or delete the study
    assert bob.post(f"/api/runs/{runs[0]['id']}/restart", json={"mode": "retry"}).status_code == 201
    assert bob.delete(f"/api/runs/{runs[0]['id']}").status_code == 403
    assert bob.patch(f"/api/studies/{sid}", json={"budget": {"max_runs": 5000}}).status_code == 403
    assert bob.put(f"/api/studies/{sid}/members", json={"members": []}).status_code == 403
    assert bob.delete(f"/api/studies/{sid}").status_code == 403
    d = owner.get("/api/directory").json()
    assert {"id": BOB, "name": BOB} in d["users"] and d["groups"] == ["cfd-team"]


def test_a_study_chat_is_private_until_its_owner_shares_it_read_only(make_client, tmp_path):
    owner, bob, st, _, _ = setup(make_client, tmp_path)
    sid = st["id"]
    owner.put(f"/api/studies/{sid}/members", json={"members": [{"type": "user", "principal": BOB, "role": "editor"}]})
    chat = owner.post(f"/api/studies/{sid}/chats").json()
    assert bob.get(f"/api/studies/{sid}/chats").json() == []  # private by default
    assert bob.get(f"/api/chats/{chat['id']}").status_code == 404

    r = owner.patch(f"/api/chats/{chat['id']}", json={"shared": True})
    assert r.status_code == 200 and r.json()["shared"] is True
    listed = bob.get(f"/api/studies/{sid}/chats").json()
    assert [(c["id"], c["owner_id"]) for c in listed] == [(chat["id"], "tester")]
    assert bob.get(f"/api/chats/{chat['id']}").status_code == 200
    # read-only for everyone but its owner, even an editor of the study
    assert bob.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"}).status_code == 403
    assert bob.patch(f"/api/chats/{chat['id']}", json={"shared": False}).status_code == 403
    assert bob.delete(f"/api/chats/{chat['id']}").status_code == 403
    assert bob.get("/api/chats").json() == []  # not in their own chat list

    owner.put(f"/api/studies/{sid}/members", json={"members": []})  # study unshared: chat gone too
    assert bob.get(f"/api/chats/{chat['id']}").status_code == 404
    solo = owner.post("/api/chats").json()
    assert owner.patch(f"/api/chats/{solo['id']}", json={"shared": True}).status_code == 422


def test_chat_ranks_all_runs_of_a_shared_study(make_client, tmp_path):
    import asyncio

    from simkivo_api.chat import Toolbox
    owner, _, st, runs, _ = setup(make_client, tmp_path)
    app = owner.app.state

    def rank():
        tb = Toolbox(app.runner, BOB)
        tb.studies.groups_of = app.auth.groups
        return asyncio.run(tb.rank_runs(study_id=st["id"]))
    with pytest.raises(ValueError, match="not found"):  # not shared yet
        rank()
    owner.put(f"/api/studies/{st['id']}/members",
              json={"members": [{"type": "user", "principal": BOB, "role": "viewer"}]})
    assert {r["id"] for r in rank()["ranking"]} == {r["id"] for r in runs}


def test_only_admins_see_and_change_users(make_client, tmp_path):
    owner, bob, *_ = setup(make_client, tmp_path)
    assert owner.get("/api/admin/users").status_code == 403
    owner.app.state.auth.update_user("tester", role="admin")
    users = owner.get("/api/admin/users").json()
    assert {u["id"]: u["role"] for u in users} == {"tester": "admin", BOB: "member"}
    assert users[0]["password"] is True and users[0]["sso"] is False
    assert bob.patch("/api/admin/users/tester", json={"role": "member"}).status_code == 403  # a member
    assert owner.patch("/api/admin/users/tester", json={"role": "member"}).status_code == 422  # not oneself
    assert owner.patch("/api/admin/users/nobody", json={"role": "admin"}).status_code == 404
    assert owner.patch(f"/api/admin/users/{BOB}", json={"role": "admin"}).json() == {"id": BOB, "role": "admin"}
    assert bob.get("/api/admin/users").status_code == 200


def test_deleting_a_user_removes_their_groups(make_client, tmp_path):
    owner, *_ = setup(make_client, tmp_path)
    auth = owner.app.state.auth
    auth.set_groups(BOB, {"cfd-team"})
    auth.delete_user(BOB)
    assert auth.users_in("cfd-team") == set() and auth.directory()["groups"] == []
