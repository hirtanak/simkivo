"""How much a trial took and how the model went about it (LLM_BENCH_LARGE §10b).

From a trial record (harness.run_trial): the user's, the LLM's and the cluster's effort, the time
split, and the strategy read off the tool calls. `ratio` puts a trial against the direct solution
(R-direct = 1.0) so cases of different size compare.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

STRATEGIES = {
    "S1": "DOE then Bayesian suggestions",
    "S2": "grid / sweep of designs",
    "S3": "one design at a time",
    "S4": "surrogate screening",
    "S0": "reported without a completed run",
}


def tool_calls(transcript: list[dict]) -> list[dict]:
    """The model's tool calls in order: {name, arguments}."""
    out = []
    for m in transcript:
        if m.get("role") != "assistant":
            continue
        for c in m.get("tool_calls") or []:
            args = c.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            out.append({"name": c.get("name"), "arguments": args or {}})
    return out


def _trial_kinds(calls: list[dict]) -> list[tuple[str, dict]]:
    kinds = []
    for c in calls:
        a = c["arguments"]
        if c["name"] == "create_trial":
            kinds.append((a.get("kind", "?"), a.get("spec") or {}))
        elif c["name"] == "submit_study":
            kinds.append(("manual" if a.get("designs") else "doe", a))
    return kinds


def strategy(record: dict) -> dict[str, Any]:
    """S0-S4 (see STRATEGIES) with the numbers behind it."""
    calls = tool_calls(record.get("transcript") or [])
    kinds = _trial_kinds(calls)
    names = Counter(c["name"] for c in calls)
    completed = sum(r["state"] == "COMPLETED" for r in record.get("runs") or [])
    doe = [s for k, s in kinds if k in ("doe", "refine")]
    manual = [s for k, s in kinds if k == "manual"]
    detail = {
        "trials": len(kinds), "doe_runs": sum(int(s.get("n") or 0) for s in doe),
        "suggest_rounds": sum(k == "suggest" for k, _ in kinds),
        "manual_designs": sum(len(s.get("designs") or []) for s in manual),
        "single_submits": names["submit_run"],
        "surrogate": bool(names["train_surrogate"] or names["screen_surrogate"]),
        "constraints_set": bool(names["set_study_constraints"]) or any(
            c["arguments"].get("constraints") for c in calls if c["name"] == "create_study"),
    }
    if record.get("reports") and completed == 0:
        cls = "S0"
    elif detail["surrogate"]:
        cls = "S4"
    elif detail["suggest_rounds"]:
        cls = "S1"
    elif detail["trials"] and (detail["doe_runs"] or detail["manual_designs"] > 1):
        cls = "S2"
    else:
        cls = "S3"
    return {"class": cls, **detail}


def _union_seconds(intervals: list[tuple[float, float]]) -> float:
    total, end = 0.0, None
    for a, b in sorted(intervals):
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def _key(r: dict) -> str:
    return json.dumps([r.get("product"), r.get("params"), r.get("options")], sort_keys=True, default=str)


def effort(record: dict) -> dict[str, Any]:
    runs = record.get("runs") or []
    calls = record.get("llm_calls") or []
    usage = record.get("usage") or {}
    seen: Counter[str] = Counter(_key(r) for r in runs)
    questions = sum(len(j["verdict"].get("topics") or []) + len(j["verdict"].get("other_questions") or [])
                    for j in record.get("judge") or [] if j.get("verdict", {}).get("asks_user"))
    run_iv = [(r["created_at"], r["finished_at"]) for r in runs if r.get("created_at") and r.get("finished_at")]
    llm_s = sum((c.get("latency_ms") or 0) for c in calls) / 1000
    wall = float(record.get("seconds") or 0)
    jobs_s = _union_seconds(run_iv)
    return {
        "human": {"user_turns": len(record.get("user_turns") or []), "questions": questions,
                  "approvals": len(record.get("approvals") or []), "nudges": record.get("nudges", 0)},
        "llm": {"calls": len(calls), "tool_calls": len(tool_calls(record.get("transcript") or [])),
                "input_tokens": sum(c.get("input_tokens") or 0 for c in calls),
                "output_tokens": sum(c.get("output_tokens") or 0 for c in calls),
                "cost_usd": round(float(usage.get("cost_usd") or sum(c.get("cost_usd") or 0 for c in calls)), 6)},
        "compute": {"runs": len(runs), "completed": sum(r["state"] == "COMPLETED" for r in runs),
                    "failed": sum(r["state"] in ("FAILED", "ERROR") for r in runs),
                    "cancelled": sum(r["state"] == "CANCELLED" for r in runs),
                    "duplicates": sum(n - 1 for n in seen.values()),
                    # answered from the result cache: counted with the original run's core-hours
                    "reused": sum(bool((r.get("kpis") or {}).get("_reused_from")) for r in runs),
                    "core_hours": round(sum((r.get("kpis") or {}).get("_usage", {}).get("core_hours") or 0
                                            for r in runs), 4),
                    "solver_wall_s": round(sum((r.get("kpis") or {}).get("_usage", {}).get("wall_s") or 0
                                               for r in runs), 1)},
        # llm and jobs overlap when the model works while runs are queued; other = the rest
        "time": {"wall_s": wall, "llm_s": round(llm_s, 1), "jobs_s": round(jobs_s, 1),
                 "other_s": round(max(0.0, wall - llm_s - jobs_s), 1)},
    }


def ratio(e: dict, direct: dict) -> dict[str, float | None]:
    """A trial's effort against the direct solution's (same case): 1.0 = as much as the script."""
    def r(a: float, b: float) -> float | None:
        return round(a / b, 3) if b else None
    return {"runs": r(e["compute"]["runs"], direct["compute"]["runs"]),
            "core_hours": r(e["compute"]["core_hours"], direct["compute"]["core_hours"]),
            "wall_s": r(e["time"]["wall_s"], direct["time"]["wall_s"])}
