"""Backfill a log store (VictoriaLogs) from the local log files, each record once.

    uv run simkivo-api logs backfill --to http://victorialogs:9428 [--since 2026-12-01] [--dry-run]

Reads var/log/<kind>.jsonl and the rotated <kind>.jsonl.YYYY-MM-DD files of the shipped kinds
(SIMKIVO_LOG_SHIP_KINDS), asks the store which log_ids it already holds for that time range, and
sends only the others, in the same form the shippers use (fields as written, `msg` as the message,
`ts` as the time, `app,host,kind` as the stream). Running it again sends nothing new.

Use it when shipping starts (the history), after switching between Vector and syslog, or after the
receiver was down while syslog was used (records dropped then are still in the files).

Lines written before 0.4.2 lack log_id, app, host and kind: they get a log_id derived from the line
(the same on every run), this host, and the kind of their file; 0.4.1 audit lines have their nested
`audit` fields moved to the top level.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .logs import log_app, log_host

STREAM_FIELDS = "app,host,kind"
BATCH = 1000


def normalize(line: str, kind: str) -> dict | None:
    """One stored line as the shippers send it; None if it is not a JSON record."""
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    if not isinstance(rec, dict) or "ts" not in rec:
        return None
    if isinstance(rec.get("audit"), dict):  # 0.4.1 audit lines
        nested = rec.pop("audit")
        for k, v in nested.items():
            rec.setdefault(k, v)
    if not rec.get("log_id"):
        rec["log_id"] = "h-" + hashlib.sha256(f"{kind}\n{line.strip()}".encode()).hexdigest()[:24]
    rec.setdefault("app", log_app())
    rec.setdefault("host", log_host())
    rec.setdefault("kind", kind)
    rec.setdefault("msg", rec.get("event") or "")
    return rec


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def read_records(directory: Path, kinds: Iterable[str], since: datetime | None = None) -> Iterator[dict]:
    """Every record of the kinds' current and rotated files, oldest file first."""
    for kind in kinds:
        files = sorted(directory.glob(f"{kind}.jsonl.*")) + [directory / f"{kind}.jsonl"]
        for f in files:
            if not f.is_file():
                continue
            with f.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    rec = normalize(line, kind)
                    if rec is None:
                        continue
                    if since is not None and _parse_ts(rec["ts"]) < since:
                        continue
                    yield rec


class VictoriaLogs:
    def __init__(self, url: str, timeout: float = 60.0) -> None:
        self.url = url.rstrip("/")
        self.http = httpx.Client(timeout=timeout)

    def existing_ids(self, start: datetime, end: datetime, app: str) -> set[str]:
        """log_ids the store holds for this app between start and end (inclusive)."""
        q = (f"_time:[{start.isoformat()}, {end.isoformat()}] app:={json.dumps(app)} "
             "| fields log_id")
        r = self.http.post(f"{self.url}/select/logsql/query", data={"query": q})
        r.raise_for_status()
        return {json.loads(x).get("log_id") for x in r.text.splitlines() if x.strip()} - {None}

    def send(self, records: list[dict]) -> None:
        body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
        r = self.http.post(f"{self.url}/insert/jsonline", content=body.encode(), headers={
            "Content-Type": "application/stream+json", "VL-Msg-Field": "msg", "VL-Time-Field": "ts",
            "VL-Stream-Fields": STREAM_FIELDS})
        r.raise_for_status()

    def close(self) -> None:
        self.http.close()


@dataclass
class Result:
    read: int = 0
    present: int = 0
    sent: int = 0
    by_kind: dict = field(default_factory=dict)


def backfill(store, records: Iterable[dict], dry_run: bool = False) -> Result:
    """Send the records the store lacks, a day of records at a time."""
    res = Result()
    by_day: dict[str, list[dict]] = {}
    for rec in records:
        by_day.setdefault(rec["ts"][:10], []).append(rec)
    for day in sorted(by_day):
        recs = by_day[day]
        times = [_parse_ts(r["ts"]) for r in recs]
        apps = {r["app"] for r in recs}
        have: set[str] = set()
        for app in apps:
            have |= store.existing_ids(min(times) - timedelta(seconds=1), max(times) + timedelta(seconds=1), app)
        missing = [r for r in recs if r["log_id"] not in have]
        res.read += len(recs)
        res.present += len(recs) - len(missing)
        for r in missing:
            res.by_kind[r["kind"]] = res.by_kind.get(r["kind"], 0) + 1
        if not dry_run:
            for i in range(0, len(missing), BATCH):
                store.send(missing[i:i + BATCH])
        res.sent += len(missing)
    return res


def parse_since(v: str | None) -> datetime | None:
    if not v:
        return None
    d = datetime.fromisoformat(v)
    return d if d.tzinfo else d.replace(tzinfo=UTC)
