import asyncio
import json

from conftest import PASSWORD, USER, add_user
from fastapi.testclient import TestClient
from simkivo_api.auth import hash_password, verify_password
from simkivo_api.events import Broker


def test_password_hashing():
    h = hash_password("correct horse battery")
    assert h.startswith("scrypt$") and verify_password("correct horse battery", h)
    assert not verify_password("wrong", h) and not verify_password("x", "garbage")


def test_every_failed_login_costs_one_hash(make_client, monkeypatch):
    """Not more for a name that does not exist: the time would tell which names do."""
    import hashlib

    client, _ = make_client(None)
    with client:
        auth, scrypt, calls = client.app.state.auth, hashlib.scrypt, []
        monkeypatch.setattr(hashlib, "scrypt", lambda *a, **k: calls.append(k["n"]) or scrypt(*a, **k))
        for name in (USER, "nobody"):
            calls.clear()
            assert auth.login(name, name, "not the password") is None
            assert calls == [2**14], name


def test_requires_login_and_csrf(make_client):
    client, _ = make_client(None)
    with client:
        anon = TestClient(client.app)
        assert anon.get("/api/health").status_code == 200
        assert anon.get("/api/runs").status_code == 401
        assert anon.get("/api/events").status_code == 401
        assert anon.get("/api/products").status_code == 401
        # logged in, but a state-changing request without the CSRF header is refused
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"},
                        headers={"x-simkivo-csrf": ""})
        assert r.status_code == 403
        assert client.get("/api/auth/me").json() == {"user": USER, "name": USER, "email": None, "role": "member", "sso": False}
        assert client.get("/docs").status_code == 404  # no public API browser


def test_login_cookie_flags_and_throttle(make_client):
    client, _ = make_client(None)
    with client:
        anon = TestClient(client.app, headers={"x-simkivo-csrf": "1", "x-forwarded-proto": "https"})
        r = anon.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
        for _ in range(5):
            assert anon.post("/api/auth/login", json={"username": USER, "password": "nope"}).status_code == 401
        # throttled even with the right password now
        assert anon.post("/api/auth/login", json={"username": USER, "password": PASSWORD}).status_code == 429
        assert anon.post("/api/auth/login", json={"username": "ghost", "password": "x"},
                         headers={"x-forwarded-for": "10.0.0.9"}).status_code == 401


def test_password_change_logs_out_everywhere(make_client, tmp_path):
    client, _ = make_client(None)
    with client:
        assert client.get("/api/runs").status_code == 200
        add_user(tmp_path / "other", "x", "y" * 10)  # unrelated db, just exercising the helper
        client.app.state.auth.set_password(USER, "another long password")
        assert client.get("/api/runs").status_code == 401


def test_events_are_scoped_to_their_owner():
    async def scenario():
        b = Broker()
        got = []

        async def reader():
            async for chunk in b.stream(owner="alice", heartbeat=0.05):
                if chunk.startswith("data:"):
                    got.append(json.loads(chunk[5:]))
                if len(got) == 1:
                    return

        task = asyncio.create_task(reader())
        await asyncio.sleep(0.01)
        b.publish({"type": "run", "run": {"id": "b1", "owner_id": "bob"}})
        b.publish({"type": "note"})  # unowned: delivered to nobody
        b.publish({"type": "chat", "chat_id": "c1", "owner": "alice", "event": {}})
        await asyncio.wait_for(task, 1)
        return got

    got = asyncio.run(scenario())
    assert got == [{"type": "chat", "chat_id": "c1", "event": {}}]  # owner stripped, bob's run filtered
