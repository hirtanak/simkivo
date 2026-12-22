"""Personal access tokens for scripts, CI and MCP clients.

    Authorization: Bearer skv_<id>_<secret>

Only the SHA-256 of the secret is stored (32 random bytes: no slow hash needed). Scopes:
read (GET requests, MCP read tools), write (other requests; MCP proposes runs for approval in the
dashboard), admin (administrator endpoints; only for administrators). A token cannot create
tokens. Each token is limited to SIMKIVO_TOKEN_RATE requests per minute (120).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from .db import ApiToken, Database

PREFIX = "skv_"
SCOPES = ("read", "write", "admin")
DEFAULT_DAYS = 90


def max_days() -> int:
    return max(1, int(os.environ.get("SIMKIVO_TOKEN_MAX_DAYS", "365")))


def rate_per_minute() -> int:
    return max(1, int(os.environ.get("SIMKIVO_TOKEN_RATE", "120")))


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _aware(d: datetime | None) -> datetime | None:
    return d if d is None or d.tzinfo else d.replace(tzinfo=UTC)


@dataclass
class TokenIdentity:
    user: str
    token_id: str
    name: str
    scopes: set[str]


# why a token is refused -> (HTTP status, what the client is told)
REFUSALS = {"invalid": (401, "invalid token"), "revoked": (401, "token revoked"),
            "expired": (401, "token expired"),
            "disabled": (401, "the token's user is disabled"),
            "idle": (401, "token paused until its user signs in to the dashboard again"),
            "throttled": (429, "too many requests with this token")}


class TokenError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = REFUSALS[reason][0]


def refusal(reason: str) -> tuple[int, str]:
    """The response for a refused token. The text comes from REFUSALS, never from the exception,
    so nothing internal can reach the client."""
    if reason == "throttled":
        return 429, f"more than {rate_per_minute()} requests per minute with this token"
    return REFUSALS.get(reason, REFUSALS["invalid"])


class Tokens:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._touched: dict[str, float] = {}

    def create(self, user: str, name: str, scopes: list[str], days: int = DEFAULT_DAYS,
               is_admin: bool = False) -> tuple[ApiToken, str]:
        """A new token and its plain value (shown once)."""
        scopes = sorted(set(scopes))
        if not scopes or any(s not in SCOPES for s in scopes):
            raise ValueError(f"scopes must be some of {', '.join(SCOPES)}")
        if "admin" in scopes and not is_admin:
            raise PermissionError("only administrators can create tokens with the admin scope")
        if not 1 <= days <= max_days():
            raise ValueError(f"a token lasts 1 to {max_days()} days")
        name = name.strip()[:100] or "token"
        tid, secret = secrets.token_hex(6), secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        tok = ApiToken(id=tid, user_id=user, name=name, secret_hash=_hash(secret), scopes=scopes,
                       created_at=now, expires_at=now + timedelta(days=days))
        with self.db.session() as s:
            s.add(tok)
            s.commit()
            s.refresh(tok)
        return tok, f"{PREFIX}{tid}_{secret}"

    def list(self, user: str | None = None) -> list[ApiToken]:
        """A user's tokens, or everyone's (None), newest first."""
        with self.db.session() as s:
            q = select(ApiToken)
            if user is not None:
                q = q.where(ApiToken.user_id == user)
            return list(s.scalars(q.order_by(ApiToken.created_at.desc())))

    def get(self, token_id: str) -> ApiToken | None:
        with self.db.session() as s:
            return s.get(ApiToken, token_id)

    def revoke(self, token_id: str, user: str | None = None) -> ApiToken:
        """Revoke a token (of `user` when given: users revoke only their own)."""
        with self.db.session() as s:
            tok = s.get(ApiToken, token_id)
            if tok is None or (user is not None and tok.user_id != user):
                raise KeyError(token_id)
            tok.revoked_at = tok.revoked_at or datetime.now(UTC)
            s.commit()
            s.refresh(tok)
            return tok

    def verify(self, value: str) -> TokenIdentity:
        """The identity of a presented token; TokenError("invalid" | "revoked" |
        "expired") if it may not be used, TokenError("throttled") over the rate limit."""
        if not value.startswith(PREFIX) or value.count("_") < 2:
            raise TokenError("invalid")
        tid, secret = value[len(PREFIX):].split("_", 1)
        tok = self.get(tid)
        if tok is None or not hmac.compare_digest(tok.secret_hash, _hash(secret)):
            raise TokenError("invalid")
        now = datetime.now(UTC)
        if tok.revoked_at is not None:
            raise TokenError("revoked")
        if _aware(tok.expires_at) <= now:
            raise TokenError("expired")
        if self.throttled(tid):
            raise TokenError("throttled")
        # last use: written at most once a minute
        if time.monotonic() - self._touched.get(tid, -1e9) > 60:
            self._touched[tid] = time.monotonic()
            with self.db.session() as s:
                t = s.get(ApiToken, tid)
                t.last_used_at = now
                s.commit()
        return TokenIdentity(tok.user_id, tid, tok.name, set(tok.scopes))

    def throttled(self, tid: str, window_s: float = 60.0) -> bool:
        q, now = self._calls[tid], time.monotonic()
        while q and now - q[0] > window_s:
            q.popleft()
        if len(q) >= rate_per_minute():
            return True
        q.append(now)
        return False


def required_scope(method: str, path: str) -> str:
    """The scope a token needs for a request."""
    if path.startswith("/api/admin/"):
        return "admin"
    if method == "POST" and "/surrogates/" in path and path.endswith(("/predict", "/screen", "/field")):
        return "read"  # computes, changes nothing
    return "read" if method in ("GET", "HEAD", "OPTIONS") else "write"
