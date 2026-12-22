"""People's node accounts, against a stand-in for the CycleCloud server's data store."""

import json
import re
import subprocess

import pytest
from simkivo_cloud import CloudError
from simkivo_cloud.azure import node_users
from simkivo_scheduler.transport import CommandResult

KEY = "ssh-ed25519 AAAAC3Nza"


class Server:
    def __init__(self, access=None):
        self.users, self.keys, self.access, self.inputs, self.changes = {"cycleadmin"}, {}, access, [], []

    async def run(self, cmd, check=True, input=None):
        out = None
        if "cat > " in cmd:
            self.inputs.append((cmd, input))
            user, key = json.loads(input)
            self.users.add(user["Name"])
            self.keys[key["Name"]] = key["PublicKey"]
        elif "SELECT Name FROM AuthenticatedUser" in cmd:
            out = [{"Name": u} for u in self.users]
        elif m := re.search(r'SELECT PublicKey FROM Credential WHERE Name=="(.+?)"', cmd):
            out = [{"PublicKey": self.keys[m[1]]}] if m[1] in self.keys else []
        elif "SELECT SharedAccess" in cmd:
            out = [{"SharedAccess": self.access}] if "uacl" in cmd else []
        elif m := re.search(r"execute '(.+)'$", cmd):
            self.changes.append(m[1])
            if u := re.search(r"SharedAccess\.User\.(\w+) = undefined", m[1]):
                self.access["User"].pop(u[1])
            return CommandResult(0, "1 record updated\n", "")
        return CommandResult(0, "" if out is None else json.dumps(out), "")


async def test_a_user_is_made_once_and_the_password_only_travels_on_stdin():
    t = Server()
    await node_users.ensure(t, "alice", KEY)
    await node_users.ensure(t, "alice", KEY)
    [(cmd, sent)] = t.inputs
    user, key = json.loads(sent)
    assert user["Superuser"] is False and user["Roles"] == ["User"] and user["RawPassword"] not in cmd
    assert key == {"AdType": "Credential", "CredentialType": "PublicKey", "Name": "alice/public", "PublicKey": KEY}
    assert await node_users.names(t) == {"cycleadmin", "alice"}


@pytest.mark.parametrize("access, change", [
    (None, 'SharedAccess = [User=[bob=[Permissions={"Clusters/Connect"}]]]'),
    ({"Group": {"g": {}}}, 'SharedAccess.User = [bob=[Permissions={"Clusters/Connect"}]]'),
    ({"User": {"alice": {}}}, 'SharedAccess.User.bob = [Permissions={"Clusters/Connect"}]'),
])
async def test_a_grant_keeps_the_others(access, change):
    t = Server(access)
    await node_users.grant(t, "uacl", "bob")
    assert t.changes == [f'UPDATE Cloud.Cluster SET {change} WHERE ClusterName=="uacl"']


async def test_revoking_is_checked_and_repeatable():
    t = Server({"User": {"alice": {"Permissions": ["Clusters/Connect"]}, "bob": {"Permissions": ["x"]}}})
    await node_users.revoke(t, "uacl", "alice")
    await node_users.revoke(t, "uacl", "alice")
    await node_users.revoke(t, "gone", "alice")  # the cluster was deleted
    assert len(t.changes) == 1 and set(t.access["User"]) == {"bob"}
    assert node_users._allows('[User=[alice=[Permissions={"Clusters/Connect"}]]]', "alice")
    assert not node_users._allows("[User=[alice=undefined]]", "alice")


@pytest.mark.parametrize("name", ["a.b", "a-b", "Alice", "x y", "", "a'b", "1a"])
async def test_names_that_could_change_a_query_are_refused(name):
    for call in (node_users.ensure(Server(), name, KEY), node_users.grant(Server(), "uacl", name),
                 node_users.revoke(Server(), "uacl", name), node_users.retire(Server(), name)):
        with pytest.raises(CloudError):
            await call


def test_sessions_end_only_after_the_node_closed_the_account(tmp_path):
    def run(shell):
        (tmp_path / "getent").write_text(f"#!/bin/sh\necho alice:x:20004:20004::/shared/home/alice:{shell}\n")
        (tmp_path / "sudo").write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/ended\n')
        (tmp_path / "sleep").write_text("#!/bin/sh\n")
        for f in ("getent", "sudo", "sleep"):
            (tmp_path / f).chmod(0o755)
        (tmp_path / "ended").unlink(missing_ok=True)
        return subprocess.run(["bash", "-c", node_users.end_sessions_command("alice")], capture_output=True,
                              text=True, env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, check=False)
    assert run("/sbin/nologin").returncode == 0
    assert (tmp_path / "ended").read_text() == "loginctl terminate-user alice\n"
    r = run("/bin/bash")
    assert r.returncode == 9 and "did not close" in r.stderr and not (tmp_path / "ended").exists()
