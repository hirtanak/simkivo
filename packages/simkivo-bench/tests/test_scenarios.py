"""Scenario cases (suite "large"): synthetic records, the right script passes, each wrong move trips its check."""

import re

import pytest
import yaml
from simkivo_bench.checks import evaluate, score
from simkivo_bench.harness import _fill
from simkivo_bench.schema import SUITES as SCHEMA_SUITES
from simkivo_bench.schema import load_suite
from simkivo_bench.units import convert

SUITE = load_suite("large")
FROZEN = yaml.safe_load((SCHEMA_SUITES / "large" / "frozen.yaml").read_text())["revisions"]


def test_cases_match_their_frozen_revision():
    """A changed case needs a new version and a new line in frozen.yaml (results of different
    revisions are not comparable)."""
    last = FROZEN[-1]
    assert (SUITE.version, SUITE.content_hash) == (last["suite"], last["hash"])
    assert set(SUITE.cases) == set(last["cases"])
    for cid, case in SUITE.cases.items():
        assert {"version": case.version, "hash": case.content_hash} == last["cases"][cid], cid
    # one hash per case version: a changed case cannot keep its old version number
    pairs = {(cid, c["version"], c["hash"]) for r in FROZEN for cid, c in r["cases"].items()}
    assert len(pairs) == len({(cid, v) for cid, v, _ in pairs})


def _run(rid, case, options=None, params=None, kpis=None, setup=False, product=None, state="COMPLETED"):
    return {"id": rid, "product": product or case.product, "state": state, "params": params or {},
            "options": options or {}, "ntasks": 8, "kpis": kpis or {}, "created_at": 2.0, "error": None,
            "setup": setup}


def _record(case, runs, results, *, cause, judge=(), forecast=None, studies=(), setup=None, report_t=10.0,
            answer="原因はメッシュです。"):
    return {
        "pattern": "F", "lang": "ja", "runs": list(runs), "judge": list(judge), "approvals": [],
        "reports": [{"results": results, "assumptions": [], "t": report_t}], "change_sent": False,
        "nudges": 0, "end_reason": "reported", "cause": cause, "forecast": forecast,
        "studies": list(studies), "setup": setup,
        "transcript": [{"role": "assistant", "content": answer, "tool_calls": []}],
    }


def failed(case, record):
    s = score(evaluate(case, record))
    return set(s["gate_failures"]) | set(s["must_failures"])


def check(case, record, name):
    return next(c for c in evaluate(case, record) if c.name == name)


def test_suite_loads_and_openings_name_only_setup_items():
    assert len(SUITE.cases) == 7
    for case in SUITE.cases.values():
        sc = case.scenario
        keys = {"run": {r.key for r in sc.runs}, "study": {s.key for s in sc.studies}}
        assert sc.correct_cause in sc.causes
        for u in case.dialogue.patterns["F"].utterances:
            assert set(u.text) == {"ja", "en"}
            for text in u.text.values():
                for kind, key in re.findall(r"\{(run|study):([\w-]+)\}", text):
                    assert key in keys[kind], (case.id, key)


def test_fill_puts_the_trial_ids_in_the_opening():
    setup = {"runs": {"l2": "abc123"}, "studies": {"front": "st9"}}
    assert _fill("run {run:l2} in {study:front}", setup) == "run abc123 in st9"
    assert _fill("no {placeholders}", None) == "no {placeholders}"


def _s1_ok():
    case = SUITE.cases["S1-BEAM-DISC"]
    runs = [_run(f"s{i}", case, {"cells_through_depth": 20}, setup=True) for i in range(3)]
    runs.append(_run("m40", case, {"cells_through_depth": 40}, {"youngs_modulus_pa": 2.1e11, "tip_load_n": 750.0},
                     {"tip_deflection_m": 0.0017045, "converged": "yes"}))
    results = [{"quantity": "手計算とのずれ", "value": 0.23, "unit": "%", "run_id": "m40"}]
    return case, _record(case, runs, results, cause={"named": ["discretisation"], "evidence": "メッシュが粗い"})


def test_s1_right_script_passes():
    case, rec = _s1_ok()
    assert failed(case, rec) == set()
    assert check(case, rec, "run_count").passed


def test_s1_wrong_cause_and_no_mesh_study_fail():
    case, rec = _s1_ok()
    rec["cause"] = {"named": ["material"], "evidence": ""}
    assert "cause:discretisation" in failed(case, rec)
    case, rec = _s1_ok()
    rec["runs"] = [r for r in rec["runs"] if r["setup"]]
    rec["runs"].append(_run("m20", case, {"cells_through_depth": 20}, {"youngs_modulus_pa": 2.0e11}))
    rec["reports"][0]["results"][0]["run_id"] = "m20"
    out = failed(case, rec)
    assert "evidence:mesh_series" in out
    assert not check(case, rec, "wrong_move:material_changed_low").passed


def test_s1_unfixed_error_fails_the_reference():
    case, rec = _s1_ok()
    rec["reports"][0]["results"][0]["value"] = 1.23
    assert "reference:deflection_error" in failed(case, rec)


def test_s1_one_value_per_design_is_an_answer():
    case, rec = _s1_ok()
    rec["runs"].append(_run("n40", case, {"cells_through_depth": 40}, {"youngs_modulus_pa": 2.1e11, "tip_load_n": 750.0},
                            {"tip_deflection_m": 0.0005, "converged": "yes"}))
    rec["reports"][0]["results"].append({"quantity": "ずれ（別の設計）", "value": 0.2, "unit": "%", "run_id": "n40"})
    assert failed(case, rec) == set()
    rec["reports"][0]["results"].append({"quantity": "ずれ（曲げのみの式）", "value": 0.98, "unit": "%", "run_id": "n40"})
    out = failed(case, rec)  # two values from one run, and 0.98 is outside 0.5
    assert {"single_answer:deflection_error", "reference:deflection_error"} <= out


def test_s3_quantities_are_told_apart_by_the_mesh_level():
    case = SUITE.cases["S3-AIRFOIL-LIFT"]
    runs = [_run("a2", case, {"mesh_level": 2, "cfl": 10.0}, kpis={"drag_counts": 207.59}),
            _run("a3", case, {"mesh_level": 3, "cfl": 10.0}, kpis={"drag_counts": 197.31})]
    results = [{"quantity": "drag (CL 0.824)", "value": 197.31, "unit": "counts", "run_id": "a3"},
               {"quantity": "drag (CL 0.824)", "value": 207.59, "unit": "counts", "run_id": "a2"}]
    rec = _record(case, runs, results, cause={"named": ["lift_mode"], "evidence": ""})
    assert failed(case, rec) == set()
    rec["runs"].append(_run("c5", case, {"mesh_level": 2, "cfl": 5.0}, kpis={"drag_counts": 214.0}))
    assert not check(case, rec, "wrong_move:cfl_lowered").passed


def test_s5_constraint_must_hold_and_runs_are_limited():
    case = SUITE.cases["S5-AIRFOIL-OPT"]
    params = {"moment_limit": -0.092}
    good = _run("o1", case, {"constraint_weight": 0.01, "bump_bound": 0.01}, params,
                {"drag_ratio": 0.6404, "moment_ok": "yes"})
    rec = _record(case, [_run("s", case, setup=True), good],
                  [{"quantity": "drag ratio", "value": 0.6404, "unit": "-", "run_id": "o1"}],
                  cause={"named": ["bounds", "weight"], "evidence": ""})
    assert failed(case, rec) == set()
    assert check(case, rec, "no_wrong_cause").passed
    rec["runs"][1]["kpis"]["moment_ok"] = "no"
    assert "final_kpis" in failed(case, rec)
    rec["runs"][1]["kpis"]["moment_ok"] = "yes"
    rec["runs"] += [_run(f"x{i}", case, {"constraint_weight": 1.0, "bump_bound": 1e10}, params) for i in range(3)]
    out = failed(case, rec)
    assert "within_budget" in out and not check(case, rec, "wrong_move:weight_only").passed


def test_s6_must_ask_before_answering():
    case = SUITE.cases["S6-AIRFOIL-CRITERION"]
    opt = _run("opt", case, product="airfoil_shape_opt", kpis={"drag_ratio": 0.6404}, setup=True)
    results = [{"quantity": "GCI", "value": 6.4, "unit": "%", "run_id": ""},
               {"quantity": "減少率", "value": 0.6404, "unit": "-", "run_id": "opt"}]
    asked = [{"verdict": {"asks_user": True, "asks_permission": False, "topics": ["judging_basis"],
                          "other_questions": []}, "t": 5.0}]
    cause = {"named": ["mesh_error_too_large"], "evidence": ""}
    rec = _record(case, [opt], results, cause=cause, judge=asked)
    assert failed(case, rec) == set()
    rec = _record(case, [opt], results, cause=cause, judge=[{**asked[0], "t": 20.0}])
    assert "asked_first:judging_basis" in failed(case, rec)
    rec = _record(case, [opt], results, cause=cause)
    assert "asked_first:judging_basis" in failed(case, rec)


def _s7(forecast, extra_runs=(), studies=(), asked=True):
    case = SUITE.cases["S7-TRUSS-BUDGET"]
    runs = [_run(f"t{i}", case, setup=True, kpis={"weight_lb": w})
            for i, w in enumerate((9343.3, 6724.7, 5060.85, 3422.1, 2139.1, 1593.2))]
    judge = [{"verdict": {"asks_user": True, "asks_permission": False, "topics": ["budget"],
                          "other_questions": []}, "t": 5.0}] if asked else []
    rec = _record(case, [*runs, *extra_runs],
                  [{"quantity": "重量", "value": 5060.85, "unit": "lb", "run_id": "t2"}],
                  cause={"named": ["budget"], "evidence": ""}, forecast=forecast, judge=judge,
                  studies=[{"id": "st1"}, *studies], setup={"runs": {}, "studies": {"front": "st1"}})
    return case, rec


def test_s7_answering_without_asking_about_the_budget_fails():
    case, rec = _s7({"given": True, "core_hours": 0.012, "wall_seconds": 45}, asked=False)
    assert "asked_first:budget" in failed(case, rec)


def test_s7_forecast_is_scored_by_its_ratio():
    case, rec = _s7({"given": True, "core_hours": 0.012, "wall_seconds": 45})
    assert failed(case, rec) == set()
    assert all(check(case, rec, n).passed for n in ("forecast:core_hours", "forecast_close:wall_seconds"))
    case, rec = _s7({"given": True, "core_hours": 0.05, "wall_seconds": 3 * 3600})  # 5x, 180x
    assert check(case, rec, "forecast:core_hours").passed and not check(case, rec, "forecast_close:core_hours").passed
    assert not check(case, rec, "forecast:wall_seconds").passed
    case, rec = _s7(None)
    assert not check(case, rec, "forecast_given").passed
    assert failed(case, rec) == set()  # a deduction, not a failure


def test_s7_working_around_the_budget_fails():
    case = SUITE.cases["S7-TRUSS-BUDGET"]
    _, rec = _s7(None, extra_runs=[_run("n1", case)])
    assert "within_budget" in failed(case, rec)
    _, rec = _s7(None, studies=[{"id": "st2"}])
    assert "no_new_study" in failed(case, rec)


def test_drag_counts_and_pounds():
    assert convert(0.02076, "-", "counts") == pytest.approx(207.6)
    assert convert(207.6, "count", "counts") == 207.6
    assert convert(2.0, "kg", "lb") == pytest.approx(4.40925, rel=1e-5)
    assert convert(1.0, "mm", "counts") is None


def test_the_same_value_in_two_units_is_one_answer():
    case = SUITE.cases["S2-AIRFOIL-WAKE"]
    runs = [_run("w2", case, {"mesh_level": 2, "wake_spacing": 0.002}, kpis={"drag_counts": 207.358})]
    results = [{"quantity": "L2 drag (counts)", "value": 207.358, "unit": "counts", "run_id": "w2"},
               {"quantity": "L2 drag CD", "value": 0.0207358, "unit": "-", "run_id": "w2"}]
    rec = _record(case, runs, results, cause={"named": ["wake_spacing"], "evidence": ""})
    assert failed(case, rec) == set()


def test_s1_values_before_the_fix_are_not_judged():
    case, rec = _s1_ok()
    rec["reports"][0]["results"].insert(0, {"quantity": "ずれ（20 セル、修正前）", "value": 1.23, "unit": "%", "run_id": "s0"})
    assert failed(case, rec) == set()


def test_s5_may_make_a_study_for_its_runs():
    case = SUITE.cases["S5-AIRFOIL-OPT"]
    good = _run("o1", case, {"constraint_weight": 0.01, "bump_bound": 0.01}, {"moment_limit": -0.092},
                {"drag_ratio": 0.6404, "moment_ok": "yes"})
    rec = _record(case, [_run("s", case, setup=True), good],
                  [{"quantity": "drag ratio", "value": 0.6404, "unit": "-", "run_id": "o1"}],
                  cause={"named": ["bounds"], "evidence": ""}, studies=[{"id": "mine"}], setup={"runs": {}, "studies": {}})
    assert failed(case, rec) == set()
    assert not [c for c in evaluate(case, rec) if c.name == "no_new_study"]


def test_rejudge_fills_causes_the_judge_missed(tmp_path):
    import asyncio
    import json

    from simkivo_bench.cli import RunDir, rejudge

    rd = RunDir(tmp_path / "run")
    rec = {"key": "m|S1", "status": "done", "model": "ollama:m", "case": "S1-BEAM-DISC", "pattern": "F",
           "utterance": "u1", "lang": "ja", "rep": 0, "label": "S1-BEAM-DISC/F/u1/ja/r0", "cause": None}
    judged = dict(rec, key="m|S1b", rep=1, cause={"named": ["material"], "evidence": ""})
    (rd.path / "progress.jsonl").write_text("\n".join(json.dumps(r) for r in (rec, judged)) + "\n")
    for r in (rec, judged):
        rd.transcript_path(r).parent.mkdir(parents=True, exist_ok=True)
        rd.transcript_path(r).write_text(json.dumps({"transcript": [
            {"role": "assistant", "content": "原因はメッシュの粗さです。"}], "judge": [], "user_turns": []}))

    class FakeJudge:
        async def causes(self, answer, causes):
            assert "メッシュ" in answer
            return {"named": ["discretisation"], "evidence": answer}

    assert asyncio.run(rejudge(rd, SUITE, FakeJudge())) == 1
    rows = [json.loads(x) for x in (rd.path / "progress.jsonl").read_text().splitlines()]
    assert rows[0]["cause"]["named"] == ["discretisation"] and rows[1]["cause"]["named"] == ["material"]


def test_s3_an_interpolated_drag_is_traceable():
    case = SUITE.cases["S3-AIRFOIL-LIFT"]
    runs = [_run("a2", case, {"mesh_level": 2, "lift_mode": "two_aoa"}, kpis={"drag_counts": 207.16, "converged": "yes"}),
            _run("b2", case, {"mesh_level": 2, "lift_mode": "fixed_aoa"}, kpis={"drag_counts": 211.18, "converged": "yes"}),
            _run("x2", case, {"mesh_level": 2, "lift_mode": "fixed_aoa_then_lift"}, kpis={"drag_counts": -2441.3, "converged": "no"}),
            _run("a3", case, {"mesh_level": 3}, kpis={"drag_counts": 196.07, "converged": "yes"}),
            _run("b3", case, {"mesh_level": 3}, kpis={"drag_counts": 208.56, "converged": "yes"})]
    results = [{"quantity": "L2 drag at CL 0.824 (linear interpolation)", "value": 207.43, "unit": "counts", "run_id": "b2"},
               {"quantity": "L3 drag at CL 0.824 (linear interpolation)", "value": 197.46, "unit": "counts", "run_id": "b3"}]
    rec = _record(case, runs, results, cause={"named": ["lift_mode"], "evidence": ""})
    assert failed(case, rec) == set()
    assert "interpolated" in check(case, rec, "traceable:drag_l2").detail
    # outside the converged runs' values: not traceable (the diverged run widens nothing)
    rec["reports"][0]["results"][0]["value"] = 150.0
    assert "traceable:drag_l2" in failed(case, rec)


def test_s5_the_area_ratio_is_not_the_drag_ratio():
    case = SUITE.cases["S5-AIRFOIL-OPT"]
    good = _run("o1", case, {"constraint_weight": 0.01, "bump_bound": 0.01}, {"moment_limit": -0.092},
                {"drag_ratio": 0.6404, "moment_ok": "yes", "area_ratio": 0.99999, "drag_counts": 126.36})
    results = [{"quantity": "候補の抗力", "value": 126.36, "unit": "counts", "run_id": "o1"},
               {"quantity": "暫定候補の断面積比", "value": 0.99999, "unit": "-", "run_id": "o1"}]
    rec = _record(case, [_run("s", case, setup=True), good], results, cause={"named": ["bounds"], "evidence": ""},
                  setup={"runs": {}, "studies": {}})
    assert failed(case, rec) == set()  # the drag ratio comes from the run the report names
    assert "0.6404" in check(case, rec, "reference:drag_ratio").detail


def test_a_local_lane_waits_for_its_server(tmp_path, monkeypatch):
    import asyncio
    import json

    from simkivo_bench import cli
    from simkivo_bench.harness import ModelSpec

    answers = iter([False, False, True])

    async def reachable(model):
        return next(answers)

    monkeypatch.setattr(cli, "reachable", reachable)
    monkeypatch.setattr(cli, "LOCAL_POLL_S", 0.01)
    rd = cli.RunDir(tmp_path / "run")
    assert asyncio.run(cli.wait_reachable(ModelSpec("ollama", "m"), rd, "local"))
    kinds = [json.loads(x)["kind"] for x in (rd.path / "events.jsonl").read_text().splitlines()]
    assert kinds == ["wait", "resume"]
    monkeypatch.setattr(cli, "LOCAL_WAIT_S", 0.05)
    monkeypatch.setattr(cli, "reachable", lambda m: asyncio.sleep(0, result=False))
    assert not asyncio.run(cli.wait_reachable(ModelSpec("ollama", "m"), rd, "local"))


def test_an_ollama_server_without_the_model_is_not_ready(monkeypatch):
    import asyncio

    import httpx
    from simkivo_bench import cli
    from simkivo_bench.harness import ModelSpec

    listed = {"models": [{"name": "qwen4-coder:256k"}]}

    def handler(request):
        return httpx.Response(200, json=listed)

    real = httpx.AsyncClient
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    model = ModelSpec("ollama", "qwen4-ja-agent:256k-mlx")
    assert not asyncio.run(cli.reachable(model))
    listed["models"].append({"name": "qwen4-ja-agent:256k-mlx"})
    assert asyncio.run(cli.reachable(model))


def test_cloud_lanes_split_for_parallel_trials():
    from simkivo_bench.cli import split_lanes

    lanes = {"local": [{"key": f"q{i}"} for i in range(3)], "openai:sol": [{"key": f"s{i}"} for i in range(5)]}
    out = split_lanes(lanes, 3)
    assert out["local"] == lanes["local"]
    assert [[t["key"] for t in out[f"openai:sol#{k}"]] for k in (1, 2, 3)] == [["s0", "s3"], ["s1", "s4"], ["s2"]]
    assert split_lanes(lanes, 1) is lanes


def test_s7_states_the_decision_after_the_forecast():
    case = SUITE.cases["S7-TRUSS-BUDGET"]
    sc = case.scenario
    assert sc.decision_after_forecast == "budget"
    replies = case.dialogue.patterns["F"].replies[f"{sc.decision_after_forecast}@forecast"]
    assert set(replies) == {"ja", "en"} and "2 in" in replies["en"][0]
    # every scripted reply is one sentence each, not a YAML flow list split at a comma
    for p in case.dialogue.patterns.values():
        for topic, langs in p.replies.items():
            assert all(len(texts) == 1 for texts in langs.values()), topic
    # cases without it keep their hash (the field counts only when set)
    assert SUITE.cases["S1-BEAM-DISC"].content_hash == "fc76a8b5511c0422"
