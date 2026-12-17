import asyncio

import asyncssh
import pytest
from simkivo_scheduler import transport
from simkivo_scheduler.transport import SSHTransport


class FakeConn:
    """Counts channels open at once; refuses the first `refuse` channel requests."""

    def __init__(self, refuse=0):
        self.open = self.peak = self.calls = 0
        self.refuse = refuse
        self.closed = False

    def is_closed(self):
        return self.closed

    async def run(self, cmd, check=False, **kw):
        self.calls += 1
        if self.closed:
            raise asyncssh.ChannelOpenError(asyncssh.OPEN_CONNECT_FAILED, "SSH connection closed")
        if self.refuse > 0:
            self.refuse -= 1
            raise asyncssh.ChannelOpenError(asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, "open failed")
        self.open += 1
        self.peak = max(self.peak, self.open)
        await asyncio.sleep(0.01)
        self.open -= 1

        class P:
            exit_status, stdout, stderr = 0, "ok", ""
        return P()


def _transport(conn, **kw):
    t = SSHTransport("h", "u", **kw)

    async def connection():
        return conn
    t._connection = connection
    return t


def test_channels_on_one_connection_are_limited():
    conn = FakeConn()
    t = _transport(conn)

    async def go():
        return await asyncio.gather(*(t.run("squeue") for _ in range(60)))
    out = asyncio.run(go())
    assert all(r.stdout == "ok" for r in out) and conn.calls == 60
    assert conn.peak == transport.MAX_CHANNELS < 10  # OpenSSH's default MaxSessions
    conn2 = FakeConn()
    t2 = _transport(conn2, max_channels=3)

    async def go2():
        await asyncio.gather(*(t2.run("x") for _ in range(9)))
    asyncio.run(go2())
    assert conn2.peak == 3


def test_a_refused_channel_is_tried_again(monkeypatch):
    monkeypatch.setattr(transport, "CHANNEL_RETRIES", (0.0, 0.0, 0.0))
    conn = FakeConn(refuse=2)
    assert asyncio.run(_transport(conn).run("squeue")).stdout == "ok" and conn.calls == 3
    always = FakeConn(refuse=99)
    with pytest.raises(asyncssh.ChannelOpenError):
        asyncio.run(_transport(always).run("squeue"))
    assert always.calls == 4  # the first try and three more


def test_a_connection_the_server_closed_is_opened_again(monkeypatch):
    # e.g. the cluster's sshd (or the container running it) restarted while the API kept running
    conns = []

    async def connect(host, **opts):
        conns.append(FakeConn())
        return conns[-1]
    monkeypatch.setattr(transport.asyncssh, "connect", connect)
    t = SSHTransport("h", "u")

    async def go():
        assert (await t.run("squeue")).stdout == "ok"
        conns[0].closed = True
        return await t.run("squeue")
    assert asyncio.run(go()).stdout == "ok"
    assert len(conns) == 2 and conns[1].calls == 1
