"""Time and cost estimates from earlier trials, and the record of estimate vs actual.

Every finished trial is kept in its run's progress.jsonl; the mean seconds and cost per
(model, case) over all runs under the reports root are the estimate for new trials. Each run
appends its estimate and, later, its actual figures to <bench>/estimates.jsonl, so the
estimates can be checked and reused.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# before any history: rough per-trial figures by provider kind (from the 2026-12-05 smoke)
DEFAULTS = {"ollama": (90.0, 0.0), "openai_compat": (90.0, 0.0), "anthropic": (60.0, 0.05),
            "openai": (60.0, 0.10)}
LOCAL_LANE = "local"  # all local models share one machine and run one after another
LOCAL_KINDS = ("ollama", "openai_compat")


def history(reports_root: Path) -> list[dict]:
    out = []
    for f in sorted(reports_root.glob("*/progress.jsonl")):
        for line in f.read_text().splitlines():
            t = json.loads(line)
            if t.get("status", "done") == "done":
                out.append(t)
    return out


def per_trial(hist: list[dict]) -> dict[tuple[str, str], tuple[float, float, int]]:
    acc: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    for t in hist:
        cost = (t.get("usage") or {}).get("cost_usd", 0.0)
        acc[(t["model"], t["case"])].append((t["seconds"], cost))
        acc[(t["model"], "*")].append((t["seconds"], cost))
    return {k: (sum(s for s, _ in v) / len(v), sum(c for _, c in v) / len(v), len(v)) for k, v in acc.items()}


def predict(pending: list[dict], hist: list[dict]) -> dict[str, Any]:
    table = per_trial(hist)
    models: dict[str, dict] = {}
    lanes: dict[str, float] = defaultdict(float)
    for t in pending:
        kind = t["model"].split(":", 1)[0]
        s, c, n = table.get((t["model"], t["case"])) or table.get((t["model"], "*")) or (*DEFAULTS[kind], 0)
        m = models.setdefault(t["model"], {"trials": 0, "seconds": 0.0, "cost_usd": 0.0, "basis_trials": n})
        m["trials"] += 1
        m["seconds"] += s
        m["cost_usd"] += c
        lanes[LOCAL_LANE if kind in LOCAL_KINDS else t["model"]] += s
    for m in models.values():
        m["seconds"], m["cost_usd"] = round(m["seconds"]), round(m["cost_usd"], 2)
    by_kind: dict[str, float] = defaultdict(float)
    for k, m in models.items():
        by_kind[k.split(":", 1)[0]] += m["cost_usd"]
    return {"trials": len(pending), "models": models, "cost_usd_by_provider": dict(by_kind),
            "wall_seconds": round(max(lanes.values(), default=0)),
            "note": "wall time = the longest lane; cluster queueing is included in the history"}


def actual(done: list[dict]) -> dict[str, Any]:
    models: dict[str, dict] = {}
    for t in done:
        m = models.setdefault(t["model"], {"trials": 0, "seconds": 0.0, "cost_usd": 0.0})
        m["trials"] += 1
        m["seconds"] += t["seconds"]
        m["cost_usd"] += (t.get("usage") or {}).get("cost_usd", 0.0)
    for m in models.values():
        m["seconds"], m["cost_usd"] = round(m["seconds"]), round(m["cost_usd"], 4)
    starts = [t["started"] for t in done]
    ends = [t["started"] + t["seconds"] for t in done]
    by_kind: dict[str, float] = defaultdict(float)
    for k, m in models.items():
        by_kind[k.split(":", 1)[0]] += m["cost_usd"]
    return {"trials": len(done), "models": models, "cost_usd_by_provider": dict(by_kind),
            "wall_seconds": round(max(ends) - min(starts)) if done else 0}


def log(bench_root: Path, run: str, kind: str, data: dict) -> None:
    """Append to <bench>/estimates.jsonl: kind = estimate | actual."""
    bench_root.mkdir(parents=True, exist_ok=True)
    with (bench_root / "estimates.jsonl").open("a") as f:
        f.write(json.dumps({"run": run, "kind": kind, "at": datetime.now(UTC).isoformat(timespec="seconds"),
                            **data}, ensure_ascii=False) + "\n")
