import asyncio
import json
import os
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from conftest import PASSWORD, USER, add_user
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from simkivo_api.events import Broker
from simkivo_api.health import check_oidc
from simkivo_api.main import create_app
from simkivo_api.oidc import OIDC

ISS = "https://idp.example.com/realms/lab"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeIdP:
    """Discovery, keys and a token endpoint that answers with an ID token for `claims`."""

    def __init__(self):
        self.claims: dict = {}
        self.key, self.nonce = KEY, None
        self.token_requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={"issuer": ISS, "authorization_endpoint": f"{ISS}/auth",
                                             "token_endpoint": f"{ISS}/token", "jwks_uri": f"{ISS}/certs"})
        if path.endswith("/certs"):
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]})
        if path.endswith("/token"):
            form = dict(parse_qs(request.content.decode()))
            self.token_requests.append({k: v[0] for k, v in form.items()})
            now = int(time.time())
            claims = {"iss": ISS, "aud": "simkivo", "sub": "u-123", "iat": now, "exp": now + 300,
                      "nonce": self.nonce, "email": "alice@lab.example.com", "email_verified": True,
                      "name": "Alice Example", "groups": ["hpc-users"], **self.claims}
            claims = {k: v for k, v in claims.items() if v is not None}
            token = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})
            return httpx.Response(200, json={"id_token": token, "access_token": "x"})
        return httpx.Response(404)


@pytest.fixture
def sso(tmp_path, monkeypatch):
    for k, v in {"SIMKIVO_OIDC_ISSUER": ISS, "SIMKIVO_OIDC_CLIENT_ID": "simkivo",
                 "SIMKIVO_OIDC_REDIRECT_URL": "https://simkivo.lab/api/auth/oidc/callback",
                 "SIMKIVO_OIDC_NAME": "Lab login", "SIMKIVO_OIDC_ADMIN_GROUPS": "hpc-admins",
                 "SIMKIVO_OIDC_ALLOWED_DOMAINS": "lab.example.com"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SIMKIVO_AUTH", raising=False)
    clusters = tmp_path / "clusters.yaml"
    clusters.write_text("clusters:\n  dev:\n    scheduler: slurm\n    transport: {type: local}\n")
    add_user(tmp_path / "data")
    idp = FakeIdP()

    def factory(settings, secret):
        return OIDC(settings, secret, http=httpx.AsyncClient(transport=httpx.MockTransport(idp.handler)))
    app = create_app(tmp_path / "data", str(clusters), oidc_factory=factory)
    with TestClient(app, base_url="https://testserver") as client:
        yield client, idp


def login(client, idp, next_path="/studies"):
    r = client.get("/api/auth/oidc/start", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["simkivo"]
    idp.nonce = q["nonce"][0]
    return client.get("/api/auth/oidc/callback", params={"code": "c0de", "state": q["state"][0]},
                      follow_redirects=False)


def test_sso_login_creates_the_user_and_a_session(sso):
    client, idp = sso
    assert client.get("/api/auth/config").json() == {"password": True, "oidc": {"name": "Lab login"}}
    r = login(client, idp)
    assert r.status_code == 200 and 'location.replace("/studies")' in r.text
    assert "simkivo_session" in r.headers["set-cookie"] and "samesite=strict" in r.headers["set-cookie"].lower()
    me = client.get("/api/auth/me").json()
    assert me == {"user": "alice", "name": "Alice Example", "email": "alice@lab.example.com",
                  "role": "member", "sso": True}
    tok = idp.token_requests[0]
    assert tok["grant_type"] == "authorization_code" and len(tok["code_verifier"]) > 40
    # the same account comes back as the same user; an admin group makes it an admin
    client.cookies.clear()
    idp.claims = {"groups": ["hpc-admins"]}
    login(client, idp)
    assert client.get("/api/auth/me").json()["role"] == "admin"
    # an SSO-only user has no password to log in with
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"username": "alice", "password": "x" * 12},
                    headers={"x-simkivo-csrf": "1"})
    assert r.status_code == 401


@pytest.mark.parametrize("change,reason", [
    ({"aud": "someone-else"}, "not valid"),
    ({"iss": "https://evil.example.com"}, "not valid"),
    ({"exp": 1}, "not valid"),
    ({"nonce": "replayed"}, "nonce"),
    ({"email": "mallory@other.example.org"}, "email domain"),
    ({"email_verified": False}, "email domain"),  # unverified address does not count
])
def test_bad_tokens_and_foreign_accounts_get_no_session(sso, change, reason):
    client, idp = sso
    idp.claims = change
    r = login(client, idp)
    assert r.status_code == 302 and r.headers["location"].startswith("/login?error=")
    assert reason.replace(" ", "%20") in r.headers["location"]
    assert client.get("/api/auth/me").status_code == 401


def test_forged_signature_and_mismatched_state_are_refused(sso):
    client, idp = sso
    idp.key = OTHER_KEY
    r = login(client, idp)
    assert "not%20valid" in r.headers["location"]
    idp.key = KEY
    client.get("/api/auth/oidc/start", follow_redirects=False)
    r = client.get("/api/auth/oidc/callback", params={"code": "c", "state": "guessed"}, follow_redirects=False)
    assert "does%20not%20match" in r.headers["location"]
    client.cookies.clear()  # no transaction cookie: a login started elsewhere
    r = client.get("/api/auth/oidc/callback", params={"code": "c", "state": "s"}, follow_redirects=False)
    assert "try%20again" in r.headers["location"]


def test_sso_links_to_a_password_user_by_the_email_an_admin_set(sso):
    client, idp = sso
    client.app.state.auth.update_user(USER, email="alice@lab.example.com")
    login(client, idp)
    assert client.get("/api/auth/me").json()["user"] == USER
    assert client.app.state.auth.get_user(USER).oidc_subject == f"{ISS}|u-123"


@pytest.mark.parametrize("path", ["//evil.example", "/\\evil.example", "/\t/evil.example", "/\n/evil.example",
                                  "https://evil.example", "javascript:alert(1)", ""])
def test_sso_returns_only_to_this_site(sso, path):
    client, idp = sso
    r = login(client, idp, path)
    assert r.status_code == 200 and 'location.replace("/")' in r.text and "evil" not in r.text


def test_the_page_after_sso_cannot_carry_a_script(sso):
    client, idp = sso
    r = login(client, idp, "/studies?a=1&q=</script><script>alert(1)</script>")
    assert r.status_code == 200 and r.text.count("<script>") == r.text.count("</script>") == 1
    # the script still goes to the very same address
    target = r.text.split("location.replace(")[1].split(")</script>")[0]
    assert json.loads(target) == "/studies?a=1&q=</script><script>alert(1)</script>"


def test_oidc_only_mode_refuses_passwords(sso, monkeypatch):
    client, _ = sso
    client.app.state.auth_mode = "oidc"
    assert client.get("/api/auth/config").json()["password"] is False
    r = client.post("/api/auth/login", json={"username": USER, "password": "correct horse battery"},
                    headers={"x-simkivo-csrf": "1"})
    assert r.status_code == 403


# Microsoft Entra ID -------------------------------------------------------------------------

TENANT = "11111111-2222-3333-4444-555555555555"
ENTRA = f"https://login.microsoftonline.com/{TENANT}/v2.0"
CSRF = {"x-simkivo-csrf": "1"}


@pytest.fixture
def entra(sso, monkeypatch):
    """The same app with an Entra ID issuer; tokens look like Entra ID's (no email_verified)."""
    client, idp = sso
    s = client.app.state.oidc.s
    s.issuer, s.name = ENTRA, "Microsoft"
    s.allowed_domains = s.admin_groups = frozenset()
    s.allowed_roles, s.admin_roles = frozenset({"Simkivo.User"}), frozenset({"Simkivo.Admin"})
    monkeypatch.setattr(f"{__name__}.ISS", ENTRA)
    base = {"iss": ENTRA, "tid": TENANT, "oid": "oid-alice", "email": "Alice@Lab.example.com",
            "preferred_username": "alice@lab.example.com", "roles": ["Simkivo.User"], "groups": []}

    def signin(**claims):
        client.cookies.clear()
        idp.claims = {**base, "email_verified": None, **claims}
        return login(client, idp)
    return client, idp, signin


def me(client):
    return client.get("/api/auth/me").json()


def test_entra_roles_decide_who_may_sign_in_and_who_is_admin(entra):
    client, _, signin = entra
    assert "no%20role" in signin(roles=None).headers["location"]
    assert "no%20role" in signin(roles=["Other"]).headers["location"]
    assert signin(email=None).status_code == 200  # no email is no obstacle
    assert me(client)["user"] == "alice" and me(client)["role"] == "member"
    signin(roles=["Simkivo.Admin"])  # the admin role alone lets in
    assert me(client)["role"] == "admin"
    signin()  # the role is gone: so is the administrator
    assert me(client)["role"] == "member"
    client.app.state.auth.set_role("alice", "admin")  # made one by hand: stays
    signin()
    assert me(client)["role"] == "admin"


def test_entra_accounts_are_known_by_object_id(entra):
    client, _, signin = entra
    auth = client.app.state.auth
    signin(sub="app-one")
    assert auth.get_user("alice").oidc_subject == f"{ENTRA}|oid:oid-alice"
    signin(sub="app-two", email="alice.new@lab.example.com")  # registered again, address changed
    assert me(client)["user"] == "alice" and auth.list_users() == ["alice", USER]
    auth.update_user("alice", oidc_subject=f"{ENTRA}|app-three")  # as earlier versions stored it
    signin(sub="app-three")
    assert me(client)["user"] == "alice"
    assert auth.get_user("alice").oidc_subject == f"{ENTRA}|oid:oid-alice"
    assert "object%20ID" in signin(oid=None).headers["location"]


def test_linking_by_email_ignores_case_but_not_an_unverified_domain(entra):
    client, _, signin = entra
    client.app.state.auth.update_user(USER, email="alice@LAB.example.com")
    signin(xms_edov=False)
    assert me(client)["user"] == "alice"
    signin(oid="oid-2", xms_edov=True)
    assert me(client)["user"] == USER


def test_group_overage_is_explained_when_groups_decide(entra, caplog):
    client, _, signin = entra
    over = {"groups": None, "_claim_names": {"groups": "src1"}}
    assert signin(**over).status_code == 200  # roles decide: only sharing by group is lost
    assert "too many groups" in caplog.text
    client.app.state.oidc.s.allowed_groups = frozenset({"g"})
    assert "too%20many%20groups" in signin(**over).headers["location"]


def test_provider_errors_show_the_code_and_log_the_rest(entra, caplog):
    client, _, _ = entra
    r = client.get("/api/auth/oidc/callback", follow_redirects=False, params={
        "error": "access_denied", "error_description": "AADSTS50105: <b>Your administrator</b>\nTrace: 1"})
    where = r.headers["location"]
    assert "not%20assigned" in where and "AADSTS50105" in where and "administrator%3C" not in where
    assert "Trace: 1" in caplog.text and "\nTrace" not in caplog.text
    r = client.get("/api/auth/oidc/callback", follow_redirects=False,
                   params={"error": "call +1 555 now", "error_description": "x"})
    assert "555" not in r.headers["location"]


def test_an_expired_client_secret_is_named(entra, monkeypatch):
    client, idp, signin = entra
    handler = idp.handler

    def broken(request):
        if request.url.path.endswith("/token"):
            return httpx.Response(401, json={"error": "invalid_client",
                                             "error_description": "AADSTS7000222: The provided client secret keys are expired."})
        return handler(request)
    client.app.state.oidc.http = httpx.AsyncClient(transport=httpx.MockTransport(broken))
    assert "secret%20has%20expired" in signin().headers["location"]


def test_a_name_with_data_left_is_not_given_to_someone_else(entra):
    client, _, signin = entra
    signin()
    token = client.post("/api/tokens", json={"name": "ci", "scopes": ["read"]}, headers=CSRF).json()["token"]
    client.app.state.auth.delete_user("alice")
    signin(oid="oid-other")
    assert me(client)["user"] == "alice2"
    client.cookies.clear()
    client.app.state.auth.set_password("alice", "x" * 12, create=True)  # an administrator may
    r = client.get("/api/runs", headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 401 and "revoked" in r.json()["detail"]


def test_sso_sessions_are_short_and_idle_users_tokens_pause(entra, monkeypatch):
    client, _, signin = entra
    assert "max-age=43200" in signin().headers["set-cookie"].lower()
    token = client.post("/api/tokens", json={"name": "ci", "scopes": ["read"]}, headers=CSRF).json()["token"]
    bearer = {"authorization": f"Bearer {token}"}
    auth = client.app.state.auth
    auth.update_user("alice", last_login_at=datetime.now(UTC) - timedelta(days=31))
    client.cookies.clear()
    r = client.get("/api/runs", headers=bearer)
    assert r.status_code == 401 and "paused" in r.json()["detail"]
    monkeypatch.setenv("SIMKIVO_OIDC_TOKEN_IDLE_DAYS", "0")
    assert client.get("/api/runs", headers=bearer).status_code == 200
    monkeypatch.delenv("SIMKIVO_OIDC_TOKEN_IDLE_DAYS")
    signin()  # signing in brings the token back
    client.cookies.clear()
    assert client.get("/api/runs", headers=bearer).status_code == 200


def test_a_disabled_user_is_out_everywhere(entra):
    client, _, signin = entra
    auth, state = client.app.state.auth, client.app.state
    signin()
    alice = dict(client.cookies)
    token = client.post("/api/tokens", json={"name": "ci", "scopes": ["read"]}, headers=CSRF).json()["token"]
    signin(oid="oid-boss", email="boss@lab.example.com", roles=["Simkivo.Admin"])
    assert client.post("/api/admin/users/boss/disable", headers=CSRF).status_code == 422  # not oneself
    assert client.post("/api/admin/users/nobody/disable", headers=CSRF).status_code == 404
    assert state.runner.may_use("alice", "dev")
    assert client.post("/api/admin/users/alice/disable", headers=CSRF).json() == {"id": "alice", "disabled": True}
    assert "alice" not in {u["id"] for u in client.get("/api/directory").json()["users"]}
    assert client.get("/api/admin/audit").json()[0]["action"] == "user.disable"
    assert not state.runner.may_use("alice", "dev")
    assert not state.terminal._keeps_account("alice", "dev")
    client.cookies.clear()
    r = client.get("/api/runs", headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 401 and "disabled" in r.json()["detail"]
    assert auth.verify(alice["simkivo_session"]) is None
    assert "disabled" in signin().headers["location"]
    auth.set_disabled("alice", False)
    assert auth.verify(alice["simkivo_session"]) is None  # old sessions stay ended
    assert signin().status_code == 200


def test_disabled_password_users_cannot_sign_in(sso):
    client, _ = sso
    client.app.state.auth.set_disabled(USER, True)
    r = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD}, headers=CSRF)
    assert r.status_code == 401


def test_event_streams_end_with_the_session():
    async def collect():
        up = iter([True, False])
        return [x async for x in Broker().stream(owner="a", heartbeat=0.01, alive=lambda: next(up))]
    out = asyncio.run(asyncio.wait_for(collect(), 5))
    assert out[0].startswith("retry") and len(out) >= 2


def test_doctor_checks_the_provider(monkeypatch):
    idp = FakeIdP()

    def check(**env):
        for k in [k for k in os.environ if k.startswith("SIMKIVO_OIDC_")]:
            monkeypatch.delenv(k)
        for k, v in env.items():
            monkeypatch.setenv(f"SIMKIVO_OIDC_{k}", v)
        return asyncio.run(check_oidc(httpx.AsyncClient(transport=httpx.MockTransport(idp.handler))))
    good = {"ISSUER": ISS, "CLIENT_ID": "c", "REDIRECT_URL": "https://s/api/auth/oidc/callback"}
    assert check().detail.startswith("not configured")
    assert check(ISSUER=ISS, CLIENT_ID="c").status == "fail"  # no redirect URL
    assert check(**good).status == "warn"  # anyone may sign in
    assert check(**good, ALLOWED_ROLES="u").status == "ok"
    assert check(**{**good, "ISSUER": "https://idp.example.com/other"}).status == "fail"
    monkeypatch.setattr(f"{__name__}.ISS", ENTRA)
    entra = {**good, "ISSUER": ENTRA}
    assert "SECRET" in check(**entra, ALLOWED_ROLES="u").detail
    assert "email" in check(**entra, CLIENT_SECRET="s", ALLOWED_DOMAINS="x.jp").detail
    assert check(**entra, CLIENT_SECRET="s", ALLOWED_ROLES="u").status == "ok"
