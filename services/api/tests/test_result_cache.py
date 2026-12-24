"""Identical cases reuse an earlier run's result instead of being computed again (opt-in)."""

import json

from conftest import FIXTURES, wait_state

DONE = {"COMPLETED", "FAILED", "ERROR"}


def test_off_by_default(make_client, monkeypatch):
    monkeypatch.delenv("SIMKIVO_RESULT_CACHE", raising=False)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        assert client.app.state.runner.result_cache is None


def test_identical_cases_reuse_the_result(make_client, monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    monkeypatch.setenv("SIMKIVO_RESULT_CACHE", str(cache))
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        body = {"product": "crashbox", "cluster": "dev", "params": {"thickness": 1.8}}
        first = wait_state(client, client.post("/api/runs", json=body | {"label": "a"}).json()["id"], DONE)
        assert first["state"] == "COMPLETED" and len(fake.submitted) == 1
        stored = list(cache.iterdir())
        assert len(stored) == 1 and json.loads((stored[0] / "meta.json").read_text())["run_id"] == first["id"]

        second = wait_state(client, client.post("/api/runs", json=body | {"label": "b"}).json()["id"], DONE)
        assert len(fake.submitted) == 1  # not computed again
        assert second["state"] == "COMPLETED" and second["kpis"]["_reused_from"] == first["id"]
        assert {k: v for k, v in second["kpis"].items() if k != "_reused_from"} == first["kpis"]
        assert "reused from run" in second["notice"]
        runner = client.app.state.runner
        assert sorted(p.name for p in (runner.run_dir(second["id"]) / "results").iterdir()) \
            == sorted(p.name for p in (runner.run_dir(first["id"]) / "results").iterdir())

        other = wait_state(client, client.post("/api/runs", json=body | {"params": {"thickness": 2.0}}).json()["id"],
                           DONE)
        assert len(fake.submitted) == 2 and "_reused_from" not in other["kpis"]

        # a job array: the cached design is reused, only the new one is submitted
        st = client.post("/api/studies", json={"name": "S", "product": "crashbox"}).json()
        trial = client.post(f"/api/studies/{st['id']}/trials", json={
            "kind": "manual", "cluster": "dev",
            "spec": {"designs": [{"thickness": 1.8}, {"thickness": 2.2}]}}).json()
        runs = [wait_state(client, r["id"], DONE) for r in trial["runs"]]
        reused = [r for r in runs if "_reused_from" in r["kpis"]]
        assert len(reused) == 1 and reused[0]["params"]["thickness"] == 1.8
        assert len(fake.submitted) == 3 and len(list(cache.iterdir())) == 3


def test_earlier_runs_can_be_imported(make_client, monkeypatch, tmp_path):
    from simkivo_api.result_cache import ResultCache, case_key

    monkeypatch.delenv("SIMKIVO_RESULT_CACHE", raising=False)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        run = wait_state(client, client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"}).json()["id"],
                         DONE)
        runner = client.app.state.runner
        db_run = runner.db.get(run["id"])
        cache = ResultCache(tmp_path / "imported")
        key = cache.import_run(db_run, runner.run_dir(run["id"]) / "results")
        assert key == case_key(db_run.product, db_run.cluster, db_run.params, db_run.options)
        entry = cache.get(key)
        assert entry.run_id == run["id"] and entry.kpis == {k: v for k, v in run["kpis"].items()
                                                            if k not in ("_warnings",)}
        # a run that never finished is not imported
        db_run.state = "CANCELLED"
        assert cache.import_run(db_run, runner.run_dir(run["id"]) / "results") is None


def test_rekey_after_a_model_change(make_client, monkeypatch, tmp_path):
    from simkivo_api import result_cache

    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("SIMKIVO_RESULT_CACHE", str(cache_dir))
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        wait_state(client, client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"}).json()["id"], DONE)
        old = {p.name for p in cache_dir.iterdir()}
        result_cache.code_fingerprint.cache_clear()
        monkeypatch.setattr(result_cache, "code_fingerprint", lambda: "changed-model-code")
        moved = result_cache.ResultCache(cache_dir).rekey()
        assert len(moved) == 1 and moved[0][0] in old
        again = wait_state(client, client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"}).json()["id"],
                           DONE)
        assert len(fake.submitted) == 1 and "_reused_from" in again["kpis"]  # found under the new key
