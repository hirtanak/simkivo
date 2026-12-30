from simkivo_bench.harness import infra_error


def test_infra_errors_are_not_model_failures():
    assert infra_error("openai_compat HTTP 404: generation thread died") == "pause"
    assert infra_error("openai_compat HTTP 502 server error: bad gateway") == "retry"
    assert infra_error("openai_compat HTTP 400: Input plus output must fit in 32768 tokens") is None
    # the model is missing for a while (Ollama updated on the LLM host): not the model's failure
    assert infra_error("ollama HTTP 404: model 'qwen4-ja-agent:256k-mlx' not found (run `ollama pull <model>`?)") == "retry"
    assert infra_error("ReadTimeout: ") == "retry"  # the judge did not answer within its timeout


def test_bench_chats_get_no_diagnosis_hint(tmp_path):
    from simkivo_bench.harness import BenchEnv

    clusters = tmp_path / "clusters.yaml"
    clusters.write_text("clusters:\n  dev:\n    scheduler: slurm\n    transport: {type: local}\n")
    env = BenchEnv(tmp_path, str(clusters), judge=None)
    assert env.chats.diagnosis_hint is False


def test_judge_default_and_anthropic_path(monkeypatch, tmp_path):
    import asyncio
    import sys
    import types

    from simkivo_bench.judge import DEFAULT_MODEL, Judge

    assert Judge().model == DEFAULT_MODEL == "qwen4-ja-agent:256k-mlx"
    seen = {}

    class FakeMessages:
        async def create(self, **kw):
            seen.update(kw)
            block = types.SimpleNamespace(type="tool_use", input={
                "asks_user": True, "asks_permission": False, "topics": ["load", "nope"],
                "other_questions": [], "gives_results": False})
            return types.SimpleNamespace(content=[block])

    fake = types.ModuleType("anthropic")
    fake.AsyncAnthropic = lambda: types.SimpleNamespace(messages=FakeMessages())
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    j = Judge("anthropic:claude-haiku-5-5", cache=tmp_path / "cache.json")
    out = asyncio.run(j.classify("What load should I use?", {"load": "tip load"}))
    assert out["asks_user"] and out["topics"] == ["load"]  # unknown keys dropped
    assert seen["model"] == "claude-haiku-5-5" and "temperature" not in seen
    assert seen["tool_choice"] == {"type": "tool", "name": "classify"}
    assert j.describe()["runtime"] == "anthropic"
    # the decision is cached: no second call
    seen.clear()
    assert asyncio.run(j.classify("What load should I use?", {"load": "tip load"})) == out and not seen
