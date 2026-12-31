"""An installation without Gmsh or MeshNavo refuses the cases that need it before anything is stored."""

from pathlib import Path

import pytest
from conftest import FIXTURES, wait_state
from simkivo_api.runner import Runner
from simkivo_model import meshers

WHY = "is not installed"


@pytest.fixture
def without_gmsh(monkeypatch):
    monkeypatch.setattr(meshers, "problem", lambda m: f"{m} {WHY}" if m == "gmsh" else None)


def test_runs_without_the_mesher_are_refused(make_client, without_gmsh):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        products = {p["name"]: p["meshers"] for p in client.get("/api/products").json()}
        assert products["crashbox"] == {"gmsh": f"gmsh {WHY}", "meshnavo": None}
        assert products["bench_cylinder"] == {"gmsh": f"gmsh {WHY}"} and products["ahmed"] == {}
        for product, options in (("crashbox", {"mesher": "gmsh"}), ("bench_cylinder", {})):
            r = client.post("/api/runs", json={"product": product, "cluster": "dev", "options": options})
            assert r.status_code in (400, 422) and WHY in r.text
        assert client.get("/api/runs").json() == [] and not fake.submitted


def test_trials_are_refused_at_the_preview(make_client, without_gmsh):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        study = client.post("/api/studies", json={"name": "s", "product": "crashbox"}).json()["id"]
        body = {"kind": "manual", "spec": {"designs": [{"thickness": 2.0}]}, "cluster": "dev"}
        gmsh = {**body, "options": {"mesher": "gmsh"}}
        for path in ("trials/preview", "trials"):
            r = client.post(f"/api/studies/{study}/{path}", json=gmsh)
            assert r.status_code in (400, 422) and WHY in r.text
        r = client.post(f"/api/studies/{study}/trials/preview", json=body)  # the default mesher
        assert r.status_code == 200 and r.json()["conditions"]["mesher"] == "meshnavo"


def test_runs_from_before_the_choice_stay_with_gmsh(make_client, monkeypatch):
    """They have no mesher entry and used Gmsh, whatever the default is today."""
    monkeypatch.setattr(meshers, "problem", lambda m: None)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        run = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"}).json()
        assert run["options"]["mesher"] == "meshnavo"
        wait_state(client, run["id"], {"COMPLETED"})
        client.app.state.db.update(run["id"], options={k: v for k, v in run["options"].items() if k != "mesher"})
        again = client.post(f"/api/runs/{run['id']}/restart", json={"mode": "retry"}).json()
        assert again["options"]["mesher"] == "gmsh"
        study = client.post("/api/studies", json={"name": "s", "product": "crashbox"}).json()["id"]
        r = client.post(f"/api/studies/{study}/trials/preview", json={
            "kind": "manual", "cluster": "dev",
            "spec": {"designs": [{"thickness": 2.0}], "base_run_id": run["id"]}})
        assert "mesher" not in r.json()["conditions"]  # how the conditions say Gmsh


def _legacy(client, thickness, **changes):
    """A finished run turned into one an earlier version stored: no mesher entry."""
    run = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "params": {"thickness": thickness}}).json()
    wait_state(client, run["id"], {"COMPLETED"})
    options = {k: v for k, v in run["options"].items() if k != "mesher"}
    client.app.state.db.update(run["id"], options=options, **changes)
    return run["id"]


@pytest.fixture
def builds(monkeypatch):
    """The builder is replaced: no mesher is needed, and the arguments are kept."""
    seen = []

    async def build(self, args, *a, **k):
        seen.append(args)
        out = Path(args[args.index("-o") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "CRASHBOX_0000.rad").write_text("deck")
        mesher = args[args.index("--mesher") + 1]
        return {"command": "run", "mesher": mesher, "mesher_versions": {mesher: "1"}}

    monkeypatch.setattr(Runner, "_build", build)
    return seen


@pytest.mark.parametrize("gmsh", [True, False])
def test_upgrade_with_runs_of_an_earlier_version(make_client, monkeypatch, builds, gmsh):
    """Queued runs without a mesher entry are Gmsh cases: built with Gmsh, or failed where it is missing,
    never built with MeshNavo. Jobs on a cluster are followed without the mesher."""
    monkeypatch.setattr(meshers, "problem", lambda m: None)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        queued = _legacy(client, 1.5, state="QUEUED", job_id=None, build_info={})
        running = _legacy(client, 1.6, state="RUNNING")
        ended = _legacy(client, 1.7)
    builds.clear()

    if not gmsh:
        monkeypatch.setattr(meshers, "problem", lambda m: f"{m} {WHY}" if m == "gmsh" else None)
    client, fake = make_client(FIXTURES / "crashbox")
    with client:  # the start after the upgrade
        assert wait_state(client, running, {"COMPLETED", "ERROR"})["state"] == "COMPLETED"
        assert client.get(f"/api/runs/{ended}").json()["kpis"]["max_crush_mm"] > 0
        run = wait_state(client, queued, {"COMPLETED", "ERROR"})
        assert run["options"]["mesher"] == "gmsh"
        retry = client.post(f"/api/runs/{ended}/restart", json={"mode": "retry"})
        if gmsh:
            assert run["state"] == "COMPLETED" and run["build_info"]["mesher"] == "gmsh"
            assert run["build_info"]["mesher_versions"] == {"gmsh": "1"}
            wait_state(client, retry.json()["id"], {"COMPLETED"})
            assert [a[a.index("--mesher") + 1] for a in builds] == ["gmsh", "gmsh"]
        else:
            assert run["state"] == "ERROR" and WHY in run["error"] and not builds and not fake.submitted
            assert retry.status_code in (400, 409, 422) and WHY in retry.text


@pytest.mark.parametrize("gmsh", [True, False])
def test_job_array_with_a_design_of_an_earlier_version(make_client, monkeypatch, builds, gmsh):
    monkeypatch.setattr(meshers, "problem", lambda m: None)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        body = {"product": "crashbox", "cluster": "dev"}
        ids = [_legacy(client, 1.5, state="building", job_id=None, build_info={}), client.post("/api/runs", json=body).json()["id"]]
        wait_state(client, ids[1], {"COMPLETED"})
        client.app.state.db.update(ids[1], state="building", job_id=None, build_info={})
        builds.clear()
        if not gmsh:
            monkeypatch.setattr(meshers, "problem", lambda m: f"{m} {WHY}" if m == "gmsh" else None)
        client.portal.call(client.app.state.runner.start_array, ids)
        old, new = (wait_state(client, i, {"COMPLETED", "ERROR"}) for i in ids)
        assert new["state"] == "COMPLETED" and new["build_info"]["mesher"] == "meshnavo"
        assert old["options"]["mesher"] == "gmsh"
        if gmsh:
            assert old["state"] == "COMPLETED" and old["build_info"]["mesher"] == "gmsh"
        else:
            assert old["state"] == "ERROR" and WHY in old["error"] and len(builds) == 1


def test_the_cache_key_of_an_earlier_run_is_that_of_a_gmsh_case(make_client, monkeypatch, builds, tmp_path):
    from simkivo_api.products import PRODUCTS
    from simkivo_api.result_cache import case_key

    monkeypatch.setenv("SIMKIVO_RESULT_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(meshers, "problem", lambda m: None)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        queued = _legacy(client, 1.5, state="QUEUED", job_id=None, build_info={})
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        run = wait_state(client, queued, {"COMPLETED", "ERROR"})
        assert "_reused_from" not in run["kpis"]  # not the MeshNavo result of the same design
        assert run["build_info"]["cache_key"] == case_key("crashbox", "dev", run["params"], run["options"])
        assert "mesher" not in PRODUCTS["crashbox"].condition(run["options"])  # how it says Gmsh
