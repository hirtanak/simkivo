"""Checks shared by /api/readyz and `simkivo-api doctor`.

Each check returns Check(name, status ok|warn|fail, detail, fix). Readiness fails only on the
database and the data directory's free space; clusters and LLM providers are reported as degraded.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import text

DISK_WARN_MB, DISK_FAIL_MB = 2048, 256


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str = ""
    fix: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def worst(checks: list[Check]) -> str:
    s = {c.status for c in checks}
    return "fail" if "fail" in s else "warn" if "warn" in s else "ok"


# --- local -------------------------------------------------------------------------------

def check_db(db) -> Check:
    try:
        with db.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return Check("database", "ok", str(db.engine.url.database or db.engine.url))
    except Exception as e:  # noqa: BLE001
        return Check("database", "fail", f"{type(e).__name__}: {e}", "check SIMKIVO_DATA and file permissions")


def check_disk(path: Path, name: str = "disk") -> Check:
    try:
        free = shutil.disk_usage(path).free // 2**20
    except OSError as e:
        return Check(name, "fail", str(e))
    detail = f"{path}: {free / 1024:.1f} GiB free"
    if free < DISK_FAIL_MB:
        return Check(name, "fail", detail, "free space: old runs (Delete), var/log, var/backup")
    if free < DISK_WARN_MB:
        return Check(name, "warn", detail, "less than 2 GiB left")
    return Check(name, "ok", detail)


def check_private_file(path: Path, name: str, required: bool = True) -> Check:
    if not path.exists():
        return Check(name, "fail" if required else "warn", f"{path} missing",
                     "start the API once to create it" if required else f"create {path.name}")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        return Check(name, "warn", f"{path} is {oct(mode)} (others can read it)", f"chmod 600 {path}")
    return Check(name, "ok", f"{path} ({oct(mode)})")


def check_python() -> Check:
    v = sys.version_info
    return Check("python", "ok" if v >= (3, 12) else "fail", sys.version.split()[0],
                 "" if v >= (3, 12) else "Python 3.12 or later is required")


def check_migrations(db) -> Check:
    from . import migrate

    cur, head = migrate.current(db.engine), migrate.head()
    if cur == head:
        return Check("migrations", "ok", f"at {head}")
    return Check("migrations", "fail", f"at {cur}, latest {head}", "simkivo-api db upgrade")


def check_tls(cert: Path) -> Check:
    if not cert.exists():
        return Check("tls", "warn", f"{cert} missing", "the dashboard serves HTTPS with it (docs/SETUP.md)")
    try:
        from cryptography import x509

        end = x509.load_pem_x509_certificate(cert.read_bytes()).not_valid_after_utc
    except Exception as e:  # noqa: BLE001
        return Check("tls", "warn", f"cannot read {cert}: {e}")
    days = (end - datetime.now(UTC)).days
    if days < 0:
        return Check("tls", "fail", f"expired {end:%Y-%m-%d}", "renew the dashboard certificate")
    return Check("tls", "warn" if days < 30 else "ok", f"valid until {end:%Y-%m-%d} ({days} days)",
                 "renew soon" if days < 30 else "")


def check_backups(directory: Path, interval_h: float) -> Check:
    files = sorted(directory.glob("simkivo-*.db")) if directory.is_dir() else []
    if not files:
        return Check("backup", "warn", f"no backups in {directory}", "simkivo-api backup")
    age_h = (datetime.now().timestamp() - files[-1].stat().st_mtime) / 3600
    limit = max(interval_h, 24) * 2
    return Check("backup", "warn" if age_h > limit else "ok",
                 f"{len(files)} kept, newest {files[-1].name} ({age_h:.0f} h ago)",
                 "simkivo-api backup" if age_h > limit else "")


def check_writable(path: Path, name: str) -> Check:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("x")
        probe.unlink()
        return Check(name, "ok", str(path))
    except OSError as e:
        return Check(name, "fail", f"{path}: {e}")


async def check_oidc(http=None) -> Check:
    """Single sign-on: the settings, and that the provider answers for this issuer."""
    from urllib.parse import urlsplit

    from .oidc import OIDC, OIDCError, OIDCSettings

    try:
        s = OIDCSettings.from_env()
    except ValueError as e:
        return Check("oidc", "fail", str(e))
    if s is None:
        return Check("oidc", "ok", "not configured (password logins)")
    client = OIDC(s, b"", http=http)
    try:
        await client.metadata()
    except (OIDCError, httpx.HTTPError, ValueError) as e:
        return Check("oidc", "fail", f"{s.issuer}: {e or type(e).__name__}",
                     "SIMKIVO_OIDC_ISSUER must be the provider's exact issuer (Entra ID: "
                     "https://login.microsoftonline.com/<tenant ID>/v2.0), reachable over HTTPS")
    finally:
        if http is None:
            await client.http.aclose()
    url = urlsplit(s.redirect_url)
    if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1"):
        return Check("oidc", "warn", f"redirect URL {s.redirect_url}", "most providers accept only https://")
    if s.entra and not s.client_secret:
        return Check("oidc", "warn", "no SIMKIVO_OIDC_CLIENT_SECRET",
                     "Entra ID needs a client secret for a web application")
    if s.entra and s.allowed_domains:
        return Check("oidc", "warn", "sign-in limited by email domain",
                     "Entra ID's email addresses can be missing or changed: use SIMKIVO_OIDC_ALLOWED_ROLES")
    if not (s.allowed_roles or s.allowed_groups or s.allowed_domains):
        return Check("oidc", "warn", f"issuer {s.issuer}: every account the provider accepts may sign in",
                     "set SIMKIVO_OIDC_ALLOWED_ROLES (Entra ID) or _ALLOWED_GROUPS")
    return Check("oidc", "ok", f"issuer {s.issuer}")


def check_shipping() -> Check:
    """SIMKIVO_LOG_SHIP: how the logs reach a log store, and how long the files stay here."""
    from .logs import local_days, ship_kinds, ship_mode

    try:
        mode, kinds = ship_mode(), ship_kinds()
    except ValueError as e:
        return Check("log_shipping", "fail", str(e))
    days = local_days("api") if mode != "none" else None
    detail = {"none": "not shipped (files only)",
              "vector": f"by an agent reading the files (Vector): {','.join(kinds)}; files kept {days} days",
              "syslog": f"to syslog: {','.join(kinds)}; files kept {days} days"}[mode]
    warn = mode == "syslog" and not os.environ.get("SIMKIVO_LOG_SYSLOG")
    return Check("log_shipping", "fail" if warn else "ok", detail,
                 "set SIMKIVO_LOG_SYSLOG=tcp://host:port" if warn else "")


def check_syslog() -> Check | None:
    """SIMKIVO_LOG_SHIP=syslog: a TCP receiver must accept a connection (UDP cannot be checked)."""
    import socket
    from urllib.parse import urlsplit

    from .logs import ship_mode

    url = os.environ.get("SIMKIVO_LOG_SYSLOG", "").strip()
    try:
        if not url or ship_mode() != "syslog":
            return None
    except ValueError:
        return None
    u = urlsplit(url)
    if u.scheme not in ("tcp", "udp") or not u.hostname:
        return Check("syslog", "fail", f"SIMKIVO_LOG_SYSLOG={url!r}", "use tcp://host:port or udp://host:port")
    if u.scheme == "udp":
        return Check("syslog", "ok", f"{url} (UDP: not checked)")
    try:
        socket.create_connection((u.hostname, u.port or 514), timeout=5).close()
        return Check("syslog", "ok", f"{url} accepts connections")
    except OSError as e:
        return Check("syslog", "warn", f"{url}: {e}",
                     "start the receiver; logs stay in the files meanwhile")


# --- LLM ---------------------------------------------------------------------------------

async def check_llm(timeout: float = 5.0) -> list[Check]:
    from simkivo_llm import allowed_kinds, current_mode

    out = [Check("llm.mode", "ok", current_mode())]
    for kind in allowed_kinds():
        if kind == "ollama":
            url = os.environ.get("SIMKIVO_OLLAMA_URL", "http://localhost:11434").rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=timeout) as c:
                    r = await c.get(f"{url}/api/tags")
                    r.raise_for_status()
                n = len(r.json().get("models", []))
                out.append(Check("llm.ollama", "ok", f"{url}: {n} models"))
            except Exception as e:  # noqa: BLE001
                out.append(Check("llm.ollama", "warn", f"{url}: {type(e).__name__}",
                                 "start Ollama or set SIMKIVO_OLLAMA_URL (an SSH tunnel?)"))
        elif kind == "openai_compat" and (url := os.environ.get("SIMKIVO_OPENAI_COMPAT_URL", "").rstrip("/")):
            key = os.environ.get("SIMKIVO_OPENAI_COMPAT_KEY")
            try:
                async with httpx.AsyncClient(timeout=timeout) as c:
                    r = await c.get(f"{url}/models", headers={"Authorization": f"Bearer {key}"} if key else None)
                    r.raise_for_status()
                out.append(Check("llm.openai_compat", "ok", f"{url}: {len(r.json().get('data', []))} models"))
            except Exception as e:  # noqa: BLE001
                out.append(Check("llm.openai_compat", "warn", f"{url}: {type(e).__name__}",
                                 "start the server or correct SIMKIVO_OPENAI_COMPAT_URL"))
        elif kind in ("anthropic", "openai"):
            env = {"anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
                   "openai": ("OPENAI_API_KEY",)}[kind]
            have = [e for e in env if os.environ.get(e)]
            out.append(Check(f"llm.{kind}", "ok" if have else "warn",
                             f"{have[0]} set" if have else f"{' or '.join(env)} not set",
                             "" if have else f"set {env[0]} in local.env"))
    return out


# --- clusters ----------------------------------------------------------------------------

async def check_cluster(name: str, cluster, cloud_state: str | None = None,
                        source: Path | None = None, timeout: float = 10.0,
                        cfg=None) -> list[Check]:
    """SSH reachability and, with `source`, whether the deployed wrappers match it. A cloud
    cluster that is not running is not woken up."""
    from simkivo_scheduler.adapters.base import shell_path
    from simkivo_scheduler.check import MARKER, solvers_fingerprint

    cfg = cfg or cluster.cfg
    if cfg.provider != "onprem":
        state = cloud_state
        if state is None:
            try:
                state = str((await asyncio.wait_for(cluster.provider.detail(), timeout))["state"])
            except Exception as e:  # noqa: BLE001
                return [Check(f"cluster.{name}", "warn", f"cloud state unknown: {type(e).__name__}")]
        if "READY" not in state.upper():
            return [Check(f"cluster.{name}", "ok", f"{cfg.provider}: {state} (not checked while stopped)")]
    try:
        out = await asyncio.wait_for(cluster.transport.run(
            f"hostname; cat {shell_path(cfg.solvers_root)}/{MARKER} 2>/dev/null; true", check=True), timeout)
    except Exception as e:  # noqa: BLE001
        msg = str(e).splitlines()[0] if str(e) else type(e).__name__
        return [Check(f"cluster.{name}", "fail", f"ssh: {msg[:200]}",
                      f"simkivo-api doctor shows the transport; try `simkivo check {name}`")]
    lines = out.stdout.strip().splitlines()
    checks = [Check(f"cluster.{name}", "ok", f"ssh to {lines[0] if lines else '?'}")]
    if source is not None:
        local = solvers_fingerprint(source)
        remote = lines[1].split()[0] if len(lines) > 1 and lines[1].strip() else None
        if remote is None:
            checks.append(Check(f"solvers.{name}", "warn", "version unknown (deployed before 0.4.1, "
                                "or mounted read-only)", f"simkivo deploy-solvers {name}"))
        elif remote != local:
            checks.append(Check(f"solvers.{name}", "warn", f"deployed {remote}, local {local}",
                                f"Deploy solvers on the Clusters page, or simkivo deploy-solvers {name}"))
        else:
            checks.append(Check(f"solvers.{name}", "ok", f"up to date ({local})"))
    return checks
