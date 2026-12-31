"""Runs computed under different conditions (load, mesh) are never compared or learnt from together."""

import asyncio

import pytest
from conftest import FIXTURES, USER, wait_state
from simkivo_api.chat import Toolbox
from simkivo_api.conditions import condition_key, labels

DONE = {"COMPLETED", "FAILED", "ERROR"}
FINE = {"element_size_mm": 2.0}


def _trial(client, sid, kind, spec, options=None, path="", **kw):
    r = client.post(f"/api/studies/{sid}/trials{path}",
                    json={"kind": kind, "cluster": "dev", "spec": spec, "options": options or {}, **kw})
    return r


def _computed(client, sid, ts, options, scale=1.0):
    r = _trial(client, sid, "manual", {"designs": [{"thickness": t} for t in ts]}, options).json()
    for run, t in zip(r["runs"], ts, strict=True):
        wait_state(client, run["id"], DONE)
        client.app.state.db.update(run["id"], kpis={
            "max_crush_mm": scale * (80 - 20 * t), "peak_force_kN": scale * 100 * t, "absorbed_energy_J": 2460.0,
            "final_impactor_velocity_ms": -1.0})
    return r["trial"]["id"], [x["id"] for x in r["runs"]]


def test_what_counts_as_the_same_condition():
    assert condition_key("crashbox", {}) == condition_key("crashbox", {"element_size_mm": 5, "mesher": "gmsh",
                                                                       "run": {"anim_frames": 7}})
    for other in (FINE, {"mesher": "meshnavo"}, {"load": {"mass_kg": 60}}, {"load": {"gap_mm": 1}},
                  {"run": {"end_time_ms": 30}}):
        assert condition_key("crashbox", other) != condition_key("crashbox", {})
    assert labels("crashbox", [{}, FINE, {"mesher": "meshnavo"}]) == [
        "element_size_mm=5, mesher=gmsh", "element_size_mm=2, mesher=gmsh", "element_size_mm=5, mesher=meshnavo"]
    assert condition_key("ahmed", {"velocity_ms": 20.0}) != condition_key("ahmed", {"velocity_ms": 40.0})
    assert condition_key("ahmed", {"velocity_ms": 20.0, "iterations": 10}) == condition_key("ahmed", {"velocity_ms": 20.0})
    # an airfoil study varies its options: they are not told apart
    assert condition_key("airfoil_flow", {"aoa": 1.0}) == condition_key("airfoil_flow", {"aoa": 2.0})


def test_conditions_are_ranked_and_learnt_from_apart(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid = client.post("/api/studies", json={"name": "Mix", "product": "crashbox"}).json()["id"]
        t1, coarse = _computed(client, sid, (1.4, 1.6, 1.8, 2.0, 2.2, 2.4), {})
        t2, fine = _computed(client, sid, (1.5, 1.9), FINE, scale=0.5)  # looks better on both objectives
        d = client.get(f"/api/studies/{sid}").json()
        assert d["best"]["run_id"] == coarse[-1]
        assert [(c["label"], len(c["run_ids"])) for c in d["conditions"]] == [
            ("element_size_mm=5", 6), ("element_size_mm=2", 2)]
        assert [t["best"]["run_id"] for t in d["trials"]] == [coarse[-1], fine[-1]]

        tb = Toolbox(client.app.state.runner, USER)
        out = asyncio.run(tb.rank_runs(study_id=sid))
        assert {r["id"] for r in out["ranking"]} == set(coarse)
        assert [(c["differs_in"], c["ranked"]) for c in out["conditions"]] == [
            ("element_size_mm=5", True), ("element_size_mm=2", False)]
        out = asyncio.run(tb.rank_runs(study_id=sid, trial_id=t2))
        assert {r["id"] for r in out["ranking"]} == set(fine) and "conditions" not in out
        # runs the user names are all ranked, and the difference is said
        out = asyncio.run(tb.rank_runs(product="crashbox", sort_by="max_crush_mm", run_ids=[coarse[0], fine[0]],
                                       baseline_run_id=coarse[0]))
        assert len(out["ranking"]) == 2 and "baseline_note" in out
        assert next(r for r in out["ranking"] if r["id"] == fine[0])["vs_baseline"] is None

        # a model learns from one condition, and its designs are computed under the same
        p = _trial(client, sid, "suggest", {"q": 1}, path="/preview").json()
        assert p["spec"]["training_runs"] == 6 and p["options"]["element_size_mm"] == 5
        r = _trial(client, sid, "suggest", {"q": 1}, FINE, path="/preview")
        assert r.status_code == 422 and "6 with element_size_mm=5; 2 with element_size_mm=2" in r.json()["detail"]
        # a refinement of the fine trial is fine as well, unless asked otherwise
        p = _trial(client, sid, "refine", {"n": 2}, parent_trial_id=t2).json()
        assert {x["options"]["element_size_mm"] for x in p["runs"]} == {2.0}
        p = _trial(client, sid, "refine", {"n": 2}, FINE, parent_trial_id=t1).json()
        assert {x["options"]["element_size_mm"] for x in p["runs"]} == {2.0}
        for x in p["runs"]:
            wait_state(client, x["id"], DONE)


def test_a_surrogate_is_used_under_its_conditions_and_the_studys_constraints(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies
        svc.surrogates.background = False
        sid = client.post("/api/studies", json={"name": "Mix", "product": "crashbox"}).json()["id"]
        _, fine = _computed(client, sid, (1.4, 1.55, 1.7, 1.85, 2.0, 2.2), FINE)
        _computed(client, sid, (1.5, 2.1), {}, scale=3.0)
        sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
        assert set(sg["training_run_ids"]) == set(fine)
        spec = {"surrogate_id": sg["id"], "designs": [{"thickness": 1.6}]}
        assert _trial(client, sid, "surrogate", spec, path="/preview").json()["options"]["element_size_mm"] == 2
        r = _trial(client, sid, "surrogate", spec, {"element_size_mm": 5}, path="/preview")
        assert r.status_code == 422 and "element_size_mm=2" in r.json()["detail"]

        def screen():
            return client.post(f"/api/studies/{sid}/surrogates/{sg['id']}/screen", json={"n": 2000, "top": 4}).json()

        def study(**kw):
            assert client.patch(f"/api/studies/{sid}", json=kw).status_code == 200

        free = screen()
        assert free["feasible_designs"] is None and "feasible_p" not in free["designs"][0]
        assert max(d["params"]["thickness"] for d in free["designs"]) > 2.0
        # peak force <= 180 kN: thickness up to 1.8; the KPI the model lacks is said
        study(constraints=[{"kpi": "peak_force_kN", "op": "<=", "value": 180},
                           {"kpi": "energy_absorption_ratio", "op": ">=", "value": 0.9}])
        s = screen()
        assert all(d["params"]["thickness"] <= 1.82 and d["feasible_p"] >= 0.5 for d in s["designs"])
        assert 0 < s["feasible_designs"] < 2000
        assert [c["kpi"] for c in s["unchecked_constraints"]] == ["energy_absorption_ratio"]
        # nothing meets it: the closest, the thinnest walls
        study(constraints=[{"kpi": "peak_force_kN", "op": "<=", "value": 100}])
        s = screen()
        assert s["feasible_designs"] == 0 and s["front_size"] == 0
        assert s["designs"] and s["designs"][0]["params"]["thickness"] < 1.5
        # the study's new objectives are used where the model knows them, else it says so
        study(constraints=[], objectives=["absorbed_energy_J"])
        assert screen()["objectives"] == ["absorbed_energy_J"]
        study(objectives=["mean_force_kN"])
        s = screen()
        assert s["objectives"] == ["max_crush_mm", "peak_force_kN"] and s["study_objectives"] == ["mean_force_kN"]


@pytest.mark.parametrize("options", [{}, FINE])
def test_the_approval_card_says_the_conditions(make_client, options):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid = client.post("/api/studies", json={"name": "Box", "product": "crashbox"}).json()["id"]
        tb = Toolbox(client.app.state.runner, USER)
        from types import SimpleNamespace
        call = SimpleNamespace(name="create_trial", arguments={
            "study_id": sid, "kind": "manual", "cluster": "dev", "options": options, "spec": {"designs": [{}]}})
        card = tb.preview(call)
        assert card["conditions"]["element_size_mm"] == (options or {"element_size_mm": 5})["element_size_mm"]
