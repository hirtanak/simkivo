"""`simkivo-api user ...`: manage dashboard logins (works while the server is running).
`simkivo-api db ...`: show or apply schema migrations."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .auth import Auth, load_secret
from .db import Database


def _data_dir() -> Path:
    data_dir = Path(os.environ.get("SIMKIVO_DATA", "var"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _auth() -> Auth:
    data_dir = _data_dir()
    return Auth(Database(f"sqlite:///{data_dir / 'simkivo.db'}"), load_secret(data_dir))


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
    return 0
