"""Password login with signed session cookies.

- Passwords: scrypt (stdlib), stored as "scrypt$n$r$p$salt$hash".
- Sessions: stateless HMAC-signed cookie {user, version, expiry}; bumping a user's
  session_version (password change) invalidates all their sessions.
- Single sign-on: shorter sessions (SIMKIVO_OIDC_SESSION_HOURS), so that an account ended at the
  identity provider also ends here; its API tokens pause when the person has not signed in for
  SIMKIVO_OIDC_TOKEN_IDLE_DAYS.
- An administrator can disable a user: nothing of theirs works any more, their data stays.
- CSRF: state-changing requests must carry the X-SIMKIVO-CSRF header. Browsers cannot add a
  custom header cross-site without a CORS preflight, which this API never grants; together
  with SameSite=Strict cookies this blocks cross-site requests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import DateTime, Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import ApiToken, Base, ChatSession, Database, Run
from .terminal_accounts import forget_user

COOKIE = "simkivo_session"
CSRF_HEADER = "x-simkivo-csrf"
SESSION_TTL_S = 7 * 24 * 3600


def sso_session_s() -> int:
    """How long a single sign-on lasts (SIMKIVO_OIDC_SESSION_HOURS, 12)."""
    return max(60, min(SESSION_TTL_S, int(float(os.environ.get("SIMKIVO_OIDC_SESSION_HOURS") or 12) * 3600)))


def token_idle_days() -> float:
    """API tokens of single sign-on users pause after so many days without a sign-in (0 = never)."""
    return max(0.0, float(os.environ.get("SIMKIVO_OIDC_TOKEN_IDLE_DAYS") or 30))


_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # login name = owner_id
    password_hash: Mapped[str] = mapped_column(String(300))  # "" = no password (OIDC only)
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str] = mapped_column(String(20), default="member")  # member | admin
    # who made them an administrator: manual (dashboard, CLI) or sso (their group or role at the
    # identity provider; taken away again at the first sign-in without it)
    role_source: Mapped[str] = mapped_column(String(10), default="manual")
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # "<issuer>|<sub>" (Entra ID: "<issuer>|oid:<oid>") of the identity provider's account; None for password-only users
    oidc_subject: Mapped[str | None] = mapped_column(String(500), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=lambda: datetime.now(UTC))


class UserGroup(Base):
    """A user's groups: from the identity provider at each sign-on, or set with the CLI."""

    __tablename__ = "user_groups"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group: Mapped[str] = mapped_column(String(200), primary_key=True)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${_b64(salt)}${_b64(h)}"


# checked for logins without a password (unknown names, single sign-on users): the same work as a real
# check, and no password matches it
_NO_PASSWORD = f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${_b64(bytes(16))}${_b64(bytes(32))}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    got = hashlib.scrypt(password.encode(), salt=_unb64(salt), dklen=32, n=int(n), r=int(r), p=int(p))
    return hmac.compare_digest(got, _unb64(h))


def load_secret(data_dir: Path) -> bytes:
    """Per-installation signing key, created on first start with owner-only permissions."""
    path = data_dir / "secret.key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    return path.read_bytes()


class Auth:
    def __init__(self, db: Database, secret: bytes) -> None:
        self.db, self.secret = db, secret
        self._fails: dict[str, deque[float]] = defaultdict(deque)

    # users ---------------------------------------------------------------------------

    def get_user(self, name: str) -> User | None:
        with self.db.session() as s:
            return s.get(User, name)

    def set_password(self, name: str, password: str, create: bool = False) -> User:
        if len(password) < 10:
            raise ValueError("password must be at least 10 characters")
        with self.db.session() as s:
            u = s.get(User, name)
            if u is None:
                if not create:
                    raise KeyError(name)
                u = User(id=name, password_hash=hash_password(password), session_version=1)
                s.add(u)
            else:
                u.password_hash = hash_password(password)
                u.session_version += 1  # log out everywhere
            s.commit()
            s.refresh(u)
            return u

    def delete_user(self, name: str) -> None:
        with self.db.session() as s:
            u = s.get(User, name)
            if u is None:
                raise KeyError(name)
            s.delete(u)
            s.query(UserGroup).filter(UserGroup.user_id == name).delete()
            forget_user(s, name)
            for t in s.scalars(select(ApiToken).where(ApiToken.user_id == name, ApiToken.revoked_at.is_(None))):
                t.revoked_at = datetime.now(UTC)  # not for a later user of the same name
            s.commit()

    def login_oidc(self, ident) -> User:
        """The user of a verified OIDC identity: the one linked to it, else a password user
        whose email an administrator set to the identity's (linked now), else a new user named
        after the email's local part or preferred username. Admin while the identity is in an
        admin group or role; a role set by hand (dashboard, CLI) stays. PermissionError if disabled."""
        with self.db.session() as s:
            u = s.query(User).filter(User.oidc_subject == ident.subject).one_or_none()
            if u is None and ident.legacy_subject:
                u = s.query(User).filter(User.oidc_subject == ident.legacy_subject).one_or_none()
            if u is None and ident.email:
                found = s.query(User).filter(func.lower(User.email) == ident.email.lower(),
                                             User.oidc_subject.is_(None)).all()
                if len(found) > 1:
                    raise PermissionError("several users have this account's email; ask an administrator")
                u = found[0] if found else None
            if u is not None and u.disabled_at is not None:
                raise PermissionError("this user is disabled; ask an administrator")
            if u is None:
                base = re.sub(r"[^a-z0-9._-]", "", (ident.email or ident.username or "user")
                              .split("@")[0].lower())[:56] or "user"
                name, i = base, 1
                while self._name_used(s, name):
                    i += 1
                    name = f"{base}{i}"
                u = User(id=name, password_hash="", session_version=1, role="member")
                s.add(u)
            u.oidc_subject = ident.subject
            u.email = ident.email or u.email
            u.display_name = ident.name or u.display_name
            if ident.admin and u.role != "admin":
                u.role, u.role_source = "admin", "sso"
            elif not ident.admin and u.role == "admin" and u.role_source == "sso":
                u.role, u.role_source = "member", "manual"
            u.last_login_at = datetime.now(UTC)
            s.commit()
            s.refresh(u)
        self.set_groups(u.id, ident.groups)  # the provider's groups as of this sign-on
        return u

    @staticmethod
    def _name_used(s, name: str) -> bool:
        """A user has this name, or had it and left something behind (runs, studies, tokens, shares):
        someone else must not come into it."""
        if s.get(User, name) is not None:
            return True
        for table in Base.metadata.sorted_tables:
            c = table.c
            mine = [c[k] == name for k in ("owner_id", "user_id") if k in c]
            if "principal" in c:
                mine.append((c.principal == name) & (c.principal_type == "user"))
            if any(s.execute(select(table).where(m).limit(1)).first() is not None for m in mine):
                return True
        return False

    def active(self, name: str) -> bool:
        u = self.get_user(name)
        return u is not None and u.disabled_at is None

    def is_disabled(self, name: str) -> bool:
        u = self.get_user(name)
        return u is not None and u.disabled_at is not None

    def is_admin(self, name: str) -> bool:
        u = self.get_user(name)
        return u is not None and u.role == "admin" and u.disabled_at is None

    def tokens_paused(self, u: User) -> bool:
        """A single sign-on user who has not signed in for a while may have left."""
        days = token_idle_days()
        if not u.oidc_subject or not days or u.last_login_at is None:
            return False
        last = u.last_login_at if u.last_login_at.tzinfo else u.last_login_at.replace(tzinfo=UTC)
        return datetime.now(UTC) - last > timedelta(days=days)

    def set_role(self, name: str, role: str) -> User:
        return self.update_user(name, role=role, role_source="manual")

    def set_disabled(self, name: str, disabled: bool) -> User:
        """Their sessions, API tokens, terminals and accounts on clusters stop working; their runs
        and data stay. Enabling gives the API tokens back, not the sessions."""
        with self.db.session() as s:
            u = s.get(User, name)
            if u is None:
                raise KeyError(name)
            if disabled and u.disabled_at is None:
                u.disabled_at = datetime.now(UTC)
                u.session_version += 1
            elif not disabled:
                u.disabled_at = None
            s.commit()
            s.refresh(u)
            return u

    def groups(self, name: str) -> set[str]:
        with self.db.session() as s:
            return {g.group for g in s.query(UserGroup).filter(UserGroup.user_id == name)}

    def users_in(self, group: str) -> set[str]:
        with self.db.session() as s:
            return {g.user_id for g in s.query(UserGroup).filter(UserGroup.group == group)}

    def set_groups(self, name: str, groups) -> None:
        with self.db.session() as s:
            s.query(UserGroup).filter(UserGroup.user_id == name).delete()
            for g in sorted(set(groups)):
                s.add(UserGroup(user_id=name, group=g))
            s.commit()

    def directory(self) -> dict[str, list]:
        """Users and groups to share with (names only)."""
        with self.db.session() as s:
            users = [{"id": u.id, "name": u.display_name or u.id}
                     for u in s.query(User).filter(User.disabled_at.is_(None)).order_by(User.id)]
            groups = sorted({g.group for g in s.query(UserGroup)})
        return {"users": users, "groups": groups}

    def update_user(self, name: str, **fields) -> User:
        with self.db.session() as s:
            u = s.get(User, name)
            if u is None:
                raise KeyError(name)
            for k, v in fields.items():
                setattr(u, k, v)
            s.commit()
            s.refresh(u)
            return u

    def list_users(self) -> list[str]:
        with self.db.session() as s:
            return [u.id for u in s.query(User).order_by(User.id)]

    def claim(self, name: str, previous_owner: str = "local") -> int:
        """Hand runs/chats created before login existed to a real user."""
        n = 0
        with self.db.session() as s:
            for model in (Run, ChatSession):
                rows = s.query(model).filter(model.owner_id == previous_owner).all()
                for row in rows:
                    row.owner_id = name
                n += len(rows)
            s.commit()
        return n

    # login ---------------------------------------------------------------------------

    def throttled(self, client: str, window_s: float = 600, limit: int = 5) -> bool:
        q = self._fails[client]
        now = time.monotonic()
        while q and now - q[0] > window_s:
            q.popleft()
        return len(q) >= limit

    def login(self, client: str, name: str, password: str) -> str | None:
        u = self.get_user(name)
        # verify even for unknown users so timing does not reveal which names exist; users
        # without a password (OIDC only) never match
        stored = u.password_hash if u and u.password_hash else _NO_PASSWORD
        ok = verify_password(password, stored) and u is not None and bool(u.password_hash)
        ok = ok and u.disabled_at is None
        if not ok:
            self._fails[client].append(time.monotonic())
            return None
        self._fails.pop(client, None)
        self.update_user(u.id, last_login_at=datetime.now(UTC))
        return self.issue(u)

    def issue(self, u: User, ttl_s: int = SESSION_TTL_S) -> str:
        payload = _b64(json.dumps({"u": u.id, "v": u.session_version,
                                   "exp": int(time.time()) + ttl_s}).encode())
        sig = _b64(hmac.new(self.secret, payload.encode(), hashlib.sha256).digest())
        return f"{payload}.{sig}"

    def verify(self, token: str | None) -> str | None:
        if not token or "." not in token:
            return None
        payload, sig = token.rsplit(".", 1)
        good = _b64(hmac.new(self.secret, payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        try:
            data = json.loads(_unb64(payload))
        except ValueError:
            return None
        if data.get("exp", 0) < time.time():
            return None
        u = self.get_user(data.get("u", ""))
        if u is None or u.disabled_at is not None or u.session_version != data.get("v"):
            return None
        return u.id
