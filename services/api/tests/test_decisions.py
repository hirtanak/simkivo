"""Uncertain values order no designs and decide no limit, and the product decides as the qualification of
the default mesher does: checked with the solves of the release (docs/validation/0.9.0-qualification.json)."""

import asyncio
import json
from pathlib import Path

import pytest
from conftest import FIXTURES, USER
from simkivo_api.analysis import decide, feasible, pareto, qualified
from simkivo_api.chat import Toolbox
from simkivo_api.db import Run
from simkivo_api.products import PRODUCTS

REPORT = json.loads((Path(__file__).parents[3] / "docs/validation/0.9.0-qualification.json").read_text())
BOX = PRODUCTS["crashbox"]
MARKED = {"bead-xy", "beads-asymmetric", "h3-bead-xy-mid", "h5-bead-xy-low", "h7-three-beads"}
PEAK = [{"kpi": "peak_force_kN", "op": "<=", "value": 140}]


def _solved(mesher):
    keys = {k for k, _, _ in BOX.kpi_columns} | {"crush_complete", "late_force_ratio"}
    return {r["name"]: {k: v for k, v in r.items() if k in keys} for r in REPORT["solves"]
            if r["size"] == 5 and r["mesher"] == mesher}


NAVO, GMSH = _solved("meshnavo"), _solved("gmsh")
# Gmsh makes another mesh each time: every one of its runs is a reference
GMSHS = [g for m in ("gmsh", "gmsh-2", "gmsh-3") if (g := _solved(m))]


def test_what_decides_a_limit():
    def of(v, op="<=", limit=100, **kw):
        return decide(BOX.screening, {"peak_force_kN": v, "late_force_ratio": 0.5} | kw, [{"kpi": "peak_force_kN", "op": op, "value": limit}])
    assert [of(v) for v in (80, 90, 110, 120)] == ["feasible", "undecided", "undecided", "infeasible"]
    assert [of(v, ">=") for v in (80, 90, 110, 120)] == ["infeasible", "undecided", "undecided", "feasible"]
    assert of(None) == "infeasible"
    assert of(10, late_force_ratio=0.9) == of(500, late_force_ratio=0.9) == "undecided"
    # another limit broken for certain settles it
    assert decide(BOX.screening, {"peak_force_kN": 90, "late_force_ratio": 0.9, "max_crush_mm": 60},
                  [*PEAK, {"kpi": "max_crush_mm", "op": "<=", "value": 40}]) == "infeasible"
    # products that are no screening products decide by the value itself
    assert decide(None, {"a": 99}, [{"kpi": "a", "op": "<=", "value": 100}]) == "feasible"


def test_no_limit_is_decided_otherwise_than_by_the_reference_mesh():
    seen = 0
    for kpi in ("max_crush_mm", "peak_force_kN", "mean_force_kN"):
        for limit in sorted({r[kpi] for g in (NAVO, *GMSHS) for r in g.values()}):
            for name, r in NAVO.items():
                c = [{"kpi": kpi, "op": "<=", "value": limit}]
                if (state := decide(BOX.screening, r, c)) != "undecided":
                    assert all((state == "feasible") == feasible(g[name], c) for g in GMSHS), (name, c)
                    seen += 1
    assert seen > 1000


@pytest.fixture
def study(make_client):
    """A study with the release's solves as its runs."""
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid = client.post("/api/studies", json={"name": "Release", "product": "crashbox"}).json()["id"]
        db = client.app.state.db
        ids = {}
        with db.session() as s:
            for i, (name, kpis) in enumerate(NAVO.items()):
                r = Run(label=name, owner_id=USER, product="crashbox", cluster="dev", state="COMPLETED", study_id=sid,
                        params=BOX.params(thickness=1 + 0.05 * i).model_dump(), options={"mesher": "meshnavo"},
                        build_info={"mesher_versions": {"meshnavo": "0.5.0"}}, kpis=kpis)
                s.add(r)
                s.flush()
                ids[name] = r.id
            s.commit()
        yield client, sid, ids, Toolbox(client.app.state.runner, USER)


def test_the_front_of_the_product_is_the_qualified_one(study):
    client, sid, _ids, tb = study
    out = asyncio.run(tb.rank_runs(study_id=sid))
    gate = REPORT["decisions"]["5"]["pareto"]
    assert out["pareto_optimal"] == gate["meshnavo"] and out["pareto_exploratory"] == gate["all"]["meshnavo"]
    assert len(MARKED & set(gate["all"]["meshnavo"])) == 4
    # ranked by the crush, which is reliable, the marked designs count
    assert None not in [r["rank"] for r in out["ranking"]]
    out = asyncio.run(tb.rank_runs(study_id=sid, sort_by="peak_force_kN"))
    assert {r["label"] for r in out["ranking"] if r["rank"] is None} == MARKED
    assert {r["label"] for r in out["ranking"] if r.get("not_reliable")} == MARKED
    assert out["ranking"][0]["label"] == REPORT["decisions"]["5"]["peak_force_kN"]["best"]["meshnavo"]
    # each run says it by itself, whatever the study's objectives are
    client.patch(f"/api/studies/{sid}", json={"objectives": ["max_crush_mm"]})
    runs = client.get(f"/api/runs?study_id={sid}").json()
    assert {r["label"] for r in runs if "peak_force_kN" in r["uncertain"]} == MARKED
    assert next(p for p in client.get("/api/products").json() if p["name"] == "crashbox")["spread"]["peak_force_kN"] == 0.15


def test_an_uncertain_peak_does_not_meet_a_limit(study):
    client, sid, ids, tb = study
    assert NAVO["bead-xy"]["peak_force_kN"] < 140 < GMSH["bead-xy"]["peak_force_kN"]
    d = client.patch(f"/api/studies/{sid}", json={"constraints": PEAK}).json()
    d = client.get(f"/api/studies/{sid}").json()
    sure = {n for n, r in NAVO.items() if n not in MARKED and r["peak_force_kN"] <= 140 * 0.85}
    best = min(sure, key=lambda n: NAVO[n]["max_crush_mm"])
    assert d["best"]["label"] == best and d["feasible"] == len(sure) and d["undecided"] >= len(MARKED)
    assert GMSH[best]["peak_force_kN"] <= 140
    out = asyncio.run(tb.rank_runs(study_id=sid))
    row = next(r for r in out["ranking"] if r["label"] == "bead-xy")
    assert (row["feasible"], row["rank"], row["not_reliable"]) == (None, None, ["peak_force_kN"])
    assert out["ranking"][0]["label"] == best and not set(out["pareto_optimal"]) & MARKED
    out = asyncio.run(tb.compare_runs(ids["plain"], [ids["bead-xy"]]))
    verdicts = {k["kpi"]: k["designs"][0]["verdict"] for k in out["kpis"]}
    assert verdicts["peak_force_kN"] == "not decided" and verdicts["max_crush_mm"] == "worse"


def test_uncertain_values_teach_no_model_and_centre_no_refinement(study):
    client, sid, ids, _tb = study
    svc = client.app.state.studies
    marked = {ids[n] for n in MARKED}

    def learnt():
        return {r.id for r in svc.dataset(svc.get(USER, sid))[2]}
    assert learnt() == set(ids.values()) - marked
    with pytest.raises(ValueError, match="no design to refine on.*not reliable"):
        svc._elite(svc.get(USER, sid), [client.app.state.db.get(i) for i in marked], 3)
    with pytest.raises(ValueError, match="run a DOE first.*5 completed runs are left out"):
        svc.dataset(svc.get(USER, sid), {"thickness": [1, 2]}, outputs=["no_such_kpi"])
    svc.surrogates.background = False
    sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
    assert not marked & set(sg["training_run_ids"]) and "peak_force_kN" in sg["outputs"]
    # a study of the crush alone keeps every run, and its model does not know the peak force
    client.patch(f"/api/studies/{sid}", json={"objectives": ["max_crush_mm"]})
    assert learnt() == set(ids.values())
    sg = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"}).json()
    assert len(sg["training_run_ids"]) == len(ids) and not {"peak_force_kN", "crush_force_efficiency"} & set(sg["outputs"])


def test_the_functions_of_the_gate_are_those_of_the_product():
    names = list(NAVO)
    rows = [NAVO[n] for n in names]
    sure = qualified(BOX.screening, rows, ["max_crush_mm", "peak_force_kN"])
    assert {names[i] for i in sure} == set(names) - MARKED
    front = [names[sure[i]] for i in pareto([rows[i] for i in sure], {"max_crush_mm": "lower", "peak_force_kN": "lower"})]
    assert front == REPORT["decisions"]["5"]["pareto"]["meshnavo"]
