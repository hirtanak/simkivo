from simkivo_bench.report import speed_notes


def test_speed_notes_describe_the_models_of_the_run():
    mixed = speed_notes(["anthropic:claude-opus-5-5", "openai:gpt-6.2-sol", "ollama:qwen3.5:35b-a3b",
                         "ollama:gpt-oss:120b"], "gpt-oss:120b", "en")
    where = mixed[2]
    assert "The 2 local models" in where and "gpt-oss:120b is the judge itself" in where
    assert "The 2 cloud models" in where

    local_only = speed_notes(["ollama:qwen4:35b-a3b", "ollama:qwen3.6:35b-a3b"], "gpt-oss:120b", "ja")
    assert "ローカルの 2 モデル" in local_only[2]
    assert not any("クラウド" in n for n in local_only)  # no cloud model ran
    assert not any("入れ替えがない" in n for n in local_only)  # the judge was not a tested model

    cloud_only = speed_notes(["openai:gpt-6.2-sol"], "gpt-oss:120b", "en")
    assert "The 1 cloud model ran" in cloud_only[2] and not any("Mac Studio" in n for n in cloud_only)


def test_header_rows_become_theads_without_backtracking():
    import time

    from simkivo_bench.report import _theads
    doc = "<table><caption>c</caption><tr><th>a <small>x</small></th><th>b</th></tr><tr><td>1</td></tr></table>"
    assert _theads(doc) == ("<table><caption>c</caption><thead><tr><th>a <small>x</small></th><th>b</th></tr>"
                            "</thead><tbody><tr><td>1</td></tr></tbody></table>")
    # a header row that never closes used to take exponential time (CodeQL py/redos)
    bad = "<table><tr><th>" + "</th><th>" * 5000
    t0 = time.monotonic()
    assert _theads(bad) == bad
    assert time.monotonic() - t0 < 1.0


def test_speed_per_call_from_the_usage_records():
    from simkivo_bench.report import speed
    transcript = [{"role": "user", "ts": "2026-12-16T00:00:00+00:00"},
                  {"role": "assistant", "ts": "2026-12-16T00:00:10+00:00"}]
    calls = [{"output_tokens": 100, "latency_ms": 2000}, {"output_tokens": 300, "latency_ms": 3000},
             {"output_tokens": 0, "latency_ms": 500}]  # an empty answer does not count
    tr = {"transcript": transcript, "usage": {"output_tokens": 400}, "score": {"passed": True}}
    assert speed([tr | {"llm_calls": calls}])["call_tok_per_s_p50"] == 50.0  # median of 50 and 100 (lower)
    assert speed([tr])["call_tok_per_s_p50"] is None  # trials recorded before the usage records


def test_speed_notes_count_openai_compat_as_local():
    notes = " ".join(speed_notes(["openai_compat:nano", "ollama:qwen4-ja", "openai:gpt-6.2-sol"], "gpt-oss:120b", "en"))
    assert "The 2 local models" in notes and "Ollama + OpenAI-compatible server" in notes
    assert "The 1 cloud model ran" in notes
