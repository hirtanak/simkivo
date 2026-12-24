from simkivo_bench.harness import infra_error


def test_infra_errors_are_not_model_failures():
    assert infra_error("openai_compat HTTP 404: generation thread died") == "pause"
    assert infra_error("openai_compat HTTP 502 server error: bad gateway") == "retry"
    assert infra_error("openai_compat HTTP 400: Input plus output must fit in 32768 tokens") is None


def test_bench_chats_get_no_diagnosis_hint(tmp_path):
    from simkivo_bench.harness import BenchEnv

    clusters = tmp_path / "clusters.yaml"
    clusters.write_text("clusters:\n  dev:\n    scheduler: slurm\n    transport: {type: local}\n")
    env = BenchEnv(tmp_path, str(clusters), judge=None)
    assert env.chats.diagnosis_hint is False
