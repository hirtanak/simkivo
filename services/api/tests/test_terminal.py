import asyncio
import json
from typing import ClassVar

import pytest
from conftest import USER
from simkivo_api.auth import COOKIE
from simkivo_api.terminal import Settings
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
    def __init__(self, cfg):
        self.cfg = cfg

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
    from simkivo_api.db import Run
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
    from simkivo_api.db import Run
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
