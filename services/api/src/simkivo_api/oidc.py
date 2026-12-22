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
SIMKIVO_OIDC_NAME (button label), SIMKIVO_OIDC_ALLOWED_ROLES / _ALLOWED_DOMAINS / _ALLOWED_GROUPS
(empty = any account the provider accepts), SIMKIVO_OIDC_ADMIN_ROLES / _ADMIN_GROUPS,
SIMKIVO_OIDC_ROLES_CLAIM (roles), SIMKIVO_OIDC_GROUPS_CLAIM (groups).

Microsoft Entra ID differs from other providers in ways that matter here:
- `sub` is different for every app registration, so accounts are known by their object ID (`oid`).
- `email` may be missing, can change and says nothing about being verified: decide who may sign in
  by app roles (the `roles` claim), not by email domain.
- `groups` is left out for people in more than 200 groups, with a pointer to another API instead.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

TXN_COOKIE = "simkivo_oidc"
TXN_TTL_S = 600
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384"]


log = logging.getLogger(__name__)


def local_path(path: str) -> str:
    """`path` if it is one of this site, else "/". Browsers read a backslash as a slash and drop tabs
    and line breaks, so "/\\host" and "/<tab>/host" lead to another site as "//host" does."""
    ok = path.startswith("/") and not path.startswith("//") and not re.search(r"[\\\x00-\x1f\x7f]", path)
    return path if ok else "/"


ENTRA_HOSTS = {"login.microsoftonline.com", "login.microsoftonline.us", "login.partner.microsoftonline.cn"}
# Entra ID's error codes that an administrator can act on
ENTRA_ERRORS = {
    "AADSTS50105": "this account is not assigned to Simkivo; ask an administrator",
    "AADSTS65001": "an administrator must first consent to Simkivo's permissions in Entra ID",
    "AADSTS90094": "an administrator must first consent to Simkivo's permissions in Entra ID",
    "AADSTS7000215": "Simkivo's client secret is wrong (the secret's value is needed, not its ID)",
    "AADSTS7000222": "Simkivo's client secret has expired; an administrator must make a new one",
    "AADSTS700016": "Simkivo's client ID is not known in this tenant",
}


class OIDCError(Exception):
    """Login failed; the message is safe to show. `detail` is for the log and the audit trail."""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


def _provider_error(what: str, error: str | None, description: str | None) -> OIDCError:
    """The provider's own words go to the log; the person sees its error code and what it means.
    (`description` can come from the address bar, so it is never shown.)"""
    detail = " ".join(f"{error or ''}: {description or ''}".split())[:300]
    m = re.search(r"AADSTS\d+", description or "")
    if m is None:
        code = error if error and re.fullmatch(r"[a-z_]{1,40}", error) else "unknown error"
        return OIDCError(f"{what}: {code}", detail)
    known = ENTRA_ERRORS.get(m[0])
    return OIDCError(f"{known} ({m[0]})" if known else f"{what}: {m[0]}", detail)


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
    allowed_roles: frozenset[str] = field(default_factory=frozenset)
    admin_roles: frozenset[str] = field(default_factory=frozenset)
    roles_claim: str = "roles"
    scopes: str = "openid email profile"

    @property
    def entra(self) -> bool:
        return urlsplit(self.issuer).hostname in ENTRA_HOSTS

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
                   groups_claim=e.get("SIMKIVO_OIDC_GROUPS_CLAIM") or "groups",
                   allowed_roles=_split(e.get("SIMKIVO_OIDC_ALLOWED_ROLES")),
                   admin_roles=_split(e.get("SIMKIVO_OIDC_ADMIN_ROLES")),
                   roles_claim=e.get("SIMKIVO_OIDC_ROLES_CLAIM") or "roles")


@dataclass
class Identity:
    subject: str  # "<issuer>|<sub>" (Entra ID: "<issuer>|oid:<oid>"): stable and unique across providers
    email: str | None
    name: str | None
    username: str | None  # preferred_username
    groups: frozenset[str]
    admin: bool
    legacy_subject: str | None = None  # how earlier versions stored the account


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
        next_path = local_path(next_path)
        url = meta["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": self.s.client_id,
            "redirect_uri": self.s.redirect_url, "scope": self.s.scopes, "state": state,
            "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
        txn = self._sign({"state": state, "nonce": nonce, "verifier": verifier,
                          "next": next_path, "exp": int(time.time()) + TXN_TTL_S})
        return url, txn

    async def finish(self, code: str | None, state: str | None, txn_cookie: str | None,
                     error: str | None = None, error_description: str | None = None) -> tuple[Identity, str]:
        """Verify the provider's answer; (identity, where to go back)."""
        if error:
            raise _provider_error("the identity provider refused the login", error, error_description)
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
            try:
                body = r.json()
            except ValueError:
                body = None
            if not isinstance(body, dict) or not body.get("error"):
                raise OIDCError(f"exchanging the login code failed: HTTP {r.status_code}")
            raise _provider_error("exchanging the login code failed", str(body["error"]),
                                  str(body.get("error_description") or ""))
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
        def values(claim: str) -> frozenset[str]:
            v = claims.get(claim) or []
            return frozenset(str(x) for x in (v if isinstance(v, list) else [v]))

        groups, roles = values(self.s.groups_claim), values(self.s.roles_claim)
        subject = legacy = f"{claims['iss']}|{claims['sub']}"
        if self.s.entra:
            if not claims.get("oid"):
                raise OIDCError("the ID token has no object ID (oid); Simkivo needs the profile scope")
            subject = f"{claims['iss']}|oid:{claims['oid']}"
        if "groups" in (claims.get("_claim_names") or {}) or claims.get("hasgroups"):
            if self.s.allowed_groups or self.s.admin_groups:
                raise OIDCError("this account is in too many groups for the sign-in to list them; an "
                                "administrator should send only the groups assigned to Simkivo, or use app roles")
            log.warning("single sign-on: %s is in too many groups to list, so none are known; send only "
                        "the groups assigned to the application", subject)
        email = claims.get("email")
        # an unverified address proves nothing (xms_edov: Entra ID's "the domain's owner is verified")
        if claims.get("email_verified") is False or str(claims.get("xms_edov", "1")).lower() in ("0", "false"):
            email = None
        ident = Identity(subject=subject, email=email,
                         name=claims.get("name"), username=claims.get("preferred_username"),
                         groups=groups, admin=bool(groups & self.s.admin_groups or roles & self.s.admin_roles),
                         legacy_subject=legacy if legacy != subject else None)
        if self.s.allowed_roles and not roles & (self.s.allowed_roles | self.s.admin_roles):
            raise OIDCError("this account has no role that may use Simkivo")
        if self.s.allowed_domains:
            if not email:
                raise OIDCError("the identity provider sent no verified email address, and only some "
                                "email domains may use Simkivo")
            if email.rsplit("@", 1)[-1].lower() not in {d.lower() for d in self.s.allowed_domains}:
                raise OIDCError("this account's email domain may not use Simkivo")
        if self.s.allowed_groups and not (groups & self.s.allowed_groups):
            raise OIDCError("this account is in no group that may use Simkivo")
        return ident
