import importlib.util
import json
import subprocess
import sys

import numpy as np
import pytest
from conftest import FIXTURES, wait_state
from simkivo_api import surrogate as sg_mod
from simkivo_api.surrogate import (
    GPModel,
    NNModel,
    SSHWorker,
    _remote_path,
    metrics,
    pareto_front,
    sensitivity,
    trust,
)

HAVE_TORCH = importlib.util.find_spec("torch") is not None
DONE = {"COMPLETED", "FAILED", "ERROR"}


def bowl(x):
    return np.c_[(x[:, 0] - 0.3) ** 2 + 0.5 * x[:, 1], np.sin(3 * x[:, 0]) + x[:, 1] ** 2]


def test_gp_model_learns_round_trips_and_reports_accuracy():
    rng = np.random.default_rng(0)
    x = rng.random((30, 2))
    y = bowl(x)
    model = GPModel.train(x, y)
    xt = rng.random((200, 2))
    mean, sd = model.predict(xt)
    assert mean.shape == sd.shape == (200, 2)
    assert np.abs(mean - bowl(xt)).max() < 0.05
    again = GPModel.from_arrays(model.arrays())
    assert np.allclose(again.predict(xt)[0], mean)
    cv = sg_mod.cross_validate(x, y)
    m = metrics(y, cv, ["a", "b"])
    assert m["a"]["n"] == 30 and m["a"]["r2"] > 0.95 and m["a"]["grade"] == "good"
    assert metrics(y, y.mean(0) + 0 * y, ["a", "b"])["a"]["r2"] == pytest.approx(0, abs=1e-9)
    # a constant KPI has no r2; one that barely varies is "flat", whatever its r2
    assert metrics(np.ones((5, 1)), np.ones((5, 1)), ["c"])["c"]["grade"] == "n/a"
    capped = np.array([[2466.0], [2467.0], [2466.5], [2466.2]])
    flat = metrics(capped, capped[::-1], ["e"])["e"]
    assert flat["grade"] == "flat" and flat["r2"] < 0 and flat["err_pct"] < 0.1 and flat["spread_pct"] < 1


def test_trust_flags_points_outside_or_far_from_the_training_runs():
    grid = np.array([[a, b] for a in np.linspace(0.2, 0.8, 5) for b in np.linspace(0.2, 0.8, 5)])
    novelty, extra = trust(np.array([[0.5, 0.5], [0.95, 0.5], [0.35, 0.35]]), grid)
    assert novelty[0] == pytest.approx(0) and not extra[0]
    assert extra[1]  # beyond the trained bounds
    assert not extra[2] and novelty[2] < 1  # between training runs


def test_pareto_front_and_sensitivity():
    f = np.array([[1, 5], [2, 3], [3, 4], [4, 1], [2, 3.5]], float)
    assert pareto_front(f) == [0, 1, 3]
    rng = np.random.default_rng(1)
    xs = rng.random((5000, 3))
    s = sensitivity(xs, 5 * xs[:, 0] + 0.5 * xs[:, 2])
    assert s[0] > 0.9 and s[1] < 0.01 and 0 < s[2] < 0.05


def test_nn_forward_pass_in_numpy():
    w0, b0 = np.array([[1.0, -1.0]]), np.array([0.0, 0.5])
    w1, b1 = np.array([[2.0], [1.0]]), np.array([0.1])
    model = NNModel([[(w0, b0), (w1, b1)]], np.array([10.0]), np.array([2.0]))
    x = np.array([[0.3]])
    h = x @ w0 + b0
    expect = ((h / (1 + np.exp(-h))) @ w1 + b1) * 2 + 10
    assert np.allclose(model.predict(x)[0], expect)
    again = NNModel.from_arrays(model.arrays())
    assert np.allclose(again.predict(x)[0], expect)


@pytest.mark.skipif(not HAVE_TORCH, reason="PyTorch not installed")
def test_worker_trains_an_ensemble_numpy_can_run():
    rng = np.random.default_rng(2)
    x = rng.random((40, 2))
    y = bowl(x)
    req = {"x": x.tolist(), "y": y.tolist(), "folds": [f.tolist() for f in sg_mod.folds(40)],
           **sg_mod.NN, "members": 3, "epochs": 600, "device": "cpu"}
    p = subprocess.run([sys.executable, str(sg_mod.WORKER_SCRIPT)], input=json.dumps(req),
                       capture_output=True, text=True, check=True)
    out = json.loads(p.stdout)
    assert out["device"] == "cpu" and len(out["model"]["members"]) == 3
    cv = np.array(out["cv"], float)
    assert metrics(y, cv, ["a", "b"])["a"]["r2"] > 0.8
    model = NNModel.from_worker(out["model"])
    xt = rng.random((50, 2))
    assert np.abs(model.predict(xt)[0] - bowl(xt)).mean() < 0.05


def test_worker_reports_errors_as_json():
    p = subprocess.run([sys.executable, str(sg_mod.WORKER_SCRIPT)], input="{", capture_output=True,
                       text=True, check=True)
    assert "error" in json.loads(p.stdout)
    with pytest.raises(sg_mod.WorkerError, match="exit 1"):
        sg_mod._parse("Traceback", "boom", 1)


def test_ssh_worker_commands(monkeypatch):
    calls = []

    def fake_run(args, input, **kw):
        calls.append((args, input))
        out = json.dumps({"device": "cuda (GTX)", "torch": "2", "cv": [], "model": {}}) if len(calls) == 2 else ""
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(sg_mod.subprocess, "run", fake_run)
    w = SSHWorker("me@gpu", "~/bin/gpu-wrapper --x ~/venv/bin/python", key="/k")
    assert w.run({"x": []})["device"] == "cuda (GTX)"
    (copy, script), (train, data) = calls
    assert copy[:7] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-i", "/k"]
    assert copy[7] == "me@gpu" and "cat >" in copy[8] and "def run(" in script
    # a command line: a site wrapper in front of the Python, each word quoted, ~/ expandable
    assert train[8].startswith('"$HOME"/bin/gpu-wrapper --x "$HOME"/venv/bin/python "$HOME"/.cache/')
    assert json.loads(data) == {"x": []}
    assert _remote_path("/usr/bin/python3") == "/usr/bin/python3"
    assert w.name == "ssh:me@gpu"


def _doe_study(client, n=10):
    st = client.post("/api/studies", json={
        "name": "Box", "product": "crashbox",
        "objectives": ["absorbed_energy_J", "peak_force_kN"]}).json()
    doe = {"kind": "doe", "spec": {"n": n, "ranges": {"thickness": [1.4, 2.2]}, "seed": 3},
           "cluster": "dev"}
    runs = client.post(f"/api/studies/{st['id']}/trials", json=doe).json()["runs"]
    db = client.app.state.db
    for run in runs:
        wait_state(client, run["id"], DONE)
        t = db.get(run["id"]).params["thickness"]
        db.update(run["id"], kpis={"crush_complete": 1,
                                   "absorbed_energy_J": 2000 + 400 * (t - 1.4),
                                   "peak_force_kN": 150 + 300 * (t - 1.4) ** 2, "late_force_ratio": 0.5,
                                   "max_crush_mm": 80 - 20 * (t - 1.4), "mean_force_kN": 30.0})
    return st["id"], runs


def test_surrogate_api_train_predict_screen_and_verify(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        client.app.state.studies.surrogates.background = False
        sid, _ = _doe_study(client, 3)
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"})
        assert r.status_code == 422 and "run a DOE first" in r.json()["detail"]
        sid, runs = _doe_study(client)
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "gp"})
        assert r.status_code == 202, r.text
        sg = client.get(f"/api/studies/{sid}/surrogates/{r.json()['id']}").json()
        assert sg["status"] == "ready", sg["error"]
        assert sg["inputs"] == ["thickness"] and sg["worker"] == "api"
        assert sg["outputs"][:2] == ["absorbed_energy_J", "peak_force_kN"]  # objectives first
        assert "mean_force_kN" in sg["outputs"]  # every run has it (constant: no r2)
        assert sg["metrics"]["absorbed_energy_J"]["r2"] > 0.99
        assert sg["metrics"]["mean_force_kN"]["grade"] == "n/a"
        assert set(sg["cv"]) == {r["id"] for r in runs} and sg["verification"] == []
        assert [s["id"] for s in client.get(f"/api/studies/{sid}/surrogates").json()] == [sg["id"]]
        base = f"/api/studies/{sid}/surrogates/{sg['id']}"

        p = client.post(f"{base}/predict", json={"designs": [{"thickness": 1.8}, {"thickness": 3.0}]})
        assert p.status_code == 200, p.text
        near, far = p.json()
        assert near["pred"]["absorbed_energy_J"][0] == pytest.approx(2160, rel=0.01)
        assert not near["extrapolated"] and far["extrapolated"]
        bad = client.post(f"{base}/predict", json={"designs": [{"width": 1}]})
        assert bad.status_code == 422 and "thickness" in bad.json()["detail"]

        sc = client.post(f"{base}/screen", json={"n": 5000, "top": 4}).json()
        assert sc["n"] == 5000 and sc["objectives"] == ["absorbed_energy_J", "peak_force_kN"]
        assert len(sc["designs"]) == 4 and sc["front_size"] > 4
        ts = sorted(d["params"]["thickness"] for d in sc["designs"])
        assert ts[-1] - ts[0] > 0.3  # spread along the energy / peak-force trade-off
        assert not any(d["extrapolated"] for d in sc["designs"])  # the ends beyond the runs are skipped
        assert len(sc["sample"]["params"]) == 600 and len(sc["sample"]["outputs"][0]) == len(sg["outputs"])
        assert sc["sensitivity"]["absorbed_energy_J"]["thickness"] > 0.95

        # check two designs with the solver; the trial keeps the predictions
        body = {"kind": "surrogate", "cluster": "dev",
                "spec": {"surrogate_id": sg["id"], "designs": [d["params"] for d in sc["designs"][:2]]}}
        prev = client.post(f"/api/studies/{sid}/trials/preview", json=body).json()
        assert prev["spec"]["surrogate_kind"] == "gp" and prev["spec"]["training_runs"] == 10
        assert set(prev["spec"]["predictions"][0]) >= {"absorbed_energy_J", "extrapolated"}
        t = client.post(f"/api/studies/{sid}/trials", json=body).json()
        assert t["trial"]["kind"] == "surrogate"
        db = client.app.state.db
        for run in t["runs"]:
            wait_state(client, run["id"], DONE)
            db.update(run["id"], kpis={"crush_complete": 1, "absorbed_energy_J": 2100.0, "peak_force_kN": 160.0, "late_force_ratio": 0.5})
        ver = client.get(base).json()["verification"]
        assert len(ver) == 2 and ver[0]["trial_seq"] == 2 and ver[0]["state"] == "COMPLETED"
        a = ver[0]["actual"]["absorbed_energy_J"]
        m = ver[0]["pred"]["absorbed_energy_J"][0]
        assert a == 2100.0 and ver[0]["error_pct"]["absorbed_energy_J"] == pytest.approx((m - a) / a * 100, abs=0.01)
        bad = dict(body, spec={"surrogate_id": "nope", "designs": [{"thickness": 1.5}]})
        assert client.post(f"/api/studies/{sid}/trials/preview", json=bad).status_code == 404

        # audited; predictions are not
        actions = [e["action"] for e in client.get("/api/admin/audit").json()["events"]] \
            if client.get("/api/admin/audit").status_code == 200 else None
        if actions is not None:
            assert "surrogate.train" in actions and not any("predict" in a or "screen" in a for a in actions)

        assert client.delete(base).status_code == 204
        assert client.get(base).status_code == 404
        assert not (client.app.state.data_dir / "surrogates" / f"{sg['id']}.npz").exists()


def test_nn_surrogate_uses_the_worker_and_failures_are_recorded(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies.surrogates
        svc.background = False
        sid, _ = _doe_study(client)

        class Broken:
            name = "ssh:gpu"

            def run(self, request):
                raise sg_mod.WorkerError("cannot reach gpu over SSH: refused")
        svc.worker_factory = Broken
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "nn"}).json()
        assert r["worker"] == "ssh:gpu"
        sg = client.get(f"/api/studies/{sid}/surrogates/{r['id']}").json()
        assert sg["status"] == "failed" and "refused" in sg["error"]
        p = client.post(f"/api/studies/{sid}/surrogates/{sg['id']}/screen", json={})
        assert p.status_code == 422 and "failed" in p.json()["detail"]

        class Fake:
            name = "local"

            def run(self, request):
                x, y = np.array(request["x"]), np.array(request["y"])
                assert request["members"] == 5 and len(request["folds"]) == 5
                mu, sd = y.mean(0), y.std(0) + 1e-9
                # a linear "network" fitted by least squares stands in for training
                a = np.c_[x, np.ones(len(x))]
                coef = np.linalg.lstsq(a, (y - mu) / sd, rcond=None)[0]
                member = {"W0": coef[:-1].tolist(), "b0": coef[-1].tolist()}
                return {"device": "cuda (Fake GPU)", "torch": "2.x", "seconds": 0.1,
                        "cv": (a @ coef * sd + mu).tolist(),
                        "model": {"y_mu": mu.tolist(), "y_sd": sd.tolist(), "members": [member, member]}}
        svc.worker_factory = Fake
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "nn"}).json()
        sg = client.get(f"/api/studies/{sid}/surrogates/{r['id']}").json()
        assert sg["status"] == "ready" and sg["device"] == "cuda (Fake GPU), torch 2.x"
        assert sg["metrics"]["absorbed_energy_J"]["r2"] > 0.99
        pred = client.post(f"/api/studies/{sid}/surrogates/{sg['id']}/predict",
                           json={"designs": [{"thickness": 2.0}]}).json()[0]
        mean, sd = pred["pred"]["absorbed_energy_J"]
        assert mean == pytest.approx(2240, rel=0.01) and sd == pytest.approx(0)


def test_viewer_may_use_but_not_train_and_restart_marks_training_failed(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies.surrogates
        svc.background = False
        sid, _ = _doe_study(client)
        sg = client.post(f"/api/studies/{sid}/surrogates", json={}).json()
        studies = client.app.state.studies
        from simkivo_api.db import StudyMember
        with client.app.state.db.session() as s:
            s.add(StudyMember(study_id=sid, principal_type="user", principal="bob", role="viewer",
                              created_by="x"))
            s.commit()
        assert [x.id for x in svc.list("bob", sid)] == [sg["id"]]
        assert svc.predict("bob", sid, sg["id"], [{"thickness": 1.5}])[0]["pred"]
        with pytest.raises(PermissionError):
            svc.train("bob", sid)
        with pytest.raises(KeyError):
            svc.list("eve", sid)
        svc._update(sg["id"], status="training")
        assert svc.interrupted() == 1
        assert svc.get(studies.get(sg["owner_id"], sid).owner_id, sid, sg["id"]).status == "failed"


def test_chat_tools_train_screen_and_predict(make_client):
    import asyncio

    from simkivo_api.chat import Toolbox
    from simkivo_api.mcp import READ_TOOLS, WRITE_TOOLS
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        sid, _ = _doe_study(client)
        owner = client.app.state.db.get(_[0]["id"]).owner_id
        tb = Toolbox(client.app.state.runner, owner)

        async def go():
            with pytest.raises(ValueError, match="train_surrogate first"):
                await tb.screen_surrogate(study_id=sid)
            t = await tb.train_surrogate(study_id=sid, timeout_s=120)  # trains in a thread
            assert t["status"] == "ready" and t["accuracy"]["absorbed_energy_J"]["grade"] == "good"
            s = await tb.screen_surrogate(study_id=sid, n=2000, top=3)
            assert s["screened"] == 2000 and len(s["best_designs"]) == 3
            assert "mean" in s["best_designs"][0]["predicted"]["peak_force_kN"]
            assert t["surrogate_id"] in s["next"]
            p = await tb.predict_designs([{"thickness": 1.7}], study_id=sid)
            assert p["predictions"][0]["pred"]["absorbed_energy_J"][0] == pytest.approx(2120, rel=0.01)
        asyncio.run(go())
        assert {"screen_surrogate", "predict_designs"} <= set(READ_TOOLS)
        assert "train_surrogate" in WRITE_TOOLS
        assert "surrogate" in tb.tools["create_trial"].spec.parameters["properties"]["kind"]["enum"]


def test_worker_uses_the_gpu_only_with_enough_free_memory():
    from simkivo_api.surrogate_worker import _device

    class Cuda:
        def __init__(self, free_mb):
            self.free = list(free_mb)

        def is_available(self):
            return True

        def mem_get_info(self):
            mb = self.free.pop(0) if len(self.free) > 1 else self.free[0]
            return mb << 20, 8192 << 20

    class Torch:
        def __init__(self, free_mb):
            self.cuda = Cuda(free_mb)

        def zeros(self, *a, **k):
            class T:
                def add_(self, x):
                    return self
            return T()

    assert _device(Torch([7000]), "auto", 1024) == ("cuda", "")
    dev, note = _device(Torch([300]), "auto", 1024)
    assert dev == "cpu" and note == "the GPU had 300 MB free, 1024 MB needed"
    with pytest.raises(RuntimeError, match="300 MB free"):
        _device(Torch([300]), "cuda", 1024)
    # waits (every 5 s) until another job frees the GPU
    sleeps = []
    assert _device(Torch([300, 300, 7000]), "auto", 1024, wait_s=60, sleep=sleeps.append) == ("cuda", "")
    assert sleeps == [5, 5]
    assert _device(Torch([7000]), "cpu", 1024) == ("cpu", "")
    assert sg_mod.gpu_request() == {"min_gpu_mb": 1024, "gpu_wait_s": 0.0}
