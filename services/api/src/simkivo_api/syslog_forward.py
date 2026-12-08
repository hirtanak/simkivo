"""Forward the logs to a syslog server (rsyslog, ...): RFC 5424, over TCP (RFC 6587 octet counting)
or UDP. The message is the same masked JSON line as in the log files; MSGID is the log's kind
(api, access, llm, cloud, audit), so the receiver can route and parse it.

    SIMKIVO_LOG_SYSLOG=tcp://loghost:514        (udp://...; unset = no forwarding)
    SIMKIVO_LOG_SYSLOG_KINDS=api,llm,cloud,audit (default: all but access)
    SIMKIVO_LOG_SYSLOG_FACILITY=local0
    SIMKIVO_LOG_SYSLOG_APPNAME=simkivo
    SIMKIVO_LOG_SYSLOG_HOSTNAME=<this host's name>

Records are formatted in the caller's thread (with its request context), queued, and sent by a
background thread: a slow or unreachable receiver never blocks a request. When the queue is full or
the receiver is down, records are dropped (the log files still have them) and the number dropped is
logged once the connection is back. Only the standard library is used.
"""

from __future__ import annotations

import atexit
import logging
import logging.handlers
import os
import queue
import select
import socket
import threading
import time
from urllib.parse import urlsplit

from .logs import JsonFormatter, _ts

FACILITIES = {"kern": 0, "user": 1, "daemon": 3, "auth": 4, "syslog": 5, "authpriv": 10,
              **{f"local{i}": 16 + i for i in range(8)}}
SEVERITY = {"CRITICAL": 2, "ERROR": 3, "WARNING": 4, "INFO": 6, "DEBUG": 7}
DEFAULT_KINDS = ("api", "llm", "cloud", "audit")
QUEUE_SIZE = 10000
UDP_MAX = 65000
log = logging.getLogger(__name__)


def _field(value: str, limit: int) -> str:
    """An RFC 5424 header field: printable ASCII without spaces, '-' when empty."""
    out = "".join(c for c in value if 33 <= ord(c) <= 126)[:limit]
    return out or "-"


class Rfc5424Formatter(logging.Formatter):
    """`<PRI>1 TIMESTAMP HOST APP PROCID MSGID - {json}` for one record of one kind."""

    def __init__(self, kind: str, facility: int, app: str, host: str) -> None:
        super().__init__()
        self.kind, self.facility = kind, facility
        self.app, self.host = _field(app, 48), _field(host, 255)
        self.json = JsonFormatter()

    def format(self, record: logging.LogRecord) -> str:
        pri = self.facility * 8 + SEVERITY.get(record.levelname, 6)
        return (f"<{pri}>1 {_ts(record)} {self.host} {self.app} {record.process or '-'} "
                f"{_field(self.kind, 32)} - {self.json.format(record)}")


class _Queue(logging.handlers.QueueHandler):
    """Formats in the caller's thread, never blocks: a full queue drops the record."""

    def __init__(self, q: queue.Queue, sender: SyslogSender, kind: str, formatter: logging.Formatter) -> None:
        super().__init__(q)
        self.sender, self.kind = sender, kind
        self.setFormatter(formatter)

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        line = self.format(record)
        rec = logging.makeLogRecord({"msg": line, "levelname": record.levelname, "name": record.name})
        return rec

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            self.sender.dropped += 1


class SyslogSender(logging.Handler):
    """Sends formatted lines (record.msg) to the receiver; reconnects, drops while it is down."""

    def __init__(self, url: str, timeout: float = 5.0, retry_s: float = 5.0) -> None:
        super().__init__()
        u = urlsplit(url)
        if u.scheme not in ("tcp", "udp") or not u.hostname:
            raise ValueError(f"SIMKIVO_LOG_SYSLOG: use tcp://host:port or udp://host:port, not {url!r}")
        self.proto, self.addr = u.scheme, (u.hostname, u.port or 514)
        self.timeout, self.retry_s = timeout, retry_s
        self.sock: socket.socket | None = None
        self.down_until = 0.0
        self.dropped = 0
        self.sent = 0
        self._lock = threading.Lock()

    def _connect(self) -> socket.socket:
        if self.proto == "udp":
            s = socket.socket(socket.AF_INET6 if ":" in self.addr[0] else socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(self.addr)
            return s
        return socket.create_connection(self.addr, timeout=self.timeout)

    def _peer_closed(self) -> bool:
        """The receiver closed the TCP connection (restart, idle timeout): a send would still
        succeed once, into the kernel's buffer, and the record would be lost unnoticed."""
        if self.proto != "tcp" or self.sock is None:
            return False
        try:
            readable, _, _ = select.select([self.sock], [], [], 0)
            return bool(readable) and self.sock.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def emit(self, record: logging.LogRecord) -> None:
        data = record.getMessage().encode("utf-8", "replace")
        with self._lock:
            if time.monotonic() < self.down_until:
                self.dropped += 1
                return
            for attempt in (1, 2):  # a connection the receiver closed: reconnect once
                try:
                    if self._peer_closed():
                        self._close()
                    if self.sock is None:
                        self.sock = self._connect()
                        if self.dropped:
                            n, self.dropped = self.dropped, 0
                            log.warning("syslog %s:%s reachable again; %d records were not sent "
                                        "(they are in the log files)", *self.addr, n,
                                        extra={"event": "syslog.dropped", "dropped": n})
                    if self.proto == "udp":
                        if len(data) > UDP_MAX:
                            self.dropped += 1
                            return
                        self.sock.send(data)
                    else:
                        self.sock.sendall(f"{len(data)} ".encode() + data)
                    self.sent += 1
                    return
                except OSError:
                    self._close()
                    if attempt == 2:
                        self.dropped += 1
                        self.down_until = time.monotonic() + self.retry_s

    def close(self) -> None:
        with self._lock:
            self._close()
        super().close()


class Forwarder:
    """The queue, the sending thread, and one queue handler per kind."""

    def __init__(self, url: str, kinds: tuple[str, ...], facility: str = "local0", app: str = "simkivo",
                 host: str | None = None) -> None:
        if facility not in FACILITIES:
            raise ValueError(f"SIMKIVO_LOG_SYSLOG_FACILITY: one of {', '.join(FACILITIES)}")
        from .logs import FILES

        if unknown := [k for k in kinds if k not in FILES]:
            raise ValueError(f"SIMKIVO_LOG_SYSLOG_KINDS: unknown {', '.join(unknown)} "
                             f"(kinds: {', '.join(FILES)})")
        self.url, self.kinds = url, kinds
        self.sender = SyslogSender(url)
        self.queue: queue.Queue = queue.Queue(QUEUE_SIZE)
        self.listener = logging.handlers.QueueListener(self.queue, self.sender)
        host = host or socket.gethostname()
        self.handlers = {k: _Queue(self.queue, self.sender, k, Rfc5424Formatter(k, FACILITIES[facility], app, host))
                         for k in kinds}
        self.listener.start()
        atexit.register(self.stop)

    def stop(self) -> None:
        if self.listener._thread is not None:  # not stopped yet (atexit after a stop)
            self.listener.stop()  # sends what is queued
        self.sender.close()


def from_env() -> Forwarder | None:
    url = os.environ.get("SIMKIVO_LOG_SYSLOG", "").strip()
    if not url:
        return None
    kinds = tuple(k.strip() for k in os.environ.get("SIMKIVO_LOG_SYSLOG_KINDS", ",".join(DEFAULT_KINDS))
                  .split(",") if k.strip())
    return Forwarder(url, kinds, os.environ.get("SIMKIVO_LOG_SYSLOG_FACILITY", "local0").lower(),
                     os.environ.get("SIMKIVO_LOG_SYSLOG_APPNAME", "simkivo"),
                     os.environ.get("SIMKIVO_LOG_SYSLOG_HOSTNAME") or None)
