"""Field surrogates of a study: train, measure on held-out runs, predict new designs, compare.

Kinds (surrogate.Surrogates):
- field-pod  POD + GP on a common layout (field_surrogate), fitted inside the API in about a minute.
- field-nn   a neural field (Transolver-lite) trained by field_worker.py next to the API or on a GPU
             host over SSH (SIMKIVO_SURROGATE_HOST / _PYTHON, as surrogate_worker.py), typically
             30 minutes on a mid-range GPU; the API predicts with numpy.

Both learn from the runs of the study that kept their surface field (results/field.npz), all of one
kind: time-averaged (pMean, 0.6.1 on) or the last iteration's, never mixed; a fifth
of them (HOLDOUT) is kept out of training and used to measure the accuracy where the solver
computed it: Cp error per surface group and the pressure drag integrated from the field.
A new design is predicted on the reference run's body plus the product's CAD of the parts it
changes (product.field_parts), so no mesh is needed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from scipy.spatial import cKDTree

from . import field_surrogate as fs
from . import results
from .products import PRODUCTS
from .suggest import GP

if TYPE_CHECKING:
    from .db import Run, Surrogate
    from .surrogate import Surrogates

log = logging.getLogger(__name__)

KINDS = ("field-pod", "field-nn")
HOLDOUT = 0.2
FIELD_WORKER = Path(__file__).with_name("field_worker.py")
MIN_RUNS = 10


def nn_options() -> dict:
    from .surrogate import gpu_request
    gpu = gpu_request()
    return {"epochs": int(os.environ.get("SIMKIVO_FIELD_EPOCHS", "200")), "dim": 128, "layers": 4,
            "heads": 8, "slices": 32, "lr": 1e-3, "seed": 0,
            "device": os.environ.get("SIMKIVO_SURROGATE_DEVICE", "auto"),
            "min_gpu_mb": max(gpu["min_gpu_mb"], 2500), "gpu_wait_s": gpu["gpu_wait_s"]}


# --- where neural fields are trained -------------------------------------------------------

class FieldWorkerError(RuntimeError):
    pass


def _stream(cmd: list[str], on_line: Callable[[str], None], timeout_s: float) -> tuple[int, str]:
    """Run cmd, feeding each stderr line to on_line; returns (exit code, stdout)."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for line in p.stderr:
            on_line(line.rstrip("\n"))
        out, _ = p.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        p.kill()
        raise FieldWorkerError(f"the training did not finish within {timeout_s / 3600:.1f} h") from None
    return p.returncode, out


def _result(code: int, out: str, tail: list[str]) -> dict:
    try:
        res = json.loads(out.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        raise FieldWorkerError(f"the training worker failed (exit {code}): {' | '.join(tail[-3:]) or 'no output'}") from None
    if res.get("error"):
        raise FieldWorkerError(f"the training worker failed: {res['error']}")
    return res


def train_neural(data: Path, out: Path, opts: dict, on_progress: Callable[[dict], None]) -> dict:
    """field_worker.py on this machine or on SIMKIVO_SURROGATE_HOST; the weights land in `out`."""
    from .surrogate import _remote_command
    timeout = float(os.environ.get("SIMKIVO_FIELD_TIMEOUT_S", "7200"))
    tail: list[str] = []

    def on_line(line: str) -> None:
        tail.append(line)
        del tail[:-20]
        if line.startswith("{"):
            try:
                on_progress(json.loads(line))
            except json.JSONDecodeError:
                pass
    host = os.environ.get("SIMKIVO_SURROGATE_HOST")
    if not host:
        code, stdout = _stream([sys.executable, str(FIELD_WORKER), str(data), str(out), json.dumps(opts)],
                               on_line, timeout)
        return _result(code, stdout, tail)
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if key := os.environ.get("SIMKIVO_SURROGATE_SSH_KEY"):
        ssh += ["-i", key]
    scp = ["scp", "-q", "-o", "BatchMode=yes", *(["-i", key] if key else [])]
    digest = hashlib.sha256(data.read_bytes()).hexdigest()[:16]
    remote = ".cache/simkivo/fields"
    rdata, rout = f"{remote}/{digest}.npz", f"{remote}/out-{out.stem}.npz"

    def run(args: list[str], what: str, t: float = 600) -> None:
        p = subprocess.run(args, capture_output=True, text=True, timeout=t, check=False)
        if p.returncode != 0:
            raise FieldWorkerError(f"{what} on {host} failed: {p.stderr.strip()[-300:]}")
    run([*ssh, host, f'mkdir -p "$HOME"/{remote}'], "mkdir")
    have = subprocess.run([*ssh, host, f'test -f "$HOME"/{rdata}'], capture_output=True, check=False).returncode == 0
    if not have:  # the same training data is sent once
        run([*scp, str(data), f"{host}:{rdata}"], "copying the training data", 3600)
    run([*scp, str(FIELD_WORKER), f"{host}:{remote}/field_worker.py"], "copying the worker")
    python = _remote_command(os.environ.get("SIMKIVO_SURROGATE_PYTHON", "python3"))
    command = f'cd "$HOME" && {python} {remote}/field_worker.py {rdata} {rout} {shlex.quote(json.dumps(opts))}'
    code, stdout = _stream([*ssh, host, command], on_line, timeout)
    res = _result(code, stdout, tail)
    run([*scp, f"{host}:{rout}", str(out)], "copying the trained model back")
    subprocess.run([*ssh, host, f'rm -f "$HOME"/{rout}'], capture_output=True, check=False)
    return res


# --- models ------------------------------------------------------------------------------------

class PodModel:
    def __init__(self, layout: fs.Layout, pod: fs.PodGp) -> None:
        self.layout, self.pod = layout, pod

    def predict(self, f: dict, x: np.ndarray) -> np.ndarray:
        return self.layout.decode(self.pod.predict(np.asarray(x)[None])[0], f)

    def arrays(self) -> dict:
        lay, pod = self.layout, self.pod
        a = {"body_center": lay.body_center, "body_normal": lay.body_normal, "body_group": lay.body_group,
             "grid": lay.grid, "weight": lay.weight, "mean": pod.mean, "modes": pod.modes}
        for j, gp in enumerate(pod.gps):
            a[f"gp{j}_z"], a[f"gp{j}_ls"] = gp.y, gp.ls
            a[f"gp{j}_h"] = np.array([gp.sig, gp.noise, gp._mu, gp._sd])
        a["gp_x"] = pod.gps[0].x
        return a

    @classmethod
    def from_arrays(cls, a: dict) -> PodModel:
        lay = fs.Layout(a["body_center"], a["body_normal"], a["body_group"], a["grid"], a["weight"])
        pod = fs.PodGp()
        pod.mean, pod.modes = a["mean"], a["modes"]
        pod.k = len(pod.modes)
        pod.gps = [GP.restore(a["gp_x"], a[f"gp{j}_z"], a[f"gp{j}_ls"], *map(float, a[f"gp{j}_h"]))
                   for j in range(pod.k)]
        return cls(lay, pod)


class NnModel:
    def __init__(self, net: fs.NeuralField) -> None:
        self.net = net

    def predict(self, f: dict, x: np.ndarray) -> np.ndarray:
        out = np.full(len(f["area"]), np.nan)
        out[f["group"] != fs.GROUND] = self.net.predict(fs.face_features(f, x))
        return out


# --- the study's field models ----------------------------------------------------------------

class FieldModels:
    def __init__(self, surrogates: Surrogates) -> None:
        self.s = surrogates
        self._cache: dict[str, Any] = {}

    def _runs_dir(self) -> Path:
        return self.s.dir.parent / "runs"

    def field_path(self, run_id: str) -> Path:
        return self._runs_dir() / run_id / "results" / "field.npz"

    def training_set(self, st) -> tuple[list[str], dict, list[Run]]:
        if PRODUCTS[st.product].field is None:
            raise ValueError(f"{st.product} keeps no surface field: field surrogates need a product that "
                             "does (e.g. motorbike_screen)")
        keys, ranges, done = self.s.studies.dataset(st)
        done = [r for r in done if self.field_path(r.id).exists()]
        # the last iteration's field differs from the time-averaged one by the solver's 5-7 %
        # wobble: keep the larger kind (time-averaged on a tie), leave the other out
        averaged = {r.id: results.field_averaged(self.field_path(r.id)) for r in done}
        n_avg = sum(averaged.values())
        keep = n_avg >= len(done) - n_avg
        if 0 < n_avg < len(done):
            log.warning("study %s: %d runs with a time-averaged surface field, %d with the last iteration's; "
                        "training on the %s ones only", st.id, n_avg, len(done) - n_avg,
                        "time-averaged" if keep else "last-iteration")
        done = [r for r in done if averaged[r.id] == keep]
        if len(done) < MIN_RUNS:
            other = f" ({len(averaged) - len(done)} more of the other kind are left out)" if len(averaged) > len(done) else ""
            raise ValueError(f"{len(done)} completed runs with a surface field{other}; a field surrogate needs at "
                             f"least {MIN_RUNS} (run a DOE first, or `simkivo-api fields backfill` for older runs)")
        return keys, ranges, done

    def _x(self, sg: Surrogate, params: dict) -> np.ndarray:
        return np.array([(float(params[k]) - sg.ranges[k][0]) / ((sg.ranges[k][1] - sg.ranges[k][0]) or 1.0)
                         for k in sg.inputs])

    def fit(self, sg: Surrogate) -> dict:
        """Train (and measure) a field surrogate; returns the fields to store on the surrogate."""
        runs = {r.id: r for r in self.s.db.list(None, study_id=sg.study_id, limit=5000)}
        done = [runs[i] for i in sg.training_run_ids if i in runs]
        fields = [fs.load(self.field_path(r.id)) for r in done]
        x = np.array([self._x(sg, r.params) for r in done])
        n = len(done)
        test = np.sort(np.random.default_rng(1).permutation(n)[: max(1, round(n * HOLDOUT))])
        train = np.setdiff1d(np.arange(n), test)
        ref = int(train[np.argsort([len(fields[i]["cp"]) for i in train])[len(train) // 2]])
        names = [str(g) for g in fields[0]["groups"]]
        extra: dict = {"reference": done[ref].id, "test": [done[i].id for i in test],
                       "time_averaged": bool(fields[0].get("time_averaged", False)),
                       "average_iterations": int(fields[0].get("average_iterations", 0))}
        if sg.kind == "field-pod":
            layout = fs.Layout.from_field(fields[ref])
            y = np.stack([layout.encode(f) for f in fields])
            model = PodModel(layout, fs.PodGp().fit(x[train], y[train], layout.weight))
            arrays, device = model.arrays(), "cpu (API)"
            extra["modes"] = model.pod.k
        else:
            with tempfile.TemporaryDirectory() as tmp:
                data, out = Path(tmp) / "data.npz", Path(tmp) / f"{sg.id}.npz"
                feats = [fs.face_features(f, x[i]) for i, f in enumerate(fields)]
                keep = [f["group"] != fs.GROUND for f in fields]
                off = np.r_[0, np.cumsum([len(a) for a in feats])]
                np.savez(data, x=np.concatenate(feats), cp=np.concatenate([f["cp"][k] for f, k in zip(fields, keep, strict=True)]),
                         area=np.concatenate([f["area"][k] for f, k in zip(fields, keep, strict=True)]),
                         offsets=off, train=train, test=test)

                def progress(p: dict) -> None:
                    if "epoch" in p and (p["epoch"] % 5 == 0 or p["epoch"] == p.get("epochs")):
                        self.s._update(sg.id, progress=p)
                meta = train_neural(data, out, nn_options(), progress)
                with np.load(out) as f:
                    arrays = {k: f[k] for k in f.files if not k.startswith("pred_") and k != "meta"}
            model = NnModel(fs.NeuralField(arrays))
            device = f"{meta['device']}, torch {meta['torch']}"
            extra |= {"train_s": meta["train_s"], "peak_mb": meta.get("peak_mb")}
        errs = {done[i].id: fs.field_errors(model.predict(fields[i], x[i]), fields[i], names) for i in test}
        self.s.dir.mkdir(parents=True, exist_ok=True)
        np.savez(self.s.dir / f"{sg.id}.npz", **arrays, meta=json.dumps(extra))
        groups = ["all", *[g for g in names if g != "ground"]]
        cd = np.array([abs(e["cd_pred"] - e["cd_true"]) / abs(e["cd_true"]) * 100 for e in errs.values()])
        metrics = {"field": {g: round(float(np.median([e[g] for e in errs.values() if g in e])) * 100, 2)
                             for g in groups},
                   "cd": {"mean_abs_pct": round(float(cd.mean()), 2), "max_abs_pct": round(float(cd.max()), 2)},
                   "holdout": len(test), "train": len(train)} | {k: v for k, v in extra.items() if k != "test"}
        return {"metrics": metrics, "device": device,
                "cv": {rid: {k: round(v, 5) for k, v in e.items()} for rid, e in errs.items()}}

    def model(self, sg: Surrogate) -> tuple[Any, dict]:
        if sg.status != "ready":
            raise ValueError(f"surrogate {sg.id} is {sg.status}" + (f": {sg.error}" if sg.error else ""))
        if sg.id not in self._cache:
            with np.load(self.s.dir / f"{sg.id}.npz") as f:
                a = {k: f[k] for k in f.files}
            meta = json.loads(str(a.pop("meta")))
            m = PodModel.from_arrays(a) if sg.kind == "field-pod" else NnModel(fs.NeuralField(a))
            self._cache[sg.id] = (m, meta)
            while len(self._cache) > 4:
                self._cache.pop(next(iter(self._cache)))
        return self._cache[sg.id]

    # --- use ---------------------------------------------------------------------------------

    @staticmethod
    def _parts(f: dict, cp: np.ndarray) -> dict[str, float]:
        """Pressure drag per surface group (they add up to the total)."""
        names = [str(g) for g in f["groups"]]
        return {names[g]: round(fs.pressure_drag(cp[f["group"] == g], f["normal"][f["group"] == g],
                                                 f["area"][f["group"] == g]), 5)
                for g in np.unique(f["group"]) if g != fs.GROUND}

    def _vertex_values(self, points: np.ndarray, f: dict, values: list[np.ndarray]) -> list[np.ndarray]:
        body = f["group"] != fs.GROUND
        _, j = cKDTree(f["center"][body]).query(points)
        return [v[body][j] for v in values]

    def predict_design(self, user: str, study_id: str, sid: str, params: dict) -> dict:
        """Cp of a design that has not been computed, for the viewer, with its pressure drag."""
        sg = self.s.get(user, study_id, sid)
        st = self.s.studies.get(user, study_id)
        model, meta = self.model(sg)
        if missing := [k for k in sg.inputs if not isinstance(params.get(k), (int, float))]:
            raise ValueError(f"the design lacks {missing} (the surrogate's inputs: {sg.inputs})")
        full = self.s.studies.design_check(user, study_id)
        if not full({k: params[k] for k in sg.inputs}):
            raise ValueError("the design violates the product's constraints")
        product = PRODUCTS[st.product]
        base = {**product.params().model_dump(), **{k: params[k] for k in sg.inputs}}
        ref = fs.load(self.field_path(meta["reference"]))
        parts = product.field_parts(base)
        f = fs.design_surface(ref, parts["screen"])
        x = self._x(sg, params)
        cp = model.predict(f, x)
        novelty, extra = self.s.trust_of(sg, x[None])
        # viewer: the reference run's body with the new screen's triangles
        vtk_dir = self._runs_dir() / meta["reference"] / "results" / "VTK"
        pts, tris, _ = results.boundary_surface(vtk_dir, skip=("lowerWall", "motorBike_screen"))
        sv, st_ = fs.subdivide(*parts["screen"], 1e9)  # the CAD triangles as they are
        points = np.r_[pts, sv].astype(np.float32)
        indices = np.r_[tris, (st_ + len(pts)).ravel()].astype(np.uint32)
        (vals,) = self._vertex_values(points, f, [cp])
        mesh = results.pack_surface(points, indices, [("Cp (predicted)", "diverging", vals)])
        parts_cd = self._parts(f, cp)
        return {"mesh": mesh, "cd_pressure": round(sum(parts_cd.values()), 5), "cd_parts": parts_cd,
                "novelty": round(float(novelty[0]), 3), "extrapolated": bool(extra[0]),
                "reference_run_id": meta["reference"]}

    def compare_run(self, user: str, study_id: str, sid: str, run_id: str) -> dict:
        """A computed run's Cp next to the model's prediction for its design, and their difference."""
        sg = self.s.get(user, study_id, sid)
        run = self.s.studies.readable_run(user, run_id)
        path = self.field_path(run.id)
        if not path.exists():
            raise ValueError("this run kept no surface field")
        model, meta = self.model(sg)
        f = fs.load(path)
        x = self._x(sg, run.params)
        cp = model.predict(f, x)
        names = [str(g) for g in f["groups"]]
        errs = fs.field_errors(cp, f, names)
        pts, tris, _ = results.boundary_surface(path.parent / "VTK", skip=("lowerWall",))
        computed, predicted = self._vertex_values(pts, f, [f["cp"], cp])
        mesh = results.pack_surface(pts, tris, [("Cp (computed)", "diverging", computed),
                                                ("Cp (predicted)", "diverging", predicted),
                                                ("Cp error (predicted - computed)", "diverging", predicted - computed)],
                                    same_range=("Cp (computed)", "Cp (predicted)"))
        return {"mesh": mesh, "errors": {k: round(v, 5) for k, v in errs.items()},
                "time_averaged": bool(f.get("time_averaged", False)),
                "model_time_averaged": bool(meta.get("time_averaged", False)),
                "cd_parts": {"computed": self._parts(f, f["cp"]), "predicted": self._parts(f, cp)},
                "trained_on": run.id in sg.training_run_ids and run.id not in meta.get("test", []),
                "held_out": run.id in meta.get("test", [])}
