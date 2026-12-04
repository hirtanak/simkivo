"""Login with an OpenID Connect provider (Microsoft Entra ID, Keycloak, Google, ...).

Authorization Code flow with PKCE; the code is exchanged by the API (with the client secret
when one is configured). The ID token is verified against the provider's published keys:
signature, issuer, audience, expiry and the nonce of this login.

The login's own state (state, nonce, PKCE verifier, where to go back) travels in a short-lived
HMAC-signed cookie with SameSite=Lax: the provider sends the browser back with a cross-site
redirect, on which SameSite=Strict cookies are not sent. The session cookie itself stays Strict;
the callback therefore answers with a small same-site page that moves on.

Settings (local.env): SIMKIVO_OIDC_ISSUER, SIMKIVO_OIDC_CLIENT_ID, SIMKIVO_OIDC_CLIENT_SECRET
(optional with PKCE), SIMKIVO_OIDC_REDIRECT_URL (https://<server>:8443/api/auth/oidc/callback),
SIMKIVO_OIDC_NAME (button label), SIMKIVO_OIDC_ALLOWED_DOMAINS / _ALLOWED_GROUPS (empty = any
account the provider accepts), SIMKIVO_OIDC_ADMIN_GROUPS, SIMKIVO_OIDC_GROUPS_CLAIM (groups).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

TXN_COOKIE = "simkivo_oidc"
TXN_TTL_S = 600
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384"]


class OIDCError(Exception):
    """Login failed; the message is safe to show."""


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _split(v: str | None) -> frozenset[str]:
    return frozenset(x.strip() for x in (v or "").split(",") if x.strip())


@dataclass
class OIDCSettings:
    issuer: str
    client_id: str
    redirect_url: str
    client_secret: str | None = None
    name: str = "single sign-on"
    allowed_domains: frozenset[str] = field(default_factory=frozenset)
    allowed_groups: frozenset[str] = field(default_factory=frozenset)
    admin_groups: frozenset[str] = field(default_factory=frozenset)
    groups_claim: str = "groups"
    scopes: str = "openid email profile"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> OIDCSettings | None:
        e = os.environ if env is None else env
        if not (e.get("SIMKIVO_OIDC_ISSUER") and e.get("SIMKIVO_OIDC_CLIENT_ID")):
            return None
        if not e.get("SIMKIVO_OIDC_REDIRECT_URL"):
            raise ValueError("SIMKIVO_OIDC_REDIRECT_URL is required with SIMKIVO_OIDC_ISSUER")
        return cls(issuer=e["SIMKIVO_OIDC_ISSUER"].rstrip("/"), client_id=e["SIMKIVO_OIDC_CLIENT_ID"],
                   redirect_url=e["SIMKIVO_OIDC_REDIRECT_URL"],
                   client_secret=e.get("SIMKIVO_OIDC_CLIENT_SECRET") or None,
                   name=e.get("SIMKIVO_OIDC_NAME") or "single sign-on",
                   allowed_domains=_split(e.get("SIMKIVO_OIDC_ALLOWED_DOMAINS")),
                   allowed_groups=_split(e.get("SIMKIVO_OIDC_ALLOWED_GROUPS")),
                   admin_groups=_split(e.get("SIMKIVO_OIDC_ADMIN_GROUPS")),
                   groups_claim=e.get("SIMKIVO_OIDC_GROUPS_CLAIM") or "groups")


@dataclass
class Identity:
    subject: str  # "<issuer>|<sub>": stable and unique across providers
    email: str | None
    name: str | None
    username: str | None  # preferred_username
    groups: frozenset[str]
    admin: bool


class OIDC:
    def __init__(self, settings: OIDCSettings, secret: bytes,
                 http: httpx.AsyncClient | None = None) -> None:
        self.s, self.secret = settings, secret
        self.http = http or httpx.AsyncClient(timeout=15)
        self._meta: dict[str, Any] | None = None
        self._jwks: tuple[float, jwt.PyJWKSet] | None = None

    async def metadata(self) -> dict[str, Any]:
        if self._meta is None:
            r = await self.http.get(f"{self.s.issuer}/.well-known/openid-configuration")
            if r.status_code != 200:
                raise OIDCError(f"the identity provider's discovery document: HTTP {r.status_code}")
            meta = r.json()
            if meta.get("issuer", "").rstrip("/") != self.s.issuer:
                raise OIDCError("the discovery document names another issuer")
            self._meta = meta
        return self._meta

    async def _keys(self, refresh: bool = False) -> jwt.PyJWKSet:
        if self._jwks is None or refresh or time.time() - self._jwks[0] > 3600:
            r = await self.http.get((await self.metadata())["jwks_uri"])
            if r.status_code != 200:
                raise OIDCError(f"the identity provider's keys: HTTP {r.status_code}")
            self._jwks = (time.time(), jwt.PyJWKSet.from_dict(r.json()))
        return self._jwks[1]

    # the login transaction (cookie) ------------------------------------------------------

    def _sign(self, data: dict) -> str:
        payload = _b64(json.dumps(data).encode())
        return f"{payload}.{_b64(hmac.new(self.secret, b'oidc.' + payload.encode(), hashlib.sha256).digest())}"

    def _unsign(self, token: str | None) -> dict | None:
        if not token or "." not in token:
            return None
        payload, sig = token.rsplit(".", 1)
        good = _b64(hmac.new(self.secret, b"oidc." + payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(_unb64(payload))
        return data if data.get("exp", 0) >= time.time() else None

    async def start(self, next_path: str = "/") -> tuple[str, str]:
        """(URL to send the browser to, value of the transaction cookie)."""
        meta = await self.metadata()
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        if not next_path.startswith("/") or next_path.startswith("//"):
            next_path = "/"  # only paths of this site
        url = meta["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": self.s.client_id,
            "redirect_uri": self.s.redirect_url, "scope": self.s.scopes, "state": state,
            "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
        txn = self._sign({"state": state, "nonce": nonce, "verifier": verifier,
                          "next": next_path, "exp": int(time.time()) + TXN_TTL_S})
        return url, txn

    async def finish(self, code: str | None, state: str | None, txn_cookie: str | None,
                     error: str | None = None) -> tuple[Identity, str]:
        """Verify the provider's answer; (identity, where to go back)."""
        if error:
            raise OIDCError(f"the identity provider refused the login: {error}")
        txn = self._unsign(txn_cookie)
        if txn is None:
            raise OIDCError("the login took too long or started elsewhere; try again")
        if not code or not state or not hmac.compare_digest(state, txn["state"]):
            raise OIDCError("the login answer does not match this login; try again")
        meta = await self.metadata()
        form = {"grant_type": "authorization_code", "code": code,
                "redirect_uri": self.s.redirect_url, "client_id": self.s.client_id,
                "code_verifier": txn["verifier"]}
        if self.s.client_secret:
            form["client_secret"] = self.s.client_secret
        r = await self.http.post(meta["token_endpoint"], data=form)
        if r.status_code != 200:
            raise OIDCError(f"exchanging the login code failed: HTTP {r.status_code}")
        id_token = r.json().get("id_token")
        if not id_token:
            raise OIDCError("the identity provider returned no ID token")
        claims = await self.verify(id_token, txn["nonce"])
        return self.identity(claims), txn["next"]

    async def verify(self, id_token: str, nonce: str) -> dict[str, Any]:
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
            keys = await self._keys()
            try:
                key = keys[kid] if kid else keys.keys[0]
            except KeyError:  # the provider rotated its keys
                key = (await self._keys(refresh=True))[kid]
            claims = jwt.decode(id_token, key=key.key, algorithms=ALGORITHMS,
                                audience=self.s.client_id, issuer=(await self.metadata())["issuer"],
                                options={"require": ["exp", "iat", "sub", "iss", "aud"]}, leeway=60)
        except (jwt.PyJWTError, KeyError) as e:
            raise OIDCError(f"the ID token is not valid: {e}") from e
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OIDCError("the ID token belongs to another login (nonce)")
        return claims

    def identity(self, claims: dict[str, Any]) -> Identity:
        groups = claims.get(self.s.groups_claim) or []
        groups = frozenset(str(g) for g in (groups if isinstance(groups, list) else [groups]))
        email = claims.get("email")
        if email and claims.get("email_verified") is False:
            email = None  # an unverified address proves nothing
        ident = Identity(subject=f"{claims['iss']}|{claims['sub']}", email=email,
                         name=claims.get("name"), username=claims.get("preferred_username"),
                         groups=groups, admin=bool(groups & self.s.admin_groups))
        if self.s.allowed_domains and not (
                email and email.rsplit("@", 1)[-1].lower() in {d.lower() for d in self.s.allowed_domains}):
            raise OIDCError("this account's email domain may not use Simkivo")
        if self.s.allowed_groups and not (groups & self.s.allowed_groups):
            raise OIDCError("this account is in no group that may use Simkivo")
        return ident
