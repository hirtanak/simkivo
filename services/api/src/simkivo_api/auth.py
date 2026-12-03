"""Password login with signed session cookies.

- Passwords: scrypt (stdlib), stored as "scrypt$n$r$p$salt$hash".
- Sessions: stateless HMAC-signed cookie {user, version, expiry}; bumping a user's
  session_version (password change) invalidates all their sessions.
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
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, ChatSession, Database, Run

COOKIE = "simkivo_session"
CSRF_HEADER = "x-simkivo-csrf"
SESSION_TTL_S = 7 * 24 * 3600
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # login name = owner_id
    password_hash: Mapped[str] = mapped_column(String(300))
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=lambda: datetime.now(UTC))


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${_b64(salt)}${_b64(h)}"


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
        Base.metadata.create_all(db.engine)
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
            s.commit()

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
        # verify even for unknown users so timing does not reveal which names exist
        ok = verify_password(password, u.password_hash if u else hash_password("x" * 12)) and u is not None
        if not ok:
            self._fails[client].append(time.monotonic())
            return None
        self._fails.pop(client, None)
        return self.issue(u)

    def issue(self, u: User) -> str:
        payload = _b64(json.dumps({"u": u.id, "v": u.session_version,
                                   "exp": int(time.time()) + SESSION_TTL_S}).encode())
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
        if u is None or u.session_version != data.get("v"):
            return None
        return u.id
