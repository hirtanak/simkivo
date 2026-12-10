"""`simkivo-api user ...`: manage dashboard logins (works while the server is running).
`simkivo-api token ...`: API tokens for scripts and MCP clients.
`simkivo-api db ...`: show or apply schema migrations.
`simkivo-api backup`: copy the database (safe while the server runs).
`simkivo-api doctor`: check the installation, configuration and clusters.
`simkivo-api logs backfill`: send the local log files' records a log store lacks."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
from pathlib import Path

from .audit import Audit
from .auth import Auth, load_secret
from .db import Database


def _data_dir() -> Path:
    data_dir = Path(os.environ.get("SIMKIVO_DATA", "var"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _auth() -> Auth:
    data_dir = _data_dir()
    return Auth(Database(f"sqlite:///{data_dir / 'simkivo.db'}"), load_secret(data_dir))


def _cli_audit(db: Database, action: str, target_type: str, target_id: str, **detail) -> None:
    Audit(db).record(action, actor=f"cli:{getpass.getuser()}", via="cli", target_type=target_type,
                     target_id=target_id, **detail)


def db_command(argv: list[str]) -> int:
    from sqlalchemy import create_engine

    from . import migrate

    ap = argparse.ArgumentParser(prog="simkivo-api db")
    ap.add_argument("cmd", choices=["current", "upgrade", "history"])
    args = ap.parse_args(argv)
    if args.cmd == "history":
        print("\n".join(migrate.history()))
        return 0
    engine = create_engine(f"sqlite:///{_data_dir() / 'simkivo.db'}")
    if args.cmd == "current":
        rev = migrate.current(engine)
        print(f"{rev or '(none)'} (latest: {migrate.head()})")
    else:
        print(f"at {migrate.upgrade(engine)}")
    return 0


def _password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\n")
    pw = getpass.getpass("New password (10+ chars): ")
    if pw != getpass.getpass("Repeat: "):
        sys.exit("passwords do not match")
    return pw


def user_command(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="simkivo-api user")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="create a login")
    a.add_argument("name")
    a.add_argument("--claim-local", action="store_true",
                   help="take over runs and chats created before logins existed")
    a.add_argument("--password-stdin", action="store_true")
    p = sub.add_parser("passwd", help="change a password (logs the user out everywhere)")
    p.add_argument("name")
    p.add_argument("--password-stdin", action="store_true")
    d = sub.add_parser("delete", help="remove a login (their runs and chats stay)")
    d.add_argument("name")
    sub.add_parser("list")
    r = sub.add_parser("role", help="make a user an administrator or a member")
    r.add_argument("name")
    r.add_argument("role", choices=["admin", "member"])
    e = sub.add_parser("email", help="set the email a single sign-on account is linked by")
    e.add_argument("name")
    e.add_argument("email")
    g = sub.add_parser("groups", help="set a local user's groups (single sign-on users get theirs at sign-in)")
    g.add_argument("name")
    g.add_argument("groups", help="comma-separated, empty to clear")
    args = ap.parse_args(argv)

    auth = _auth()
    try:
        if args.cmd == "list":
            users = [auth.get_user(n) for n in auth.list_users()]
            print("\n".join(f"{u.id}\t{u.role}\t{u.email or '-'}\t"
                            f"{'sso' if u.oidc_subject else ''}{'+password' if u.password_hash else ''}"
                            for u in users) or "(no users)")
        elif args.cmd == "role":
            auth.update_user(args.name, role=args.role)
            print(f"{args.name} is now {args.role}")
        elif args.cmd == "groups":
            if auth.get_user(args.name) is None:
                raise KeyError(args.name)
            groups = {x.strip() for x in args.groups.split(",") if x.strip()}
            auth.set_groups(args.name, groups)
            print(f"{args.name}: {', '.join(sorted(groups)) or '(no groups)'}")
        elif args.cmd == "email":
            auth.update_user(args.name, email=args.email)
            print(f"{args.name} will be linked to the single sign-on account with {args.email}")
        elif args.cmd == "add":
            if auth.get_user(args.name):
                sys.exit(f"user {args.name!r} exists; use passwd")
            auth.set_password(args.name, _password(args), create=True)
            print(f"created {args.name}")
            if args.claim_local:
                print(f"assigned {auth.claim(args.name)} existing runs/chats to {args.name}")
        elif args.cmd == "delete":
            auth.delete_user(args.name)
            print(f"deleted {args.name}")
        elif args.cmd == "passwd":
            auth.set_password(args.name, _password(args))
            print(f"password changed; existing sessions of {args.name} are logged out")
    except (ValueError, KeyError) as e:
        sys.exit(f"error: {e}")
    if args.cmd != "list":
        detail = {k: v for k, v in vars(args).items()
                  if k in ("role", "email", "groups", "claim_local") and v not in (None, False)}
        _cli_audit(auth.db, f"user.{args.cmd}", "user", args.name, **detail)
    return 0


def token_command(argv: list[str]) -> int:
    from .tokens import DEFAULT_DAYS, SCOPES, Tokens

    ap = argparse.ArgumentParser(prog="simkivo-api token")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="make a token for USER (printed once)")
    c.add_argument("user")
    c.add_argument("--name", default="cli")
    c.add_argument("--scopes", default="read", help=f"comma-separated: {', '.join(SCOPES)}")
    c.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ls = sub.add_parser("list", help="tokens (of USER, or everyone's)")
    ls.add_argument("user", nargs="?")
    r = sub.add_parser("revoke")
    r.add_argument("token_id")
    args = ap.parse_args(argv)

    auth = _auth()
    tokens = Tokens(auth.db)
    try:
        if args.cmd == "create":
            u = auth.get_user(args.user)
            if u is None:
                raise KeyError(f"no user {args.user!r}")
            tok, value = tokens.create(args.user, args.name, args.scopes.split(","), args.days,
                                       is_admin=u.role == "admin")
            _cli_audit(auth.db, "token.create", "token", tok.id, user=args.user, scopes=tok.scopes)
            print(value)
            print(f"token {tok.id} for {args.user} ({', '.join(tok.scopes)}), expires "
                  f"{tok.to_dict()['expires_at'][:10]}; it is shown only now", file=sys.stderr)
        elif args.cmd == "list":
            rows = tokens.list(args.user)
            for t in rows:
                d = t.to_dict()
                state = "revoked" if d["revoked_at"] else f"expires {d['expires_at'][:10]}"
                print(f"{t.id}\t{t.user_id}\t{t.name}\t{','.join(t.scopes)}\t{state}\t"
                      f"last used {(d['last_used_at'] or '-')[:16]}")
            if not rows:
                print("(no tokens)")
        elif args.cmd == "revoke":
            t = tokens.revoke(args.token_id)
            _cli_audit(auth.db, "token.revoke", "token", t.id, user=t.user_id)
            print(f"revoked {t.id} ({t.user_id}: {t.name})")
    except (ValueError, KeyError, PermissionError) as e:
        sys.exit(f"error: {str(e).strip(chr(39))}")
    return 0


def backup_command(argv: list[str]) -> int:
    from . import backup

    data_dir = _data_dir()
    ap = argparse.ArgumentParser(prog="simkivo-api backup")
    ap.add_argument("--dir", type=Path, default=backup.backup_dir(data_dir))
    ap.add_argument("--keep", type=int, default=backup.keep_default(),
                    help="backups to keep (oldest removed)")
    args = ap.parse_args(argv)
    db_file = data_dir / "simkivo.db"
    if not db_file.exists():
        sys.exit(f"error: {db_file} not found (SIMKIVO_DATA?)")
    path = backup.backup(db_file, args.dir, args.keep)
    _cli_audit(Database(f"sqlite:///{db_file}"), "backup.create", "backup", path.name)
    print(path)
    return 0


def logs_command(argv: list[str]) -> int:
    from . import logship
    from .logs import log_dir, ship_kinds

    ap = argparse.ArgumentParser(prog="simkivo-api logs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill", help="send the records a VictoriaLogs lacks (by log_id), e.g. "
                                        "after switching SIMKIVO_LOG_SHIP")
    b.add_argument("--to", required=True, help="VictoriaLogs, e.g. http://victorialogs:9428")
    b.add_argument("--since", help="only records from this time (ISO date or date-time, UTC)")
    b.add_argument("--kinds", default=None, help="comma-separated (default: SIMKIVO_LOG_SHIP_KINDS)")
    b.add_argument("--dir", type=Path, default=None, help="log directory (default: SIMKIVO_LOG_DIR)")
    b.add_argument("--dry-run", action="store_true", help="count only, send nothing")
    args = ap.parse_args(argv)

    kinds = tuple(k.strip() for k in args.kinds.split(",")) if args.kinds else ship_kinds()
    directory = args.dir or log_dir(_data_dir())
    store = logship.VictoriaLogs(args.to)
    try:
        res = logship.backfill(store, logship.read_records(directory, kinds, logship.parse_since(args.since)),
                               dry_run=args.dry_run)
    except Exception as e:  # noqa: BLE001 - network or store errors: say what failed
        sys.exit(f"error: {type(e).__name__}: {e}")
    finally:
        store.close()
    verb = "would send" if args.dry_run else "sent"
    print(f"{res.read} records read from {directory} ({', '.join(kinds)}), {res.present} already in "
          f"the store, {verb} {res.sent}" + (f" ({', '.join(f'{k} {n}' for k, n in sorted(res.by_kind.items()))})"
                                            if res.by_kind else ""))
    if not args.dry_run and res.sent:
        _cli_audit(Database(f"sqlite:///{_data_dir() / 'simkivo.db'}"), "logs.backfill", "logs", args.to,
                   sent=res.sent, kinds=list(kinds), since=args.since)
    return 0


def fields_command(argv: list[str]) -> int:
    """Save results/field.npz (the surface field for field surrogates) for runs that lack it."""
    from sqlalchemy import select

    from .db import Run
    from .products import PRODUCTS
    from .runner import write_field

    ap = argparse.ArgumentParser(prog="simkivo-api fields")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill", help="extract the surface field of completed runs that have none")
    b.add_argument("--product", help="only runs of this product")
    b.add_argument("--force", action="store_true", help="extract again where field.npz exists")
    args = ap.parse_args(argv)

    data = _data_dir()
    db = Database(f"sqlite:///{data / 'simkivo.db'}")
    with db.session() as s:
        runs = list(s.scalars(select(Run).where(Run.state == "COMPLETED")))
    done = skipped = failed = 0
    for run in runs:
        product = PRODUCTS.get(run.product)
        if product is None or product.field is None or (args.product and run.product != args.product):
            continue
        res = data / "runs" / run.id / "results"
        if not res.is_dir() or ((res / "field.npz").exists() and not args.force):
            skipped += 1
            continue
        try:
            if write_field(product, res, run.options):
                done += 1
            else:
                skipped += 1
        except Exception as e:  # noqa: BLE001 - report and go on with the other runs
            failed += 1
            print(f"{run.id}: {type(e).__name__}: {e}", file=sys.stderr)
    print(f"surface fields saved for {done} runs ({skipped} skipped, {failed} failed)")
    return 1 if failed else 0


def doctor_command(argv: list[str]) -> int:
    from . import backup, health
    from .logs import log_dir

    ap = argparse.ArgumentParser(prog="simkivo-api doctor")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-clusters", action="store_true", help="skip SSH to the clusters")
    ap.add_argument("--solvers", type=Path, default=Path("solvers"),
                    help="the repository's solvers/ (to compare the deployed wrappers)")
    args = ap.parse_args(argv)
    data_dir = _data_dir()
    root = Path.cwd()
    checks = [health.check_python(), health.check_writable(data_dir, "data_dir"),
              health.check_private_file(data_dir / "secret.key", "secret.key"),
              health.check_private_file(root / "local.env", "local.env", required=False)]
    try:
        db = Database(f"sqlite:///{data_dir / 'simkivo.db'}")
        checks += [health.check_db(db), health.check_migrations(db)]
    except Exception as e:  # noqa: BLE001
        checks.append(health.Check("database", "fail", f"{type(e).__name__}: {e}"))
    checks += [health.check_disk(data_dir),
               health.check_writable(log_dir(data_dir), "log_dir"),
               health.check_backups(backup.backup_dir(data_dir), backup.interval_hours()),
               health.check_tls(Path(os.environ.get("SIMKIVO_TLS_DIR", data_dir / "tls")) / "server.crt")]
    checks.append(health.check_shipping())
    if (sl := health.check_syslog()) is not None:
        checks.append(sl)
    oidc = os.environ.get("SIMKIVO_OIDC_ISSUER")
    checks.append(health.Check("oidc", "ok", f"issuer {oidc}" if oidc else "not configured (password logins)"))
    checks += asyncio.run(health.check_llm())
    if not args.no_clusters:
        checks += asyncio.run(_doctor_clusters(args.solvers if args.solvers.is_dir() else None))
    if args.json:
        print(json.dumps({"status": health.worst(checks), "checks": [c.to_dict() for c in checks]},
                         ensure_ascii=False, indent=2))
    else:
        mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
        for c in checks:
            print(f"{mark[c.status]}  {c.name:<22} {c.detail}")
            if c.fix and c.status != "ok":
                print(f"{'':28}-> {c.fix}")
        print(f"\n{health.worst(checks).upper()}")
    return 1 if health.worst(checks) == "fail" else 0


async def _doctor_clusters(source: Path | None) -> list:
    from simkivo_scheduler import load_config
    from simkivo_scheduler.cluster import Cluster
    from simkivo_scheduler.config import ClusterConfig, Config
    from sqlalchemy import select

    from . import health
    from .clusters import ClusterRecord

    # the same default as scripts/services.sh when run from the repository root
    path = os.environ.get("SIMKIVO_CLUSTERS") or (
        "examples/clusters.yaml" if Path("examples/clusters.yaml").is_file() else None)
    try:
        config = load_config(path)
    except FileNotFoundError:
        config = Config(clusters={})
    db = Database(f"sqlite:///{_data_dir() / 'simkivo.db'}")
    with db.session() as s:
        for rec in s.scalars(select(ClusterRecord)):
            if rec.name not in config.clusters:
                try:
                    config.clusters[rec.name] = ClusterConfig.model_validate(rec.config)
                except ValueError:
                    pass
    if not config.clusters:
        return [health.Check("clusters", "warn", "none configured", "Clusters page or clusters.yaml")]

    async def one(name: str) -> list:
        cluster = Cluster.from_config(config, name)
        try:
            return await health.check_cluster(name, cluster, source=source)
        finally:
            await cluster.close()

    out: list = []
    for res in await asyncio.gather(*(one(n) for n in config.clusters), return_exceptions=True):
        out += res if isinstance(res, list) else [health.Check("cluster", "fail", repr(res)[:200])]
    return out
