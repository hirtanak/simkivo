import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from conftest import USER, add_user
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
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


def test_oidc_only_mode_refuses_passwords(sso, monkeypatch):
    client, _ = sso
    client.app.state.auth_mode = "oidc"
    assert client.get("/api/auth/config").json()["password"] is False
    r = client.post("/api/auth/login", json={"username": USER, "password": "correct horse battery"},
                    headers={"x-simkivo-csrf": "1"})
    assert r.status_code == 403
