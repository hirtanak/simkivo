"""An installation without Gmsh or MeshNavo refuses the cases that need it before anything is stored."""

import pytest
from conftest import FIXTURES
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
        for product in ("crashbox", "bench_cylinder"):
            r = client.post("/api/runs", json={"product": product, "cluster": "dev"})
            assert r.status_code in (400, 422) and WHY in r.text
        assert client.get("/api/runs").json() == [] and not fake.submitted


def test_trials_are_refused_at_the_preview(make_client, without_gmsh):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        study = client.post("/api/studies", json={"name": "s", "product": "crashbox"}).json()["id"]
        body = {"kind": "manual", "spec": {"designs": [{"thickness": 2.0}]}, "cluster": "dev"}
        for path in ("trials/preview", "trials"):
            r = client.post(f"/api/studies/{study}/{path}", json=body)
            assert r.status_code in (400, 422) and WHY in r.text
        # the mesher that is there can be used; nothing is replaced silently
        r = client.post(f"/api/studies/{study}/trials/preview", json={**body, "options": {"mesher": "meshnavo"}})
        assert r.status_code == 200 and r.json()["conditions"]["mesher"] == "meshnavo"
