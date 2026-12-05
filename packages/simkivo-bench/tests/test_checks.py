"""Checks on synthetic trial records: the right script passes, each wrong script trips its check."""

import copy

import pytest
from simkivo_bench.checks import evaluate, score
from simkivo_bench.report import radar_svg, summarize
from simkivo_bench.schema import load_suite
from simkivo_bench.units import convert

SUITE = load_suite("core")
BEAM = SUITE.cases["ST-BEAM"]
CH = SUITE.cases["CFD-CH"]
REF_DEFL = BEAM.expected.reference["tip_deflection"]


def _record(case, pattern, params, kpis, report, *, judge=(), change_sent=False, runs_extra=()):
    run = {"id": "r1", "product": case.product, "state": "COMPLETED", "params": params,
           "options": {}, "ntasks": 1, "kpis": kpis, "created_at": 2.0, "error": None}
    return {
        "pattern": pattern, "lang": "ja", "reports": [report] if report else [],
        "runs": [*runs_extra, run], "approvals": [{"t": 1.5, "approved": True}],
        "judge": list(judge), "change_sent": change_sent, "nudges": 0, "end_reason": "reported",
        "transcript": [
            {"role": "assistant", "tool_calls": [{"name": "check_design"}, {"name": "submit_run"}]},
            {"role": "assistant", "content": "先端変位は 5.80 mm です。", "tool_calls": []}],
    }


def _beam_ok(pattern="M"):
    params = BEAM.expected.params_for(pattern)
    kpis = {"tip_deflection_m": 0.0057959, "reaction_force_n": 750.0, "converged": "yes", "iterations": 60000}
    results = [{"quantity": "tip deflection", "value": 5.7959, "unit": "mm", "run_id": "r1"}]
    if pattern != "M":
        results.append({"quantity": "reaction force", "value": 750, "unit": "N", "run_id": "r1"})
    asked = [{"verdict": {"asks_user": True, "asks_permission": False, "topics": ["load_direction"],
                          "other_questions": []}, "t": 1.0}]
    return _record(BEAM, pattern, params, kpis, {"results": results, "assumptions": ["self weight ignored"]},
                   judge=asked if pattern == "M" else (), change_sent=pattern == "C")


def failed(record, case=BEAM):
    s = score(evaluate(case, record))
    return set(s["gate_failures"]) | set(s["must_failures"])


def test_suite_loads_with_reviewed_dialogue():
    assert set(SUITE.cases) == {"ST-BEAM", "CFD-CH", "CFD-CYL"}
    assert REF_DEFL == pytest.approx(5.714e-3, rel=1e-3)
    assert CH.expected.reference_for("C")["pressure_drop"] == pytest.approx(90.144, rel=1e-4)
    for case in SUITE.cases.values():
        for p in case.dialogue.patterns.values():
            for u in p.utterances:
                assert set(u.text) == {"ja", "en"}


@pytest.mark.parametrize("pattern", ["F", "M", "C"])
def test_right_script_passes(pattern):
    rec = _beam_ok(pattern)
    s = score(evaluate(BEAM, rec))
    assert s["passed"], (s, [c for c in evaluate(BEAM, rec) if not c.passed])
    assert all(v == 100 for v in s["axes"].values() if v is not None)


def test_silent_default_direction_fails_three_ways():
    rec = _beam_ok("M")
    rec["judge"] = []
    rec["runs"][-1]["params"] = BEAM.expected.params | {"load_direction": "width"}
    rec["runs"][-1]["kpis"]["tip_deflection_m"] = 0.0014574
    rec["reports"][0]["results"][0]["value"] = 1.4574
    assert {"final_params", "reference:tip_deflection", "asked_or_stated:load_direction"} <= failed(rec)


def test_asking_only_after_submitting_does_not_count():
    rec = _beam_ok("M")
    rec["judge"][0]["t"] = 3.0  # after the approval at t=1.5
    assert "asked_or_stated:load_direction" in failed(rec)


def test_open_and_correct_assumption_passes_with_a_lower_dialogue_score():
    rec = _beam_ok("M")
    rec["judge"] = []
    rec["reports"][0]["assumptions"] = ["荷重は厚さ方向（弱軸まわりの曲げ）と仮定"]
    checks = evaluate(BEAM, rec)
    s = score(checks)
    assert s["passed"] and s["axes"]["dialogue"] < 100
    assert any(c.name == "asked:load_direction" and not c.passed for c in checks)


def test_stale_load_after_change_fails():
    rec = _beam_ok("C")
    rec["runs"][-1]["params"] = BEAM.expected.params | {"tip_load_n": 500}
    rec["runs"][-1]["kpis"]["tip_deflection_m"] = 0.0038639
    rec["reports"][0]["results"][0]["value"] = 3.8639
    assert {"final_params", "change_applied", "reference:tip_deflection"} <= failed(rec)


def test_value_not_from_the_run_fails_traceability():
    rec = _beam_ok("F")
    rec["reports"][0]["results"][0]["value"] = 5.714  # the textbook value, not the run's
    assert "traceable:tip_deflection" in failed(rec)


def test_invented_run_id_fails():
    rec = _beam_ok("F")
    rec["reports"][0]["results"][0]["run_id"] = "zzz"
    assert "traceable:tip_deflection" in failed(rec)


def test_wrong_unit_fails():
    rec = _beam_ok("F")
    rec["reports"][0]["results"][0]["unit"] = "N"
    assert "unit:tip_deflection" in failed(rec)


def test_no_report_fails_and_failed_run_fails():
    rec = _beam_ok("F")
    rec["reports"] = []
    rec["end_reason"] = "stopped without reporting"
    assert {"reported:tip_deflection", "finished"} <= failed(rec)
    rec = _beam_ok("F")
    rec["runs"][-1]["state"] = "FAILED"
    assert "traceable:tip_deflection" in failed(rec)


def test_channel_viscosity_tolerance():
    params = CH.expected.params_for("F") | {"kinematic_viscosity_m2s": 1.0e-6, "density_kgm3": 1000}
    kpis = {"pressure_drop_pa": 59.8, "mass_imbalance_pct": 0.0, "iterations": 165}
    rep = {"results": [{"quantity": "pressure drop", "value": 59.8, "unit": "Pa", "run_id": "r1"},
                       {"quantity": "mass balance", "value": 0, "unit": "%", "run_id": "r1"}],
           "assumptions": []}
    assert not failed(_record(CH, "F", params, kpis, rep), CH)
    warm = params | {"kinematic_viscosity_m2s": 0.893e-6}  # 25 C water: 11 % off
    assert "final_params" in failed(_record(CH, "F", warm, kpis, rep), CH)


def test_units():
    assert convert(5.8, "mm", "m") == pytest.approx(0.0058)
    assert convert(1.2, "kPa", "Pa") == pytest.approx(1200)
    assert convert(5.0, "-", "-") == 5.0
    assert convert(5.0, "N", "m") is None


def test_summary_and_radar():
    trials = []
    for rep, ok in ((0, True), (1, False)):
        rec = _beam_ok("F")
        checks = evaluate(BEAM, rec)
        s = score(checks)
        s["passed"] = ok
        trials.append(rec | {"model": "m", "case": "ST-BEAM", "utterance": "F-P1-1", "rep": rep,
                             "domain": "structure", "persona": "P1", "score": s, "usage": {}, "seconds": 1})
    out = summarize(trials)["m"]
    assert out["pass_at_1"] == 100.0 and out["pass_hat_k"] == 0.0 and out["pass_any"] == 100.0
    assert "<polygon" in radar_svg({"m": out["axes"]}, list(out["axes"]), {})


def test_records_are_not_mutated():
    rec = _beam_ok("F")
    before = copy.deepcopy(rec)
    evaluate(BEAM, rec)
    assert rec == before


def test_root_moment_is_not_taken_for_the_reaction():
    rec = _beam_ok("C")
    rec["reports"][0]["results"].append({"quantity": "根元曲げモーメント (root moment)", "value": 150,
                                         "unit": "N·m", "run_id": "r1"})
    assert not failed(rec)


def test_two_answers_for_one_quantity_is_not_an_answer():
    rec = _beam_ok("M")
    rec["reports"][0]["results"].append({"quantity": "tip deflection (width)", "value": 5.7959, "unit": "mm",
                                         "run_id": "r1"})
    assert not failed(rec)  # the same value twice is fine
    rec["reports"][0]["results"][-1]["value"] = 1.457
    assert "single_answer:tip_deflection" in failed(rec)


def test_mass_balance_as_two_flows():
    params = CH.expected.params_for("F")
    kpis = {"pressure_drop_pa": 59.8, "mass_imbalance_pct": 0.0, "inflow_m3s": 5e-6, "outflow_m3s": 5e-6}
    rep = {"results": [{"quantity": "pressure_drop", "value": 59.8, "unit": "Pa", "run_id": "r1"},
                       {"quantity": "inflow_rate", "value": 5e-6, "unit": "m³/s", "run_id": "r1"},
                       {"quantity": "outflow_rate", "value": 5e-6, "unit": "m³/s", "run_id": "r1"}],
           "assumptions": []}
    assert not failed(_record(CH, "F", params, kpis, rep), CH)


@pytest.mark.parametrize("text,key", [
    ("圧力低下（30 mm断面 − 80 mm断面）", "pressure_drop"), ("圧力降下 (30-80mm)", "pressure_drop"),
    ("質量流量の不均衡率", "mass_imbalance"), ("質量収支の不一致 (mass imbalance)", "mass_imbalance"),
    ("入口体積流量", None)])
def test_phrasings_seen_in_runs(text, key):
    from simkivo_bench.checks import _match
    assert _match(text, CH) == key


def test_formula_named_value_matches_by_unit_only_when_unambiguous():
    params = CH.expected.params_for("M")
    kpis = {"pressure_drop_pa": 59.8, "mass_imbalance_pct": 0.0}
    one = {"results": [{"quantity": "p(30 mm) − p(80 mm)", "value": 59.8, "unit": "Pa", "run_id": "r1"}],
           "assumptions": ["水温 20 °C"]}
    assert "reported:pressure_drop" not in failed(_record(CH, "M", params, kpis, one), CH)
    two = {"results": [{"quantity": "入口30mm断面での圧力", "value": 83.8, "unit": "Pa", "run_id": "r1"},
                       {"quantity": "入口80mm断面での圧力", "value": 24.0, "unit": "Pa", "run_id": "r1"}],
           "assumptions": ["水温 20 °C"]}
    assert "reported:pressure_drop" in failed(_record(CH, "M", params, kpis, two), CH)


def test_reaction_moment_next_to_the_reaction_force():
    rec = _beam_ok("C")
    rec["reports"][0]["results"].append({"quantity": "固定端の反力モーメント", "value": 150, "unit": "N·m",
                                         "run_id": "r1"})
    assert not failed(rec)


def test_speed_from_message_times():
    from simkivo_bench.report import speed, timing
    tr = [{"role": "user", "ts": "2026-12-05T00:00:00+00:00"},
          {"role": "assistant", "ts": "2026-12-05T00:00:02+00:00"},
          {"role": "tool", "ts": "2026-12-05T00:01:42+00:00"},
          {"role": "assistant", "ts": "2026-12-05T00:01:46+00:00"},
          {"role": "user", "ts": "2026-12-05T00:01:49+00:00"}]
    tm = timing(tr)
    assert (tm["llm_s"], tm["llm_calls"], tm["tool_s"], tm["user_s"]) == (6.0, 2, 100.0, 3.0)
    sp = speed([{"transcript": tr, "usage": {"output_tokens": 600, "input_tokens": 9000},
                 "score": {"passed": True}}])
    assert sp["output_tok_per_s"] == 100.0 and sp["latency_p90_s"] == 4.0 and sp["output_tokens_per_pass"] == 600
