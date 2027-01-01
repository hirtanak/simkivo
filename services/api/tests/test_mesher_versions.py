"""Runs meshed by different versions of a mesher, or by an unknown one, are never pooled: not in a
ranking, a front, a model's training data, a check of a model or an AutoSim export."""

import asyncio

import pytest
from conftest import FIXTURES, USER
from simkivo_api import conditions
from simkivo_api.chat import Toolbox
from simkivo_api.db import Run, Surrogate
from simkivo_api.products import PRODUCTS
from simkivo_model import meshers

DONE = {"COMPLETED", "FAILED", "ERROR"}
THICK = (1.4, 1.6, 1.8, 2.0, 2.2, 2.4)
GMSH4 = ({"mesher": "gmsh"}, {"mesher_versions": {"gmsh": "4.15.2"}})
GMSH5 = ({"mesher": "gmsh"}, {"mesher_versions": {"gmsh": "5.0.0"}})
NAVO = ({"mesher": "meshnavo"}, {"mesher_versions": {"meshnavo": "0.5.0"}})
OLD = ({}, {})  # 0.8.0 stored neither the choice of mesher nor a version
NULL = ({"mesher": "gmsh"}, {"mesher_versions": {"gmsh": None}})


def _run(options, info, **kw):
    return Run(product="crashbox", params={}, options=options, build_info=info, **kw)


def test_the_version_is_part_of_the_condition():
    keys = [conditions.run_key(_run(*c)) for c in (GMSH4, GMSH5, NAVO, OLD)]
    assert len(set(keys)) == 4
    assert conditions.run_key(_run(*NULL)) == conditions.run_key(_run(*OLD))  # a record without a version says nothing
    assert conditions.mesher_version(_run(*OLD)) == "unknown"
    assert conditions.mesher_version(Run(product="ahmed", params={}, options={}, build_info={})) is None
    assert conditions.run_labels([_run(*c) for c in (GMSH4, GMSH5, OLD)]) == [
        "gmsh 4.15.2", "gmsh 5.0.0", "gmsh of unknown version"]
    # products whose options are not told apart are still split by the version
    [name] = [n for n, p in PRODUCTS.items() if p.meshers == ("gmsh",)]
    assert len({conditions.run_key(Run(product=name, params={}, options={}, build_info=i)) for _, i in (GMSH4, GMSH5)}) == 2


@pytest.fixture
def study(make_client, monkeypatch):
    """A study and a way to add computed runs of a mesher version; the installed one is Gmsh 5.0.0 / MeshNavo 0.5.0."""
    client, _ = make_client(FIXTURES / "crashbox")
    monkeypatch.setattr(meshers, "_installed", {"gmsh": "5.0.0", "meshnavo": "0.5.0"}.get)
    monkeypatch.setattr(meshers, "problem", lambda m: None)
    with client:
        sid = client.post("/api/studies", json={"name": "Versions", "product": "crashbox"}).json()["id"]
        seq = iter(range(1000))

        def add(kind, ts=THICK, scale=1.0, **kpis):
            db, ids = client.app.state.db, []
            for t in ts:
                with db.session() as s:
                    r = Run(label=f"D{next(seq):02d}", owner_id=USER, product="crashbox", cluster="dev", state="COMPLETED",
                            study_id=sid, params=PRODUCTS["crashbox"].params(thickness=t).model_dump(), options=kind[0], build_info=kind[1],
                            kpis={"max_crush_mm": scale * (80 - 20 * t), "peak_force_kN": scale * 100 * t,
                                  "crush_complete": 1, "late_force_ratio": 0.5} | kpis)
                    s.add(r)
                    s.commit()
                    ids.append(r.id)
            return ids
        yield client, sid, add


def _preview(client, sid, kind, spec, **kw):
    return client.post(f"/api/studies/{sid}/trials/preview", json={"kind": kind, "cluster": "dev", "spec": spec, **kw})


def test_no_ranking_front_or_training_set_mixes_versions(study):
    client, sid, add = study
    groups = {name: set(add(kind, THICK[:n], scale)) for name, kind, n, scale in (
        ("old", OLD, 6, 1.0), ("gmsh4", GMSH4, 5, 0.5), ("gmsh5", GMSH5, 4, 0.4), ("navo", NAVO, 3, 0.3))}
    d = client.get(f"/api/studies/{sid}").json()
    assert [set(c["run_ids"]) for c in d["conditions"]] == list(groups.values())
    assert [c["mesher_version"] for c in d["conditions"]] == ["unknown", "4.15.2", "5.0.0", "0.5.0"]
    assert d["best"]["run_id"] in groups["old"]  # though the others look better

    tb = Toolbox(client.app.state.runner, USER)
    out = asyncio.run(tb.rank_runs(study_id=sid))
    assert {r["id"] for r in out["ranking"]} == groups["old"] and len(out["conditions"]) == 4

    _, _, done = tb.studies.dataset(tb.studies.get(USER, sid))
    assert {r.id for r in done} in groups.values()


def test_new_designs_need_a_model_of_the_installed_version(study):
    client, sid, add = study
    old = add(OLD)
    r = _preview(client, sid, "suggest", {"q": 1})
    assert r.status_code == 422 and "unknown" in r.json()["detail"] and "5.0.0" in r.json()["detail"]
    r = _preview(client, sid, "suggest", {"q": 1}, options={"mesher": "gmsh"})
    assert r.status_code == 422
    # a refinement starts from the earlier runs, and says that its own are another cohort
    db = client.app.state.db
    trial = client.post(f"/api/studies/{sid}/trials", json={"kind": "manual", "cluster": "dev", "spec": {"designs": [{"thickness": 3}]},
                                                             "options": {"mesher": "gmsh"}}).json()["trial"]["id"]
    for i in old:
        db.update(i, trial_id=trial)
    p = _preview(client, sid, "refine", {"n": 2}, parent_trial_id=trial).json()
    assert p["conditions"]["mesher_version"] == "5.0.0" and "version unknown" in p["cautions"][0]
    # once the installed version has enough runs, the model learns from those alone
    new = add(GMSH5, scale=0.5)
    p = _preview(client, sid, "suggest", {"q": 1}).json()
    assert set(p["spec"]["training_run_ids"]) == set(new) and p["cautions"] == [client.get(f"/api/studies/{sid}").json()["screening"]]


def test_a_surrogate_of_another_version_is_not_checked(study):
    client, sid, add = study
    ids = add(OLD)
    sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
    wait = client.app.state.db
    for _ in range(200):
        with wait.session() as s:
            row = s.get(Surrogate, sg["id"])
            if row.status != "training":
                break
        asyncio.run(asyncio.sleep(0.05))
    assert row.status == "ready" and set(row.training_run_ids) == set(ids)
    assert row.trained_on["mesher_version"] == "unknown"
    spec = {"surrogate_id": sg["id"], "designs": [{"thickness": 1.7}]}
    r = _preview(client, sid, "surrogate", spec)
    assert r.status_code == 422 and "version unknown" in r.json()["detail"]
    # a surrogate from before 0.9.0 has no version entry: its runs say it
    with wait.session() as s:
        row = s.get(Surrogate, sg["id"])
        row.trained_on = {k: v for k, v in row.trained_on.items() if k != "mesher_version"}
        s.commit()
    assert _preview(client, sid, "surrogate", spec).status_code == 422
    screened = client.post(f"/api/studies/{sid}/surrogates/{sg['id']}/screen", json={"n": 200}).json()
    assert screened["can_check"] is False and screened["cautions"]


def test_cautions_reach_whoever_chooses_a_design(study):
    client, sid, add = study
    good = add(NAVO)
    [late] = add(NAVO, (1.5,), late_force_ratio=0.98)
    [old] = add(NAVO, (1.7,), late_force_ratio=None)
    r = client.patch(f"/api/studies/{sid}", json={"constraints": [{"kpi": "max_crush_mm", "op": "<=", "value": 42}]})
    assert r.status_code == 200, r.text
    d = client.get(f"/api/studies/{sid}").json()
    assert "not for absolute values" in d["screening"]
    assert "not reliable" in d["cautions"][late][0] and "backfill" in d["cautions"][old][0]
    assert "within 10% of the limit 42" in d["cautions"][good[2]][0]  # 44 mm
    assert good[5] not in d["cautions"]  # 32 mm: well below

    tb = Toolbox(client.app.state.runner, USER)
    out = asyncio.run(tb.rank_runs(study_id=sid))
    assert "scope" in out and "not reliable" in next(x for x in out["ranking"] if x["id"] == late)["cautions"][0]
    out = asyncio.run(tb.get_study(sid))
    assert "scope" in out and {c["run_id"] for c in out["cautions"]} >= {late, old}
    out = asyncio.run(tb.compare_runs(good[0], [late]))
    assert "scope" in out and len(out["cautions"]) == 1
    assert "scope" in asyncio.run(tb.get_product("crashbox"))
    p = _preview(client, sid, "suggest", {"q": 1}).json()
    assert "2 completed runs are left out" in p["cautions"][0] and not {late, old} & set(p["spec"]["training_run_ids"])
