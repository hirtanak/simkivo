import hashlib
import importlib.util
import io
import json
import re
import shutil
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from conftest import FIXTURES, USER, LoggedInClient, add_user
from simkivo_api import autosim, cli, scoring
from simkivo_api.db import AuditEvent, Database, Run, Study
from simkivo_model import kpi
from sqlalchemy import select

OPTIONS = {"element_size_mm": 5.0, "load": {"mass_kg": 50.0, "velocity_ms": 10.0, "gap_mm": 0.5},
           "run": {"end_time_ms": 20.0, "anim_frames": 20, "th_dt_ms": 0.01, "integration_points": 5}}
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def design(width=60.0, thickness=1.6, beads=()):
    return {"width": width, "depth": 60.0, "length": 200.0, "thickness": thickness,
            "beads": [{"z": z, "depth": 4.0, "width": 12.0, "faces": f} for z, f in beads]}


def series(scale=1.0, end=20.0, n=400, **over):
    t = np.linspace(0, end, n)
    s = {"time_ms": t, "displacement_mm": 30 * scale * np.sin(np.pi / 2 * t / end),
         "velocity_ms": 10 * np.cos(np.pi / 2 * t / end),
         "force_kN": 100 * scale * np.exp(-((t - 1) / 0.5) ** 2) + 40,
         "internal_energy_J": 2500 * t / end}
    s.update(over)
    return {k: [float(x) for x in v] for k, v in s.items()}


class Lab:
    """A data directory with studies and completed crashbox runs (no solver)."""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(f"sqlite:///{data_dir / 'simkivo.db'}")
        self.n = 0

    def study(self, sid, owner=USER, product="crashbox"):
        with self.db.session() as s:
            s.add(Study(id=sid, owner_id=owner, name=sid, product=product, objectives=[]))
            s.commit()
        return sid

    def run(self, rid, study, params, hist=None, csv=False, options=OPTIONS, kpis=None, state="COMPLETED"):
        self.n += 1
        res = self.data_dir / "runs" / rid / "results"
        res.mkdir(parents=True)
        if hist is not None:
            (res / "series.json").write_text(json.dumps(hist))
        if csv:
            shutil.copy(FIXTURES / "crashbox" / "CRASHBOXT01.csv", res)
        with self.db.session() as s:
            s.add(Run(id=rid, owner_id=USER, product="crashbox", cluster="dev", params=params,
                      options=options, state=state, kpis=kpis or {}, build_info={"solver": "opencourant"},
                      study_id=study, created_at=T0 + timedelta(minutes=self.n)))
            s.commit()

    def export(self, studies, **kw):
        product, runs, _ = autosim.collect(self.db, studies, kw.pop("product", None),
                                           kw.get("include_unassigned", False))
        return autosim.build(product, runs, self.data_dir, studies=studies, **kw)


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path / "data")


def test_checks_before_interpolation_and_the_study_boundary(lab):
    a, b = lab.study("A"), lab.study("B")
    for i, t in enumerate([1.4, 1.6, 1.8, 2.0]):
        lab.run(f"plain{i}", a, design(thickness=t), series(1 + 0.1 * i))
    lab.run("dup", a, design(thickness=1.4), series(1.01))  # same design as plain0, run again
    lab.run("short", a, design(thickness=1.5), series(end=12.0))  # stopped before the grid's end
    back = series()
    back["time_ms"][10] = back["time_ms"][9]
    lab.run("back", a, design(thickness=1.55), back)
    nan = series()
    nan["force_kN"][5] = float("nan")
    lab.run("nan", a, design(thickness=1.65), nan)
    newton = series()
    newton["force_N"] = [1000 * f for f in newton.pop("force_kN")]
    lab.run("newton", a, design(thickness=1.7), newton)
    lab.run("threex", a, design(beads=[(60, "x"), (100, "x"), (140, "xy")]), series())
    lab.run("nofile", a, design(thickness=1.75))
    lab.run("failed", a, design(thickness=1.85), series(), state="FAILED")
    lab.run("other", b, design(thickness=1.4), series())  # same shape in another study
    lab.run("loose", None, design(thickness=1.4), series())  # in no study

    ex = lab.export(["A"], source="series")
    m = ex.manifest
    ids = [r["run_id"] for r in m["runs"]]
    assert ids == ["plain0", "plain1", "plain2", "plain3", "dup"]
    reasons = {x["run_id"]: x["reason"] for x in m["excluded"]}
    assert "covers 0-12 ms only" in reasons["short"]
    assert "time not increasing" in reasons["back"]
    assert "force_kN not finite" in reasons["nan"]
    assert "no force_kN" in reasons["newton"] and "units" in reasons["newton"]
    assert "3 beads on the x faces" in reasons["threex"]
    assert "no time history" in reasons["nofile"]
    assert set(reasons) == {"short", "back", "nan", "newton", "threex", "nofile"}
    # the duplicate is kept, in the same design and on the same side of the split
    by = {r["run_id"]: r for r in m["runs"]}
    assert by["dup"]["design_id"] == by["plain0"]["design_id"]
    assert by["dup"]["split"] == by["plain0"]["split"]
    assert m["duplicates"] == [{"design_id": by["dup"]["design_id"], "run_ids": ["plain0", "dup"],
                                "kpi_spread": {}}]
    assert ex.arrays["force_kN"].shape == (5, 400)
    assert m["studies"] == ["A"] and m["source"] == "series"

    oldest = lab.export(["A"], source="series", dedup="oldest").manifest
    assert [r["run_id"] for r in oldest["runs"]] == ["plain0", "plain1", "plain2", "plain3"]
    assert any(x["run_id"] == "dup" and "duplicate of plain0" in x["reason"] for x in oldest["excluded"])

    both = lab.export(["A", "B"], source="series").manifest
    assert "other" in [r["run_id"] for r in both["runs"]]
    assert "loose" not in [r["run_id"] for r in both["runs"]]
    with pytest.raises(ValueError, match="--product"):
        autosim.collect(lab.db, ["A"], None, include_unassigned=True)
    loose = lab.export(["A"], source="series", product="crashbox", include_unassigned=True).manifest
    assert "loose" in [r["run_id"] for r in loose["runs"]]
    with pytest.raises(KeyError):
        autosim.collect(lab.db, ["nope"])


def test_runs_without_a_mesher_count_as_gmsh(lab):
    a = lab.study("A")
    lab.run("r1", a, design(thickness=1.4), series())  # from before the option existed
    lab.run("r2", a, design(thickness=1.6), series(), options=OPTIONS | {"mesher": "gmsh"})
    ex = lab.export(["A"], source="series")
    assert len(ex.manifest["runs"]) == 2
    # the condition reads as before, so older exports and programs still match new runs
    assert "mesher" not in ex.manifest["condition"]["options"]
    lab.run("r3", a, design(thickness=1.8), series(), options=OPTIONS | {"mesher": "meshnavo"})
    for mixed in (False, True):
        with pytest.raises(ValueError, match="options.mesher"):
            lab.export(["A"], source="series", allow_mixed=mixed)
    b = lab.study("B")
    lab.run("r4", b, design(thickness=1.8), series(), options=OPTIONS | {"mesher": "meshnavo"})
    assert lab.export(["B"], source="series").manifest["condition"]["options"]["mesher"] == "meshnavo"


def test_versions_of_a_mesher_are_exported_apart(lab):
    a = lab.study("A")
    for i, version in enumerate((None, None, "5.0.0", "5.0.0", "4.15.2")):
        lab.run(f"r{i}", a, design(thickness=1.4 + i / 10), series())
        if version:
            lab.db.update(f"r{i}", build_info={"solver": "opencourant", "mesher_versions": {"gmsh": version}})
    with pytest.raises(ValueError, match="different versions") as e:
        lab.export(["A"], source="series", allow_mixed=True)
    ids = {n: i for i, n in re.findall(r"([0-9a-f]{12}) \((.+?), \d runs", str(e.value))}
    assert set(ids) == {"gmsh of unknown version", "gmsh 5.0.0", "gmsh 4.15.2"}
    ex = lab.export(["A"], source="series", condition=ids["gmsh 5.0.0"])
    assert [r["run_id"] for r in ex.manifest["runs"]] == ["r2", "r3"]
    assert ex.manifest["condition"]["mesher_version"] == "5.0.0"
    with pytest.raises(ValueError, match="no run has the condition"):
        lab.export(["A"], source="series", condition="nope")


def test_load_cases_must_match_unless_given_as_scalars(lab):
    a = lab.study("A")
    heavy = json.loads(json.dumps(OPTIONS))
    heavy["load"]["mass_kg"] = 60.0
    lab.run("r1", a, design(thickness=1.4), series())
    lab.run("r2", a, design(thickness=1.6), series(), options=heavy)
    same_but_frames = json.loads(json.dumps(OPTIONS))
    same_but_frames["run"]["anim_frames"] = 5  # animation output only: the same load case
    lab.run("r3", a, design(thickness=1.8), series(), options=same_but_frames)
    with pytest.raises(ValueError, match="load.mass_kg"):
        lab.export(["A"], source="series")
    ex = lab.export(["A"], source="series", allow_mixed=True)
    assert list(ex.arrays["cond_load_mass_kg"]) == [50.0, 60.0, 50.0]
    assert "cond_load_mass_kg" in ex.manifest["scalars"] and "cond_load_mass_kg" in ex.draft["scalars"]


def test_beads_per_face_groups_and_stratified_split(lab):
    a = lab.study("A")
    n = 0
    for beads in ([], [(150, "x")], [(150, "x"), (170, "y")], [(160, "xy")]):
        for t in (1.3, 1.5, 1.7, 1.9, 2.1):
            lab.run(f"r{n}", a, design(thickness=t, beads=beads), series())
            n += 1
    ex = lab.export(["A"], source="series", seed=3)
    m = ex.manifest
    for g in ("plain", "1 bead", "2 beads"):
        sides = [r["split"] for r in m["runs"] if r["group"] == g]
        assert "train" in sides and "val" in sides, (g, sides)
    sub = {r["subgroup"] for r in m["runs"]}
    assert sub == {"plain", "1 bead x", "2 beads y+x", "1 bead xy"}
    xy = next(i for i, r in enumerate(m["runs"]) if r["subgroup"] == "1 bead xy")
    # a bead on both face pairs counts on each (the PoC export dropped its position)
    assert ex.arrays["bead_x1_z_mm"][xy] == ex.arrays["bead_y1_z_mm"][xy] == 160
    assert ex.arrays["bead_x_n"][xy] == ex.arrays["bead_y_n"][xy] == 1
    assert m["split"]["counts"] == {"train": 12, "val": 4, "test": 4}
    again = lab.export(["A"], source="series", seed=3).manifest
    assert [r["split"] for r in again["runs"]] == [r["split"] for r in m["runs"]]


def test_split_from_a_file_keeps_designs_together(lab, tmp_path):
    a = lab.study("A")
    lab.run("r1", a, design(thickness=1.4), series())
    lab.run("r2", a, design(thickness=1.4), series())
    lab.run("r3", a, design(thickness=1.8), series())
    f = tmp_path / "split.json"
    f.write_text(json.dumps({"r1": "train", "r2": "train", "r3": "test"}))
    m = lab.export(["A"], source="series", split=f"file:{f}").manifest
    assert [r["split"] for r in m["runs"]] == ["train", "train", "test"]
    f.write_text(json.dumps({"r1": "train", "r2": "val", "r3": "test"}))
    with pytest.raises(ValueError, match="different sides"):
        lab.export(["A"], source="series", split=f"file:{f}")


def test_csv_source_and_the_interpolation_check(lab):
    a = lab.study("A")
    th = (FIXTURES / "crashbox" / "CRASHBOXT01.csv").read_text()
    k = kpi.crash_kpis(th, 50.0, 10.0)
    lab.run("good", a, design(thickness=1.6), csv=True, kpis=k)
    lab.run("off", a, design(thickness=1.8), csv=True, kpis={**k, "peak_force_kN": k["peak_force_kN"] * 1.05})
    ex = lab.export(["A"])
    by = {r["run_id"]: r for r in ex.manifest["runs"]}
    full = kpi.crash_arrays(th, 50.0, 10.0)
    grid = np.interp(np.arange(400) * 0.05, full["time_ms"], full["force_kN"])
    assert by["good"]["interp_vs_kpi"]["peak_force_kN"] == pytest.approx(grid.max() / k["peak_force_kN"] - 1)
    assert abs(by["good"]["interp_vs_kpi"]["max_crush_mm"]) < 1e-3
    assert [w for w in ex.warnings if "run off: peak_force_kN" in w]
    assert not [w for w in ex.warnings if "run good" in w]
    # without the csv the run is left out, not read from elsewhere
    lab.run("series_only", a, design(thickness=2.0), series())
    assert "series_only" in {x["run_id"] for x in lab.export(["A"]).manifest["excluded"]}


def test_bundle_files_metrics_and_scoring_round_trip(lab, tmp_path):
    a = lab.study("A")
    for i, t in enumerate([1.3, 1.5, 1.7, 1.9, 2.1, 1.4, 1.6, 1.8]):
        lab.run(f"r{i}", a, design(thickness=t), series(t / 1.7))
    ex = lab.export(["A"], source="series")
    out = tmp_path / "bundle"
    autosim.write(ex, out)
    assert sorted(p.name for p in out.iterdir()) == ["draft.json", "simkivo_meta.json",
                                                     "simkivo_metrics.py", "trajectories.npz"]
    draft = json.loads((out / "draft.json").read_text())
    assert draft["windows"] == {"input": 1, "horizon": 399, "perTrajectory": "first"}
    assert draft["split"] == {"rule": "column", "key": "split_label"}
    assert [f["name"] for f in draft["metrics"]["functions"]][-1] == scoring.WORST
    man = json.loads((out / "simkivo_meta.json").read_text())
    src = (out / "simkivo_metrics.py").read_text()
    assert man["scoring"]["file_sha256"] == hashlib.sha256(src.encode()).hexdigest()
    assert src.startswith(Path(scoring.__file__).read_text())
    spec = importlib.util.spec_from_file_location("m", out / "simkivo_metrics.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.ROLES == {"crush": 0, "force": 2, "energy": 3}
    b = autosim.load(out)
    assert man["data"]["arrays_sha256"] == autosim.arrays_sha256(dict(np.load(out / "trajectories.npz")))
    assert b.Y.shape == (8, 400, 4) and b.X.shape[1] == len(man["scalars"])
    # the truth scores perfectly; the baselines run
    rows = np.flatnonzero(b.split != "train")
    perfect = autosim.score_rows(b, rows, pred=b.Y[rows, 1:])
    assert all(r["force_rmse_kN"] == 0 and r["max_crush_rel"] == 0 for r in perfect)
    k, f = autosim.baseline_gp(b.Y, b.X, b.split == "train", rows)
    assert k.shape == (len(rows), 3) and f.shape == (len(rows), 399)
    z = zipfile.ZipFile(io.BytesIO(autosim.zip_bytes(ex)))
    assert sorted(z.namelist()) == sorted(p.name for p in out.iterdir() if p.is_file())


def test_cli_export_and_score(lab, tmp_path, monkeypatch, capsys):
    a = lab.study("A")
    for i, t in enumerate([1.3, 1.5, 1.7, 1.9, 2.1, 1.4, 1.6, 1.8]):
        lab.run(f"r{i}", a, design(thickness=t), series(t / 1.7))
    monkeypatch.setenv("SIMKIVO_DATA", str(lab.data_dir))
    out = tmp_path / "bundle"
    assert cli.autosim_command(["export", "--study", "A", "--source", "series", "--out", str(out)]) == 0
    assert "8 runs, 8 designs" in capsys.readouterr().out
    np.save(tmp_path / "truth.npy", autosim.load(out).Y)
    assert cli.autosim_command(["score", "--bundle", str(out), "--pred", f"truth={tmp_path / 'truth.npy'}",
                                "--baseline", "gp", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["models"]["truth"]["all"]["max_crush_rel"] == 0
    assert "GP / POD+GP" in rep["models"]
    assert cli.autosim_command(["export", "--study", "nope", "--out", str(out)]) == 2
    with lab.db.session() as s:
        ev = s.scalars(select(AuditEvent).where(AuditEvent.action == "study.export")).all()
    assert len(ev) == 1 and ev[0].via == "cli"


def test_rest_export_needs_read_access_and_is_audited(make_client):
    client, _ = make_client(None)
    with client:
        sid = client.post("/api/studies", json={"name": "s", "product": "crashbox"}).json()["id"]
        db = client.app.state.db
        for i, t in enumerate([1.3, 1.5, 1.7]):
            res = client.app.state.data_dir / "runs" / f"r{i}" / "results"
            res.mkdir(parents=True)
            (res / "series.json").write_text(json.dumps(series(t)))
            db.add(Run(id=f"r{i}", owner_id=USER, product="crashbox", cluster="dev",
                       params=design(thickness=t), options=OPTIONS, state="COMPLETED", study_id=sid))
        r = client.get(f"/api/studies/{sid}/export/autosim")
        assert r.status_code == 422 and "no time history" in r.text  # no csv: nothing to export
        r = client.get(f"/api/studies/{sid}/export/autosim", params={"source": "series"})
        assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        assert "trajectories.npz" in names and "simkivo_meta.json" in names
        with db.session() as s:
            ev = s.scalars(select(AuditEvent).where(AuditEvent.action == "study.export")).all()
        assert [e.outcome for e in ev] == ["failed", "ok"] and ev[-1].detail["runs"] == 3
    add_user(client.app.state.data_dir, "other")
    with LoggedInClient(client.app, user="other") as other:
        assert other.get(f"/api/studies/{sid}/export/autosim", params={"source": "series"}).status_code == 404
