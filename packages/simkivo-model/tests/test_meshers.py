"""Choosing the shell mesher; runs with either mesher missing."""

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from simkivo_model import meshers
from simkivo_model.cli import main

needs_gmsh = pytest.mark.skipif(meshers.problem("gmsh") is not None, reason="on request: uv sync --group gmsh")
needs_meshnavo = pytest.mark.skipif(meshers._installed("meshnavo") is None and not os.environ.get("SIMKIVO_REQUIRE_MESHNAVO"),
                                    reason="installed by uv sync")


def with_versions(monkeypatch, **versions):
    monkeypatch.setattr(meshers, "_installed", versions.get)


@pytest.mark.parametrize("version, ok", [("0.5.0", True), ("0.5.1", True), ("0.5.12", True), ("0.4.1", False),
                                         ("0.6.0", False), ("0.5.0rc1", False), ("0.50.0", False)])
def test_supported_versions(monkeypatch, version, ok):
    with_versions(monkeypatch, meshnavo=version)
    if ok:
        assert meshers.require_meshnavo() == version
    else:
        with pytest.raises(ValueError, match=re.escape(f"MeshNavo {version} is not supported (needs >=0.5.0,<0.6)")):
            meshers.require_meshnavo()


def test_the_range_is_that_of_the_package():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    assert project["optional-dependencies"]["meshnavo"] == ["meshnavo" + meshers.MESHNAVO_VERSIONS]


def test_missing_meshnavo_says_how_to_install_it(monkeypatch, tmp_path, capsys):
    with_versions(monkeypatch, gmsh="5.0.0")
    with pytest.raises(SystemExit) as e:
        main(["crashbox", "-o", str(tmp_path), "--mesher", "meshnavo"])
    assert e.value.code
    assert "run `uv sync`" in capsys.readouterr().err + str(e.value.code)


def test_missing_gmsh_says_how_to_install_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(sys.modules, "simkivo_gmsh", None)
    for command in (["crashbox", "--mesher", "gmsh"], ["bench-cylinder"]):
        with pytest.raises(SystemExit) as e:
            main([*command, "-o", str(tmp_path / command[0])])
        assert "uv sync --group gmsh" in capsys.readouterr().err + str(e.value.code)


def test_only_the_gmsh_package_imports_gmsh():
    """Gmsh is GPL/AGPL software: the MIT OR Apache-2.0 packages must not use or require it."""
    root = Path(__file__).parents[3]
    for package in [*root.glob("packages/*"), root / "services/api"]:
        project = tomllib.loads((package / "pyproject.toml").read_text())["project"]
        if package.name == "simkivo-gmsh":
            assert project["license"] == "GPL-3.0-only"
            continue
        assert "GPL" not in project["license"]
        assert not [d for d in project["dependencies"] if "gmsh" in d]
        for f in package.glob("src/**/*.py"):
            assert not re.search(r"^\s*(import|from) gmsh\b", f.read_text(), re.MULTILINE), f


def test_the_default_install_and_release_leave_gmsh_out():
    root = Path(__file__).parents[3]
    assert "gmsh" not in tomllib.loads((root / "pyproject.toml").read_text())["tool"]["uv"]["default-groups"]
    assert "rm dist/simkivo_gmsh-*" in (root / ".github/workflows/release.yml").read_text()


def test_no_release_without_the_gmsh_tests():
    root = Path(__file__).parents[3] / ".github/workflows"
    release, integration = ((root / f).read_text() for f in ("release.yml", "integration.yml"))
    assert "needs: [build, ci, gmsh, integration]" in release
    # a trial run by hand never publishes
    assert release.count("gh release create") == 1 and "if: github.event_name == 'push' && github.ref_type == 'tag'" in release
    assert "infra/dev-cluster/check_gmsh.py" in integration and "scripts/qualify_meshnavo.py" in integration


@needs_meshnavo
def test_meshnavo_is_the_default(tmp_path, capsys):
    main(["crashbox", "-o", str(tmp_path), "--size", "15"])
    info = json.loads(capsys.readouterr().out)
    assert info["mesher"] == "meshnavo" and list(info["mesher_versions"]) == ["meshnavo"]
    with pytest.raises(ValueError, match="unknown mesher"):
        meshers.mesh_step_shell(tmp_path / "midsurface.step", 15, "other")


def test_versions_that_decide_the_mesh(monkeypatch):
    with_versions(monkeypatch, gmsh="5.0.0", meshnavo="0.5.0")
    assert meshers.mesher_versions("gmsh") == {"gmsh": "5.0.0"}
    assert meshers.mesher_versions() == {"meshnavo": "0.5.0"} and meshers.mesher_versions(None) == {}
    with_versions(monkeypatch, gmsh="5.0.0")
    assert meshers.mesher_versions("meshnavo") == {"meshnavo": None}


@needs_gmsh
def test_gmsh_after_cadquery_is_an_error_on_macos(monkeypatch):
    monkeypatch.setitem(sys.modules, "OCP", object())  # CadQuery's CAD kernel
    monkeypatch.delitem(sys.modules, "gmsh", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(RuntimeError, match="new process"):
        meshers.load_mesher("gmsh")
    monkeypatch.setitem(sys.modules, "gmsh", object())
    meshers.load_mesher("gmsh")  # already loaded: any order will do


BUILD = """
import sys
if {block!r}:
    sys.modules[{block!r}] = None  # importing it raises ImportError
from simkivo_model.cli import main
assert not {{"gmsh", "meshnavo", "cadquery"}} & {{m for m in sys.modules if sys.modules[m]}}
main(["crashbox", "-o", sys.argv[1], "--size", "15", "--mesher", {mesher!r}])
"""


def build_without(block: str, mesher: str, out: Path) -> dict:
    """A crash box built in a fresh interpreter that cannot import the package `block`."""
    r = subprocess.run([sys.executable, "-c", BUILD.format(block=block, mesher=mesher), str(out)],
                       capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@needs_gmsh
def test_the_gmsh_case_does_not_load_meshnavo(tmp_path):
    assert build_without("meshnavo", "gmsh", tmp_path)["mesher"] == "gmsh"


@needs_meshnavo
def test_the_meshnavo_case_does_not_load_gmsh(tmp_path):
    info = build_without("gmsh", "meshnavo", tmp_path)
    assert info["mesher"] == "meshnavo" and info["mesh"]["elements"] == 208
    assert (tmp_path / "CRASHBOX_0000.rad").exists()


def test_a_mesher_that_is_installed_but_broken_is_reported(monkeypatch):
    """E.g. a missing system library: known before a run is stored, not when it is built."""
    import subprocess
    import types

    from simkivo_model import meshers

    monkeypatch.setattr(meshers, "_installed", lambda p: "0.5.0" if p == "meshnavo" else "5.0.0")
    monkeypatch.setattr(meshers, "find_spec", lambda name: name)
    calls = []

    def run(cmd, **_):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=code, stderr="Traceback\nImportError: libGLU.so.1: cannot open")

    monkeypatch.setattr(meshers.subprocess, "run", run)
    meshers._probe.cache_clear()
    try:
        code = 1
        for m in ("gmsh", "meshnavo"):
            assert "does not work here: ImportError: libGLU.so.1" in meshers.problem(m)
        code = 0
        assert meshers.problem("gmsh") is None and meshers.problem("gmsh") is None
        assert len(calls) == 3  # a working one is not tried again

        def slow(cmd, **_):
            raise subprocess.TimeoutExpired(cmd, 60)
        monkeypatch.setattr(meshers.subprocess, "run", slow)
        assert "60 s" in meshers.problem("meshnavo")
    finally:
        meshers._probe.cache_clear()


def test_missing_parts_and_unknown_meshers(monkeypatch):
    from simkivo_model import meshers

    monkeypatch.setattr(meshers, "find_spec", lambda name: name)  # the adapter is there, Gmsh is not
    monkeypatch.setattr(meshers, "_installed", {"meshnavo": "0.6.0"}.get)
    assert "not installed" in meshers.problem("gmsh")
    assert "0.6.0 is not supported" in meshers.problem("meshnavo")
    assert "unknown mesher" in meshers.problem("netgen")
