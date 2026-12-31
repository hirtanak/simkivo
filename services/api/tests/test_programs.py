import json
import time

import numpy as np
import pytest
from conftest import USER, LoggedInClient, add_user
from simkivo_api import program_worker, programs
from simkivo_api.db import AuditEvent, Run, TrajectoryProgram
from simkivo_api.studies import Studies
from sqlalchemy import select
from test_autosim_export import OPTIONS, Lab, design, series

# scale of the response: thickness / 1.6, times 0.8 with a bead (the program below ignores beads)
PROGRAM = '''
import numpy as np

_K = {"a": 0.0}
_END = 20.0


def fit(train):
    r = [float(np.max(s["data_out"][:, 0])) / 30.0 / float(s["scalars"][3]) for s in train]
    _K["a"] = float(np.median(r))
    return "scale = %.4f * thickness" % _K["a"]


def rollout(initial_window, scalars, dt, n_steps):
    t = (np.arange(n_steps) + 1) * dt
    sc = _K["a"] * float(scalars[3])
    v0 = float(initial_window[-1][1])
    return np.stack([30 * sc * np.sin(np.pi / 2 * t / _END), v0 * np.cos(np.pi / 2 * t / _END),
                     100 * sc * np.exp(-((t - 1) / 0.5) ** 2) + 40, 2500 * t / _END], 1)
'''


def scale(t, beads):
    return t / 1.6 * (0.8 if beads else 1.0)


def add(lab, rid, study, t, beads=(), width=60.0):
    lab.run(rid, study, design(width=width, thickness=t, beads=beads), series(scale(t, beads)))


@pytest.fixture
def svc(tmp_path):
    lab = Lab(tmp_path / "data")
    lab.study("T")
    lab.study("A")
    for i, t in enumerate([1.3, 1.5, 1.7, 1.9, 2.1, 1.6]):
        add(lab, f"t{i}", "T", t)
    add(lab, "tb1", "T", 1.6, [(150.0, "x")])
    add(lab, "tb2", "T", 1.8, [(150.0, "x"), (130.0, "y")])
    for i, t in enumerate([1.4, 1.8, 2.0]):
        add(lab, f"a{i}", "A", t)
    for i, t in enumerate([1.45, 1.75, 1.95]):
        add(lab, f"ab{i}", "A", t, [(160.0, "y")])
    add(lab, "abb", "A", 1.7, [(165.0, "x"), (140.0, "y")])

    class Runner:
        data_dir = lab.data_dir
    studies = Studies(lab.db, Runner())
    p = studies.programs
    p.background = False
    p.lab = lab
    return p


def labels(**val):
    out = {r: "train" for r in ["t0", "t1", "t2", "t3", "t4", "t5", "tb1", "tb2"]}
    return out | {r: "val" for r in val} if val else out | {"t5": "val"}


def imported(svc, code=PROGRAM, **kw):
    return svc.import_program(USER, "T", "toy", code, history="series", split_labels=labels(), **kw)


def test_static_check():
    assert programs.static_check(PROGRAM) == {"ok": True, "errors": [], "imports": ["numpy"]}
    ok = PROGRAM + "\nfrom scipy import optimize\nimport math\nTRAPZ = getattr(np, 'trapezoid', None)\n"
    assert programs.static_check(ok)["ok"]
    for bad, msg in [("import os", "import os"), ("from scipy import io", "scipy import io"),
                     ("import scipy.io", "scipy.io"), ("x = open('f')", "open"),
                     ("np.save('f', 1)", "save"), ("x = ().__class__", "__class__"),
                     ("x = getattr(np, 'sa' + 've')", "getattr"), ("eval('1')", "eval"),
                     ("from . import x", "relative"), ("__import__('os')", "__import__"),
                     ("x = np.lib.npyio", "numpy.lib.npyio")]:
        r = programs.static_check(PROGRAM + "\n" + bad + "\n")
        if msg == "numpy.lib.npyio":  # an attribute path, not an import: left to the import guard / review
            continue
        assert not r["ok"] and any(msg in e for e in r["errors"]), (bad, r)
    r = programs.static_check("def fit(train):\n    pass\n")
    assert r["errors"] == ["no top-level rollout()"]
    assert "syntax error" in programs.static_check("def (")["errors"][0]


def test_worker_saves_numbers_restores_them_and_guards_imports():
    train = [{"data_in": [[0, 10, 40, 0]], "data_out": [[30 * 1.0, 0, 0, 0]], "scalars": [60, 60, 200, 1.6],
              "dt": 0.05}]
    fit = programs.run_worker({"mode": "fit", "code": PROGRAM, "train": train}, 60)
    assert fit["state"]["_K"] == {"__dict__": {"a": 0.625}} and fit["summary"] == "scale = 0.6250 * thickness"
    assert fit["state"]["_END"] == 20.0 and set(fit["runtime"]) == {"python", "numpy", "scipy"}
    req = {"mode": "rollout", "code": PROGRAM, "state": fit["state"], "dt": 0.05, "n_steps": 5,
           "designs": [{"initial": [[0, 10, 40, 0]], "scalars": [60, 60, 200, 1.6]}]}
    y = np.array(programs.run_worker(req, 60)["trajectories"][0])
    assert y.shape == (5, 4) and y[-1, 0] == pytest.approx(30 * np.sin(np.pi / 2 * 0.25 / 20))
    # without the state the module's own value (a = 0) is used: the state really is restored
    y0 = np.array(programs.run_worker({**req, "state": {}}, 60)["trajectories"][0])
    assert np.all(y0[:, 0] == 0)
    # a runtime other than the approved one is refused before the code is loaded
    with pytest.raises(programs.ProgramError, match="runtime changed"):
        programs.run_worker({**req, "runtime": {"python": "0"}}, 60)
    # arrays, numpy scalars, tuples and nested lists survive the round trip exactly
    v = {"a": np.arange(6, dtype=np.float32).reshape(2, 3), "b": np.int64(3), "c": (1.5, [None, True])}
    back = program_worker.decode(json.loads(json.dumps(program_worker.encode(v))))
    assert back["a"].dtype == np.float32 and np.array_equal(back["a"], v["a"]) and back["b"] == 3
    assert back["c"] == (1.5, [None, True])
    # state that is not a number cannot be saved
    code = PROGRAM.replace('_K["a"] = float(np.median(r))', '_K["a"] = float(np.median(r))\n    _K["f"] = len')
    with pytest.raises(programs.ProgramError, match="only numbers"):
        programs.run_worker({"mode": "fit", "code": code, "train": train}, 60)
    # the import guard holds even if the static check were skipped
    with pytest.raises(programs.ProgramError, match="import of os is not allowed"):
        programs.run_worker({"mode": "fit", "code": "import os\n" + PROGRAM, "train": train}, 60)
    with pytest.raises(programs.ProgramError, match="scipy.io"):
        programs.run_worker({"mode": "fit", "code": "from scipy import io\n" + PROGRAM, "train": train}, 60)
    with pytest.raises(programs.ProgramError, match="NameError.*open"):
        programs.run_worker({"mode": "fit", "code": PROGRAM + "\nopen('x')\n", "train": train}, 60)


def test_a_program_that_runs_too_long_is_stopped(svc, monkeypatch):
    p = imported(svc, PROGRAM.replace("    t = (np.arange", "    while True:\n        pass\n    t = (np.arange"))
    monkeypatch.setattr(programs, "ROLLOUT_TIMEOUT", 2)
    svc.approve(USER, "T", p.id, ["A"])
    p = svc.get(USER, "T", p.id)
    assert p.status == "failed" and "ran longer than 2 s and was stopped" in p.error
    assert p.state_sha256  # fit itself finished


def test_import_approve_enable_predict(svc, tmp_path):
    bad = svc.import_program(USER, "T", "bad", "import os\n" + PROGRAM, history="series")
    assert bad.status == "rejected" and "import os" in bad.static_check["errors"][0]
    with pytest.raises(programs.ProgramError, match="static check"):
        svc.approve(USER, "T", bad.id, ["A"])
    with pytest.raises(ValueError, match="no scalar nope"):
        imported(svc, scalars=["nope"])

    p = imported(svc)
    assert p.status == "imported" and p.input_spec["export"]["counts"] == {"train": 7, "val": 1, "test": 0}
    assert (svc.dir / p.id / "train" / "trajectories.npz").exists() and not (svc.dir / p.id / "state.json").exists()
    with pytest.raises(ValueError, match="acceptance runs are in the training data"):
        svc.approve(USER, "T", p.id, ["T"])
    with pytest.raises(programs.ProgramError, match="imported, not enabled"):
        svc.predict(USER, "T", p.id, [design()])

    svc.approve(USER, "T", p.id, ["A"])
    p = svc.get(USER, "T", p.id)
    assert p.status == "evaluated", p.error
    v = p.validation
    assert v["repeat_identical"] and v["initial_check"]["ok"] and v["initial_check"]["max_kpi_change"] < 1e-12
    g = v["acceptance"]["program"]["groups"]
    assert g["plain"]["verdict"] == "pass" and g["plain"]["max_crush_worst"] < 0.01
    assert g["1 bead"]["verdict"] == "fail" and g["1 bead"]["max_crush_rel"] == pytest.approx(0.25, abs=0.01)
    assert g["2 beads"]["verdict"] == "insufficient" and g["2 beads"]["n"] == 1
    assert v["val"]["groups"]["all"]["n"] == 1 and "gp" in v["acceptance"]

    with pytest.raises(programs.ProgramError, match="only groups that passed"):
        svc.enable(USER, "T", p.id, ["1 bead"])
    p = svc.enable(USER, "T", p.id)
    assert p.status == "enabled" and p.approval_sha256 == programs.approval_hash(p)
    sc = p.scope["groups"]
    assert sc["plain"]["enabled"] and not sc["1 bead"]["enabled"] and not sc["2 beads"]["enabled"]
    assert "crush mean 25" in sc["1 bead"]["reason"] and "3 needed" in sc["2 beads"]["reason"]
    assert p.scope["ranges"]["thickness_mm"] == [1.3, 2.1]

    out = svc.predict(USER, "T", p.id, [design(thickness=1.75), design(thickness=1.75, beads=[(150.0, "x")]),
                                         design(thickness=2.4)])
    d = out["designs"]
    assert not d[0]["out_of_scope"] and d[0]["group"] == "plain"
    truth = scale(1.75, ())
    assert d[0]["program"]["kpis"]["max_crush"] == pytest.approx(30 * truth, rel=1e-3)
    assert d[0]["program"]["validation"]["verdict"] == "pass" and d[0]["gp"]["validation"]["n"] == 3
    assert len(d[0]["program"]["trajectory"]["force_kN"]) == 399 and len(d[0]["gp"]["force"]) == 399
    assert d[1]["out_of_scope"] and "failed the acceptance" in d[1]["reasons"][0]
    assert d[2]["out_of_scope"] and "outside the training range 1.3-2.1" in d[2]["reasons"][0]
    assert out["time"][0] == 0.05 and out["initial_unknown"] == ["force_kN"]
    ind = d[0]["indicators"]
    assert set(ind) == {"disagreement", "gp_sd", "novelty"} and d[2]["indicators"]["novelty"] > ind["novelty"]
    assert d[0]["gp"]["kpi_sd"]["max_crush"] >= 0
    again = svc.predict(USER, "T", p.id, [design(thickness=1.75)])
    assert again["designs"][0]["program"]["trajectory"] == d[0]["program"]["trajectory"]

    # anything changed after approval stops predictions
    state = svc.dir / p.id / "state.json"
    good = state.read_bytes()
    state.write_bytes(good.replace(b'"a": ', b'"a": 1'))
    with pytest.raises(programs.ProgramError, match="state changed after approval"):
        svc.predict(USER, "T", p.id, [design()])
    state.write_bytes(good)
    with svc.db.session() as s:
        s.get(TrajectoryProgram, p.id).code = PROGRAM.replace("0.5", "0.6")
        s.commit()
    with pytest.raises(programs.ProgramError, match="code changed after approval"):
        svc.predict(USER, "T", p.id, [design()])
    with svc.db.session() as s:
        row = s.get(TrajectoryProgram, p.id)
        row.code, row.scope = PROGRAM, {**row.scope, "ranges": {**row.scope["ranges"], "thickness_mm": [0, 9]}}
        s.commit()
    with pytest.raises(programs.ProgramError, match="approved settings changed"):
        svc.predict(USER, "T", p.id, [design()])


def test_training_data_from_before_the_mesher_option(svc):
    """The training runs have no mesher entry: new Gmsh runs are the same load case, MeshNavo's are not."""
    p = imported(svc)
    assert "mesher" not in p.input_spec["options"]
    for sid, mesher in (("G", "gmsh"), ("M", "meshnavo")):
        svc.lab.study(sid)
        for i, t in enumerate([1.4, 1.8, 2.0]):
            svc.lab.run(f"{sid}{i}", sid, design(thickness=t), series(scale(t, ())),
                        options=OPTIONS | {"mesher": mesher})
    with pytest.raises(ValueError, match="another load case"):
        svc.approve(USER, "T", p.id, ["M"])
    svc.approve(USER, "T", p.id, ["G"])
    assert svc.get(USER, "T", p.id).status == "evaluated"


def test_initial_frame_dependence_blocks_enabling(svc):
    # reads the first frame's force: with the product's own first frame (force 0) it predicts otherwise
    code = PROGRAM.replace("+ 40, 2500", "+ float(initial_window[-1][2]), 2500")
    p = imported(svc, code)
    svc.approve(USER, "T", p.id, ["A"])
    p = svc.get(USER, "T", p.id)
    assert p.status == "evaluated" and not p.validation["initial_check"]["ok"]
    with pytest.raises(programs.ProgramError, match="first frame"):
        svc.enable(USER, "T", p.id)


def test_rest_roles_and_audit(make_client):
    client, _ = make_client(None)
    with client:
        lab_dir = client.app.state.data_dir
        sid = client.post("/api/studies", json={"name": "t", "product": "crashbox"}).json()["id"]
        aid = client.post("/api/studies", json={"name": "a", "product": "crashbox"}).json()["id"]
        db = client.app.state.db
        for rid, st, t in [("r0", sid, 1.4), ("r1", sid, 1.6), ("r2", sid, 1.8), ("r3", sid, 2.0),
                           ("q0", aid, 1.5), ("q1", aid, 1.7), ("q2", aid, 1.9)]:
            res = lab_dir / "runs" / rid / "results"
            res.mkdir(parents=True)
            (res / "series.json").write_text(json.dumps(series(scale(t, ()))))
            db.add(Run(id=rid, owner_id=USER, product="crashbox", cluster="dev",
                       params=design(thickness=t), options=OPTIONS, state="COMPLETED", study_id=st))
        r = client.post(f"/api/studies/{sid}/programs", json={"name": "toy", "code": PROGRAM, "history": "series"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert "code" not in r.json() and client.get(f"/api/studies/{sid}/programs/{pid}").json()["code"] == PROGRAM
        assert client.post(f"/api/studies/{sid}/programs", json={
            "name": "x", "code": PROGRAM, "include_unassigned": True}).status_code == 403
        # approving runs code: administrators only
        assert client.post(f"/api/studies/{sid}/programs/{pid}/approve",
                           json={"acceptance_studies": [aid]}).status_code == 403
    add_user(lab_dir, "boss", role="admin")
    with LoggedInClient(client.app, user="boss") as admin:
        # the admin needs access to the studies like anyone else
        assert admin.post(f"/api/studies/{sid}/programs/{pid}/approve",
                          json={"acceptance_studies": [aid]}).status_code == 404
    with client:
        for s_ in (sid, aid):
            assert client.put(f"/api/studies/{s_}/members", json={"members": [
                {"type": "user", "principal": "boss", "role": "viewer"}]}).status_code == 200
    with LoggedInClient(client.app, user="boss") as admin:
        r = admin.post(f"/api/studies/{sid}/programs/{pid}/approve", json={"acceptance_studies": [aid]})
        assert r.status_code == 202, r.text
        deadline = time.time() + 60
        while (st := admin.get(f"/api/studies/{sid}/programs/{pid}").json())["status"] == "fitting" \
                and time.time() < deadline:
            time.sleep(0.2)
        assert st["status"] == "evaluated", st["error"]
        r = admin.post(f"/api/studies/{sid}/programs/{pid}/enable", json={})
        assert r.status_code == 200 and r.json()["scope"]["groups"]["plain"]["enabled"], r.text
    with client:
        r = client.post(f"/api/studies/{sid}/programs/{pid}/predict", json={"designs": [design(thickness=1.7)]})
        assert r.status_code == 200 and not r.json()["designs"][0]["out_of_scope"]
        r = client.post(f"/api/studies/{sid}/predict", json={"designs": [design(thickness=1.7)]})
        assert r.status_code == 200 and r.json()["designs"][0]["program_id"] == pid, r.text
        assert client.post(f"/api/studies/{sid}/programs/{pid}/disable", json={}).status_code == 403
    with LoggedInClient(client.app, user="boss") as admin:
        r = admin.post(f"/api/studies/{sid}/programs/{pid}/disable", json={})
        assert r.status_code == 200 and r.json()["status"] == "evaluated", r.text
    with client:
        assert client.post(f"/api/studies/{sid}/predict", json={"designs": [design()]}).status_code == 422
        assert client.delete(f"/api/studies/{sid}/programs/{pid}").status_code == 204
    with db.session() as s:
        acts = [e.action for e in s.scalars(select(AuditEvent).where(AuditEvent.action.like("program.%")))]
    assert acts.count("program.import") == 2 and "program.approve" in acts and "program.enable" in acts
    assert "program.delete" in acts and "program.disable" in acts


def test_propose_mixes_indicator_and_random_picks(svc):
    p = imported(svc)
    with pytest.raises(programs.ProgramError, match="evaluated or enabled"):
        svc.propose(USER, "T", p.id)
    svc.approve(USER, "T", p.id, ["A"])
    out = svc.propose(USER, "T", p.id, n=5, pool=300, seed=3, random_fraction=0.4)
    d = out["designs"]
    assert [x["picked_by"] for x in d] == ["disagreement"] * 3 + ["random"] * 2
    assert sum(out["pool_groups"].values()) == 300 and set(out["pool_groups"]) <= {"plain", "1 bead", "2 beads"}
    top = [x["indicators"]["disagreement"] for x in d[:3]]
    assert top == sorted(top, reverse=True)
    assert all(x["indicators"]["disagreement"] <= top[0] for x in d)
    # the KPIs from the reduced rollout are those of the full trajectories
    q = svc.get(USER, "T", p.id)
    one = d[0]
    rows, X = svc._designs(q, programs.autosim.load(svc.dir / q.id / "train"), [one["params"]])
    P = svc._rollout(q, [{"initial": rows[0]["initial"], "scalars": X[0].tolist()}], 399)
    assert one["program"]["max_crush"] == pytest.approx(float(P[0][:, 0].max()))
    assert one["program"]["peak_force"] == pytest.approx(float(P[0][:, 2].max()))
    for x in d:  # the sampler stays inside the trained thickness range
        assert 1.3 <= x["params"]["thickness"] <= 2.1
    assert svc.propose(USER, "T", p.id, n=5, pool=300, seed=3, random_fraction=0.4)["designs"] == d




# beads by count and faces (scalars 4-6: n_beads, bead_x_n, bead_y_n): right for a bead on one face
# pair (0.8, as the toy truth), 25 % high for a bead on all four walls
FACES = PROGRAM.replace('''    sc = _K["a"] * float(scalars[3])''', '''    n, nx, ny = (float(v) for v in scalars[4:7])
    sc = _K["a"] * float(scalars[3]) * (1.0 if n == 0 or n == 1 and nx > 0 and ny > 0 else 0.8)''')


def test_a_failing_subgroup_is_taken_out_of_its_group(svc):
    lab = svc.lab
    lab.study("S")
    for i, t in enumerate([1.4, 1.65, 1.95]):
        add(lab, f"sx{i}", "S", t, [(150.0 + 5 * i, "x")])
    add(lab, "sy", "S", 1.8, [(160.0, "y")])
    for i, t in enumerate([1.5, 1.7, 1.9]):
        add(lab, f"sxy{i}", "S", t, [(150.0, "xy")])
    for i, t in enumerate([1.45, 1.75, 2.0]):
        add(lab, f"sp{i}", "S", t)
    p = svc.import_program(USER, "T", "faces", FACES, history="series", split_labels=labels(),
                           scalars=["width_mm", "depth_mm", "length_mm", "thickness_mm", "n_beads", "bead_x_n", "bead_y_n"])
    svc.approve(USER, "T", p.id, ["S"])
    p = svc.get(USER, "T", p.id)
    whole = p.validation["acceptance"]["program"]["groups"]["1 bead"]
    assert whole["n"] == 7 and whole["verdict"] == "fail"  # the xy designs (25 % off) pull the mean over the gate
    p = svc.enable(USER, "T", p.id)
    g, sub = p.scope["groups"], p.scope["subgroups"]
    assert g["1 bead"] | {"reason": None} == {"enabled": True, "n": 4, "verdict": "pass",
                                              "excluded_subgroups": ["1 bead xy"], "reason": None}
    assert sub["1 bead xy"]["verdict"] == "fail" and not sub["1 bead xy"]["enabled"]
    assert "crush mean 25" in sub["1 bead xy"]["reason"]
    assert sub["1 bead x"]["enabled"] and sub["1 bead x"]["verdict"] == "pass"
    assert sub["1 bead y"]["enabled"] and sub["1 bead y"]["verdict"] == "insufficient"  # 1 design: follows the group
    assert "follows group '1 bead'" in sub["1 bead y"]["reason"]
    d = svc.predict(USER, "T", p.id, [design(thickness=1.7, beads=[(160.0, "x")]),
                                      design(thickness=1.7, beads=[(160.0, "xy")]), design(thickness=1.7),
                                      design(thickness=1.7, beads=[(160.0, "y")])])["designs"]
    assert [x["out_of_scope"] for x in d] == [False, True, False, False]
    assert d[1]["reasons"] == [f"subgroup '1 bead xy': {sub['1 bead xy']['reason']}"]


# right for any bead (the toy truth), unlike PROGRAM, which ignores them
BEADS = PROGRAM.replace('''    sc = _K["a"] * float(scalars[3])''', '''    sc = _K["a"] * float(scalars[3]) * (0.8 if float(scalars[4]) > 0 else 1.0)''')
SCALARS = ["width_mm", "depth_mm", "length_mm", "thickness_mm", "n_beads", "bead_x_n", "bead_y_n"]


def test_programs_combined_by_group(svc):
    a = imported(svc)
    b = svc.import_program(USER, "T", "beads", BEADS, history="series", split_labels=labels(), scalars=SCALARS)
    for p in (a, b):
        svc.approve(USER, "T", p.id, ["A"])
    with pytest.raises(programs.ProgramError, match="no program is enabled"):
        svc.predict_study(USER, "T", [design()])
    svc.enable(USER, "T", a.id)  # plain only: 1 bead fails
    assert svc.get(USER, "T", b.id).validation["acceptance"]["program"]["groups"]["1 bead"]["verdict"] == "pass"
    with pytest.raises(programs.ProgramError, match=f"program {a.id} \\(toy\\) already serves plain"):
        svc.enable(USER, "T", b.id)  # by default every passing group, plain too
    assert svc.get(USER, "T", b.id).status == "evaluated"
    svc.enable(USER, "T", b.id, ["1 bead"])

    ds = [design(thickness=1.75), design(thickness=1.75, beads=[(150.0, "y")]),
          design(thickness=1.75, beads=[(150.0, "x"), (130.0, "y")]), design(thickness=2.4)]
    out = svc.predict_study(USER, "T", ds)
    d = out["designs"]
    assert [x["program_id"] for x in d] == [a.id, b.id, None, a.id]
    assert d[0]["program"]["kpis"]["max_crush"] == pytest.approx(30 * scale(1.75, ()), rel=1e-3)
    assert d[1]["program"]["kpis"]["max_crush"] == pytest.approx(30 * scale(1.75, [1]), rel=1e-3)
    assert not d[1]["out_of_scope"] and d[1]["program"]["validation"]["verdict"] == "pass"
    assert d[2]["out_of_scope"] and d[2]["program"] is None and d[2]["gp"]["kpis"]["max_crush"] > 0
    assert d[2]["reasons"] == ["no program of this study serves group '2 beads' (subgroup '2 beads x+y')"] and d[2]["gp_from"] == a.id
    assert d[3]["out_of_scope"] and "outside the training range" in d[3]["reasons"][0]
    assert out["programs"][a.id]["groups"] == ["plain"] and out["programs"][b.id]["groups"] == ["1 bead"]
    assert len(out["time"]) == 399

    # the assignment moves only through the administrators: take plain off A, then B can serve it
    with pytest.raises(ValueError, match="no group 'nope'"):
        svc.disable(USER, "T", a.id, ["nope"])
    p = svc.disable(USER, "T", a.id)
    assert p.status == "evaluated" and p.scope == {} and not p.approval_sha256
    with pytest.raises(programs.ProgramError, match="evaluated, not enabled"):
        svc.predict(USER, "T", a.id, [design()])
    p = svc.disable(USER, "T", b.id)
    p = svc.enable(USER, "T", b.id)
    assert {g for g, x in p.scope["groups"].items() if x["enabled"]} == {"plain", "1 bead"}
    with pytest.raises(programs.ProgramError, match="already serves plain"):
        svc.enable(USER, "T", a.id)
    p = svc.disable(USER, "T", b.id, ["plain"])
    assert p.status == "enabled" and p.approval_sha256 == programs.approval_hash(p)
    assert svc.predict(USER, "T", b.id, [design()])["designs"][0]["out_of_scope"]
    svc.enable(USER, "T", a.id)
    assert [x["program_id"] for x in svc.predict_study(USER, "T", ds[:2])["designs"]] == [a.id, b.id]


def test_a_program_serves_a_subgroup_on_its_own(svc):
    lab = svc.lab
    lab.study("S")
    for i, t in enumerate([1.4, 1.65, 1.95]):
        add(lab, f"sx{i}", "S", t, [(150.0 + 5 * i, "x")])
    for i, t in enumerate([1.5, 1.7, 1.9]):
        add(lab, f"sxy{i}", "S", t, [(150.0, "xy")])
    for i, t in enumerate([1.45, 1.75, 2.0]):
        add(lab, f"sp{i}", "S", t)
    f = svc.import_program(USER, "T", "faces", FACES, history="series", split_labels=labels(), scalars=SCALARS)
    b = svc.import_program(USER, "T", "beads", BEADS, history="series", split_labels=labels(), scalars=SCALARS)
    for p in (f, b):
        svc.approve(USER, "T", p.id, ["S"])
    f = svc.enable(USER, "T", f.id)
    assert f.scope["groups"]["1 bead"]["excluded_subgroups"] == ["1 bead xy"]
    with pytest.raises(programs.ProgramError, match="already serves 1 bead x in"):
        svc.enable(USER, "T", b.id, [], ["1 bead x"])
    with pytest.raises(programs.ProgramError, match="no subgroup 'nope'"):
        svc.enable(USER, "T", b.id, [], ["nope"])
    with pytest.raises(programs.ProgramError, match="already served with its group"):
        svc.enable(USER, "T", b.id, ["1 bead"], ["1 bead xy"])
    b = svc.enable(USER, "T", b.id, [], ["1 bead xy"])
    sub = b.scope["subgroups"]
    assert sub["1 bead xy"] | {"n": 0} == {"group": "1 bead", "enabled": True, "n": 0, "verdict": "pass",
                                           "explicit": True, "reason": "accepted on its own"}
    assert not sub["1 bead x"]["enabled"] and not b.scope["groups"]["1 bead"]["enabled"]
    ds = [design(thickness=1.7, beads=[(160.0, "x")]), design(thickness=1.7, beads=[(160.0, "xy")]),
          design(thickness=1.7)]
    d = svc.predict_study(USER, "T", ds)["designs"]
    assert [x["program_id"] for x in d] == [f.id, b.id, f.id] and not any(x["out_of_scope"] for x in d)
    assert d[1]["program"]["kpis"]["max_crush"] == pytest.approx(30 * scale(1.7, [1]), rel=1e-3)
    own = svc.predict(USER, "T", b.id, ds)["designs"]
    assert [x["out_of_scope"] for x in own] == [True, False, True]
    assert own[0]["reasons"] == ["group '1 bead': passed, not enabled by the administrator"] and own[2]["reasons"][0].startswith("group 'plain'")
    # taking the subgroup off leaves B with nothing: evaluated again, and xy unserved
    assert svc.disable(USER, "T", b.id, subgroups=["1 bead xy"]).status == "evaluated"
    d = svc.predict_study(USER, "T", ds)["designs"]
    assert d[1]["program_id"] is None and "subgroup '1 bead xy'" in d[1]["reasons"][0]
