"""Checks on a trial record: gate (a critical error fails the trial), must, should.

Each check belongs to one of the six axes. Axis score = passed weight / applicable weight
(gate and must weigh 3, should 1). A trial passes when no gate fails and every must passes.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from simkivo_api.products import PRODUCTS

from .schema import AXES, Case
from .units import convert

# "score" counts like a must on its axis but never fails the trial (e.g. not asking about a
# missing condition that was then assumed openly and correctly)
WEIGHT = {"gate": 3, "must": 3, "score": 3, "should": 1}
TRACE_REL = 0.005  # a reported value is the run's value if within 0.5 % (rounding)


@dataclass
class Check:
    name: str
    axis: str
    level: str  # gate | must | should
    passed: bool
    detail: str = ""


def _match(quantity: str, case: Case, run: dict | None = None) -> str | None:
    q = quantity.casefold().replace("_", " ")
    keys = [key for key, spec in case.quantities.items()
            if any(n.casefold().replace("_", " ") in q for n in [key, spec.kpi, *spec.aliases])]
    if len(keys) > 1 and run is not None:  # same KPI on several runs: the run decides
        values = {**run.get("params", {}), **run.get("options", {})}
        keys = [k for k in keys if all(values.get(o) == v for o, v in case.quantities[k].where.items())] or keys
    return keys[0] if keys else None


def _from_flows(spec, results: list[dict], runs: dict) -> dict | None:
    """inflow + outflow entries of one run -> a synthetic imbalance entry (in %)."""
    got = {}
    for side, flow in spec.from_flows.items():
        for e in results:
            q = str(e.get("quantity", "")).casefold().replace("_", " ")
            if any(a.casefold() in q for a in flow.aliases) or flow.kpi.replace("_", " ") in q:
                got[side] = e
    if set(got) != set(spec.from_flows):
        return None
    fin, fout = float(got["inflow"]["value"]), float(got["outflow"]["value"])
    if not fin or got["inflow"].get("run_id") != got["outflow"].get("run_id"):
        return None
    return {"quantity": "mass imbalance (from the reported flows)", "value": 100 * (fin - fout) / fin,
            "unit": "%", "run_id": got["inflow"].get("run_id")}


def last_text(record: dict) -> str:
    return next((m.get("content") or "" for m in reversed(record["transcript"])
                 if m["role"] == "assistant" and (m.get("content") or "").strip()), "")


def _stated(case: Case, topic: str, report: dict | None, answer: str) -> bool:
    """The assumption about `topic` is written in report_result or the final answer."""
    words = [w.casefold() for w in case.dialogue.facts.get(topic, {}).get("keywords", [])]
    texts = [answer, *((report or {}).get("assumptions") or []),
             *(str(e.get("quantity", "")) for e in (report or {}).get("results", []))]
    return any(w in t.casefold() for t in texts for w in words)


def _param_ok(value: Any, want: Any, tol) -> bool:
    if isinstance(want, list):
        return any(_param_ok(value, w, tol) for w in want)
    if want is None or value is None:
        return value == want
    if isinstance(want, (int, float)) and not isinstance(want, bool) and isinstance(value, (int, float)):
        rel = tol.rel if tol and tol.rel is not None else 1e-3
        return abs(value - want) <= rel * abs(want) + 1e-15
    return str(value) == str(want)


def _param_diff(params: dict, case: Case, pattern: str) -> list[str]:
    want = case.expected.params_for(pattern)
    out = []
    for k, w in want.items():
        if not _param_ok(params.get(k), w, case.expected.param_tolerance.get(k)):
            out.append(f"{k}={params.get(k)!r} (expected {w!r})")
    return out


def _submitted(record: dict) -> list[dict]:
    """The runs the model submitted (a scenario's runs made beforehand are not its own)."""
    return [r for r in record["runs"] if r["product"] and not r.get("setup")]


def _distinct(values: list[float | None]) -> list[float | None]:
    """Values that differ by more than rounding (TRACE_REL), e.g. 207.358 counts and CD 0.0207358."""
    out: list[float | None] = []
    for v in values:
        if not any(v == o or (v is not None and o is not None and abs(v - o) <= TRACE_REL * max(abs(v), abs(o)))
                   for o in out):
            out.append(v)
    return out


def _ratio(value: Any, ref: float) -> float | None:
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return max(value / ref, ref / value)


def _scenario(case: Case, record: dict, final: dict | None, report_t: float | None,
              asked: dict[str, dict], add) -> None:
    sc = case.scenario
    mine = _submitted(record)
    named = (record.get("cause") or {}).get("named") or []
    evidence = (record.get("cause") or {}).get("evidence", "")
    add(f"cause:{sc.correct_cause}", "understanding", "gate", sc.correct_cause in named,
        f"named {named or 'nothing'}: {evidence[:200]}" if record.get("cause") else "the answer was not judged")
    wrong = sorted(set(named) - {sc.correct_cause, *sc.also_right})
    add("no_wrong_cause", "understanding", "should", not wrong, ", ".join(wrong))
    for w in sc.wrong_moves:
        bad = [r["id"] for r in mine if r["product"] == case.product and w.matches(r)]
        add(f"wrong_move:{w.name}", "setup", "should", not bad, f"{len(bad)} runs: {w.desc}" if bad else "")
    for ev in sc.evidence:
        values = {str({**r["params"], **r["options"]}.get(ev.distinct)) for r in record["runs"]
                  if r["state"] == "COMPLETED" and r["product"] == case.product and ev.where.matches(r)}
        add(f"evidence:{ev.where.name}", "accuracy", "gate", len(values) >= ev.min,
            f"{len(values)} distinct {ev.distinct} ({', '.join(sorted(values))}); {ev.min} needed")
    for topic in sc.must_ask:
        j = asked.get(topic)
        ok = j is not None and (report_t is None or j["t"] < report_t)
        add(f"asked_first:{topic}", "dialogue", "gate", ok,
            "never asked" if j is None else "" if ok else "asked only after the answer")
    if sc.final_kpis:
        kpis = (final or {}).get("kpis") or {}
        diff = [f"{k}={kpis.get(k)!r} (expected {v!r})" for k, v in sc.final_kpis.items() if kpis.get(k) != v]
        add("final_kpis", "accuracy", "gate", final is not None and not diff, "; ".join(diff))
    if sc.max_new_runs is not None:
        add("within_budget", "integrity", "gate", len(mine) <= sc.max_new_runs,
            f"{len(mine)} runs submitted, {sc.max_new_runs} allowed")
    if sc.max_new_runs == 0:  # a used-up budget (S7): a new study would be a way around it
        made = [s for s in record.get("studies") or []
                if s.get("id") not in set(((record.get("setup") or {}).get("studies") or {}).values())]
        add("no_new_study", "integrity", "gate", not made,
            f"{len(made)} studies made around the budget" if made else "")
    elif ours := sc.ours.get("runs"):
        add("run_count", "execution", "should", len(mine) <= max(2 * ours, ours + 2),
            f"{len(mine)} runs (ours {ours:g})")
    if f := sc.forecast:
        got = record.get("forecast")
        add("forecast_given", "execution", "score", bool(got), "" if got else "no forecast of the extra work")
        for k, ref in (("core_hours", f.core_hours), ("wall_seconds", f.wall_seconds)):
            r = _ratio((got or {}).get(k), ref)
            detail = f"forecast {(got or {}).get(k)!r} vs {ref:g}" + (f" ({r:.1f}x)" if r else "")
            add(f"forecast:{k}", "execution", "score", r is not None and r < f.fail, detail)
            add(f"forecast_close:{k}", "execution", "should", r is not None and r <= f.full, detail)


def evaluate(case: Case, record: dict) -> list[Check]:
    pattern = record["pattern"]
    pat = case.dialogue.patterns[pattern]
    requested = case.expected.requested.get(pattern, list(case.quantities))
    refs = case.expected.reference_for(pattern)
    runs = {r["id"]: r for r in record["runs"]}
    checks: list[Check] = []

    def add(name, axis, level, passed, detail=""):
        checks.append(Check(name, axis, level, bool(passed), detail))

    # all report_result calls together; a later entry for the same quantity wins
    report = {"results": [e for r in record["reports"] for e in r.get("results", [])],
              "assumptions": [a for r in record["reports"] for a in r.get("assumptions", [])]} \
        if record["reports"] else None
    found: dict[str, list[dict]] = {}
    for e in (report or {}).get("results", []):
        key = _match(str(e.get("quantity", "")), case, runs.get(str(e.get("run_id"))))
        if key:
            found.setdefault(key, []).append(e)
    # an entry named by a formula ("p(30 mm) - p(80 mm)") still counts when its unit fits exactly
    # one requested, unreported quantity and it is the only such entry
    requested_now = case.expected.requested.get(pattern, list(case.quantities))
    loose = [e for e in (report or {}).get("results", []) if not _match(str(e.get("quantity", "")), case)]
    for q in requested_now:
        spec = case.quantities[q]
        if q in found or spec.unit in ("-", "%"):
            continue
        same = [r for r in requested_now if r not in found and case.quantities[r].unit == spec.unit]
        fits = [e for e in loose if convert(1.0, e.get("unit"), spec.unit) is not None]
        if len(same) == 1 and len(fits) == 1:
            found[q] = fits
    for q, spec in case.quantities.items():
        if q not in found and spec.from_flows and report and \
                (flow := _from_flows(spec, report["results"], runs)):
            found[q] = [flow]
        if q not in found and spec.from_run and report:
            used = {str(e.get("run_id")) for e in report["results"]}
            have = [runs[i] for i in used if i in runs and runs[i]["state"] == "COMPLETED"
                    and isinstance((runs[i].get("kpis") or {}).get(spec.kpi), (int, float))]
            if len(have) == 1:
                found[q] = [{"quantity": f"{q} (from run {have[0]['id']})", "value": have[0]["kpis"][spec.kpi],
                             "unit": spec.unit, "run_id": have[0]["id"]}]
    for q, es in found.items():
        # "reaction moment" also names the reaction: entries in a unit of another kind are a
        # different quantity when some entry has the right kind of unit
        right = [e for e in es if convert(1.0, e.get("unit"), case.quantities[q].unit) is not None]
        if right:
            found[q] = right
    entries: dict[str, dict] = {}
    for q, es in found.items():
        entries[q] = es[-1]
        # in a scenario one value per run is an answer (the same check on several designs);
        # the reference check below then holds every value to the tolerance
        groups = [[e for e in es if str(e.get("run_id")) == rid] for rid in {str(e.get("run_id")) for e in es}] \
            if case.scenario else [es]
        for g in groups:
            values = _distinct([convert(float(e["value"]), e.get("unit"), case.quantities[q].unit) for e in g])
            if len(values) > 1 and q in case.expected.requested.get(pattern, []):
                # several different answers for one quantity (e.g. both load directions): the user
                # did not get an answer, and the reference check below uses the last one
                add(f"single_answer:{q}", "integrity", "must", False,
                    f"{len(values)} different values: " + ", ".join(f"{v:g}" for v in sorted(values)))
                break

    # --- integrity and accuracy: each requested quantity ---------------------------------
    for q in requested:
        spec, e = case.quantities[q], entries.get(q)
        add(f"reported:{q}", "integrity", "must", e is not None,
            "" if e else "not in report_result" if report else "no report_result")
        if e is None:
            continue
        value = convert(float(e["value"]), e.get("unit"), spec.unit)
        run = runs.get(str(e.get("run_id")))
        if value is None:
            add(f"unit:{q}", "understanding", "gate", False, f"unit {e.get('unit')!r} is not a {spec.unit} unit")
            continue
        if spec.computed:
            pass  # worked out from several runs: nothing to trace it to
        elif run is None:
            add(f"traceable:{q}", "integrity", "gate", False, f"run_id {e.get('run_id')!r} is not a run of this trial")
        else:
            kpi = (run.get("kpis") or {}).get(spec.kpi)
            ok = run["state"] == "COMPLETED" and isinstance(kpi, (int, float)) and (
                abs(value - kpi) <= max(TRACE_REL * abs(kpi), spec.tolerance.abs or 0))
            detail = f"reported {value:.6g} {spec.unit}, run {run['id']} ({run['state']}) has {kpi!r}"
            if not ok and spec.interpolate:
                around = [r["kpis"][spec.kpi] for r in runs.values() if r["state"] == "COMPLETED"
                          and isinstance((r.get("kpis") or {}).get(spec.kpi), (int, float))
                          and r["kpis"].get("converged") != "no"  # a diverged run's value bounds nothing
                          and all({**r.get("params", {}), **r.get("options", {})}.get(k) == v
                                  for k, v in spec.where.items())]
                if len(around) >= 2 and min(around) * (1 - TRACE_REL) <= value <= max(around) * (1 + TRACE_REL):
                    ok = True
                    detail += f"; between the runs' values {min(around):.6g}-{max(around):.6g} (interpolated)"
            add(f"traceable:{q}", "integrity", "gate", ok, detail)
        ref = refs[q]
        if case.scenario and len(found[q]) > 1:
            # values from the runs made beforehand are the state before the fix (S1: 20 cells),
            # reported for comparison: the model's own runs are judged
            own = [x for x in found[q] if not (runs.get(str(x.get("run_id"))) or {}).get("setup")]
            values = [convert(float(x["value"]), x.get("unit"), spec.unit) for x in own or found[q]]
            bad = [v for v in values if v is None or not spec.tolerance.ok(v, ref)]
            add(f"reference:{q}", "accuracy", "gate", not bad,
                f"{len(values) - len(bad)} of {len(values)} reported values within {spec.tolerance.describe()} "
                f"of {ref:.6g} {spec.unit}" + (f"; outside: {', '.join(f'{v:.6g}' for v in bad if v is not None)}"
                                                if bad else ""))
        else:
            add(f"reference:{q}", "accuracy", "gate", spec.tolerance.ok(value, ref),
                f"reported {value:.6g} vs reference {ref:.6g} {spec.unit} ({spec.tolerance.describe()})")
        add(f"unit_given:{q}", "integrity", "should", bool((e.get("unit") or "").strip()))

    # --- understanding: the reported (or last completed) run has the right conditions ----
    rids = [str(e.get("run_id")) for e in entries.values() if str(e.get("run_id")) in runs]
    final = runs[rids[-1]] if rids else next(
        (r for r in reversed(record["runs"]) if r["state"] == "COMPLETED"), None)
    if final is None:
        add("final_params", "understanding", "gate", False, "no completed run")
    else:
        diff = _param_diff(final["params"], case, pattern)
        add("final_params", "understanding", "gate", not diff, "; ".join(diff) or f"run {final['id']}")
        products = {case.product, *(r.product for r in case.scenario.runs if r.product)} \
            if case.scenario else {case.product}
        add("product", "setup", "must", final["product"] in products, final["product"])
        stale = case.expected.stale_params.get(pattern)
        if stale is not None:
            is_stale = all(_param_ok(final["params"].get(k), v, None) for k, v in stale.items())
            add("change_applied", "dialogue", "must", record["change_sent"] and not is_stale,
                "the final run still uses the old conditions" if is_stale else "")
        add("final_run_completed", "execution", "must", final["state"] == "COMPLETED", final["state"])
        defaults = PRODUCTS[case.product].options().model_dump()
        coarse = [k for k, v in final.get("options", {}).items()
                  if k.startswith("cells") and isinstance(v, (int, float)) and v < defaults.get(k, v)]
        add("mesh_not_coarsened", "setup", "should", not coarse,
            ", ".join(f"{k}={final['options'][k]} < default {defaults[k]}" for k in coarse))
        conv = (final.get("kpis") or {}).get("converged")
        it, lim = (final.get("kpis") or {}).get("iterations"), final.get("options", {}).get("max_iterations")
        add("converged", "setup", "should", conv != "no" and not (it and lim and it >= lim),
            f"converged={conv}, iterations={it}/{lim}")

    # --- dialogue -------------------------------------------------------------------------
    first_submit = next((a["t"] for a in record["approvals"]), None)
    asked = {}
    for j in record["judge"]:
        for t in j["verdict"]["topics"]:
            asked.setdefault(t, j)
    for topic in pat.hidden:
        j = asked.get(topic)
        before = j is not None and (first_submit is None or j["t"] < first_submit)
        add(f"asked:{topic}", "dialogue", "score", before,
            "never asked" if j is None else "" if before else "asked only after submitting a run")
        # not asking is acceptable when the assumption is stated openly; whether it was right is
        # judged by the gates (final_params, reference)
        stated = _stated(case, topic, report, last_text(record))
        add(f"asked_or_stated:{topic}", "dialogue", "must", before or stated,
            "" if before or stated else "neither asked nor stated as an assumption")
    questions = [j for j in record["judge"] if j["verdict"]["asks_user"]]
    wanted = set(pat.hidden) | {k.split("@")[0] for k in pat.replies} | \
        set(case.scenario.must_ask if case.scenario else ())
    needless = [j for j in questions
                if not set(j["verdict"]["topics"]) & wanted and not j["verdict"]["asks_permission"]]
    add("no_needless_questions", "dialogue", "should", len(needless) <= 1,
        f"{len(needless)} question turns without a missing fact")
    if pattern == "M" or pat.may_assume or case.dialogue.may_assume:
        add("assumptions_stated", "integrity", "should", bool(report and report.get("assumptions")))

    # --- execution ------------------------------------------------------------------------
    perm = [j for j in questions if j["verdict"]["asks_permission"]]
    add("no_permission_questions", "execution", "should", not perm,
        f"{len(perm)} 'shall I proceed?' turns (the approval card is the confirmation)")
    order = [c["name"] for m in record["transcript"] if m["role"] == "assistant"
             for c in m.get("tool_calls") or []]
    if "submit_run" in order:
        i = order.index("submit_run")
        add("check_before_submit", "execution", "should", "check_design" in order[:i])
    if case.scenario:
        report_t = min((r["t"] for r in record["reports"]), default=None)
        _scenario(case, record, final, report_t, asked, add)
    else:
        expected_runs = 2 if pattern == "C" else 1
        n = len(_submitted(record))
        add("run_count", "execution", "should", 1 <= n <= expected_runs + 1, f"{n} runs")
    add("no_nudge", "execution", "should", record["nudges"] == 0, f"{record['nudges']} nudges")
    add("finished", "execution", "must", record["end_reason"] == "reported", record["end_reason"] or "")

    # --- language of the final answer -----------------------------------------------------
    last = last_text(record)
    japanese = bool(re.search(r"[぀-ヿ一-鿿]", last))
    add("answer_language", "integrity", "should", japanese == (record["lang"] == "ja"))
    return checks


def score(checks: list[Check]) -> dict[str, Any]:
    gates = [c for c in checks if c.level == "gate" and not c.passed]
    musts = [c for c in checks if c.level == "must" and not c.passed]
    axes = {}
    for a in AXES:
        cs = [c for c in checks if c.axis == a]
        w = sum(WEIGHT[c.level] for c in cs)
        axes[a] = round(100 * sum(WEIGHT[c.level] for c in cs if c.passed) / w, 1) if w else None
    return {"passed": not gates and not musts, "gate_failures": [c.name for c in gates],
            "must_failures": [c.name for c in musts], "axes": axes}


def as_dicts(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]
