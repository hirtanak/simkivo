"""Personal terminal accounts that Simkivo makes itself, on clusters it created in a cloud."""

import time

import pytest
from conftest import PASSWORD, USER, LoggedInClient, add_user
from simkivo_api.cloud import CloudServer
from simkivo_api.db import Run
from simkivo_api.node_logins import linux_name
from simkivo_api.terminal import INSTALL_ACL, Settings
from simkivo_api.terminal_accounts import NodeGrant, NodeLogin
from simkivo_scheduler.transport import CommandResult, TransportError
from sqlalchemy import select
from test_cloud_api import FakeProvisioner, wait_op
from test_terminal import CLOUD, FakeShell, FakeTransport, statuses, ws


class Nodes(FakeProvisioner):
    """A cloud whose nodes follow the server at once."""

    node_accounts = True
    known: dict = {}  # noqa: RUF012 - reset by the fixture
    granted: set = set()  # noqa: RUF012
    down = False

    async def create_cluster(self, server, name, spec, progress):
        return {"config": CLOUD, "cloud": {"kind": "fake", "server": server["name"], "cluster_name": name}}

    async def account_names(self, server):
        return {"cycleadmin", *self.known}

    async def allow_account(self, server, cloud, user, public_key):
        if self.down:
            raise RuntimeError("the CycleCloud VM is stopped")
        self.known[user] = public_key
        self.granted.add((cloud["cluster_name"], user))

    async def end_account(self, server, cloud, user):
        if self.down:
            raise RuntimeError("the CycleCloud VM is stopped")
        self.granted.discard((cloud["cluster_name"], user))

    async def retire_account(self, server, user):
        self.known[user] = None


@pytest.fixture
def cloud(make_client, tmp_path):
    FakeShell.opened, Nodes.known, Nodes.granted, Nodes.down = [], {}, set(), False
    client, fake = make_client(None, cloud_loader=lambda kind, workdir: Nodes(workdir), admin=True)
    add_user(tmp_path / "data", "bob", PASSWORD)
    with client, LoggedInClient(client.app, "bob", PASSWORD) as bob:
        t = client.app.state.terminal
        t.settings = Settings(enabled=True, users=frozenset({USER, "bob"}))
        t.setup_poll_s, t.made = 0.01, []

        async def up(cluster):
            pass
        t._ensure_up = up

        class Transport(FakeTransport):
            async def run(self, cmd, check=True):
                t.made.append(self)
                if not any(u == self.cfg.user for _, u in Nodes.granted):
                    raise TransportError("Permission denied")
                return CommandResult(0, f"simkivo:{self.cfg.user}:20003\n", "")

            async def close(self):
                pass
        t._shell_factory = Transport

        async def run(cmd, check=True):
            fake.transport.commands.append(cmd)
            return CommandResult(0, "root\nbob\n" if cmd.startswith("getent passwd") else "", "")
        fake.transport.run = run
        with t.db.session() as s:
            s.add(CloudServer(name="srv", kind="fake", state="ready", record={}))
            s.commit()
        for name in ("one", "two"):
            op = client.post("/api/cloud/servers/srv/clusters", json={"name": name, "spec": {}})
            assert op.status_code < 300, op.text
            wait_op(client, op.json()["id"])
        yield client, bob, t, fake


def set_up(person, cluster="one"):
    r = person.put(f"/api/terminal/accounts/{cluster}", json={})
    assert r.status_code == 200, r.text
    for _ in range(300):
        acc = person.get(f"/api/terminal/accounts/{cluster}").json()
        if not acc["setting_up"]:
            return acc
        time.sleep(0.01)
    raise AssertionError("still setting up")


def reconcile(person, t):
    t.logins._retry.clear()
    person.portal.call(t.reconcile)


def test_a_new_cloud_cluster_gives_each_person_an_account(cloud):
    admin, bob, _, _ = cloud
    assert bob.get("/api/terminal/config").json()["accounts"]["one"]["automatic"]
    r = bob.post("/api/terminal/tickets", json={"cluster": "one"})
    assert r.status_code == 409 and "set it up" in r.json()["detail"]
    assert bob.put("/api/terminal/accounts/one", json={"linux_user": "root"}).status_code == 422
    acc = set_up(bob)
    # "bob" is an account the node has by itself: never taken over
    assert acc["verified"] and acc["linux_user"] == "bob2" and acc["authorized_keys"] is None
    assert Nodes.granted == {("one", "bob2")} and Nodes.known["bob2"].startswith("ssh-ed25519 ")
    tk = bob.post("/api/terminal/tickets", json={"cluster": "one"}).json()
    assert tk["user"] == "bob2"
    # the second cluster: the same account, allowed separately
    assert bob.post("/api/terminal/tickets", json={"cluster": "two"}).status_code == 409
    assert set_up(bob, "two")["linux_user"] == "bob2"
    assert set_up(admin)["linux_user"] == "tester"


@pytest.mark.parametrize("change", [
    lambda admin, bob: admin.put("/api/clusters/one/access", json={"restricted": True, "members": []}),
    lambda admin, bob: admin.put("/api/clusters/one/terminal-accounts", json={"personal": False}),
    lambda admin, bob: bob.delete("/api/terminal/accounts/one"),
])
def test_lost_access_ends_on_that_cluster_only(cloud, change):
    admin, bob, t, _ = cloud
    set_up(bob)
    set_up(bob, "two")
    reconcile(admin, t)
    assert Nodes.granted == {("one", "bob2"), ("two", "bob2")}  # nothing to end yet
    Nodes.down = True
    assert change(admin, bob).status_code < 300
    reconcile(admin, t)  # the server is stopped: remembered
    assert ("one", "bob2") in Nodes.granted
    Nodes.down = False
    reconcile(admin, t)
    assert Nodes.granted == {("two", "bob2")} and t.accounts.get("bob", "one") is None
    assert t.accounts.get("bob", "two").verified_at and Nodes.known["bob2"]


def test_switching_the_terminal_off_ends_nobodys_account(cloud):
    admin, bob, t, _ = cloud
    set_up(bob)
    t.settings.enabled = False
    reconcile(admin, t)
    assert Nodes.granted == {("one", "bob2")}


def test_a_deleted_users_account_is_ended_and_its_name_never_reused(cloud):
    admin, bob, t, _ = cloud
    set_up(bob)
    t.auth.delete_user("bob")
    t.auth.set_password("bob", PASSWORD, create=True)
    reconcile(admin, t)
    assert Nodes.granted == set() and Nodes.known["bob2"] is None
    assert bob.post("/api/auth/login", json={"username": "bob", "password": PASSWORD}).status_code == 200
    assert set_up(bob)["linux_user"] == "bob3"
    with t.db.session() as s:
        assert s.get(NodeLogin, ("srv", "bob2")).retired
    admin.app.state.clusters.delete("one")
    t.logins.forget_server("srv")
    with t.db.session() as s:
        assert not list(s.scalars(select(NodeGrant))) and not list(s.scalars(select(NodeLogin)))


def test_a_failed_setup_says_why_and_can_be_repeated(cloud):
    _, bob, _, _ = cloud
    Nodes.down = True
    acc = set_up(bob)
    assert not acc["verified"] and "is stopped" in acc["setup_error"]
    Nodes.down = False
    acc = set_up(bob)
    assert acc["verified"] and acc["setup_error"] is None and acc["linux_user"] == "bob2"


def test_a_run_on_nodes_without_setfacl_and_on_a_compute_node(cloud):
    _, bob, t, fake = cloud
    set_up(bob)
    with t.db.session() as s:
        s.add(Run(id="r1", owner_id="bob", product="crashbox", cluster="one", params={}, options={},
                  state="RUNNING", job_id="7", workdir="/shared/home/cycleadmin/simkivo-jobs/r1", kpis={}))
        s.commit()
    ran, installed = [], []

    async def run(cmd, check=True):
        ran.append(cmd)
        if cmd == INSTALL_ACL:
            installed.append(cmd)
        if cmd.startswith("getent hosts"):
            return CommandResult(0, "10.40.1.9\n", "")
        return CommandResult(3 if "setfacl" in cmd and not installed else 0, "", "")
    fake.transport.run = run

    async def head_node(job_id):
        return "htc-1"
    fake.adapter.head_node = head_node
    tk = bob.post("/api/terminal/tickets", json={"cluster": "one", "run_id": "r1", "node": "compute"})
    assert tk.status_code == 201, tk.text
    assert len(installed) == 1 and "u=bob2;" in ran[2]  # asked again after the installation
    # straight to the node as the person, through the server with the shared login
    assert tk.json()["host"] == "10.40.1.9" and tk.json()["user"] == "bob2"
    with ws(bob, tk.json()["ticket"]) as conn:
        statuses(conn, "connected")
    assert FakeShell.opened[-1].command.startswith("cd /shared/home/cycleadmin/")


def test_account_names():
    assert linux_name("Hiroshi.Tanaka@example.com", set()) == "hiroshi_tanaka"
    assert linux_name("a-b", {"a_b"}) == "a_b2"
    assert linux_name("7up", set()) == "u7up"
    assert linux_name("root", set()) == "root2" and linux_name("user", set()) == "user2"
    assert linux_name("田中", set()) == "user2"
