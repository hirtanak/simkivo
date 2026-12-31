import pytest
from conftest import FIXTURES, wait_state
from simkivo_api.studies import refine_ranges

DONE = {"COMPLETED", "FAILED", "ERROR"}


STOPPED = {"final_impactor_velocity_ms": -1.0, "crush_complete": 1, "late_force_ratio": 0.5}  # the crash is over: the run can be ranked


def _study(client, **kw):
    r = client.post("/api/studies", json={"name": "Thickness", "product": "crashbox", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_refine_ranges_centres_on_the_elite_inside_the_parent():
    parent = {"t": [1.0, 3.0], "w": [10.0, 20.0]}
    # elite span 0.2 < shrink x width (0.5 x 2 = 1.0): width 1.0 around 2.6, pushed inside [1, 3]
    out = refine_ranges(parent, [{"t": 2.5, "w": 15.0}, {"t": 2.7, "w": 15.0}], 0.5)
    assert out["t"] == [2.0, 3.0]
    assert out["w"] == [12.5, 17.5]
    # a parameter the elite does not have keeps the parent range
    assert refine_ranges({"x": [0.0, 1.0]}, [{}], 0.5) == {"x": [0.0, 1.0]}


def test_study_lifecycle(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client, description="find a lighter box")
        assert st["objectives"] == ["max_crush_mm", "peak_force_kN"]  # product defaults
        assert st["objectives_set"] is False and st["trials"] == [] and st["runs"] == 0

        body = {"kind": "doe", "spec": {"n": 3, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2},
                "cluster": "dev", "include_baseline": True, "note": "first sweep"}
        prev = client.post(f"/api/studies/{st['id']}/trials/preview", json=body).json()
        assert len(prev["designs"]) == 3 and fake.submitted == []
        r = client.post(f"/api/studies/{st['id']}/trials", json=body)
        assert r.status_code == 201, r.text
        t1, runs = r.json()["trial"], r.json()["runs"]
        assert t1["seq"] == 1 and t1["note"] == "first sweep" and len(runs) == 4
        assert runs[0]["label"] == "Thickness T1 baseline"
        assert runs[1]["label"].startswith("Thickness T1 D01 thickness=")
        for run in runs:
            assert wait_state(client, run["id"], DONE)["state"] == "COMPLETED"

        st = client.get(f"/api/studies/{st['id']}").json()
        assert st["baseline_run_id"] == runs[0]["id"]  # the first baseline becomes the study's
        assert (st["runs"], st["completed"], st["active"]) == (4, 4, 0)
        assert st["trials"][0]["completed"] == 4 and st["best"]["kpi"] == "max_crush_mm"
        assert client.get(f"/api/runs?study_id={st['id']}").json().__len__() == 4
        listed = client.get("/api/studies").json()[0]
        assert listed["trial_seq"] == {t1["id"]: 1}

        # make the KPIs differ, then refine around the best designs of T1
        db = client.app.state.db
        for i, run in enumerate(runs[1:]):
            db.update(run["id"], kpis={**STOPPED, "max_crush_mm": 50.0 - i, "peak_force_kN": 100.0})
        best = runs[3]  # least crush, same peak: the only Pareto design -> top_k instead
        body = {"kind": "refine", "parent_trial_id": t1["id"], "cluster": "dev",
                "spec": {"n": 2, "top_k": 1, "shrink": 0.25}}
        prev = client.post(f"/api/studies/{st['id']}/trials/preview", json=body).json()
        assert prev["spec"]["elite_run_ids"] == [best["id"]]
        assert prev["spec"]["objectives"] == ["max_crush_mm", "peak_force_kN"]  # what chose them
        assert prev["spec"]["constraints"] == []
        lo, hi = prev["spec"]["ranges"]["thickness"]
        assert 1.4 <= lo < hi <= 2.2 and abs((hi - lo) - 0.2) < 1e-6  # 0.25 x 0.8
        t2 = client.post(f"/api/studies/{st['id']}/trials", json=body).json()["trial"]
        assert t2["parent_trial_id"] == t1["id"] and t2["seq"] == 2

        # objectives must be optimisable KPIs of the product
        r = client.patch(f"/api/studies/{st['id']}", json={"objectives": ["cells"]})
        assert r.status_code == 422
        r = client.patch(f"/api/studies/{st['id']}", json={"objectives": ["peak_force_kN"],
                                                          "status": "done"})
        assert r.json()["objectives"] == ["peak_force_kN"] and r.json()["status"] == "done"

        # chats can belong to the study
        chat = client.post(f"/api/studies/{st['id']}/chats").json()
        assert chat["study_id"] == st["id"]
        assert [c["id"] for c in client.get(f"/api/studies/{st['id']}/chats").json()] == [chat["id"]]

        # deleting the study keeps runs and chats, unlinked
        assert client.delete(f"/api/studies/{st['id']}").status_code == 204
        assert client.get(f"/api/studies/{st['id']}").status_code == 404
        assert all(r["study_id"] is None and r["trial_id"] is None
                   for r in client.get("/api/runs").json())
        assert client.get(f"/api/chats/{chat['id']}").json()["study_id"] is None


def test_attach_detach_and_errors(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        run = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev",
                                             "label": "hand made"}).json()
        st = _study(client)
        assert client.post(f"/api/studies/{st['id']}/runs",
                           json={"run_ids": [run["id"]]}).json() == {"attached": 1}
        assert client.get(f"/api/runs/{run['id']}").json()["study_id"] == st["id"]
        assert client.patch(f"/api/studies/{st['id']}",
                            json={"baseline_run_id": run["id"]}).status_code == 200
        assert client.delete(f"/api/studies/{st['id']}/runs/{run['id']}").status_code == 204
        after = client.get(f"/api/studies/{st['id']}").json()
        assert after["runs"] == 0 and after["baseline_run_id"] is None

        other = client.post("/api/studies", json={"name": "Aero", "product": "ahmed"}).json()
        assert client.post(f"/api/studies/{other['id']}/runs",
                           json={"run_ids": [run["id"]]}).status_code == 422  # other product
        assert client.post("/api/studies", json={"name": "x", "product": "nope"}).status_code == 422
        assert client.get("/api/studies/missing").status_code == 404
        bad = {"kind": "doe", "cluster": "dev", "spec": {"n": 2, "ranges": {"beads": [0, 1]}}}
        assert client.post(f"/api/studies/{st['id']}/trials", json=bad).status_code == 422
        many = {"kind": "manual", "cluster": "dev", "spec": {"designs": [{}] * 31}}
        r = client.post(f"/api/studies/{st['id']}/trials/preview", json=many)
        assert r.status_code == 422 and "at most 30" in r.json()["detail"]
        refine = {"kind": "refine", "cluster": "dev", "spec": {}}
        assert client.post(f"/api/studies/{st['id']}/trials", json=refine).status_code == 422
        assert client.get(f"/api/studies/{st['id']}").json()["trials"] == []  # nothing half-made
        wait_state(client, run["id"], DONE)


def test_refine_on_a_wide_pareto_front_keeps_the_top_k(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client, objectives=["absorbed_energy_J", "peak_force_kN"])
        body = {"kind": "manual", "cluster": "dev", "spec": {"designs": [
            {"thickness": t} for t in (1.4, 1.6, 1.8, 2.0, 2.2)]}}
        r = client.post(f"/api/studies/{st['id']}/trials", json=body).json()
        for run in r["runs"]:
            wait_state(client, run["id"], DONE)
        # a pure trade-off: more energy always costs more peak force -> every design is Pareto
        db = client.app.state.db
        for run, t in zip(r["runs"], (1.4, 1.6, 1.8, 2.0, 2.2), strict=True):
            db.update(run["id"], kpis={**STOPPED, "absorbed_energy_J": 1000 * t, "peak_force_kN": 100 * t})
        prev = client.post(f"/api/studies/{st['id']}/trials/preview", json={
            "kind": "refine", "parent_trial_id": r["trial"]["id"], "cluster": "dev",
            "spec": {"n": 2, "top_k": 2, "shrink": 0.1}}).json()
        # the two highest-energy designs of the front, not the whole parent range
        assert prev["spec"]["elite_run_ids"] == [r["runs"][4]["id"], r["runs"][3]["id"]]
        assert prev["spec"]["ranges"]["thickness"] == [2.0, 2.2]


def test_rank_runs_keeps_the_baseline_off_the_pareto_front(make_client):
    import asyncio

    from conftest import USER
    from simkivo_api.chat import Toolbox

    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client, objectives=["absorbed_energy_J", "peak_force_kN"])
        body = {"kind": "manual", "cluster": "dev", "include_baseline": True,
                "spec": {"designs": [{"thickness": 1.8}, {"thickness": 2.0}]}}
        runs = client.post(f"/api/studies/{st['id']}/trials", json=body).json()["runs"]
        for run in runs:
            wait_state(client, run["id"], DONE)
        db = client.app.state.db
        # the baseline (runs[0]) would dominate the 2.0 mm design if it were a candidate
        for run, (e, f) in zip(runs, [(1000, 100), (990, 150), (1010, 160)], strict=True):
            db.update(run["id"], kpis={**STOPPED, "absorbed_energy_J": e, "peak_force_kN": f})
        tb = Toolbox(client.app.state.runner, USER)
        out = asyncio.run(tb.rank_runs(study_id=st["id"]))
        assert out["sort_by"] == "absorbed_energy_J" and out["baseline"] == runs[0]["label"]
        assert set(out["pareto_optimal"]) == {runs[1]["label"], runs[2]["label"]}
        assert out["baseline_kpis"] == {"absorbed_energy_J": 1000, "peak_force_kN": 100}
        row = next(r for r in out["ranking"] if r["id"] == runs[2]["id"])
        assert row["vs_baseline"]["peak_force_kN"] == {"pct": 60.0, "verdict": "worse"}
        assert row["vs_baseline"]["absorbed_energy_J"]["verdict"] == "better"
        assert row["mass_kg"] > 0


def test_a_trial_goes_as_one_job_array(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client)
        body = {"kind": "doe", "spec": {"n": 3, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2},
                "cluster": "dev", "ntasks": 2}
        runs = client.post(f"/api/studies/{st['id']}/trials", json=body).json()["runs"]
        done = [wait_state(client, r["id"], {"COMPLETED", "FAILED", "ERROR"}) for r in runs]
        assert [r["state"] for r in done] == ["COMPLETED"] * 3
        assert len(fake.submitted) == 1  # one job for the trial
        spec, cases = fake.submitted[0]
        assert spec.array_size == 3 and cases == ["d0", "d1", "d2"]
        assert spec.resources.ntasks_per_node == 2 and len(spec.commands) == 1
        assert sorted(r["job_id"] for r in done) == ["77_0", "77_1", "77_2"]
        assert sorted(r["workdir"] for r in done) == ["/w/trial/d0", "/w/trial/d1", "/w/trial/d2"]

        fake.submitted.clear()  # one job per run when asked, and for a single design
        runs = client.post(f"/api/studies/{st['id']}/trials", json={**body, "array": False}).json()["runs"]
        for r in runs:
            wait_state(client, r["id"], {"COMPLETED", "FAILED", "ERROR"})
        assert len(fake.submitted) == 3 and all(s.array_size is None for s, _ in fake.submitted)


def test_a_design_that_does_not_build_leaves_the_others_in_the_array(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        runner = client.app.state.runner
        real = runner._build
        calls = []

        async def build(args):
            calls.append(args)
            if len(calls) == 2:
                raise RuntimeError("gmsh failed")
            return await real(args)
        runner._build = build
        st = _study(client)
        body = {"kind": "doe", "spec": {"n": 3, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2},
                "cluster": "dev"}
        runs = client.post(f"/api/studies/{st['id']}/trials", json=body).json()["runs"]
        states = sorted(wait_state(client, r["id"], {"COMPLETED", "FAILED", "ERROR"})["state"] for r in runs)
        assert states == ["COMPLETED", "COMPLETED", "ERROR"]
        spec, cases = fake.submitted[0]
        assert spec.array_size == 2 and cases == ["d0", "d1"]


def test_a_run_cancelled_before_the_array_is_submitted_stays_out(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client)
        body = {"kind": "doe", "spec": {"n": 3, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2},
                "cluster": "dev"}
        runs = client.post(f"/api/studies/{st['id']}/trials", json=body).json()["runs"]
        r = client.post(f"/api/runs/{runs[0]['id']}/cancel")  # still building
        assert r.status_code == 200 and r.json()["state"] == "CANCELLED"
        states = [wait_state(client, x["id"], {"COMPLETED", "FAILED", "ERROR", "CANCELLED"})["state"]
                  for x in runs]
        assert states == ["CANCELLED", "COMPLETED", "COMPLETED"]
        assert fake.submitted[0][0].array_size == 2


def test_suggested_trial_from_a_model_of_the_completed_runs(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client, objectives=["absorbed_energy_J", "peak_force_kN"])
        sid = st["id"]
        suggest = {"kind": "suggest", "spec": {"q": 3, "seed": 4}, "cluster": "dev"}
        r = client.post(f"/api/studies/{sid}/trials/preview", json=suggest)
        assert r.status_code == 422 and "run a DOE first" in r.json()["detail"]
        doe = {"kind": "doe", "spec": {"n": 6, "ranges": {"thickness": [1.4, 2.2]}, "seed": 2},
               "cluster": "dev"}
        for run in client.post(f"/api/studies/{sid}/trials", json=doe).json()["runs"]:
            wait_state(client, run["id"], {"COMPLETED", "FAILED", "ERROR"})
        prev = client.post(f"/api/studies/{sid}/trials/preview", json=suggest)
        assert prev.status_code == 200, prev.text
        p = prev.json()
        assert len(p["designs"]) == 3 and all(1.4 <= d["thickness"] <= 2.2 for d in p["designs"])
        spec = p["spec"]
        assert spec["ranges"] == {"thickness": [1.4, 2.2]} and spec["training_runs"] == 6
        assert set(spec["predictions"][0]) == {"absorbed_energy_J", "peak_force_kN", "ei"}
        mean, sd = spec["predictions"][0]["absorbed_energy_J"]
        assert mean > 1000 and sd >= 0  # in the KPI's own units and sign
        # the same data and seed give the same designs; submitting makes the trial
        assert client.post(f"/api/studies/{sid}/trials/preview", json=suggest).json()["designs"] == p["designs"]
        t = client.post(f"/api/studies/{sid}/trials", json=suggest).json()
        assert t["trial"]["kind"] == "suggest" and len(t["runs"]) == 3


def test_constraints_on_results_decide_best_front_refine_and_suggest(make_client):
    import asyncio

    from conftest import USER
    from simkivo_api.chat import Toolbox

    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        bad = client.post("/api/studies", json={"name": "x", "product": "crashbox",
                                                "constraints": [{"kpi": "nope", "op": "<=", "value": 1}]})
        assert bad.status_code == 422 and "not a KPI of crashbox" in bad.json()["detail"]
        bad = client.post("/api/studies", json={"name": "x", "product": "crashbox",
                                                "constraints": [{"kpi": "peak_force_kN", "op": "<", "value": 1}]})
        assert bad.status_code == 422
        cons = [{"kpi": "peak_force_kN", "op": "<=", "value": 200}]
        st = _study(client, constraints=cons, objectives=["absorbed_energy_J", "peak_force_kN"])
        sid = st["id"]
        assert st["constraints"] == [{"kpi": "peak_force_kN", "op": "<=", "value": 200.0}]
        ts = (1.4, 1.6, 1.8, 2.0, 2.2, 2.4)
        body = {"kind": "manual", "cluster": "dev", "spec": {"designs": [{"thickness": t} for t in ts]}}
        r = client.post(f"/api/studies/{sid}/trials", json=body).json()
        for run in r["runs"]:
            wait_state(client, run["id"], DONE)
        db = client.app.state.db
        # more energy always costs more peak force. 15 % either side of the limit nothing is decided:
        # up to 170 kN designs meet it, above 230 kN they break it
        for run, t in zip(r["runs"], ts, strict=True):
            db.update(run["id"], kpis={**STOPPED, "absorbed_energy_J": 1000 * t, "peak_force_kN": 100 * t})
        d = client.get(f"/api/studies/{sid}").json()
        assert (d["feasible"], d["undecided"], d["completed"]) == (2, 3, 6)
        assert d["best"]["run_id"] == r["runs"][1]["id"]  # 1.6 mm: most energy for certain within 200 kN
        prev = client.post(f"/api/studies/{sid}/trials/preview", json={
            "kind": "refine", "parent_trial_id": r["trial"]["id"], "cluster": "dev",
            "spec": {"n": 2, "top_k": 2, "shrink": 0.1}}).json()
        assert prev["spec"]["elite_run_ids"] == [r["runs"][1]["id"], r["runs"][0]["id"]]

        tb = Toolbox(client.app.state.runner, USER)
        out = asyncio.run(tb.rank_runs(study_id=sid))
        assert (out["feasible_runs"], out["undecided_runs"]) == (2, 3) and out["constraints"] == d["constraints"]
        labels = [row["label"] for row in out["ranking"]]
        assert labels == [r["runs"][i]["label"] for i in (1, 0, 4, 3, 2, 5)]  # feasible, undecided, broken
        assert [x["rank"] for x in out["ranking"]] == [1, 2, None, None, None, None]
        assert [x["feasible"] for x in out["ranking"]] == [True, True, None, None, None, False]
        assert set(out["pareto_optimal"]) == {r["runs"][i]["label"] for i in range(2)}
        assert set(out["pareto_exploratory"]) == {r["runs"][i]["label"] for i in range(4)}
        last = out["ranking"][-1]
        assert last["feasible"] is False
        (v,) = last["violations"]
        assert v["kpi"] == "peak_force_kN" and v["op"] == "<=" and v["value"] == 200.0
        assert abs(v["actual"] - 240.0) < 1e-9
        # given constraints override the study's for one ranking
        out = asyncio.run(tb.rank_runs(study_id=sid, constraints=[]))
        assert "feasible_runs" not in out and len(out["pareto_optimal"]) == 6 and "pareto_exploratory" not in out

        # a tighter limit through the chat tool: the same runs, a new best
        out = asyncio.run(tb.set_study_constraints([{"kpi": "peak_force_kN", "op": "<=", "value": 185}],
                                                   study_id=sid))
        assert out["runs_feasible"] == 1 and out["best"]["run_id"] == r["runs"][0]["id"]
        got = asyncio.run(tb.get_study(sid))
        assert got["constraints"][0]["value"] == 185.0 and (got["runs_feasible"], got["runs_undecided"]) == (1, 3)

        # suggest models the constraint and says how likely each design meets it
        p = client.post(f"/api/studies/{sid}/trials/preview",
                        json={"kind": "suggest", "spec": {"q": 2, "seed": 1}, "cluster": "dev"}).json()
        assert all(0 <= x["feasible_p"] <= 1 for x in p["spec"]["predictions"])
        assert p["spec"]["feasible_runs"] == 1
        assert all(x["thickness"] < 1.6 for x in p["designs"])  # not into the region that breaks it

        # PATCH replaces and removes them
        d = client.patch(f"/api/studies/{sid}", json={"constraints": []}).json()
        assert d["constraints"] == [] and d["feasible"] is None
        assert d["best"]["run_id"] == r["runs"][5]["id"]


@pytest.mark.parametrize("objectives", [None, ["absorbed_energy_J", "peak_force_kN"]])
def test_only_finished_crashes_are_ranked_and_learnt_from(make_client, objectives):
    import asyncio

    from conftest import USER
    from simkivo_api.chat import Toolbox

    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        st = _study(client, objectives=objectives)
        ts = (1.4, 1.6, 1.8, 2.0, 2.2)
        r = client.post(f"/api/studies/{st['id']}/trials", json={
            "kind": "manual", "cluster": "dev", "spec": {"designs": [{"thickness": t} for t in ts]}}).json()
        for run in r["runs"]:
            wait_state(client, run["id"], DONE)
        good = {"absorbed_energy_J": 2460.0, "max_crush_mm": 50.0, "peak_force_kN": 100.0, **STOPPED}
        # better on every KPI, but: stopped early, failed, not a number, unknown
        bad = {"absorbed_energy_J": 2500.0, "max_crush_mm": 0.2, "peak_force_kN": 1.0}
        db = client.app.state.db
        ids = [x["id"] for x in r["runs"]]
        db.update(ids[0], kpis=good)
        db.update(ids[1], kpis={**bad, "crush_complete": 0})
        db.update(ids[2], kpis={**bad, **STOPPED}, state="FAILED")
        db.update(ids[3], kpis={**bad, "crush_complete": None})
        db.update(ids[4], kpis=bad)
        d = client.get(f"/api/studies/{st['id']}").json()
        assert d["best"]["run_id"] == d["trials"][0]["best"]["run_id"] == ids[0]
        assert (d["completed"], d["not_comparable"], d["failed"]) == (4, 3, 1)
        out = asyncio.run(Toolbox(client.app.state.runner, USER).rank_runs(study_id=st["id"]))
        assert [x["id"] for x in out["ranking"]] == [ids[0]]
        assert out["pareto_optimal"] == [r["runs"][0]["label"]]
        assert {x["id"] for x in out["not_ranked"]} == set(ids[1:])
        early = next(x for x in out["not_ranked"] if x["id"] == ids[1])
        assert early["violations"][0]["kpi"] == "crush_complete"
        prev = client.post(f"/api/studies/{st['id']}/trials/preview", json={
            "kind": "refine", "parent_trial_id": r["trial"]["id"], "cluster": "dev", "spec": {"n": 2}}).json()
        assert prev["spec"]["elite_run_ids"] == [ids[0]]
        sug = client.post(f"/api/studies/{st['id']}/trials/preview",
                          json={"kind": "suggest", "cluster": "dev", "spec": {"q": 1}})
        assert sug.status_code == 422 and "1 completed runs" in sug.json()["detail"]


def test_a_new_product_default_leaves_studies_as_they_are(make_client, monkeypatch):
    from simkivo_api.products import PRODUCTS

    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        url = f"/api/studies/{_study(client)['id']}"
        monkeypatch.setattr(PRODUCTS["crashbox"], "objectives", ["mean_force_kN"])
        st = client.get(url).json()
        assert st["objectives"] == ["max_crush_mm", "peak_force_kN"] and st["objectives_set"] is False
        st = client.patch(url, json={"objectives": ["peak_force_kN"]}).json()
        assert st["objectives"] == ["peak_force_kN"] and st["objectives_set"] is True
        client.patch(url, json={"objectives": []})  # back to the defaults, the current ones
        st = client.get(url).json()
        assert st["objectives"] == ["mean_force_kN"] and st["objectives_set"] is False


@pytest.mark.parametrize(("kpi", "op", "limit", "good", "bad"), [
    ("energy_absorption_ratio", ">=", 0.9, 0.984, 0.0), ("residual_energy_ratio", "<=", 0.05, 0.016, 1.0)])
def test_a_strong_rebound_breaks_a_constraint_on_the_energies(make_client, kpi, op, limit, good, bad):
    import asyncio

    from conftest import USER
    from simkivo_api.chat import Toolbox

    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        cons = [{"kpi": kpi, "op": op, "value": limit}]
        st = _study(client, constraints=cons)
        r = client.post(f"/api/studies/{st['id']}/trials", json={"kind": "manual", "cluster": "dev", "spec": {
            "designs": [{"thickness": t} for t in (1.6, 1.8, 2.0)]}}).json()
        ids = [x["id"] for x in r["runs"]]
        for i in ids:
            got = wait_state(client, i, DONE)["kpis"][kpi]  # from the solver's results
            assert got > limit if op == ">=" else got < limit
        db = client.app.state.db
        absorbs = {"max_crush_mm": 54.2, "peak_force_kN": 150.0, kpi: good, **STOPPED}
        rebounds = {"max_crush_mm": 40.0, "peak_force_kN": 125.0, "final_impactor_velocity_ms": -10.0, "crush_complete": 1, "late_force_ratio": 0.5}
        db.update(ids[0], kpis=absorbs)
        db.update(ids[1], kpis={**rebounds, kpi: bad})
        db.update(ids[2], kpis=rebounds)  # not known: not feasible either
        d = client.get(f"/api/studies/{st['id']}").json()
        assert d["best"]["run_id"] == ids[0] and (d["completed"], d["feasible"]) == (3, 1)
        out = asyncio.run(Toolbox(client.app.state.runner, USER).rank_runs(study_id=st["id"]))
        assert out["pareto_optimal"] == [r["runs"][0]["label"]] and out["ranking"][0]["id"] == ids[0]
        prev = client.post(f"/api/studies/{st['id']}/trials/preview", json={
            "kind": "refine", "parent_trial_id": r["trial"]["id"], "cluster": "dev", "spec": {"n": 2}}).json()
        assert prev["spec"]["elite_run_ids"] == [ids[0]] and prev["spec"]["constraints"] == cons
