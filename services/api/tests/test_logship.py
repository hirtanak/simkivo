"""Shipping one way at a time (SIMKIVO_LOG_SHIP), record identity, and backfilling a log store."""

import json
import logging

import pytest
from simkivo_api import logs, logship


def test_every_record_has_one_id_and_its_identity():
    rec = logging.LogRecord("simkivo.audit", logging.INFO, __file__, 1, "x", (), None)
    a = json.loads(logs.JsonFormatter().format(rec))
    b = json.loads(logs.JsonFormatter().format(rec))  # another handler formats the same record
    assert a["log_id"] == b["log_id"] and len(a["log_id"]) == 24
    assert a["app"] == "simkivo" and a["host"] and a["kind"] == "audit"
    other = logging.LogRecord("simkivo_api.runner", logging.INFO, __file__, 1, "y", (), None)
    o = json.loads(logs.JsonFormatter().format(other))
    assert o["kind"] == "api" and o["log_id"] != a["log_id"] and o["log_id"] > a["log_id"][:11]
    assert logs.kind_of("uvicorn.error") == "api" and logs.kind_of("simkivo.llm") == "llm"


def test_ship_mode_and_local_retention(monkeypatch):
    monkeypatch.delenv("SIMKIVO_LOG_SHIP", raising=False)
    monkeypatch.delenv("SIMKIVO_LOG_LOCAL_DAYS", raising=False)
    assert logs.ship_mode() == "none" and logs.local_days("cloud") == 90 and logs.local_days("audit") == 365
    monkeypatch.setenv("SIMKIVO_LOG_SHIP", "vector")
    assert logs.local_days("cloud") == 7 and logs.local_days("audit") == 7  # the store keeps history
    monkeypatch.setenv("SIMKIVO_LOG_LOCAL_DAYS", "3")
    assert logs.local_days("audit") == 3
    monkeypatch.setenv("SIMKIVO_LOG_SHIP", "both")
    with pytest.raises(ValueError, match="none, vector, syslog"):
        logs.ship_mode()
    monkeypatch.setenv("SIMKIVO_LOG_SHIP_KINDS", "audit,bogus")
    with pytest.raises(ValueError, match="unknown bogus"):
        logs.ship_kinds()


def test_only_the_chosen_way_ships(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMKIVO_LOG_SYSLOG", "udp://127.0.0.1:9")
    try:
        monkeypatch.setenv("SIMKIVO_LOG_SHIP", "vector")
        logs.setup_logging(tmp_path)
        assert logs.forwarder is None  # Vector reads the files; nothing is sent from here
        monkeypatch.setenv("SIMKIVO_LOG_SHIP", "syslog")
        logs.setup_logging(tmp_path)
        assert logs.forwarder is not None and logs.forwarder.kinds == ("api", "llm", "cloud", "audit")
        monkeypatch.delenv("SIMKIVO_LOG_SYSLOG")
        with pytest.raises(ValueError, match="needs SIMKIVO_LOG_SYSLOG"):
            logs.setup_logging(tmp_path)
    finally:
        if logs.forwarder is not None:
            logs.forwarder.stop()
            logs.forwarder = None
        logging.config.dictConfig({"version": 1, "disable_existing_loggers": False,
                                   "loggers": {n: {"handlers": [], "propagate": True}
                                               for names, _ in logs.FILES.values() for n in names}})


OLD_AUDIT = ('{"ts": "2026-12-08T01:19:22.695Z", "level": "INFO", "logger": "simkivo.audit", '
             '"event": "mcp.tool", "msg": "mcp.tool ok tool:list_studies", "actor": "smoke", '
             '"audit": {"actor": "smoke", "via": "mcp", "target_type": "tool", "target_id": "list_studies", '
             '"outcome": "ok", "status": null, "detail": {}}}')


def test_old_lines_are_converted_the_same_way_every_time():
    a, b = logship.normalize(OLD_AUDIT, "audit"), logship.normalize(OLD_AUDIT + "\n", "audit")
    assert a["log_id"] == b["log_id"] and a["log_id"].startswith("h-")
    assert "audit" not in a and a["via"] == "mcp" and a["outcome"] == "ok" and a["target_id"] == "list_studies"
    assert a["kind"] == "audit" and a["app"] == "simkivo" and a["host"]
    new = logship.normalize(json.dumps({"ts": "2026-12-08T02:00:00.000Z", "log_id": "abc", "kind": "api",
                                        "host": "h1", "app": "simkivo", "msg": "m"}), "api")
    assert new["log_id"] == "abc" and new["host"] == "h1"  # 0.4.2 lines are kept as written
    assert logship.normalize("not json", "api") is None


class FakeStore:
    """VictoriaLogs as far as backfill uses it."""

    def __init__(self, ids=()):
        self.rows = {i: None for i in ids}
        self.batches = []

    def existing_ids(self, start, end, app):
        return set(self.rows)

    def send(self, records):
        self.batches.append(records)
        for r in records:
            self.rows[r["log_id"]] = r


def write(directory, name, recs):
    (directory / name).write_text("".join(json.dumps(r) + "\n" for r in recs))


def test_backfill_sends_each_record_once(tmp_path):
    rec = lambda i, day="08": {"ts": f"2026-12-{day}T0{i}:00:00.000Z", "log_id": f"id{day}{i}",
                               "app": "simkivo", "host": "h", "kind": "audit", "msg": f"m{i}"}
    write(tmp_path, "audit.jsonl.2026-12-07", [rec(1, "07"), rec(2, "07")])  # rotated
    write(tmp_path, "audit.jsonl", [rec(1), rec(2), rec(3)])
    write(tmp_path, "access.jsonl", [rec(9)])  # not a shipped kind
    (tmp_path / "audit.jsonl").open("a").write(OLD_AUDIT + "\n")
    store = FakeStore(ids=["id082"])  # already shipped (e.g. by syslog before a drop)

    dry = logship.backfill(store, logship.read_records(tmp_path, ("api", "audit")), dry_run=True)
    assert (dry.read, dry.present, dry.sent) == (6, 1, 5) and store.batches == []
    res = logship.backfill(store, logship.read_records(tmp_path, ("api", "audit")))
    assert (res.read, res.present, res.sent) == (6, 1, 5) and res.by_kind == {"audit": 5}
    assert len(store.rows) == 6 and "id089" not in store.rows
    again = logship.backfill(store, logship.read_records(tmp_path, ("api", "audit")))
    assert again.sent == 0 and again.present == 6  # idempotent
    since = logship.read_records(tmp_path, ("audit",), logship.parse_since("2026-12-08"))
    assert all(r["ts"].startswith("2026-12-08") for r in since)
