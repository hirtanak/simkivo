import asyncio
import json
from pathlib import Path
from typing import ClassVar

import asyncssh
import pytest
from conftest import PASSWORD, USER, LoggedInClient, add_user
from simkivo_api.auth import COOKIE
from simkivo_api.db import Run
from simkivo_api.terminal import Settings
from simkivo_api.terminal_accounts import TerminalAccounts
from simkivo_scheduler.transport import CommandResult, TransportError
from starlette.websockets import WebSocketDisconnect

CLOUD = {"scheduler": "slurm", "provider": "cyclecloud", "max_tasks_per_node": 4,
         "transport": {"type": "ssh", "host": "10.40.1.4", "user": "cycleadmin",
                       "jump_host": "cycleadmin@198.51.100.7:22"}}


class FakeShell:
    """Echoes input upper-cased; records resizes and the command it was started with."""

    opened: ClassVar[list] = []

    def __init__(self, cols, rows, command):
        self.size, self.command, self.closed = (cols, rows), command, False
        self.q: asyncio.Queue = asyncio.Queue()
        self.q.put_nowait(b"welcome\r\n")
        FakeShell.opened.append(self)

    async def read(self, n=65536):
        return await self.q.get()

    def write(self, data):
        if data == b"exit\r":
            self.q.put_nowait(b"")
        else:
            self.q.put_nowait(data.upper())

    def resize(self, cols, rows):
        self.size = (cols, rows)

    async def close(self):
        self.closed = True


class FakeTransport:
    def __init__(self, cfg, shared=None):
        self.cfg, self.shared = cfg, shared

    async def open_shell(self, cols, rows, command=None):
        return FakeShell(cols, rows, command)


@pytest.fixture
def term(make_client, monkeypatch):
    FakeShell.opened = []
    opened = []

    def setup(**settings):
        client, _ = make_client(None)
        client.__enter__()
        opened.append(client)
        t = client.app.state.terminal
        t.settings = Settings(enabled=True, users=frozenset({USER}), **settings)
        t._shell_factory = FakeTransport
        client.app.state.clusters.add("lab", CLOUD, cloud={"kind": "fake", "server": "lab",
                                                            "cluster_name": "lab"})
        return client, t
    yield setup
    for c in opened:
        c.__exit__(None, None, None)


class _Conn:
    """websocket_connect that sends the terminal size first, as the page does."""

    def __init__(self, cm):
        self.cm = cm

    def __enter__(self):
        c = self.cm.__enter__()
        c.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
        return c

    def __exit__(self, *exc):
        return self.cm.__exit__(*exc)


def ws(client, ticket, origin="http://testserver"):
    return _Conn(client.websocket_connect(f"/api/terminal/ws?ticket={ticket}",
                                    headers={"origin": origin,
                                             "cookie": f"{COOKIE}={client.cookies.get(COOKIE)}"}))


def statuses(conn, until):
    seen = []
    while True:
        msg = conn.receive()
        if msg.get("text") is None:  # terminal output (bytes)
            continue
        m = json.loads(msg["text"])
        seen.append(m)
        if m.get("state") == until:
            return seen


def test_off_by_default_and_only_for_listed_users(make_client):
    client, _ = make_client(None)
    with client:
        assert client.get("/api/terminal/config").json()["enabled"] is False
        r = client.post("/api/terminal/tickets", json={"cluster": "dev"})
        assert r.status_code == 403
        t = client.app.state.terminal
        t.settings = Settings(enabled=True, users=frozenset({"someone-else"}))
        assert client.post("/api/terminal/tickets", json={"cluster": "dev"}).status_code == 403


def test_terminal_session_end_to_end(term):
    client, t = term()
    cfg = client.get("/api/terminal/config").json()
    assert cfg["enabled"] and cfg["clusters"] == ["lab"]  # cloud clusters only (dev is local)
    assert client.post("/api/terminal/tickets", json={"cluster": "dev"}).status_code == 404
    tk = client.post("/api/terminal/tickets", json={"cluster": "lab"}).json()
    assert tk["host"] == "10.40.1.4" and tk["node"] == "scheduler"
    with ws(client, tk["ticket"]) as conn:
        assert statuses(conn, "connected")[0]["detail"] == "cycleadmin@10.40.1.4 via 198.51.100.7:22"
        assert conn.receive_bytes() == b"welcome\r\n"
        conn.send_bytes("ls ジョブ\r".encode())
        assert conn.receive_bytes() == "LS ジョブ\r".encode()
        conn.send_text(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
        conn.send_bytes(b"exit\r")
        closed = statuses(conn, "closed")[-1]
        assert closed["detail"] == "the shell ended"
    shell = FakeShell.opened[0]
    assert shell.command is None and shell.size == (100, 30) and shell.closed
    s = client.get("/api/terminal/sessions").json()[0]
    assert s["cluster"] == "lab" and s["end_reason"] == "the shell ended" and s["recorded"]
    assert s["bytes_in"] == len("ls ジョブ\r".encode()) + 5
    cast = client.get(f"/api/terminal/sessions/{s['id']}/recording").text.splitlines()
    assert json.loads(cast[0])["width"] == 120
    events = [json.loads(x) for x in cast[1:]]
    assert ["i", "ls ジョブ\r"] in [e[1:] for e in events] and ["r", "100x30"] in [e[1:] for e in events]
    rec = t.dir / f"{s['id']}.cast"
    assert oct(rec.stat().st_mode & 0o777) == "0o600"


def test_tickets_are_single_use_and_checked(term):
    client, _ = term()
    tk = client.post("/api/terminal/tickets", json={"cluster": "lab"}).json()["ticket"]
    with pytest.raises(WebSocketDisconnect) as e, ws(client, tk, origin="https://evil.example") as c:
        c.receive_text()
    assert e.value.code == 4403  # cross-site page: refused (and the ticket is spent)
    with pytest.raises(WebSocketDisconnect), ws(client, tk) as c:
        c.receive_text()
    with pytest.raises(WebSocketDisconnect), ws(client, "made-up") as c:
        c.receive_text()


def test_run_terminal_starts_in_the_job_directory(term):
    client, t = term()
    with t.db.session() as s:
        s.add(Run(id="r1", owner_id=USER, product="crashbox", cluster="lab", params={}, options={},
                  state="COMPLETED", workdir="/shared/home/cycleadmin/simkivo-jobs/crash box-1",
                  label="Box 1", kpis={}))
        s.commit()
    tk = client.post("/api/terminal/tickets", json={"cluster": "lab", "run_id": "r1"}).json()
    assert tk["title"] == "lab · Box 1"
    r = client.post("/api/terminal/tickets", json={"cluster": "lab", "run_id": "r1", "node": "compute"})
    assert r.status_code == 409 and "not running" in r.json()["detail"]
    with ws(client, tk["ticket"]) as conn:
        statuses(conn, "connected")
    cmd = FakeShell.opened[0].command
    assert cmd.startswith("cd '/shared/home/cycleadmin/simkivo-jobs/crash box-1' 2>/dev/null ||")
    assert client.post("/api/terminal/tickets", json={"cluster": "lab", "run_id": "nope"}).status_code == 404


def test_idle_terminals_close_and_limits_apply(term):
    client, _ = term(idle_s=1.5, per_user=1)
    tk = client.post("/api/terminal/tickets", json={"cluster": "lab"}).json()
    with ws(client, tk["ticket"]) as conn:
        statuses(conn, "connected")
        r = client.post("/api/terminal/tickets", json={"cluster": "lab"})
        assert r.status_code == 429  # one per user here
        closed = statuses(conn, "closed")[-1]
        assert closed["detail"].startswith("idle for")
    assert client.get("/api/terminal/sessions").json()[0]["end_reason"].startswith("idle for")


def test_logging_out_closes_the_terminal(term):
    client, t = term(idle_s=60)
    tk = client.post("/api/terminal/tickets", json={"cluster": "lab"}).json()
    with ws(client, tk["ticket"]) as conn:
        statuses(conn, "connected")
        t.auth.set_password(USER, "a-new-password-123")  # bumps the session version
        assert statuses(conn, "closed")[-1]["detail"] == "the login ended"


def test_kubernetes_runs_have_no_compute_node_terminal(term):
    client, t = term(scope="all")
    client.app.state.clusters.add("k8s", {
        "scheduler": "kubernetes", "transport": {"type": "ssh", "host": "login", "user": "u"},
        "workdir_root": "/s/jobs", "solvers_root": "/s/solvers",
        "kubernetes": {"image": "i", "pvc": "p", "mount_path": "/s"}})
    with t.db.session() as s:
        s.add(Run(id="r1", owner_id=USER, product="crashbox", cluster="k8s", params={}, options={},
                  state="RUNNING", job_id="j", workdir="/s/jobs/j", label="Box", kpis={}))
        s.commit()
    cfg = client.get("/api/terminal/config").json()
    assert cfg["clusters"] == ["lab", "k8s"] and cfg["no_compute"] == ["k8s"]
    r = client.post("/api/terminal/tickets", json={"cluster": "k8s", "run_id": "r1", "node": "compute"})
    assert r.status_code == 422 and "Kubernetes" in r.json()["detail"]
    assert client.post("/api/terminal/tickets", json={"cluster": "k8s", "run_id": "r1"}).status_code == 201


def test_kubernetes_arrays_only_for_designs_on_one_node(term):
    client, _ = term(scope="all")
    client.app.state.clusters.add("k8s", {
        "scheduler": "kubernetes", "transport": {"type": "ssh", "host": "login", "user": "u"},
        "workdir_root": "/s/jobs", "solvers_root": "/s/solvers", "max_tasks_per_node": 8, "max_nodes": 2,
        "kubernetes": {"image": "i", "pvc": "p", "mount_path": "/s"}})
    runner = client.app.state.runner
    assert runner.uses_arrays("k8s", 4, 8) and not runner.uses_arrays("k8s", 4, 16)
    runner.check_ranks("k8s", 16)
    with pytest.raises(ValueError, match="at most 16"):
        runner.check_ranks("k8s", 24)


SITE = {"scheduler": "slurm", "workdir_root": "~/simkivo-jobs",
        "transport": {"type": "ssh", "host": "login.example", "user": "svc", "key_file": "~/.ssh/svc",
                      "jump_host": "bastion.example"}}


@pytest.fixture
def site(make_client, tmp_path):
    """A site's cluster with personal terminal accounts; tester is an administrator, bob a member."""
    FakeShell.opened = []
    client, fake = make_client(None, admin=True)
    add_user(tmp_path / "data", "bob", PASSWORD)
    with client, LoggedInClient(client.app, "bob", PASSWORD) as bob:
        t = client.app.state.terminal  # of the second start: entering a client starts the app
        t.settings = Settings(enabled=True, users=frozenset({USER, "bob"}))
        t.made, t.login = [], lambda cfg: f"motd\nsimkivo:{cfg.user}:1234\n"

        class Transport(FakeTransport):
            def __init__(self, cfg, shared=None):
                super().__init__(cfg, shared)
                t.made.append(self)

            async def run(self, cmd, check=True):
                out = t.login(self.cfg)
                if isinstance(out, Exception):
                    raise out
                return CommandResult(0, out, "")

            async def close(self):
                pass
        t._shell_factory = Transport
        client.app.state.clusters.add("site", SITE)
        yield client, bob, t, fake


def personal(admin, person, linux_user):
    assert admin.put("/api/clusters/site/terminal-accounts", json={"personal": True}).status_code == 200
    r = person.put("/api/terminal/accounts/site", json={"linux_user": linux_user})
    assert r.status_code == 200, r.text
    return person.post("/api/terminal/accounts/site/test")


def test_only_administrators_switch_a_cluster_and_only_a_sites_own(site):
    admin, bob, _, _ = site
    assert bob.put("/api/clusters/site/terminal-accounts", json={"personal": True}).status_code == 403
    admin.app.state.clusters.add("lab", CLOUD, cloud={"kind": "fake", "server": "lab", "cluster_name": "lab"})
    assert admin.put("/api/clusters/lab/terminal-accounts", json={"personal": True}).status_code == 422
    assert admin.put("/api/clusters/dev/terminal-accounts", json={"personal": True}).status_code == 422  # local
    assert bob.get("/api/terminal/accounts/site").status_code == 404  # not switched yet
    assert admin.get("/api/terminal/config").json()["can_be_personal"] == ["site"]
    assert bob.get("/api/terminal/config").json()["can_be_personal"] == []


def test_a_personal_terminal_opens_with_the_persons_account_and_key(site):
    admin, bob, t, _ = site
    r = personal(admin, bob, "bsmith")
    assert r.status_code == 200 and r.json()["verified"]
    line = r.json()["authorized_keys"]
    assert line.startswith("restrict,pty ssh-ed25519 ") and "PRIVATE" not in r.text
    # the administrator has not registered: no silent fall back to the shared account
    r = admin.post("/api/terminal/tickets", json={"cluster": "site"})
    assert r.status_code == 409 and "register" in r.json()["detail"]

    tk = bob.post("/api/terminal/tickets", json={"cluster": "site"}).json()
    assert tk["user"] == "bsmith"
    with ws(bob, tk["ticket"]) as conn:
        statuses(conn, "connected")
    used = t.made[-1]
    key = Path(used.cfg.key_file)
    assert used.cfg.user == "bsmith" and key.parent == t.dir / "keys"
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert asyncssh.read_private_key(key).export_public_key().decode().strip() in line
    # the bastion still gets the shared login
    ssh = t._ssh(used.cfg, used.shared)
    assert ssh.jump_login == ("svc", "~/.ssh/svc") and ssh.key_file == str(key)
    assert bob.get("/api/terminal/sessions").json()[0]["linux_user"] == "bsmith"


def test_accounts_that_are_not_the_persons_are_refused(site):
    admin, bob, t, _ = site
    assert personal(admin, admin, "asmith").status_code == 200
    for name in ("svc", "root", "-oProxyCommand", "1000", "a:b", "a b"):
        assert bob.put("/api/terminal/accounts/site", json={"linux_user": name}).status_code == 422, name
    r = personal(admin, bob, "asmith")
    assert r.status_code == 409 and "already in use" in r.json()["detail"]
    for shown in ("simkivo:other:1234\n", "simkivo:bsmith:0\n", "This account is not available\n"):
        t.login = lambda cfg, shown=shown: shown
        assert personal(admin, bob, "bsmith").status_code == 409, shown
    t.login = lambda cfg: TransportError("ssh failed: Permission denied")
    r = bob.post("/api/terminal/accounts/site/test")
    assert r.status_code == 409 and "authorized_keys" in r.json()["detail"]
    assert bob.post("/api/terminal/tickets", json={"cluster": "site"}).status_code == 409


def test_changing_the_account_needs_a_new_test_and_keeps_the_key(site):
    admin, bob, _, _ = site
    first = personal(admin, bob, "bsmith").json()
    second = bob.put("/api/terminal/accounts/site", json={"linux_user": "bob2"}).json()
    assert not second["verified"] and second["authorized_keys"] == first["authorized_keys"]
    assert bob.post("/api/terminal/tickets", json={"cluster": "site"}).status_code == 409
    assert bob.delete("/api/terminal/accounts/site").status_code == 204
    assert bob.delete("/api/terminal/accounts/site").status_code == 404


def test_administrator_shell_is_the_shared_account_and_audited(site):
    admin, bob, _, _ = site
    personal(admin, bob, "bsmith")
    assert bob.post("/api/terminal/tickets", json={"cluster": "site", "admin_shell": True}).status_code == 403
    r = admin.post("/api/terminal/tickets", json={"cluster": "site", "admin_shell": True})
    assert r.status_code == 201 and r.json()["user"] == "svc" and "administrator" in r.json()["title"]
    ev = next(e for e in admin.get("/api/admin/audit").json() if e["action"] == "terminal.open")
    assert ev["target_id"] == "site" and ev["detail"]["admin_shell"] and ev["detail"]["linux_user"] == "svc"


@pytest.mark.parametrize("change, reason", [
    (lambda a: a.put("/api/clusters/site/access", json={"restricted": True, "members": []}), "access to the cluster"),
    (lambda a: a.put("/api/clusters/site/terminal-accounts", json={"personal": False}), "accounts were changed"),
    (lambda a: a.app.state.terminal.accounts.remove("bob", "site"), "your account on the cluster"),
])
def test_an_open_terminal_closes_when_its_access_ends(site, change, reason):
    admin, bob, t, _ = site
    t.settings.idle_s = 60  # checks every second
    personal(admin, bob, "bsmith")
    tickets = [bob.post("/api/terminal/tickets", json={"cluster": "site"}).json()["ticket"] for _ in "ab"]
    with ws(bob, tickets[0]) as conn:
        statuses(conn, "connected")
        change(admin)
        assert reason in statuses(conn, "closed")[-1]["detail"]
    with pytest.raises(WebSocketDisconnect), ws(bob, tickets[1]) as c:  # nor does a ticket still open one
        c.receive_text()


def test_a_run_opens_in_its_directory_after_read_access_was_given(site):
    admin, bob, t, fake = site
    personal(admin, bob, "bsmith")
    with t.db.session() as s:
        s.add(Run(id="r1", owner_id="bob", product="crashbox", cluster="site", params={}, options={},
                  state="RUNNING", job_id="7", workdir="/home/svc/simkivo-jobs/box 1", label="Box", kpis={}))
        s.commit()

    def command(**ticket):
        tk = bob.post("/api/terminal/tickets", json={"cluster": "site", "run_id": "r1", **ticket})
        assert tk.status_code == 201, tk.text
        with ws(bob, tk.json()["ticket"]) as conn:
            statuses(conn, "connected")
        return FakeShell.opened[-1].command
    assert command().startswith("cd '/home/svc/simkivo-jobs/box 1' 2>/dev/null || echo ")
    grant = fake.transport.commands[-1]
    assert "u=bsmith; d='/home/svc/simkivo-jobs/box 1';" in grant and "~/simkivo-jobs/" in grant

    async def no_setfacl(cmd, check=True):
        return CommandResult(3, "", "")
    fake.transport.run = no_setfacl
    assert "no setfacl" in command()

    async def head_node(job_id):
        return "n01"
    fake.adapter.head_node = head_node
    assert command(node="compute").startswith("exec ssh -t -- n01 'cd ")  # under the site's own rules
    assert t.made[-1].cfg.host == "login.example"


def test_a_deleted_users_account_and_key_are_not_inherited(site):
    admin, bob, t, _ = site
    old = personal(admin, bob, "bsmith").json()["authorized_keys"]
    t.auth.delete_user("bob")
    t.auth.set_password("bob", PASSWORD, create=True)
    assert t.accounts.get("bob", "site") is None
    assert t.accounts.authorized_keys_line("bob") != old
    TerminalAccounts(t.db, t.config, t.dir.parent)  # a restart deletes the old private key
    assert len(list(t.accounts.keys.iterdir())) == 1
    admin.app.state.clusters.delete("site")
    assert not t.accounts.personal("site")
