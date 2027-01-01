"""A case this installation cannot mesh stops the bench before it starts, and an oracle holds only for
the cases and mesher versions it solved."""

import json

import pytest
from simkivo_bench import cli
from simkivo_bench.harness import infra_error
from simkivo_bench.schema import load_suite
from simkivo_model import meshers


@pytest.fixture
def gmsh(monkeypatch):
    """Sets the version of Gmsh, None: not installed."""
    def set_version(version):
        monkeypatch.setattr(meshers, "_installed", {"gmsh": version}.get)
        monkeypatch.setattr(meshers, "problem", lambda m: None if version else f"{m} is not installed: uv sync --group gmsh")
    return set_version


@pytest.fixture
def no_env(monkeypatch):
    def env(*a, **k):
        raise AssertionError("the bench started")
    monkeypatch.setattr(cli, "BenchEnv", env)


def test_without_gmsh_nothing_starts(gmsh, no_env, tmp_path):
    gmsh(None)
    data, out = tmp_path / "data", tmp_path / "out"
    common = ["--data", str(data), "--clusters", str(tmp_path / "none.yaml")]
    for cmd in (["oracle"], ["run", "--models", "ollama:x", "--out", str(out), "--dry-run"]):
        with pytest.raises(SystemExit) as e:
            cli.main([*cmd, *common])
        assert "CFD-CYL: gmsh is not installed" in str(e.value) and "--group gmsh" in str(e.value)
        assert "ST-BEAM" in str(e.value) and "not comparable" in str(e.value)
    assert not data.exists() and not (out / "plan.json").exists()
    with pytest.raises(SystemExit, match="no case NOPE"):
        cli.main(["oracle", "--cases", "NOPE", *common])


def test_the_plan_names_its_cases_and_meshers(gmsh, no_env, tmp_path, monkeypatch):
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "offline")
    gmsh(None)
    run = ["run", "--data", str(tmp_path / "data"), "--dry-run"]
    part = tmp_path / "part"
    cli.main([*run, "--models", "ollama:x", "--out", str(part), "--cases", "ST-BEAM,CFD-CH"])
    plan = json.loads((part / "plan.json").read_text())
    assert plan["selection"]["cases"] == ["ST-BEAM", "CFD-CH"] and plan["meshers"] == {"ST-BEAM": {}, "CFD-CH": {}}
    cli.main([*run, "--resume", str(part)])

    gmsh("5.0.0")
    full = tmp_path / "full"
    cli.main([*run, "--models", "ollama:x", "--out", str(full)])
    assert json.loads((full / "plan.json").read_text())["meshers"]["CFD-CYL"] == {"gmsh": "5.0.0"}
    cli.main([*run, "--resume", str(full)])
    gmsh("6.0.0")  # results of two mesher versions are not mixed in one run
    with pytest.raises(SystemExit, match="same versions"):
        cli.main([*run, "--resume", str(full)])
    gmsh(None)
    with pytest.raises(SystemExit, match="CFD-CYL"):
        cli.main([*run, "--resume", str(full)])


def test_a_plan_without_meshers_is_not_resumed_silently(gmsh, no_env, tmp_path, monkeypatch):
    """Plans from before 0.9.0 do not say which Gmsh made their trials."""
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "offline")
    gmsh("5.0.0")
    out = tmp_path / "old"
    resume = ["run", "--data", str(tmp_path / "data"), "--dry-run", "--resume", str(out)]
    cli.main([*resume[:-2], "--models", "ollama:x", "--out", str(out), "--cases", "ST-BEAM,CFD-CYL"])
    plan = json.loads((out / "plan.json").read_text())
    del plan["meshers"]
    old = json.dumps(plan)

    def legacy(*cases):
        (out / "plan.json").write_text(old)
        (out / "progress.jsonl").write_text("".join(json.dumps(
            {"key": c, "label": c, "case": c, "model": "ollama:x", "status": "done"}) + "\n" for c in cases))

    legacy("ST-BEAM", "CFD-CYL")
    with pytest.raises(SystemExit, match="does not say with which mesher"):
        cli.main([*resume, "--add-models", "ollama:y", "--add-langs", "en"])
    gmsh(None)
    with pytest.raises(SystemExit, match="CFD-CYL"):
        cli.main([*resume, "--add-models", "ollama:y"])
    assert (out / "plan.json").read_text() == old  # a refused resume changes nothing
    gmsh("5.0.0")
    cli.main([*resume, "--assume-installed-mesher"])  # the operator has checked it: recorded
    plan = json.loads((out / "plan.json").read_text())
    assert plan["meshers_assumed"]["versions"] == {"CFD-CYL": {"gmsh": "5.0.0"}}
    legacy("ST-BEAM")  # nothing meshed so far
    cli.main(resume)
    plan = json.loads((out / "plan.json").read_text())
    assert plan["meshers"]["CFD-CYL"] == {"gmsh": "5.0.0"} and "meshers_assumed" not in plan


def test_an_oracle_holds_for_its_cases_and_meshers(gmsh):
    gmsh("5.0.0")
    suite = load_suite("core")
    versions = cli.preflight(suite, list(suite.cases))
    rows = [{"case": c.id, "case_hash": c.content_hash, "ok": c.id != "ST-BEAM"} for c in suite.cases.values()]
    data = {"ok": False, "rows": rows, "meshers": versions}
    assert cli.oracle_for(data, suite, versions)[0]["ok"] is False
    cyl = {"CFD-CYL": {"gmsh": "5.0.0"}}
    assert cli.oracle_for(data, suite, cyl)[0]["ok"] is True  # only the cases of the run count
    for other in (None, {**data, "meshers": {"CFD-CYL": {"gmsh": "4.15.2"}}}, {"ok": True, "rows": rows},
                  {**data, "rows": [r for r in rows if r["case"] != "CFD-CYL"]},
                  {**data, "rows": [{**r, "case_hash": "old"} for r in rows]}):
        found, why = cli.oracle_for(other, suite, cyl)
        assert found is None and why


def test_a_missing_mesher_is_not_a_model_failure():
    assert infra_error(f"MesherUnavailable: {meshers.MesherUnavailable('gmsh is not installed')}") == "pause"
