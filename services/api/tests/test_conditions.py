"""Runs computed under different conditions (load, mesh) are never compared or learnt from together."""

import asyncio

import numpy as np
import pytest
from conftest import FIXTURES, USER, wait_state
from simkivo_api.chat import Toolbox
from simkivo_api.conditions import background, condition_key, describe, labels, split_params
from simkivo_api.db import Run, Surrogate
from simkivo_api.suggest import feasibility
from simkivo_api.surrogate import constraint_probability

DONE = {"COMPLETED", "FAILED", "ERROR"}
FINE = {"element_size_mm": 2.0}


def _trial(client, sid, kind, spec, options=None, path="", **kw):
    r = client.post(f"/api/studies/{sid}/trials{path}",
                    json={"kind": kind, "cluster": "dev", "spec": spec, "options": options or {}, **kw})
    return r


def _computed(client, sid, ts, options, scale=1.0, **params):
    r = _trial(client, sid, "manual", {"designs": [{"thickness": t, **params} for t in ts]}, options).json()
    for run, t in zip(r["runs"], ts, strict=True):
        wait_state(client, run["id"], DONE)
        client.app.state.db.update(run["id"], kpis={
            "max_crush_mm": scale * (80 - 20 * t), "peak_force_kN": scale * 100 * t, "late_force_ratio": 0.5, "absorbed_energy_J": 2460.0,
            "crush_complete": 1})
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
        # peak force <= 180 kN, with 15 % to spare: thickness up to 1.53; the KPI the model lacks is said
        study(constraints=[{"kpi": "peak_force_kN", "op": "<=", "value": 180},
                           {"kpi": "energy_absorption_ratio", "op": ">=", "value": 0.9}])
        s = screen()
        assert all(d["params"]["thickness"] <= 1.55 and d["feasible_p"] >= 0.5 for d in s["designs"])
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
        assert card["plan_id"]


def test_labels_and_ids_tell_close_values_apart():
    a, b = {"load": {"mass_kg": 50.0000001}}, {"load": {"mass_kg": 50.0000002}}
    runs = [Run(id=str(i), product="crashbox", params={}, options=o) for i, o in enumerate((a, b, {}))]
    groups = describe(runs)
    assert len({g["label"] for g in groups}) == len({g["id"] for g in groups}) == 3
    # the id stays when other conditions join or leave; the label does not
    assert describe(runs[:1], single=True)[0]["id"] in {g["id"] for g in groups}
    assert describe(runs[:1]) == []


def test_background_of_a_model():
    def runs(*sizes):
        return [Run(product="crashbox", params={"thickness": t, "width": w, "depth": d}) for t, (w, d) in enumerate(sizes)]
    # the most frequent combination, not the most frequent value of each: nobody ran 80 x 40
    mixed = runs(*[(60, 40)] * 4, *[(80, 60)] * 3, *[(80, 50)] * 3)
    fixed, varied = background(mixed, ["thickness"])
    assert (fixed["width"], fixed["depth"], varied) == (60, 40, ["depth", "width"])
    assert [len(g) for g in split_params(mixed, ["thickness"])] == [4, 3, 3]
    assert len(split_params(mixed, ["thickness", "width", "depth"])) == 1
    # a run from before a parameter existed had its default
    old = Run(product="crashbox", params={"thickness": 1, "width": 60, "depth": 40})
    new = Run(product="crashbox", params={**old.params, "length": 200.0, "beads": []})
    assert background([old, new], ["thickness"])[1] == []


def test_two_limits_of_one_kpi_are_an_interval():
    cons = [{"kpi": "f", "op": ">=", "value": 9.0}, {"kpi": "f", "op": "<=", "value": 11.0}]
    mean, sd = np.array([[10.0, 10.0], [12.0, 12.0], [10.0, 10.0]]), np.array([[1.0, 1.0], [1.0, 1.0], [0.0, 0.0]])
    prob, broken = constraint_probability(mean, sd, cons)
    assert prob == pytest.approx([0.6827, 0.1573, 1.0], abs=1e-3)  # not 0.841 ** 2
    assert broken == pytest.approx([0, 1 / 11, 0])

    class Model:  # of a constraint's margin, as suggest trials have them
        def __init__(self, mean, sd):
            self.out = np.array([mean]), np.array([sd])

        def predict(self, xs):
            return self.out
    both = [Model(-1.0, 1.0), Model(-1.0, 1.0)]
    x = np.zeros((1, 1))
    assert feasibility(both, x, [("f", ">="), ("f", "<=")]) == pytest.approx([0.6827], abs=1e-3)
    assert feasibility(both, x, [("f", "<="), ("f", "<=")]) == pytest.approx([0.8413], abs=1e-3)
    assert feasibility(both, x, [("f", ">="), ("h", "<=")]) == pytest.approx([0.8413 ** 2], abs=1e-3)


def test_a_baseline_under_other_conditions_is_no_reference(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid = client.post("/api/studies", json={"name": "Base", "product": "crashbox"}).json()["id"]
        _, (base,) = _computed(client, sid, (2.4,), {})
        t2, fine = _computed(client, sid, (1.5, 1.9), FINE)
        assert client.patch(f"/api/studies/{sid}", json={"baseline_run_id": base}).status_code == 200
        groups = client.get(f"/api/studies/{sid}").json()["conditions"]
        assert [set(g["run_ids"]) for g in groups] == [set(fine), {base}]  # the baseline's is told as well
        tb = Toolbox(client.app.state.runner, USER)
        for kw in ({}, {"trial_id": t2}):  # it has the least crush, but is neither ranked nor compared with
            out = asyncio.run(tb.rank_runs(study_id=sid, **kw))
            assert {r["id"] for r in out["ranking"]} == set(fine)
            assert all(r["vs_baseline"] is None for r in out["ranking"]) and "baseline_note" in out
        # one under the same conditions is
        client.patch(f"/api/studies/{sid}", json={"baseline_run_id": fine[0]})
        out = asyncio.run(tb.rank_runs(study_id=sid))
        assert next(r for r in out["ranking"] if r["id"] == fine[1])["vs_baseline"] and "baseline_note" not in out


def test_what_was_previewed_is_what_runs(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid = client.post("/api/studies", json={"name": "Plan", "product": "crashbox"}).json()["id"]
        _, runs = _computed(client, sid, (1.4, 1.7, 2.0, 2.3), FINE)
        # options given in part, on a base run or taken from the training runs: the preview has them all
        for kind, spec, options in (("manual", {"designs": [{"thickness": 1.8}]}, {"load": {"mass_kg": 60}}),
                                    ("manual", {"designs": [{"thickness": 1.8}], "base_run_id": runs[0]}, {}),
                                    ("suggest", {"q": 1}, {})):
            p = _trial(client, sid, kind, spec, options, "/preview", include_baseline=True).json()
            r = _trial(client, sid, kind, spec, options, plan_id=p["plan_id"], include_baseline=True)
            assert r.status_code == 201, r.text
            for run in r.json()["runs"]:
                assert run["options"] == p["options"]
                wait_state(client, run["id"], DONE)
        assert p["conditions"]["element_size_mm"] == 2

        p = _trial(client, sid, "suggest", {"q": 1}, path="/preview").json()
        _computed(client, sid, (1.55,), FINE)  # one more run to learn from
        r = _trial(client, sid, "suggest", {"q": 1}, plan_id=p["plan_id"])
        assert r.status_code == 422 and "preview it again" in r.json()["detail"]
        # and through the chat's approval
        args = {"study_id": sid, "kind": "suggest", "spec": {"q": 1}, "cluster": "dev"}
        tb = Toolbox(client.app.state.runner, USER)
        tb.approved_plan_id = p["plan_id"]
        with pytest.raises(ValueError, match="preview it again"):
            asyncio.run(tb.create_trial(**args))


def test_parameters_that_are_no_inputs_stay_as_in_the_training_runs(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies
        svc.surrogates.background = False
        sid = client.post("/api/studies", json={"name": "Wide", "product": "crashbox"}).json()["id"]
        t1, _ = _computed(client, sid, (1.4, 1.55, 1.7, 1.85, 2.0, 2.2), FINE, width=80.0)
        for kind, spec, kw in (("suggest", {"q": 1, "ranges": {"thickness": [1.4, 2.2]}}, {}),
                               ("refine", {"n": 2, "ranges": {"thickness": [1.4, 2.2]}}, {"parent_trial_id": t1})):
            r = _trial(client, sid, kind, spec, path="/preview", **kw)
            assert r.status_code == 200, r.text
            assert all(d["width"] == 80 for d in r.json()["designs"])
        sg = client.post(f"/api/studies/{sid}/surrogates",
                         json={"kind": "gp", "ranges": {"thickness": [1.4, 2.2]}}).json()
        spec = {"surrogate_id": sg["id"], "designs": [{"thickness": 1.6}]}
        assert _trial(client, sid, "surrogate", spec, path="/preview").json()["designs"] == [{"thickness": 1.6, "width": 80}]
        r = _trial(client, sid, "surrogate", {**spec, "designs": [{"thickness": 1.6, "width": 70}]}, path="/preview")
        assert r.status_code == 422 and "design 1 changes width" in r.json()["detail"]
        other = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "narrow",
                                               "params": {"width": 60}, "options": FINE}).json()
        wait_state(client, other["id"], DONE)
        r = _trial(client, sid, "surrogate", {**spec, "base_run_id": other["id"]}, path="/preview")
        assert r.status_code == 422 and "differs from the runs the model learnt from in width" in r.json()["detail"]


def test_an_earlier_surrogate_with_mixed_or_lost_training_runs_is_not_checked(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies
        svc.surrogates.background = False
        sid = client.post("/api/studies", json={"name": "Old", "product": "crashbox"}).json()["id"]
        _, fine = _computed(client, sid, (1.4, 1.55, 1.7, 1.85, 2.0, 2.2), FINE)
        _, coarse = _computed(client, sid, (1.5,), {})
        sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
        spec = {"surrogate_id": sg["id"], "designs": [{"thickness": 1.6}]}

        def stored(**kw):
            with svc.db.session() as s:
                row = s.get(Surrogate, sg["id"])
                for k, v in kw.items():
                    setattr(row, k, v)
                s.commit()
            status = _trial(client, sid, "surrogate", spec, path="/preview").status_code
            shown = client.post(f"/api/studies/{sid}/surrogates/{sg['id']}/screen", json={"n": 500}).json()
            return status, shown["can_check"]

        kept = svc.surrogates.get(USER, sid, sg["id"]).trained_on
        assert kept["options"]["element_size_mm"] == 2 and kept["fixed"]["width"] == 60 and kept["left_out"] is None
        assert stored(training_run_ids=[*fine, "gone"]) == (200, True)  # it knows what it learnt from
        assert stored(trained_on=None) == (422, False)  # an earlier one, and a run was deleted
        assert stored(training_run_ids=[*fine, *coarse]) == (422, False)  # mixed
        assert stored(training_run_ids=fine) == (200, True)


def test_screening_picks_only_trusted_valid_designs(make_client, monkeypatch):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies.surrogates
        svc.background = False
        sid = client.post("/api/studies", json={"name": "Pick", "product": "crashbox"}).json()["id"]
        _computed(client, sid, (1.4, 1.55, 1.7, 1.85, 2.0, 2.2), {})
        sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
        # met for certain up to 180 kN
        client.patch(f"/api/studies/{sid}", json={"constraints": [{"kpi": "peak_force_kN", "op": "<=", "value": 180 / 0.85}]})

        def screen(valid=None):
            s = svc.screen(USER, sid, sg["id"], n=2000, top=3, valid=valid)
            return s, [d["params"]["thickness"] for d in s["designs"]]

        s, ts = screen()
        assert s["status"] == "ok" and max(ts) <= 1.82
        # every feasible shape is invalid: the closest valid ones
        s, ts = screen(lambda p: p["thickness"] > 1.9)
        assert s["feasible_designs"] > 500 and s["status"] == "closest" and min(ts) > 1.9
        assert not s["all_checked"]  # stopped at the limit: a valid one among the rest is possible
        # every feasible design is an extrapolation: it is not counted, and the closest are shown
        monkeypatch.setattr("simkivo_api.surrogate.trust", lambda xs, train: (xs[:, 0], xs[:, 0] < 0.6))
        s, ts = screen()
        assert (s["status"], s["feasible_designs"], s["front_size"]) == ("closest", 0, 0)
        assert min(ts) == pytest.approx(1.88, abs=0.02) and not any(d["extrapolated"] for d in s["designs"])
        s, ts = screen(lambda p: False)
        assert ts == [] and s["status"] == "check_limit"
        monkeypatch.setattr("simkivo_api.surrogate.trust", lambda xs, train: (xs[:, 0], np.ones(len(xs), bool)))
        s, ts = screen()
        assert ts == [] and s["status"] == "none_valid"
        # with predictions alike inside the limits, the more certain design is the closer one
        client.patch(f"/api/studies/{sid}", json={"constraints": [
            {"kpi": "peak_force_kN", "op": ">=", "value": 0}, {"kpi": "peak_force_kN", "op": "<=", "value": 1000}]})
        monkeypatch.setattr("simkivo_api.surrogate.trust", lambda xs, train: (xs[:, 0], np.zeros(len(xs), bool)))
        real = svc.model(sg_row := svc.get(USER, sid, sg["id"]))

        class Unsure:
            def predict(self, xs):
                mean, sd = real.predict(xs)
                sd[:, sg_row.outputs.index("peak_force_kN")] = 2000 + 8000 * xs[:, 0]
                return mean, sd
        monkeypatch.setattr(svc, "model", lambda _sg: Unsure())
        s, ts = screen()
        assert s["status"] == "closest" and min(ts) == pytest.approx(1.4, abs=0.01)


def test_a_model_learns_from_designs_alike_in_what_it_does_not_know(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies
        svc.surrogates.background = False
        sid = client.post("/api/studies", json={"name": "Sizes", "product": "crashbox"}).json()["id"]
        rng = {"ranges": {"thickness": [1.4, 2.2]}}
        _computed(client, sid, (1.4, 1.8, 2.2), {}, width=80.0)
        _computed(client, sid, (1.5, 1.9), {}, width=60.0)
        # five runs, but no five that a model of the thickness could take for one function
        r = _trial(client, sid, "suggest", {"q": 1, **rng}, path="/preview")
        assert r.status_code == 422 and "3 completed runs (of 5) that agree" in r.json()["detail"]
        assert "width" in r.json()["detail"]
        # without given ranges the width is learnt as well
        p = _trial(client, sid, "suggest", {"q": 1}, path="/preview").json()
        assert set(p["spec"]["ranges"]) == {"thickness", "width"} and p["spec"]["training_runs"] == 5
        assert "left_out" not in p["spec"]
        # enough alike: only those, and their width; the others are said
        _, wide = _computed(client, sid, (1.6, 2.0), {}, width=80.0)
        p = _trial(client, sid, "suggest", {"q": 1, **rng}, path="/preview").json()
        assert p["spec"]["training_runs"] == 5 and p["designs"][0]["width"] == 80
        assert p["spec"]["left_out"] == {"runs": 2, "differ_in": ["width"]}
        r = _trial(client, sid, "suggest", {"q": 1, **rng, "base_run_id": wide[0]}, path="/preview")
        assert r.status_code == 200 and "width" not in r.json()["designs"][0]  # the base has it

        # an earlier surrogate that mixed them is not checked with the solver
        sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
        assert set(sg["inputs"]) == {"thickness", "width"}
        with svc.db.session() as s:
            row = s.get(Surrogate, sg["id"])
            row.trained_on, row.inputs = None, ["thickness"]
            assert svc.surrogates.trained_on(row) is None
            s.rollback()


def test_a_surrogate_outlives_its_training_runs(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies
        svc.surrogates.background = False
        sid = client.post("/api/studies", json={"name": "Gone", "product": "crashbox"}).json()["id"]
        _, ids = _computed(client, sid, (1.4, 1.55, 1.7, 1.85, 2.0, 2.2), {})
        sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
        url = f"/api/studies/{sid}/surrogates/{sg['id']}/screen"
        before = client.post(url, json={"n": 500}).json()["designs"]
        for i in ids:
            svc.db.update(i, study_id=None)
        assert client.post(url, json={"n": 500}).json()["designs"] == before
        with svc.db.session() as s:  # made before the training points were kept
            s.get(Surrogate, sg["id"]).trained_on = None
            s.commit()
        r = client.post(url, json={"n": 500})
        assert r.status_code == 422 and "train a new surrogate" in r.json()["detail"]


def test_a_baseline_that_cannot_be_compared_is_no_reference(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid = client.post("/api/studies", json={"name": "Short", "product": "crashbox"}).json()["id"]
        _, (base, a, b) = _computed(client, sid, (1.4, 1.6, 1.8), {})
        db = client.app.state.db
        db.update(base, kpis={**db.get(base).kpis, "crush_complete": 0})  # ended too early
        client.patch(f"/api/studies/{sid}", json={"baseline_run_id": base})
        tb = Toolbox(client.app.state.runner, USER)
        out = asyncio.run(tb.rank_runs(study_id=sid))
        assert {r["id"] for r in out["ranking"]} == {a, b} and out["baseline_kpis"] is None
        assert all(r["vs_baseline"] is None for r in out["ranking"])
        assert "crush_complete >= 1" in out["baseline_note"]
        out = asyncio.run(tb.compare_runs(base, [a]))
        assert "crush_complete >= 1" in out["baseline_note"]
        assert all(d["change_vs_baseline_pct"] is None for k in out["kpis"] for d in k["designs"])
        out = asyncio.run(tb.compare_runs(a, [base, b]))
        assert "baseline_note" not in out and len(out["not_comparable"]) == 1
        assert out["kpis"][0]["designs"][1]["change_vs_baseline_pct"] is not None
