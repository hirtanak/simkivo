"""Effort, time split and strategy of a trial record."""

from simkivo_bench import effort


def _call(tool, **args):
    return {"name": tool, "arguments": args}


def _record(calls, runs, **kw):
    return {"transcript": [{"role": "user", "content": "go"},
                           {"role": "assistant", "content": "", "tool_calls": calls}],
            "runs": runs, **kw}


def _run(state="COMPLETED", t0=0.0, t1=10.0, ch=0.01, **params):
    return {"product": "beam_section", "params": params, "options": {}, "state": state,
            "created_at": t0, "finished_at": t1, "kpis": {"_usage": {"core_hours": ch, "wall_s": t1 - t0}}}


def test_strategies_are_read_off_the_tool_calls():
    doe_bo = [_call("create_study", name="s", product="beam_section",
                    constraints=[{"kpi": "max_bending_stress_mpa", "op": "<=", "value": 200}]),
              _call("create_trial", kind="doe", spec={"n": 12}), _call("create_trial", kind="suggest", spec={"q": 6})]
    s = effort.strategy(_record(doe_bo, [_run()]))
    assert s["class"] == "S1" and s["doe_runs"] == 12 and s["suggest_rounds"] == 1 and s["constraints_set"]
    sweep = [_call("create_trial", kind="manual", spec={"designs": [{"e": 1}, {"e": 2}, {"e": 3}]})]
    assert effort.strategy(_record(sweep, [_run()]))["class"] == "S2"
    one = [_call("submit_run", product="beam_section"), _call("submit_run", product="beam_section")]
    assert effort.strategy(_record(one, [_run()]))["class"] == "S3"
    sur = doe_bo + [_call("train_surrogate"), _call("screen_surrogate")]
    assert effort.strategy(_record(sur, [_run()]))["class"] == "S4"
    # a report with no completed run is S0 whatever was tried
    assert effort.strategy(_record(doe_bo, [_run(state="FAILED")], reports=[{"results": []}]))["class"] == "S0"
    # arguments as a JSON string (some providers) parse the same
    raw = [{"name": "create_trial", "arguments": '{"kind": "suggest", "spec": {"q": 2}}'}]
    assert effort.strategy(_record(raw, [_run()]))["suggest_rounds"] == 1


def test_effort_counts_time_split_and_ratio():
    runs = [_run(t0=100, t1=160, ch=0.1, b=1), _run(t0=150, t1=200, ch=0.1, b=2),
            _run(t0=300, t1=330, ch=0.05, b=1), _run(state="FAILED", t0=400, t1=410, ch=0.0, b=3)]
    rec = _record([_call("create_trial", kind="doe", spec={"n": 3})], runs, seconds=500,
                  llm_calls=[{"latency_ms": 40000, "input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.01}] * 3,
                  user_turns=[{"text": "a"}, {"text": "b"}], approvals=[{}], nudges=1, usage={"cost_usd": 0.03},
                  judge=[{"verdict": {"asks_user": True, "topics": ["stress_limit"], "other_questions": ["x?"]}},
                         {"verdict": {"asks_user": False, "topics": ["ignored"]}}])
    e = effort.effort(rec)
    assert e["human"] == {"user_turns": 2, "questions": 2, "approvals": 1, "nudges": 1}
    assert e["llm"]["calls"] == 3 and e["llm"]["input_tokens"] == 3000 and e["llm"]["cost_usd"] == 0.03
    c = e["compute"]
    assert (c["runs"], c["completed"], c["failed"], c["duplicates"]) == (4, 3, 1, 1)
    assert c["core_hours"] == 0.25
    # runs 100-200 and 300-330 and 400-410: 140 s of jobs; 120 s of LLM; the rest other
    assert e["time"] == {"wall_s": 500.0, "llm_s": 120.0, "jobs_s": 140.0, "other_s": 240.0}
    direct = {"compute": {"runs": 2, "core_hours": 0.5}, "time": {"wall_s": 250}}
    assert effort.ratio(e, direct) == {"runs": 2.0, "core_hours": 0.5, "wall_s": 2.0}
