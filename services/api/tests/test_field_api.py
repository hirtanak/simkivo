"""Field surrogates through the API: train (POD + GP), predict a new design, compare a run."""

import numpy as np
from conftest import FIXTURES
from simkivo_api import field_models
from test_field_surrogate import plate


def _study_with_fields(client, n=12):
    st = client.post("/api/studies", json={"name": "Screen fields", "product": "motorbike_screen"}).json()
    db = client.app.state.db
    owner = st["owner_id"]
    from simkivo_api.db import Run
    rng = np.random.default_rng(0)
    ids = []
    for i in range(n):
        length, rake = float(rng.uniform(0.12, 0.30)), float(rng.uniform(25, 45))
        with db.session() as s:
            r = Run(owner_id=owner, label=f"D{i}", product="motorbike_screen",
                    params={"length": length, "rake_deg": rake, "width": 0.32, "top_ratio": 0.7,
                            "thickness": 0.012, "stock": False},
                    options={"velocity_ms": 20.0}, cluster="dev", ntasks=1, state="COMPLETED",
                    study_id=st["id"], kpis={"Cd": 0.4})
            s.add(r)
            s.commit()
            ids.append(r.id)
        f = plate(length=length, rake=rake, cp_of=lambda u, v, side, L=length: L * (1 + u) - side)
        f["cp"][f["group"] == 4] *= length / 0.2
        res = client.app.state.data_dir / "runs" / ids[-1] / "results"
        res.mkdir(parents=True)
        np.savez(res / "field.npz", **f)
    return st["id"], ids


def test_field_surrogate_train_predict_and_compare(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies.surrogates
        svc.background = False
        sid, _ = _study_with_fields(client)
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "field-pod"})
        assert r.status_code == 202, r.text
        sg = client.get(f"/api/studies/{sid}/surrogates/{r.json()['id']}").json()
        assert sg["status"] == "ready", sg["error"]
        assert sg["outputs"] == ["Cp"] and sg["inputs"] == ["length", "rake_deg"]
        m = sg["metrics"]
        assert m["holdout"] == 2 and m["train"] == 10 and m["field"]["all"] < 25 and "cd" in m
        base = f"/api/studies/{sid}/surrogates/{sg['id']}"
        # scalar views refuse a field model
        assert client.post(f"{base}/screen", json={}).status_code == 422
        # a design nobody computed: CAD screen on the reference body
        p = client.post(f"{base}/field", json={"design": {"length": 0.2, "rake_deg": 35}})
        assert p.status_code == 200, p.text
        out = p.json()
        assert out["mesh"]["fields"]["Cp (predicted)"]["frames"] and out["cd_parts"]["screen"] != 0
        assert abs(out["cd_pressure"] - sum(out["cd_parts"].values())) < 1e-4
        assert client.post(f"{base}/field", json={"design": {"length": 0.2}}).status_code == 422
        # a computed (held-out) run: its field, the prediction and their difference
        held = min(sg["cv"])
        c = client.get(f"{base}/field/runs/{held}").json()
        assert c["held_out"] and set(c["errors"]) >= {"all", "screen", "cd_pred", "cd_true"}
        assert c["cd_parts"]["computed"].keys() == c["cd_parts"]["predicted"].keys()


def test_field_surrogate_needs_fields_and_reports_worker_failures(make_client, monkeypatch):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        svc = client.app.state.studies.surrogates
        svc.background = False
        crash = client.post("/api/studies", json={"name": "Box", "product": "crashbox"}).json()
        r = client.post(f"/api/studies/{crash['id']}/surrogates", json={"kind": "field-pod"})
        assert r.status_code == 422 and "keeps no surface field" in r.json()["detail"]
        sid, _ = _study_with_fields(client, n=6)
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "field-pod"})
        assert r.status_code == 422 and "at least 10" in r.json()["detail"]
        sid, _ = _study_with_fields(client)

        def broken(data, out, opts, on_progress):
            on_progress({"epoch": 5, "epochs": 200, "loss": 0.3})
            raise field_models.FieldWorkerError("the training worker failed: CUDA out of memory")
        monkeypatch.setattr(field_models, "train_neural", broken)
        r = client.post(f"/api/studies/{sid}/surrogates", json={"kind": "field-nn"}).json()
        sg = client.get(f"/api/studies/{sid}/surrogates/{r['id']}").json()
        assert sg["status"] == "failed" and "out of memory" in sg["error"]
        assert sg["worker"] == "local" and sg["progress"]["epoch"] == 5
