"""Identical cases reuse an earlier run's result instead of being computed again (opt-in)."""

import json
import time

import pytest
from conftest import FIXTURES, wait_state
from simkivo_model import meshers

DONE = {"COMPLETED", "FAILED", "ERROR"}
# CI also runs this file in an installation that has only Gmsh
MESHER = {"mesher": "meshnavo" if meshers.problem("meshnavo") is None else "gmsh"}


def stored(cache, n=1, timeout=20):
    """The n entries of the cache: a result is stored just after its run shows the final state."""
    deadline = time.time() + timeout
    while True:
        entries = [p for p in cache.iterdir() if not p.name.startswith(".")]  # .tmp-*: being written
        if len(entries) >= n or time.time() > deadline:
            assert len(entries) == n
            return entries
        time.sleep(0.05)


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
        body = {"product": "crashbox", "cluster": "dev", "params": {"thickness": 1.8}, "options": MESHER}
        first = wait_state(client, client.post("/api/runs", json=body | {"label": "a"}).json()["id"], DONE)
        assert first["state"] == "COMPLETED" and len(fake.submitted) == 1
        [entry] = stored(cache)
        assert json.loads((entry / "meta.json").read_text())["run_id"] == first["id"]

        second = wait_state(client, client.post("/api/runs", json=body | {"label": "b"}).json()["id"], DONE)
        assert len(fake.submitted) == 1  # not computed again
        assert second["state"] == "COMPLETED" and second["kpis"]["_reused_from"] == first["id"]
        assert {k: v for k, v in second["kpis"].items() if k != "_reused_from"} == first["kpis"]
        assert "reused from run" in second["notice"]
        # how the computed case was built stays with the result, and that no case was built now
        was, now = first["build_info"], second["build_info"]
        assert now["reused"] == {"run_id": first["id"], "ntasks": first["ntasks"]} and "reused" not in was
        assert {k: now[k] for k in was if k != "cache_key"} == {k: v for k, v in was.items() if k != "cache_key"}
        runner = client.app.state.runner
        assert sorted(p.name for p in (runner.run_dir(second["id"]) / "results").iterdir()) \
            == sorted(p.name for p in (runner.run_dir(first["id"]) / "results").iterdir())

        other = wait_state(client, client.post("/api/runs", json=body | {"params": {"thickness": 2.0}}).json()["id"],
                           DONE)
        assert len(fake.submitted) == 2 and "_reused_from" not in other["kpis"]

        # a job array: the cached design is reused, only the new one is submitted
        st = client.post("/api/studies", json={"name": "S", "product": "crashbox"}).json()
        trial = client.post(f"/api/studies/{st['id']}/trials", json={
            "kind": "manual", "cluster": "dev", "options": MESHER,
            "spec": {"designs": [{"thickness": 1.8}, {"thickness": 2.2}]}}).json()
        runs = [wait_state(client, r["id"], DONE) for r in trial["runs"]]
        reused = [r for r in runs if "_reused_from" in r["kpis"]]
        assert len(reused) == 1 and reused[0]["params"]["thickness"] == 1.8
        assert len(fake.submitted) == 3 and len(stored(cache, 3)) == 3


def test_earlier_runs_can_be_imported(make_client, monkeypatch, tmp_path):
    from simkivo_api.result_cache import ResultCache, case_key

    monkeypatch.delenv("SIMKIVO_RESULT_CACHE", raising=False)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        run = wait_state(client, client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "options": MESHER}).json()["id"],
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
        wait_state(client, client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "options": MESHER}).json()["id"], DONE)
        old = {p.name for p in stored(cache_dir)}
        result_cache.code_fingerprint.cache_clear()
        monkeypatch.setattr(result_cache, "code_fingerprint", lambda mesher=None: "changed-model-code")
        moved = result_cache.ResultCache(cache_dir).rekey()
        assert len(moved) == 1 and moved[0][0] in old
        again = wait_state(client, client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "options": MESHER}).json()["id"],
                           DONE)
        assert len(fake.submitted) == 1 and "_reused_from" in again["kpis"]  # found under the new key


def installed(monkeypatch, **versions):
    from simkivo_model import meshers

    monkeypatch.setattr(meshers, "_installed", versions.get)


def test_the_key_holds_the_mesher_versions(monkeypatch):
    from simkivo_api.result_cache import case_key

    def key(mesher):
        return case_key("crashbox", "dev", {}, {"mesher": mesher})

    installed(monkeypatch, gmsh="5.0.0", meshnavo="0.5.0")
    gmsh, navo = key("gmsh"), key("meshnavo")
    installed(monkeypatch, gmsh="5.0.0", meshnavo="0.5.1")
    assert key("gmsh") == gmsh and key("meshnavo") != navo  # MeshNavo counts only where it is used
    installed(monkeypatch, gmsh="5.0.1", meshnavo="0.5.0")
    assert key("gmsh") != gmsh and key("meshnavo") == navo


def test_only_gmsh_cases_depend_on_the_gmsh_package(monkeypatch):
    from simkivo_api import result_cache

    def keys():
        result_cache.code_fingerprint.cache_clear()
        return [result_cache.case_key(p, "dev", {}, o) for p, o in (
            ("crashbox", {}), ("bench_cylinder", {}), ("crashbox", {"mesher": "meshnavo"}), ("ahmed", {}))]

    installed(monkeypatch, gmsh="5.0.0", meshnavo="0.5.0")
    before = keys()
    installed(monkeypatch, meshnavo="0.5.0")
    monkeypatch.setattr(result_cache, "find_spec", lambda name: None)
    after = keys()
    result_cache.code_fingerprint.cache_clear()
    assert [a == b for a, b in zip(before, after, strict=True)] == [False, False, True, True]


def test_records_that_name_both_meshers(monkeypatch):
    """Before 0.9.0 was released, a MeshNavo run also recorded the Gmsh version."""
    from types import SimpleNamespace

    from simkivo_api.result_cache import _built_with

    both = {"mesher_versions": {"gmsh": "5.0.0", "meshnavo": "0.5.0"}}
    run = SimpleNamespace(product="crashbox", options={"mesher": "meshnavo"}, build_info=both)
    assert _built_with(run) == {"meshnavo": "0.5.0"}
    assert _built_with(SimpleNamespace(product="ahmed", options={}, build_info=both)) is None


@pytest.mark.parametrize(("mesher", "version", "later"), [
    pytest.param("gmsh", "5.0.0", "6.0.0", marks=pytest.mark.skipif(
        meshers.problem("gmsh") is not None, reason="on request: uv sync --group gmsh")),
    pytest.param("meshnavo", "0.5.0", "0.5.1", marks=pytest.mark.skipif(
        meshers.problem("meshnavo") is not None, reason="installed by uv sync"))])
def test_rekey_with_mesher_versions(make_client, monkeypatch, tmp_path, mesher, version, later):
    """Entries from before the versions were recorded move to the installed versions' key only when the
    operator says so; recorded versions stay with the result, so a result of another version is not taken for
    today's."""
    from simkivo_api import result_cache

    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("SIMKIVO_RESULT_CACHE", str(cache_dir))
    installed(monkeypatch, **{mesher: version})
    client, fake = make_client(FIXTURES / "crashbox")
    body = {"product": "crashbox", "cluster": "dev", "options": {"mesher": mesher}}
    with client:
        first = wait_state(client, client.post("/api/runs", json=body).json()["id"], DONE)
        [entry] = stored(cache_dir)
        meta = json.loads((entry / "meta.json").read_text())
        assert meta["mesher_versions"] == {mesher: version}
        # as an older Simkivo stored it: another key, no versions, and no mesher option for Gmsh
        del meta["mesher_versions"]
        if mesher == "gmsh":
            del meta["options"]["mesher"]
        (entry / "meta.json").write_text(json.dumps(meta))
        entry.rename(cache_dir / "old-key")
        assert result_cache.ResultCache(cache_dir).rekey() == []  # which Gmsh made it is not known
        moved = result_cache.ResultCache(cache_dir).rekey(assume_installed=True)
        assert [old for old, _ in moved] == ["old-key"]
        assert json.loads((cache_dir / moved[0][1] / "meta.json").read_text())["mesher_versions"] == {mesher: version}
        again = wait_state(client, client.post("/api/runs", json=body).json()["id"], DONE)
        assert len(fake.submitted) == 1 and again["kpis"]["_reused_from"] == first["id"]

        (cache_dir / "old-key" / "meta.json").unlink()
        (cache_dir / "old-key").rename(tmp_path / "gone")
        installed(monkeypatch, **{mesher: later})
        assert result_cache.ResultCache(cache_dir).rekey() == []  # keeps the key of its version
        new = wait_state(client, client.post("/api/runs", json=body).json()["id"], DONE)
        assert len(fake.submitted) == 2 and "_reused_from" not in new["kpis"]


def test_a_version_that_was_not_recorded_is_not_known(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from simkivo_api.result_cache import ResultCache, _built_with

    def run(info):
        return SimpleNamespace(id="r", product="crashbox", cluster="dev", params={}, options={"mesher": "gmsh"}, kpis={},
                               state="COMPLETED", error=None, failure=None, ntasks=1, build_info=info)
    (tmp_path / "results").mkdir()
    cache = ResultCache(tmp_path / "cache")
    installed(monkeypatch)  # no Gmsh here
    for info in (None, {}, {"mesher_versions": {}}, {"mesher_versions": {"gmsh": None}}, {"mesher_versions": {"gmsh": ""}}):
        assert _built_with(run(info)) is None
        assert cache.import_run(run(info), tmp_path / "results") is None
        assert cache.import_run(run(info), tmp_path / "results", assume_installed=True) is None  # nothing to assume
    installed(monkeypatch, gmsh="5.0.0")
    key = cache.import_run(run({"mesher_versions": {"gmsh": None}, "case_sha256": "x"}), tmp_path / "results", assume_installed=True)
    built = cache.get(key).build_info
    assert built["mesher_versions"] == {"gmsh": "5.0.0"} and built["mesher_version_assumed"] and built["case_sha256"] == "x"
