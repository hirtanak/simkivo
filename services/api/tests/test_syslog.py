"""Forwarding the logs to syslog (RFC 5424 over TCP with octet counting, or UDP)."""

import json
import logging
import re
import socket
import threading
import time

import pytest
from simkivo_api import logs
from simkivo_api.syslog_forward import Forwarder, Rfc5424Formatter, SyslogSender

HEADER = re.compile(r"^<(\d+)>1 (\S+) (\S+) (\S+) (\S+) (\S+) - (.*)$", re.DOTALL)


def record(msg="run cancelled", level=logging.INFO, name="simkivo.audit", **extra):
    rec = logging.LogRecord(name, level, __file__, 1, msg, (), None)
    for k, v in extra.items():
        setattr(rec, k, v)
    return rec


class TcpReceiver:
    """Collects octet-counted frames (RFC 6587)."""

    def __init__(self):
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.frames: list[str] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            buf = b""
            while chunk := conn.recv(65536):
                buf += chunk
                while b" " in buf:
                    n, rest = buf.split(b" ", 1)
                    if len(rest) < int(n):
                        break
                    self.frames.append(rest[:int(n)].decode())
                    buf = rest[int(n):]

    def wait(self, n, timeout=5):
        deadline = time.time() + timeout
        while len(self.frames) < n and time.time() < deadline:
            time.sleep(0.02)
        return self.frames

    def close(self):
        self.srv.close()


def test_rfc5424_line_carries_the_json_record():
    f = Rfc5424Formatter("audit", 16, "simkivo", "lab host")
    toks = logs.set_context(request_id="req9", actor="alice", via="mcp")
    try:
        line = f.format(record(level=logging.WARNING, event="run.cancel", token="skv_abc_def"))
    finally:
        logs.reset_context(toks)
    pri, ts, host, app, procid, msgid, body = HEADER.match(line).groups()
    assert int(pri) == 16 * 8 + 4  # local0.warning
    assert ts.endswith("Z") and "." in ts and host == "labhost" and app == "simkivo"
    assert procid.isdigit() and msgid == "audit"
    data = json.loads(body)
    assert data["event"] == "run.cancel" and data["request_id"] == "req9" and data["actor"] == "alice"
    assert data["token"] == "***"


def test_forwarding_over_tcp_with_octet_counting():
    rx = TcpReceiver()
    fwd = Forwarder(f"tcp://127.0.0.1:{rx.port}", ("api", "audit"), host="h1")
    try:
        lg = logging.getLogger("simkivo.audit.test-tcp")
        lg.propagate, lg.level = False, logging.INFO
        lg.addHandler(fwd.handlers["audit"])
        toks = logs.set_context(request_id="r-tcp")
        try:
            for i in range(3):
                lg.info("event %d with ünïcode", i, extra={"event": "x.y", "n": i})
        finally:
            logs.reset_context(toks)
        frames = rx.wait(3)
        assert len(frames) == 3
        bodies = [json.loads(HEADER.match(f).group(7)) for f in frames]
        assert [b["n"] for b in bodies] == [0, 1, 2] and bodies[0]["msg"] == "event 0 with ünïcode"
        assert all(b["request_id"] == "r-tcp" for b in bodies)  # context captured in the caller
        assert HEADER.match(frames[0]).group(6) == "audit" and fwd.sender.sent == 3
    finally:
        fwd.stop()
        rx.close()


def test_forwarding_over_udp():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)
    fwd = Forwarder(f"udp://127.0.0.1:{rx.getsockname()[1]}", ("llm",), facility="local3")
    try:
        fwd.handlers["llm"].handle(record("call", name="simkivo.llm", event="llm.call"))
        data = rx.recv(65536).decode()
        pri, *_, msgid, body = HEADER.match(data).groups()
        assert int(pri) == 19 * 8 + 6 and msgid == "llm" and json.loads(body)["event"] == "llm.call"
    finally:
        fwd.stop()
        rx.close()


def test_an_unreachable_receiver_never_blocks_and_drops():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens there
    fwd = Forwarder(f"tcp://127.0.0.1:{port}", ("audit",))
    try:
        started = time.monotonic()
        for _ in range(200):
            fwd.handlers["audit"].handle(record())
        assert time.monotonic() - started < 0.5  # the caller only queues
        deadline = time.time() + 5
        while fwd.sender.dropped < 200 and time.time() < deadline:
            time.sleep(0.02)
        assert fwd.sender.dropped == 200 and fwd.sender.sent == 0
    finally:
        fwd.stop()


def test_reconnects_and_reports_what_was_dropped(caplog):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    sender = SyslogSender(f"tcp://127.0.0.1:{port}", retry_s=0)
    sender.emit(record("lost"))
    assert sender.dropped == 1
    srv = socket.create_server(("127.0.0.1", port))
    try:
        with caplog.at_level(logging.WARNING, logger="simkivo_api.syslog_forward"):
            sender.emit(record("1 x"))
        assert sender.sent == 1 and sender.dropped == 0
        assert "1 records were not sent" in caplog.text
    finally:
        sender.close()
        srv.close()


def test_settings_are_checked():
    with pytest.raises(ValueError, match="tcp://host:port"):
        SyslogSender("syslog.example:514")
    with pytest.raises(ValueError, match="unknown nope"):
        Forwarder("udp://127.0.0.1:9", ("audit", "nope"))
    with pytest.raises(ValueError, match="FACILITY"):
        Forwarder("udp://127.0.0.1:9", ("audit",), facility="local9")


def test_setup_logging_forwards_the_chosen_kinds(tmp_path, monkeypatch):
    rx = TcpReceiver()
    monkeypatch.setenv("SIMKIVO_LOG_SHIP", "syslog")
    monkeypatch.setenv("SIMKIVO_LOG_SYSLOG", f"tcp://127.0.0.1:{rx.port}")
    monkeypatch.delenv("SIMKIVO_LOG_SHIP_KINDS", raising=False)
    try:
        logs.setup_logging(tmp_path)
        assert logs.forwarder.kinds == ("api", "llm", "cloud", "audit")  # not access by default
        logging.getLogger("simkivo.access").info("GET /x")
        logging.getLogger("simkivo.audit").info("run.cancel ok", extra={"event": "run.cancel"})
        frames = rx.wait(2)  # syslog.start (api) and the audit record
        kinds = [HEADER.match(f).group(6) for f in frames]
        assert sorted(kinds) == ["api", "audit"]
    finally:
        logs.forwarder.stop()
        logs.forwarder = None
        logging.config.dictConfig({"version": 1, "disable_existing_loggers": False,
                                   "loggers": {n: {"handlers": [], "propagate": True}
                                               for names, _ in logs.FILES.values() for n in names}})
        rx.close()



def test_a_closed_connection_loses_no_record():
    """The receiver drops the connection (restart, idle timeout): the next record goes over a new
    one instead of vanishing into the dead socket's buffer."""
    srv = socket.create_server(("127.0.0.1", 0))
    got: list[bytes] = []

    def serve():
        for _ in range(2):  # first connection: read one frame, then close it
            conn, _ = srv.accept()
            got.append(conn.recv(65536))
            conn.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    sender = SyslogSender(f"tcp://127.0.0.1:{srv.getsockname()[1]}")
    try:
        sender.emit(record("first"))
        time.sleep(0.2)  # the receiver has closed its side by now
        sender.emit(record("second"))
        t.join(5)
        assert len(got) == 2 and b"second" in got[1]
        assert sender.sent == 2 and sender.dropped == 0
    finally:
        sender.close()
        srv.close()
