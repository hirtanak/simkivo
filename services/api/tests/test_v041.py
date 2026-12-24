"""v0.4.1: logs, audit trail, API tokens, MCP server, chat deletion, health, backups, LLM usage."""

import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FIXTURES, wait_state
from fastapi.testclient import TestClient
from simkivo_api import health, logs
from simkivo_api.backup import backup, prune
from simkivo_api.db import ApiToken
from test_chat import ScriptedLLM, say, wait_chat


def no_llm(*_a):
    raise AssertionError("MCP requests must not call an LLM")


def token(client, scopes=("read",), name="t"):
    r = client.post("/api/tokens", json={"name": name, "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def bearer(client, value):
    """A client of the same (running) app that sends only the token: no cookie, no CSRF header."""
    c = TestClient(client.app)
    c.headers["Authorization"] = f"Bearer {value}"
    return c


def rpc(c, method, params=None, id_=1, **kw):
    r = c.post("/api/mcp", json={"jsonrpc": "2.0", "id": id_, "method": method,
                                 **({"params": params} if params is not None else {})}, **kw)
    return r


def tool(c, name, **args):
    r = rpc(c, "tools/call", {"name": name, "arguments": args})
    assert r.status_code == 200, r.text
    return r.json()


# --- logs --------------------------------------------------------------------------------

def test_json_log_lines_carry_context_and_mask_secrets():
    rec = logging.LogRecord("simkivo.test", logging.INFO, __file__, 1, "login %s", ("x",), None)
    rec.event = "auth.login"
    rec.password = "hunter2hunter2"
    rec.headers = {"Authorization": "Bearer abc.def", "accept": "json"}
    rec.input_tokens = 12
    rec.note = "token skv_ab12cd34ef56_SECRETSECRET and key sk-ant-0123456789"
    toks = logs.set_context(request_id="req1", actor="alice", via="mcp")
    try:
        line = json.loads(logs.JsonFormatter().format(rec))
    finally:
        logs.reset_context(toks)
    assert line["event"] == "auth.login" and line["msg"] == "login x" and line["level"] == "INFO"
    assert line["ts"].endswith("Z") and (line["request_id"], line["actor"], line["via"]) == ("req1", "alice", "mcp")
    assert line["password"] == "***" and line["headers"]["Authorization"] == "***"
    assert line["headers"]["accept"] == "json" and line["input_tokens"] == 12
    assert "SECRET" not in line["note"] and "0123456789" not in line["note"] and "skv_***" in line["note"]
    assert logs.context() == {}


def test_setup_logging_writes_jsonl_files(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMKIVO_LOG_FILES", "1")
    try:
        d = logs.setup_logging(tmp_path)
        logging.getLogger("simkivo.access").info("GET /x", extra={"event": "http.request", "status": 200})
        logging.getLogger("simkivo_api.runner").warning("boom")
        for h in logging.getLogger("simkivo.access").handlers + logging.getLogger("simkivo_api").handlers:
            h.flush()
        access = [json.loads(x) for x in (d / "access.jsonl").read_text().splitlines()]
        assert access[-1]["status"] == 200 and access[-1]["logger"] == "simkivo.access"
        assert json.loads((d / "api.jsonl").read_text().splitlines()[-1])["msg"] == "boom"
        assert (d / "audit.jsonl").exists() and (d / "llm.jsonl").exists()
        assert (d / "api.jsonl").stat().st_mode & 0o077 == 0
    finally:
        logging.config.dictConfig({"version": 1, "disable_existing_loggers": False,
                                   "loggers": {n: {"handlers": [], "propagate": True}
                                               for names, _ in logs.FILES.values() for n in names}})


def test_requests_get_an_id(make_client):
    client, _ = make_client(None)
    with client:
        r = client.get("/api/products", headers={"X-Request-ID": "abc-123"})
        assert r.headers["x-request-id"] == "abc-123"
        assert len(client.get("/api/products").headers["x-request-id"]) == 16


# --- audit -------------------------------------------------------------------------------

def test_audit_trail_records_actions_and_sign_ins(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        run = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "a"}).json()
        wait_state(client, run["id"], {"COMPLETED"})
        assert client.post(f"/api/runs/{run['id']}/cancel").status_code == 200
        anon = TestClient(client.app, headers={"x-simkivo-csrf": "1"})
        assert anon.post("/api/auth/login", json={"username": "tester", "password": "nope"}).status_code == 401

        assert client.get("/api/admin/audit").status_code == 403  # administrators only
        client.app.state.auth.update_user("tester", role="admin")
        events = client.get("/api/admin/audit").json()
        by = {e["action"]: e for e in events}
        assert by["run.create"]["target_id"] == run["id"] and by["run.create"]["detail"]["product"] == "crashbox"
        assert by["run.cancel"]["actor"] == "tester" and by["run.cancel"]["outcome"] == "ok"
        logins = [e for e in events if e["action"] == "auth.login"]
        assert {(e["outcome"], e["detail"]["method"]) for e in logins} >= {("ok", "password"), ("denied", "password")}
        assert all(e["request_id"] for e in events if e["action"].startswith("run."))
        # reads and previews are not recorded
        assert not any(e["action"].startswith("get") for e in events)

        only = client.get("/api/admin/audit", params={"action": "run", "actor": "tester"}).json()
        assert {e["action"] for e in only} == {"run.create", "run.cancel"}
        csv = client.get("/api/admin/audit", params={"format": "csv"})
        assert csv.headers["content-type"].startswith("text/csv") and "run.cancel" in csv.text
        assert client.app.state.audit.purge(days=1) == 0


def test_denied_requests_are_recorded(make_client, tmp_path):
    client, _ = make_client(None)
    with client:
        assert client.patch("/api/admin/users/tester", json={"role": "member"}).status_code == 403
        client.app.state.auth.update_user("tester", role="admin")
        ev = next(e for e in client.get("/api/admin/audit").json() if e["action"] == "user.role")
        assert ev["outcome"] == "denied" and ev["status"] == 403


# --- API tokens --------------------------------------------------------------------------

def test_tokens_scopes_expiry_and_revocation(make_client):
    client, _ = make_client(None)
    with client:
        read = token(client, ["read"], "reader")
        assert read["token"].startswith("skv_") and "secret_hash" not in read
        assert client.get("/api/tokens").json()[0]["id"] == read["id"]
        assert "token" not in client.get("/api/tokens").json()[0]  # shown once only

        r = bearer(client, read["token"])
        assert r.get("/api/runs").status_code == 200
        assert r.get("/api/auth/me").json()["user"] == "tester"
        # GET only; no tokens from tokens; no admin API
        assert r.post("/api/studies", json={"name": "x", "product": "crashbox"}).status_code == 403
        assert r.get("/api/tokens").status_code == 403
        assert r.get("/api/admin/users").status_code == 403

        write = bearer(client, token(client, ["write"])["token"])
        # no CSRF header needed with a token
        assert write.post("/api/studies", json={"name": "x", "product": "crashbox"}).status_code == 201

        assert client.post("/api/tokens", json={"name": "a", "scopes": ["admin"]}).status_code == 403
        assert client.post("/api/tokens", json={"name": "a", "scopes": ["root"]}).status_code == 422

        assert client.delete(f"/api/tokens/{read['id']}").status_code == 204
        assert r.get("/api/runs").status_code == 401
        assert bearer(client, "skv_nothing_here").get("/api/runs").status_code == 401

        exp = token(client)
        with client.app.state.db.session() as s:
            s.get(ApiToken, exp["id"]).expires_at = datetime.now(UTC) - timedelta(minutes=1)
            s.commit()
        res = bearer(client, exp["token"]).get("/api/runs")
        assert res.status_code == 401 and "expired" in res.text
        used = {t["id"]: t["last_used_at"] for t in client.get("/api/tokens").json()}
        assert used[read["id"]] is not None and used[exp["id"]] is None


def test_token_rate_limit(make_client, monkeypatch):
    monkeypatch.setenv("SIMKIVO_TOKEN_RATE", "3")
    client, _ = make_client(None)
    with client:
        t = bearer(client, token(client)["token"])
        assert [t.get("/api/products").status_code for _ in range(4)] == [200, 200, 200, 429]


def test_admin_tokens(make_client):
    client, _ = make_client(None)
    with client:
        client.app.state.auth.update_user("tester", role="admin")
        adm = token(client, ["admin"])
        assert bearer(client, adm["token"]).get("/api/admin/users").status_code == 200
        assert [t["id"] for t in client.get("/api/admin/tokens").json()] == [adm["id"]]
        # a demoted administrator's admin token stops working for admin endpoints
        client.app.state.auth.update_user("tester", role="member")
        assert bearer(client, adm["token"]).get("/api/admin/users").status_code == 403


# --- MCP ---------------------------------------------------------------------------------

def test_mcp_handshake_tools_and_resources(make_client):
    client, _ = make_client(FIXTURES / "crashbox", llm=no_llm)
    with client:
        run = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "base"}).json()
        wait_state(client, run["id"], {"COMPLETED"})
        st = client.post("/api/studies", json={"name": "Box", "product": "crashbox"}).json()
        m = bearer(client, token(client, ["read"])["token"])

        init = rpc(m, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "pytest", "version": "1"}}).json()["result"]
        assert init["protocolVersion"] == "2025-06-18" and init["serverInfo"]["name"] == "simkivo"
        assert "tools" in init["capabilities"] and init["instructions"]
        assert rpc(m, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == "2025-11-25"
        n = m.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert n.status_code == 202
        assert rpc(m, "ping").json()["result"] == {}

        names = {t["name"] for t in rpc(m, "tools/list").json()["result"]["tools"]}
        assert {"list_runs", "get_run", "rank_runs", "get_study"} <= names
        assert not names & {"submit_run", "cancel_run", "create_study", "get_approval"}  # read token

        assert {"list_run_files", "read_run_file", "view_run_image"} <= names
        res_dir = client.app.state.runner.run_dir(run["id"]) / "results"
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "mesh.png").write_bytes(b"\x89PNG\r\n\x1a\nmcp")
        pic = tool(m, "view_run_image", run_id=run["id"], path="mesh.png")["result"]
        assert not pic["isError"] and pic["content"][1]["type"] == "image"
        assert pic["content"][1]["mimeType"] == "image/png" and "_images" not in pic["structuredContent"]
        res = tool(m, "list_runs")["result"]
        assert not res["isError"] and res["structuredContent"]["items"][0]["id"] == run["id"]
        assert json.loads(res["content"][0]["text"])[0]["label"] == "base"
        bad = tool(m, "get_run", run_id="nope")["result"]
        assert bad["isError"] and "not found" in bad["content"][0]["text"]
        denied = rpc(m, "tools/call", {"name": "submit_run", "arguments": {}}).json()
        assert denied["error"]["code"] == -32602 and "write scope" in denied["error"]["message"]

        uris = {x["uri"] for x in rpc(m, "resources/list").json()["result"]["resources"]}
        assert {"simkivo://studies", "simkivo://runs", f"simkivo://study/{st['id']}"} <= uris
        got = rpc(m, "resources/read", {"uri": f"simkivo://run/{run['id']}"}).json()["result"]
        assert json.loads(got["contents"][0]["text"])["id"] == run["id"]
        log = rpc(m, "resources/read", {"uri": f"simkivo://run/{run['id']}/log"}).json()["result"]
        assert log["contents"][0]["mimeType"] == "text/plain"
        assert rpc(m, "resources/read", {"uri": "simkivo://run/nope"}).json()["error"]["code"] == -32002
        assert rpc(m, "resources/templates/list").json()["result"]["resourceTemplates"]

        prompts = rpc(m, "prompts/list").json()["result"]["prompts"]
        assert {p["name"] for p in prompts} == {"design_study", "compare_report"}
        msg = rpc(m, "prompts/get", {"name": "design_study",
                                     "arguments": {"product": "crashbox", "goal": "lower peak"}}).json()
        assert "create_trial" in msg["result"]["messages"][0]["content"]["text"]

        assert rpc(m, "nope/nope").json()["error"]["code"] == -32601
        assert m.post("/api/mcp", content=b"{not json").json()["error"]["code"] == -32700
        batch = m.post("/api/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                         {"jsonrpc": "2.0", "method": "notifications/x"}]).json()
        assert batch == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
        assert m.get("/api/mcp").status_code == 405


def test_mcp_needs_a_token_and_a_same_origin(make_client):
    client, _ = make_client(None, llm=no_llm)
    with client:
        r = rpc(client, "ping")  # cookie session: not for MCP
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
        m = bearer(client, token(client)["token"])
        assert rpc(m, "ping", headers={"Origin": "https://evil.example"}).status_code == 403
        assert rpc(m, "ping", headers={"Origin": "http://testserver"}).status_code == 200
        assert TestClient(client.app).post("/api/mcp", json={}).status_code == 401


def test_mcp_actions_wait_for_approval_in_the_dashboard(make_client):
    client, fake = make_client(FIXTURES / "crashbox", llm=no_llm)
    with client:
        base = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "base"}).json()
        wait_state(client, base["id"], {"COMPLETED"})
        tok = token(client, ["write"], "claude-desktop")
        m = bearer(client, tok["token"])
        names = {t["name"] for t in rpc(m, "tools/list").json()["result"]["tools"]}
        assert {"submit_run", "create_trial", "cancel_run", "get_approval", "create_study"} <= names

        res = tool(m, "submit_run", product="crashbox", cluster="dev", label="t2 via mcp",
                   params={"thickness": 2.0}, base_run_id=base["id"])["result"]["structuredContent"]
        assert res["status"] == "pending_approval" and res["preview"]["changed_params"] == {"thickness": 2.0}
        assert res["approve_url"].endswith(f"/chat?id={res['approval_id'].split('.')[0]}")
        assert len(fake.submitted) == 1  # nothing ran
        aid = res["approval_id"]
        assert tool(m, "get_approval", approval_id=aid)["result"]["structuredContent"]["status"] == "pending_approval"
        # one request at a time per token
        again = tool(m, "cancel_run", run_id=base["id"])["result"]
        assert again["isError"] and "waiting for approval" in again["content"][0]["text"]

        chat_id = aid.split(".")[0]
        # the client cannot approve its own request through the REST API
        assert m.post(f"/api/chats/{chat_id}/decision", json={"approved": True}).status_code == 403
        chat = client.get(f"/api/chats/{chat_id}").json()
        assert chat["provider"] == "mcp" and chat["title"] == "MCP: claude-desktop"
        assert chat["status"] == "waiting_approval"
        # the user cannot chat in it, only decide
        assert client.post(f"/api/chats/{chat_id}/messages", json={"text": "hi"}).status_code == 409
        assert client.post(f"/api/chats/{chat_id}/decision", json={"approved": True}).status_code == 202
        c = wait_chat(client, chat_id, {"idle", "error"})
        assert c["status"] == "idle"
        st = tool(m, "get_approval", approval_id=aid)["result"]["structuredContent"]
        assert st["status"] == "approved" and st["result"]["label"] == "t2 via mcp"
        new = wait_state(client, st["result"]["run_id"], {"COMPLETED"})
        assert new["params"]["thickness"] == 2.0 and len(fake.submitted) == 2

        # rejected, with the user's reason
        res = tool(m, "cancel_run", run_id=new["id"])["result"]["structuredContent"]
        client.post(f"/api/chats/{chat_id}/decision", json={"approved": False, "note": "keep it"})
        wait_chat(client, chat_id, {"idle"})
        st = tool(m, "get_approval", approval_id=res["approval_id"])["result"]["structuredContent"]
        assert st == {"approval_id": res["approval_id"], "status": "rejected", "reason": "keep it"}
        # invalid proposals come back as tool errors, without a card
        bad = tool(m, "submit_run", product="crashbox", cluster="dev", label="x",
                   params={"thickness": -1})["result"]
        assert bad["isError"] and client.get(f"/api/chats/{chat_id}").json()["pending"] is None

        # another user's token cannot read this approval
        assert tool(m, "get_approval", approval_id="nope.x")["result"]["structuredContent"]["status"] == "not_found"

        client.app.state.auth.update_user("tester", role="admin")
        actions = [e["action"] for e in client.get("/api/admin/audit").json()]
        assert "mcp.tool" in actions and "chat.tool.submit_run" in actions and "chat.decision" in actions
        refused = client.get("/api/admin/audit", params={"action": "chat.decision", "outcome": "denied"}).json()
        assert refused[0]["actor"] == "tester" and refused[0]["via"] == "token" and refused[0]["target_id"] == chat_id
        ev = next(e for e in client.get("/api/admin/audit", params={"action": "chat.tool.submit_run"}).json())
        assert ev["via"] == "mcp" and ev["detail"]["result"]["run_id"] == new["id"]


# --- chats -------------------------------------------------------------------------------

def test_delete_a_chat(make_client):
    llm = ScriptedLLM([say("hello")])
    client, _ = make_client(None, llm=lambda *a: llm)
    with client:
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hi"})
        wait_chat(client, chat["id"], {"idle"})
        assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
        assert client.get(f"/api/chats/{chat['id']}").status_code == 404
        assert client.get("/api/chats").json() == []
        client.app.state.auth.update_user("tester", role="admin")
        ev = client.get("/api/admin/audit", params={"action": "chat.delete"}).json()[0]
        assert ev["target_id"] == chat["id"] and ev["detail"]["messages"] == 2
        # its LLM usage is kept for the monthly totals
        usage = client.get("/api/admin/llm-usage").json()
        assert usage["total"]["calls"] == 1 and usage["rows"][0]["user"] == "tester"
        assert usage["rows"][0]["input_tokens"] == 100 and usage["rows"][0]["model"] == "scripted-model"
        assert client.get("/api/admin/llm-usage", params={"month": "2020-01"}).json()["total"]["calls"] == 0


# --- health, docs, backups ---------------------------------------------------------------

def test_health_and_readiness(make_client, monkeypatch):
    async def no_llm_check(timeout=5.0):
        return [health.Check("llm.mode", "ok", "offline")]

    monkeypatch.setattr(health, "check_llm", no_llm_check)
    client, _ = make_client(None)
    with client:
        anon = TestClient(client.app)
        assert anon.get("/api/healthz").json()["ok"] is True
        r = anon.get("/api/readyz")
        assert r.status_code == 200 and r.json()["status"] in ("ready", "degraded")
        assert all(set(c) == {"name", "status"} for c in r.json()["checks"])
        full = client.get("/api/readyz").json()
        names = {c["name"]: c for c in full["checks"]}
        assert names["database"]["status"] == "ok" and "detail" in names["disk"]
        assert "cluster.dev" in names


def test_openapi_is_for_signed_in_users(make_client):
    client, _ = make_client(None)
    with client:
        assert TestClient(client.app).get("/api/openapi.json").status_code == 401
        spec = client.get("/api/openapi.json").json()
        assert "/api/mcp" in spec["paths"] and spec["components"]["securitySchemes"]["token"]["scheme"] == "bearer"
        assert spec["paths"]["/api/runs"]["get"]["tags"] == ["runs"]
        assert client.get("/api/docs").status_code == 200


def test_backup_and_prune(tmp_path):
    db = tmp_path / "simkivo.db"
    with sqlite3.connect(db) as c:
        c.execute("create table t (x)")
        c.execute("insert into t values (42)")
    out = tmp_path / "backup"
    files = [backup(db, out, keep=2) for _ in range(3)]
    assert sorted(out.glob("simkivo-*.db")) == sorted(files[1:])
    assert files[-1].stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(files[-1]) as c:
        assert c.execute("select x from t").fetchone() == (42,)
    assert prune(out, 1) == [files[1]]


def test_backup_and_doctor_commands(tmp_path, monkeypatch, capsys):
    from conftest import add_user
    from simkivo_api import cli

    add_user(tmp_path / "data")
    monkeypatch.setenv("SIMKIVO_DATA", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    assert cli.backup_command([]) == 0
    assert capsys.readouterr().out.strip().endswith(".db")

    async def no_llm_check(timeout=5.0):
        return []

    monkeypatch.setattr(health, "check_llm", no_llm_check)
    code = cli.doctor_command(["--json", "--no-clusters"])
    report = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in report["checks"]}
    assert checks["database"]["status"] == "ok" and checks["migrations"]["status"] == "ok"
    assert checks["backup"]["status"] == "ok" and checks["secret.key"]["status"] == "ok"
    assert code == (1 if report["status"] == "fail" else 0)


@pytest.mark.parametrize("deployed,expect", [(None, "warn"), ("same", "ok"), ("0000", "warn")])
async def test_cluster_check_compares_solver_wrappers(tmp_path, deployed, expect):
    from simkivo_scheduler.check import solvers_fingerprint
    from simkivo_scheduler.transport import CommandResult

    (tmp_path / "openfoam").mkdir()
    (tmp_path / "openfoam" / "run.sh").write_text("echo hi\n")
    fp = solvers_fingerprint(tmp_path)

    class T:
        async def run(self, cmd, check=True):
            lines = ["node1"] + ([fp if deployed == "same" else deployed] if deployed else [])
            return CommandResult(0, "\n".join(lines) + "\n", "")

    class C:
        transport = T()

        class cfg:
            provider, solvers_root = "onprem", "~/solvers"

    checks = await health.check_cluster("dev", C(), source=tmp_path)
    assert checks[0].status == "ok" and checks[1].status == expect
