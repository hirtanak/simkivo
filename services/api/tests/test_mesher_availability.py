"""An installation without Gmsh or MeshNavo refuses the cases that need it before anything is stored."""

import pytest
from conftest import FIXTURES, wait_state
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
