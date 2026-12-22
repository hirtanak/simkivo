"""Personal terminal accounts against the dev Slurm cluster, through the API and real SSH.

Two people (alice, bob: accounts in the image) register, install their key and open terminals.
Checks that each lands in their own account, reads their own run and nothing of the other's, and
that access ends when it is taken away. Needs the cluster running (compose.yaml); changes only
those two accounts and the job directories it makes.

    uv run python infra/dev-cluster/check_terminal_accounts.py [container]
"""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.update(SIMKIVO_TERMINAL="on", SIMKIVO_TERMINAL_USERS="alice,bob,boss")

from simkivo_api.auth import COOKIE, Auth, load_secret
from simkivo_api.db import Database, Run
from simkivo_api.main import create_app
from simkivo_scheduler import JobSpec
from starlette.testclient import TestClient

PASSWORD = "dev-cluster-check-only"
CLUSTER = "dev-slurm"
container = sys.argv[1] if len(sys.argv) > 1 else "dev-cluster-slurm-1"


def on_cluster(script: str) -> str:
    return subprocess.run(["docker", "exec", "-i", container, "bash", "-es"], input=script, text=True,
                          check=True, capture_output=True).stdout


def ok(cond: bool, what: str) -> None:
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        sys.exit(1)


def shell(client: TestClient, commands: str, **ticket) -> tuple[str, str]:
    """(output, how it ended) of a terminal that runs `commands` and exits. The output has the
    typed line too: the words looked for are written so that only running it prints them."""
    r = client.post("/api/terminal/tickets", json={"cluster": CLUSTER, **ticket})
    r.raise_for_status()
    out, end = b"", ""
    with client.websocket_connect(f"/api/terminal/ws?ticket={r.json()['ticket']}", headers={
            "origin": "http://testserver", "cookie": f"{COOKIE}={client.cookies.get(COOKIE)}"}) as ws:
        ws.send_text(json.dumps({"type": "resize", "cols": 200, "rows": 50}))
        while not end:
            m = ws.receive()
            if m.get("bytes"):
                out += m["bytes"]
            elif m.get("text"):
                s = json.loads(m["text"])
                if s.get("state") == "connected":
                    ws.send_bytes(f"{commands}\rexit\r".encode())
                elif s.get("state") == "closed":
                    end = s["detail"]
    return out.decode(errors="replace"), end


def main(tmp: Path) -> None:
    auth = Auth(Database(f"sqlite:///{tmp / 'simkivo.db'}"), load_secret(tmp))
    for name in ("alice", "bob", "boss"):
        auth.set_password(name, PASSWORD, create=True)
    auth.update_user("boss", role="admin")
    app = create_app(tmp, "examples/clusters.yaml")
    with TestClient(app, headers={"x-simkivo-csrf": "1"}) as boss, contextlib.ExitStack() as stack:
        people = {"boss": boss}
        for name in ("alice", "bob"):
            people[name] = TestClient(app, headers={"x-simkivo-csrf": "1"})
            people[name].portal = boss.portal  # one event loop: the SSH connection to the cluster is shared
            stack.callback(people[name].close)
        for name, c in people.items():
            c.post("/api/auth/login", json={"username": name, "password": PASSWORD}).raise_for_status()
        alice, bob = people["alice"], people["bob"]
        boss.put(f"/api/clusters/{CLUSTER}/terminal-accounts", json={"personal": True}).raise_for_status()

        # each person's run, made by the shared account as every run is; bob's is open to all, as from earlier versions
        runner, dirs = app.state.runner, {}
        for name in ("alice", "bob"):
            spec = JobSpec(name=f"check-{name}", commands=["true"])
            dirs[name] = boss.portal.call(runner.cluster(CLUSTER).adapter.prepare_workdir, spec)
        on_cluster(f"cd {dirs['bob']}; echo secret-of-bob > result.txt; chmod 755 .; "
                   f"cd {dirs['alice']}; mkdir -p sub; echo result-of-alice > sub/result.txt; "
                   f"chown -R hpcuser: {dirs['alice']} {dirs['bob']}")
        with app.state.terminal.db.session() as s:
            for name, d in dirs.items():
                s.add(Run(id=f"run-{name}", owner_id=name, product="crashbox", cluster=CLUSTER, params={},
                          options={}, state="COMPLETED", workdir=d, label=name, kpis={}))
            s.commit()

        url = f"/api/terminal/accounts/{CLUSTER}"
        for name, c in (("alice", alice), ("bob", bob)):
            on_cluster(f"rm -rf ~{name}/.ssh")
            line = c.put(url, json={"linux_user": name}).json()["authorized_keys"]
            r = c.post(f"{url}/test")
            ok(r.status_code == 409 and "authorized_keys" in r.json()["detail"], f"{name}: refused without the key")
            on_cluster(f"install -d -o {name} -g {name} -m 700 ~{name}/.ssh; echo '{line}' > ~{name}/.ssh/authorized_keys; "
                       f"chown {name}: ~{name}/.ssh/authorized_keys; chmod 600 ~{name}/.ssh/authorized_keys")
            r = c.post(f"{url}/test")
            ok(r.status_code == 200 and r.json()["verified"], f"{name}: tested with the key")

        r = bob.put(url, json={"linux_user": "alice"})
        ok(bob.post(f"{url}/test").status_code == 409, "bob cannot register alice's account")
        bob.put(url, json={"linux_user": "bob"})
        ok(bob.post(f"{url}/test").status_code == 200, "bob is back on his own")

        out, _ = shell(alice, f"echo me=$(id -un); cat sub/result.txt; touch sub/x || echo no-\"write\"; "
                              f"cat {dirs['bob']}/result.txt; ls ~hpcuser/simkivo-jobs; ls ~hpcuser/.ssh; "
                              "sudo -n true && echo is-\"root\"", run_id="run-alice")
        ok("me=alice" in out, "the terminal is alice's own account")
        ok("result-of-alice" in out, "in her run's directory, which she can read")
        ok("no-write" in out, "but not change")
        ok("secret-of-bob" not in out and out.count("Permission denied") >= 4, "bob's run and the shared home stay closed")
        ok("is-root" not in out, "no sudo")
        out, _ = shell(bob, "cat result.txt; id -un", run_id="run-bob")
        ok("secret-of-bob" in out, "bob reads his own run, made as by an earlier version")
        on_cluster(f"su hpcuser -c 'echo written-after > {dirs['alice']}/later.txt'")
        out, _ = shell(alice, "cat later.txt", run_id="run-alice")
        ok("written-after" in out, "files written later are readable too")

        ok(alice.post("/api/terminal/tickets", json={"cluster": CLUSTER, "admin_shell": True}).status_code == 403,
           "alice gets no administrator shell")
        out, _ = shell(boss, "echo me=$(id -un)", admin_shell=True)
        ok("me=hpcuser" in out, "an administrator does")

        r = alice.post("/api/terminal/tickets", json={"cluster": CLUSTER})
        app.state.cluster_access.set("boss", CLUSTER, True, [])
        try:
            with alice.websocket_connect(f"/api/terminal/ws?ticket={r.json()['ticket']}", headers={
                    "origin": "http://testserver", "cookie": f"{COOKIE}={alice.cookies.get(COOKIE)}"}) as ws:
                ws.receive_text()
            ok(False, "a ticket is worthless once access is gone")
        except Exception as e:  # noqa: BLE001 - starlette raises its own disconnect type
            ok(getattr(e, "code", None) == 4403, "a ticket is worthless once access is gone")
        on_cluster(f"rm -rf {dirs['alice']} {dirs['bob']}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        main(Path(d))
    print("all checks passed")
