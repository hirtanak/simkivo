"""People's own accounts on CycleCloud nodes (CycleCloud's built-in node user management).

A CycleCloud user with a public key and the permission "Clusters/Connect" on a cluster gets a Linux
account without sudo on every node of that cluster: one UID everywhere, home on the shared disk. The
nodes ask for changes about once a minute. All commands run on the CycleCloud VM as its admin user
(verified with CycleCloud 8.11).

User names reach CycleCloud's query language as attribute names: `USER` allows nothing else.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from typing import Any

from ..base import CloudError

USER = re.compile(r"[a-z][a-z0-9_]{0,30}")
EXECUTE = "sudo /opt/cycle_server/cycle_server execute --format json "
DATA = "/opt/cycle_server/config/data"


def _user(name: str) -> str:
    if not USER.fullmatch(name):
        raise CloudError(f"{name!r} cannot be a node account name")
    return name


async def _query(t: Any, query: str) -> list[dict[str, Any]]:
    # queries here hold double quotes only, never a single one
    r = await t.run(f"{EXECUTE}'{query}'", check=False)
    if r.returncode:
        raise CloudError("the CycleCloud server refused a query: " + (r.stderr or r.stdout).strip()[-300:])
    try:
        rows = json.loads(r.stdout or "[]")
    except json.JSONDecodeError as e:
        raise CloudError("unexpected answer from the CycleCloud server") from e
    return rows if isinstance(rows, list) else [rows]


async def _change(t: Any, statement: str) -> None:
    r = await t.run(f"sudo /opt/cycle_server/cycle_server execute '{statement}'", check=False)
    if r.returncode:
        raise CloudError("the CycleCloud server refused a change: " + (r.stderr or r.stdout).strip()[-300:])


async def names(t: Any) -> set[str]:
    return {str(r["Name"]).lower() for r in await _query(t, "SELECT Name FROM AuthenticatedUser")
            if r.get("Name")}


async def _has_key(t: Any, user: str, public_key: str) -> bool:
    rows = await _query(t, f'SELECT PublicKey FROM Credential WHERE Name=="{user}/public"')
    return any(str(r.get("PublicKey") or "").split()[:2] == public_key.split()[:2] for r in rows)


async def ensure(t: Any, user: str, public_key: str) -> None:
    """The CycleCloud user with this key; it logs in nowhere until `grant`."""
    _user(user)
    if await _has_key(t, user, public_key):
        return
    records = [{"AdType": "AuthenticatedUser", "Name": user, "Superuser": False, "Roles": ["User"],
                # nobody signs in to CycleCloud itself with it: random, and not kept
                "RawPassword": secrets.token_urlsafe(24) + "#aA1"},
               {"AdType": "Credential", "CredentialType": "PublicKey", "Name": f"{user}/public",
                "PublicKey": public_key}]
    f = f"{DATA}/simkivo_{user}.json"
    # CycleCloud imports *.json files it finds here: renamed once complete
    await t.run(f"sudo sh -c 'umask 077; cat > {f}.new && chown cycle_server: {f}.new && mv {f}.new {f}'",
                input=json.dumps(records))
    try:
        for _ in range(30):
            if await _has_key(t, user, public_key):
                return
            await asyncio.sleep(2)
        raise CloudError("the CycleCloud server did not take over the new user in a minute")
    finally:
        await t.run(f"sudo sh -c 'rm -f {f} {f}.*'", check=False)


def _allows(access: Any, user: str) -> bool:
    """Is there an entry for the user in a cluster's SharedAccess record?"""
    if isinstance(access, dict):
        return any((k.lower() == user and bool(v)) or _allows(v, user) for k, v in access.items())
    if isinstance(access, list):
        return any(_allows(v, user) for v in access)
    # a record printed as text: [User=[alice=[Permissions={"Clusters/Connect"}]]]
    return isinstance(access, str) and bool(
        re.search(rf"\b{user}\s*=\s*(?!undefined\b)", access, re.IGNORECASE))


async def _access(t: Any, cluster: str) -> Any:
    rows = await _query(t, f'SELECT SharedAccess FROM Cloud.Cluster WHERE ClusterName=="{cluster}"')
    if not rows:
        raise CloudError(f"CycleCloud has no cluster {cluster!r}")
    return rows[0].get("SharedAccess")


async def grant(t: Any, cluster: str, user: str) -> None:
    _user(user)
    access = await _access(t, cluster)
    entry = '[Permissions={"Clusters/Connect"}]'
    if not access:
        change = f"SharedAccess = [User=[{user}={entry}]]"
    elif "user" not in json.dumps(access).lower():  # shared with groups only
        change = f"SharedAccess.User = [{user}={entry}]"
    else:
        change = f"SharedAccess.User.{user} = {entry}"
    await _change(t, f'UPDATE Cloud.Cluster SET {change} WHERE ClusterName=="{cluster}"')


async def revoke(t: Any, cluster: str, user: str) -> None:
    _user(user)
    try:
        access = await _access(t, cluster)
    except CloudError as e:
        if "has no cluster" in str(e):
            return
        raise
    if not _allows(access, user):
        return
    await _change(t, f"UPDATE Cloud.Cluster SET SharedAccess.User.{user} = undefined "
                     f'WHERE ClusterName=="{cluster}"')
    if _allows(await _access(t, cluster), user):
        raise CloudError(f"CycleCloud still lists {user} on {cluster}")


async def retire(t: Any, user: str) -> None:
    """The person is gone: no key, no account on any cluster. The user record stays, so that its
    UID and home are never handed to somebody else."""
    _user(user)
    await _change(t, f'DELETE FROM Credential WHERE Name=="{user}/public"')
    await _change(t, f'UPDATE AuthenticatedUser SET NodeAccessDisabled = true WHERE Name=="{user}"')


def closed_command(user: str) -> str:
    """Run on a node as its admin: wait until the node has closed the account (about a minute)."""
    _user(user)
    return (f"i=0; while s=$(getent passwd {user}) && ! echo \"$s\" | grep -q 'nologin$'; do "
            "i=$((i+1)); [ $i -le 36 ] || { echo 'the node did not close the account' >&2; exit 9; }; "
            "sleep 5; done")


def cancel_jobs_command(user: str) -> str:
    """Run on the scheduler node as its admin, once the account is closed: cancel the jobs the
    person submitted, and wait until they are gone. PBS kills a job some 10 s after asking it to
    end, and asking again starts that wait anew: so ask only every 35 s. Runs belong to the shared
    account: untouched."""
    _user(user)
    # no such account (the node was made after the account was closed): squeue would refuse the name
    return (f"getent passwd {user} >/dev/null || exit 0; if command -v scancel >/dev/null; then "
            f'list() {{ squeue -a -h -u {user} -o %i; }}; cancel() {{ sudo "$(command -v scancel)" -u {user}; }}; '
            "elif command -v qselect >/dev/null; then "
            f'list() {{ sudo "$(command -v qselect)" -u {user}; }}; '
            'cancel() { list | xargs -r sudo "$(command -v qdel)"; }; '
            "else exit 0; fi; i=0; while jobs=$(list) || { echo 'the scheduler does not answer' >&2; exit 8; }; "
            '[ -n "$jobs" ]; do i=$((i+1)); [ $i -le 24 ] || { echo "jobs still there: $jobs" >&2; exit 8; }; '
            "[ $((i % 7)) -ne 1 ] || cancel >/dev/null 2>&1; sleep 5; done")


def end_processes_command(user: str) -> str:
    """Run on a node as its admin, once the account is closed: closing it leaves open sessions and
    background processes running. A crontab would go on starting new ones."""
    _user(user)
    return (f"getent passwd {user} >/dev/null || exit 0; sudo crontab -r -u {user} 2>/dev/null; "
            f"sudo loginctl terminate-user {user} 2>/dev/null; "
            f"for i in 1 2 3 4 5; do sudo pkill -KILL -u {user}; sleep 1; ps -o stat= -u {user} | grep -qv '^Z' || exit 0; "
            "done; echo 'processes are still running' >&2; exit 7")
