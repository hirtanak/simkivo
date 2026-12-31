"""Surrogate models of a study: predict its KPIs from the design parameters, without the solver.

A surrogate is fitted to the study's completed runs. Inputs are the numeric parameters the study
varies, scaled to their ranges ([0, 1]); outputs are the study's objectives and the product's other
KPIs that every training run has. Two kinds:

- gp  one Gaussian process per KPI (suggest.GP, numpy/scipy), fitted inside the API. The default:
      best for the tens of runs a study usually has, and its standard deviation is a real
      uncertainty.
- nn  an ensemble of small fully connected networks (PyTorch), trained by surrogate_worker.py on
      this machine or on a GPU host over SSH (SIMKIVO_SURROGATE_HOST); the API predicts with
      numpy. The spread of the ensemble is shown as the uncertainty.

Accuracy is measured by k-fold cross-validation (each run predicted by a model that did not see
it). Predictions far from every training run, or outside the trained ranges, are flagged as
extrapolated: there the model's numbers are not to be trusted. A surrogate never replaces the
solver; its best designs are checked with a "surrogate" trial (studies.py), and the predicted and
computed KPIs are compared in `verification`.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from scipy.stats import norm
from sqlalchemy import select

from .analysis import _num, reliable, with_margin
from .conditions import background, describe, installed_version, mesher_version, split, split_params
from .db import Database, Run, Study, Surrogate
from .products import PRODUCTS
from .suggest import GP, MIN_GAP

if TYPE_CHECKING:
    from .studies import Studies

log = logging.getLogger(__name__)

KINDS = ("gp", "nn", "field-pod", "field-nn")  # field-*: surface fields (field_models.py)
MAX_OUTPUTS = 8
MAX_CHECKS = 500  # shapes validated per screening pass
MAX_SCREEN = 100_000
SAMPLE = 600  # screened designs returned for plotting
FOLDS = 5
OUTSIDE = 0.02  # scaled units beyond the training data's bounds
FLAT = 1.0  # % spread below which a KPI is graded "flat"
FAR = 2.5  # distance to the nearest training run, in typical spacings between training runs
WORKER_SCRIPT = Path(__file__).with_name("surrogate_worker.py")
NN = {"members": 5, "hidden": [64, 64], "epochs": 1500, "lr": 0.01, "weight_decay": 1e-4}


# --- models --------------------------------------------------------------------------------

class GPModel:
    kind = "gp"

    def __init__(self, gps: list[GP]) -> None:
        self.gps = gps

    @classmethod
    def train(cls, x: np.ndarray, y: np.ndarray, seed: int = 1) -> GPModel:
        rng = np.random.default_rng(seed)
        return cls([GP.fit(x, y[:, j], rng) for j in range(y.shape[1])])

    def predict(self, xs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        out = [gp.predict(xs) for gp in self.gps]
        return np.stack([m for m, _ in out], 1), np.stack([s for _, s in out], 1)

    def arrays(self) -> dict[str, np.ndarray]:
        a: dict[str, np.ndarray] = {"x": self.gps[0].x}
        for j, gp in enumerate(self.gps):
            a[f"z{j}"], a[f"ls{j}"] = gp.y, gp.ls
            a[f"h{j}"] = np.array([gp.sig, gp.noise, gp._mu, gp._sd])
        return a

    @classmethod
    def from_arrays(cls, a: dict[str, np.ndarray]) -> GPModel:
        m = sum(k.startswith("z") for k in a)
        return cls([GP.restore(a["x"], a[f"z{j}"], a[f"ls{j}"], *map(float, a[f"h{j}"]))
                    for j in range(m)])


class NNModel:
    """An ensemble of networks exported by surrogate_worker.py: SiLU hidden layers, linear output,
    trained on standardised targets."""

    kind = "nn"

    def __init__(self, members: list[list[tuple[np.ndarray, np.ndarray]]], y_mu: np.ndarray,
                 y_sd: np.ndarray) -> None:
        self.members, self.y_mu, self.y_sd = members, y_mu, y_sd

    @classmethod
    def from_worker(cls, model: dict) -> NNModel:
        members = []
        for mem in model["members"]:
            n = sum(k.startswith("W") for k in mem)
            members.append([(np.asarray(mem[f"W{i}"], float), np.asarray(mem[f"b{i}"], float))
                            for i in range(n)])
        return cls(members, np.asarray(model["y_mu"], float), np.asarray(model["y_sd"], float))

    def predict(self, xs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        outs = []
        for layers in self.members:
            h = xs
            for i, (w, b) in enumerate(layers):
                h = h @ w + b
                if i < len(layers) - 1:
                    h = h / (1 + np.exp(-h))  # SiLU
            outs.append(h * self.y_sd + self.y_mu)
        outs = np.stack(outs)
        return outs.mean(0), outs.std(0)

    def arrays(self) -> dict[str, np.ndarray]:
        a = {"y_mu": self.y_mu, "y_sd": self.y_sd}
        for j, layers in enumerate(self.members):
            for i, (w, b) in enumerate(layers):
                a[f"m{j}_W{i}"], a[f"m{j}_b{i}"] = w, b
        return a

    @classmethod
    def from_arrays(cls, a: dict[str, np.ndarray]) -> NNModel:
        members, j = [], 0
        while f"m{j}_W0" in a:
            n = sum(k.startswith(f"m{j}_W") for k in a)
            members.append([(a[f"m{j}_W{i}"], a[f"m{j}_b{i}"]) for i in range(n)])
            j += 1
        return cls(members, a["y_mu"], a["y_sd"])


MODELS = {"gp": GPModel, "nn": NNModel}


# --- workers (where nn models are trained) --------------------------------------------------

class WorkerError(RuntimeError):
    pass


def _parse(stdout: str, stderr: str, code: int) -> dict:
    try:
        out = json.loads(stdout)
    except json.JSONDecodeError:
        tail = (stderr or stdout).strip().splitlines()[-3:]
        raise WorkerError(f"the training worker failed (exit {code}): {' | '.join(tail) or 'no output'}") from None
    if out.get("error"):
        raise WorkerError(f"the training worker failed: {out['error']}")
    return out


class LocalWorker:
    """surrogate_worker.py in a subprocess of the API (needs PyTorch next to the API)."""

    name = "local"

    def __init__(self, timeout_s: float = 900) -> None:
        self.timeout_s = timeout_s

    def run(self, request: dict) -> dict:
        if importlib.util.find_spec("torch") is None:
            raise WorkerError("PyTorch is not installed next to the API: install it (pip install torch) "
                              "or train on a GPU host with SIMKIVO_SURROGATE_HOST")
        p = subprocess.run([sys.executable, str(WORKER_SCRIPT)], input=json.dumps(request),
                           capture_output=True, text=True, timeout=self.timeout_s, check=False)
        return _parse(p.stdout, p.stderr, p.returncode)


def _remote_path(path: str) -> str:
    """Shell-quoted, keeping a leading ~/ expandable."""
    return f'"$HOME"/{shlex.quote(path[2:])}' if path.startswith("~/") else shlex.quote(path)


def _remote_command(command: str) -> str:
    """A command line (e.g. a site wrapper followed by a Python) for the remote shell, each word
    quoted, leading ~/ kept expandable."""
    return " ".join(_remote_path(word) for word in shlex.split(command))


class SSHWorker:
    """surrogate_worker.py on another host (e.g. one with a GPU), copied there and run over SSH
    with the host's Python, which needs numpy and PyTorch. `python` is a command line: a site may
    put its own wrapper in front (e.g. one that frees the GPU for the job); Simkivo only checks
    that the GPU has enough free memory when the training starts."""

    REMOTE = ".cache/simkivo/surrogate_worker.py"

    def __init__(self, host: str, python: str = "python3", key: str | None = None,
                 timeout_s: float = 900) -> None:
        self.host, self.python, self.key, self.timeout_s = host, python, key, timeout_s
        self.name = f"ssh:{host}"

    def _ssh(self, command: str, data: str, timeout: float) -> subprocess.CompletedProcess:
        args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
        if self.key:
            args += ["-i", self.key]
        return subprocess.run([*args, self.host, command], input=data, capture_output=True,
                              text=True, timeout=timeout, check=False)

    def run(self, request: dict) -> dict:
        copy = self._ssh(f'mkdir -p "$HOME"/.cache/simkivo && cat > "$HOME"/{self.REMOTE}',
                         WORKER_SCRIPT.read_text(), 60)
        if copy.returncode != 0:
            raise WorkerError(f"cannot reach {self.host} over SSH: {copy.stderr.strip()[-300:]}")
        p = self._ssh(f'{_remote_command(self.python)} "$HOME"/{self.REMOTE}', json.dumps(request),
                      self.timeout_s)
        return _parse(p.stdout, p.stderr, p.returncode)


def gpu_request() -> dict:
    """GPU memory a training needs free when it starts, and how long it may wait for it."""
    return {"min_gpu_mb": int(os.environ.get("SIMKIVO_SURROGATE_MIN_GPU_MB", "1024")),
            "gpu_wait_s": float(os.environ.get("SIMKIVO_SURROGATE_GPU_WAIT_S", "0"))}


def worker_from_env() -> LocalWorker | SSHWorker:
    timeout = float(os.environ.get("SIMKIVO_SURROGATE_TIMEOUT_S", "900"))
    if host := os.environ.get("SIMKIVO_SURROGATE_HOST"):
        return SSHWorker(host, os.environ.get("SIMKIVO_SURROGATE_PYTHON", "python3"),
                         os.environ.get("SIMKIVO_SURROGATE_SSH_KEY") or None, timeout)
    return LocalWorker(timeout)


# --- accuracy and trust ---------------------------------------------------------------------

def folds(n: int, seed: int = 1) -> list[np.ndarray]:
    k = min(FOLDS, n)
    return [f for f in np.array_split(np.random.default_rng(seed).permutation(n), k) if len(f)]


def cross_validate(x: np.ndarray, y: np.ndarray, seed: int = 1) -> np.ndarray:
    """Out-of-fold GP predictions (n, m)."""
    cv = np.full(y.shape, np.nan)
    for f in folds(len(x), seed):
        train = np.setdiff1d(np.arange(len(x)), f)
        cv[f] = GPModel.train(x[train], y[train], seed).predict(x[f])[0]
    return cv


def metrics(actual: np.ndarray, pred: np.ndarray, outputs: list[str]) -> dict[str, dict]:
    """Per KPI: r2 (1 = perfect, 0 = no better than the mean), rmse, err_pct (mean absolute error
    as % of the mean absolute value), spread_pct (the KPI's own standard deviation in the same
    terms) and a rough grade. A KPI that varies by less than FLAT % across the runs is graded
    "flat": its r2 means little (a capped energy, say), and its err_pct is small anyway."""
    out = {}
    for j, k in enumerate(outputs):
        ok = np.isfinite(pred[:, j])
        a, p = actual[ok, j], pred[ok, j]
        if not len(a):
            continue
        ss = float(((a - a.mean()) ** 2).sum())
        r2 = 1 - float(((a - p) ** 2).sum()) / ss if ss > 0 else None
        scale = float(np.abs(a).mean())
        spread = float(a.std()) / scale * 100 if scale > 0 else None
        out[k] = {"n": len(a), "r2": None if r2 is None else round(r2, 4),
                  "rmse": float(np.sqrt(((a - p) ** 2).mean())),
                  "err_pct": round(float(np.abs(a - p).mean()) / scale * 100, 2) if scale > 0 else None,
                  "spread_pct": None if spread is None else round(spread, 3),
                  "grade": "n/a" if r2 is None else "flat" if spread is not None and spread < FLAT
                  else "good" if r2 >= 0.9 else "fair" if r2 >= 0.7 else "poor"}
    return out


def _scaled(runs: list[Run], inputs: list[str], ranges: dict) -> list[list[float]]:
    """The runs' inputs, scaled to [0, 1] in the ranges."""
    return [[(r.params[k] - ranges[k][0]) / ((ranges[k][1] - ranges[k][0]) or 1.0) for k in inputs] for r in runs]


def trust(xs: np.ndarray, x_train: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(novelty, extrapolated) per point: novelty = distance to the nearest training run in
    typical spacings between training runs; extrapolated = outside the trained bounds or far."""
    def nearest(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        d2 = (a ** 2).sum(1)[:, None] + (b ** 2).sum(1)[None, :] - 2 * a @ b.T
        return np.sqrt(np.maximum(d2, 0))
    own = nearest(x_train, x_train)
    np.fill_diagonal(own, np.inf)
    spacing = float(np.median(own.min(1))) if len(x_train) > 1 else 1.0
    novelty = np.concatenate([nearest(xs[i:i + 5000], x_train).min(1)
                              for i in range(0, len(xs), 5000)]) / max(spacing, 1e-9)
    outside = ((xs < x_train.min(0) - OUTSIDE) | (xs > x_train.max(0) + OUTSIDE)).any(1)
    return novelty, outside | (novelty > FAR)


def constraint_probability(mean: np.ndarray, sd: np.ndarray, cons: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """Per design (rows; one column per constraint): the probability that all constraints hold, and
    how far the prediction is outside them (shares of the limits). Limits of one KPI share its
    distribution (an interval); different KPIs are taken as independent."""
    prob, broken = np.ones(len(mean)), np.zeros(len(mean))
    for kpi in dict.fromkeys(c["kpi"] for c in cons):
        js = [j for j, c in enumerate(cons) if c["kpi"] == kpi]
        m, s = mean[:, js[0]], sd[:, js[0]]
        lo = max((cons[j]["value"] for j in js if cons[j]["op"] == ">="), default=-np.inf)
        hi = min((cons[j]["value"] for j in js if cons[j]["op"] == "<="), default=np.inf)
        safe = np.where(s > 0, s, 1.0)
        p = np.where(s > 0, norm.cdf((hi - m) / safe) - norm.cdf((lo - m) / safe), (m >= lo) & (m <= hi))
        prob *= np.maximum(p, 0.0)
        for limit, out in ((lo, lo - m), (hi, m - hi)):
            if np.isfinite(limit):
                broken += np.maximum(out, 0) / (abs(limit) or 1.0)
    return prob, broken


def pareto_front(f: np.ndarray) -> list[int]:
    """Indices of the non-dominated rows of f (n, 2), all minimised, sorted by the first column."""
    out, best = [], np.inf
    for i in np.lexsort((f[:, 1], f[:, 0])):
        if f[i, 1] < best:
            out.append(int(i))
            best = f[i, 1]
    return out


def sensitivity(xs: np.ndarray, y: np.ndarray, bins: int = 10) -> np.ndarray:
    """First-order sensitivity (d,) of y to each input: the variance of y's mean over bins of the
    input, as a share of y's variance (inputs sampled uniformly)."""
    var = float(y.var())
    if var <= 0:
        return np.zeros(xs.shape[1])
    out = []
    for i in range(xs.shape[1]):
        idx = np.minimum((xs[:, i] * bins).astype(int), bins - 1)
        means = np.array([y[idx == b].mean() for b in range(bins) if (idx == b).any()])
        out.append(float(means.var()) / var)
    return np.round(np.array(out), 4)


# --- the service ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(UTC)


class Surrogates:
    def __init__(self, db: Database, studies: Studies, data_dir: Path,
                 worker_factory: Callable[[], Any] = worker_from_env) -> None:
        self.db, self.studies = db, studies
        self.dir = Path(data_dir) / "surrogates"
        self.worker_factory = worker_factory
        self.background = True  # tests train inline
        self._cache: dict[str, Any] = {}
        self._lock = threading.Lock()
        from .field_models import FieldModels
        self.fields = FieldModels(self)

    # records --------------------------------------------------------------------------------

    def list(self, user: str, study_id: str) -> list[Surrogate]:
        self.studies.get(user, study_id)
        with self.db.session() as s:
            return list(s.scalars(select(Surrogate).where(Surrogate.study_id == study_id)
                                  .order_by(Surrogate.created_at.desc())))

    def get(self, user: str, study_id: str, sid: str, need: str = "read") -> Surrogate:
        self.studies.get(user, study_id, need)
        with self.db.session() as s:
            sg = s.get(Surrogate, sid)
        if sg is None or sg.study_id != study_id:
            raise KeyError(f"surrogate {sid!r} not found in this study")
        return sg

    def _update(self, sid: str, **fields: Any) -> None:
        with self.db.session() as s:
            sg = s.get(Surrogate, sid)
            if sg is None:  # deleted while it was training
                return
            for k, v in fields.items():
                setattr(sg, k, v)
            s.commit()

    def delete(self, user: str, study_id: str, sid: str) -> None:
        self.get(user, study_id, sid, "edit")
        with self.db.session() as s:
            s.delete(s.get(Surrogate, sid))
            s.commit()
        self._cache.pop(sid, None)
        self.fields._cache.pop(sid, None)
        (self.dir / f"{sid}.npz").unlink(missing_ok=True)

    def interrupted(self) -> int:
        """Mark trainings cut off by a restart as failed."""
        with self.db.session() as s:
            rows = list(s.scalars(select(Surrogate).where(Surrogate.status == "training")))
            for sg in rows:
                sg.status, sg.error, sg.finished_at = "failed", "interrupted by a restart of the API", _now()
            s.commit()
        return len(rows)

    # training -------------------------------------------------------------------------------

    def _training_set(self, study_id: str) -> tuple[list[str], dict, list[str], list[str], list[Run]]:
        with self.db.session() as s:
            st = s.get(Study, study_id)
        objs = self.studies.objectives(st)
        keys, ranges, done = self.studies.dataset(st, outputs=objs)
        others = [k for k, _u, _b in PRODUCTS[st.product].kpi_columns if k not in objs]
        outputs = objs + [k for k in others
                          if all(_num(r.kpis.get(k)) and reliable(PRODUCTS[st.product].screening, r.kpis, [k]) for r in done)]
        return keys, ranges, outputs[:MAX_OUTPUTS], objs, done

    def train(self, user: str, study_id: str, kind: str = "gp") -> Surrogate:
        """Check the study has enough data, record the surrogate and fit it (in the background)."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        st = self.studies.get(user, study_id, "edit")
        if kind.startswith("field-"):
            keys, ranges, done = self.fields.training_set(st)  # fails early
            outputs, objs = ["Cp"], []
            worker = "api" if kind == "field-pod" else (
                f"ssh:{h}" if (h := os.environ.get("SIMKIVO_SURROGATE_HOST")) else "local")
        else:
            keys, ranges, outputs, objs, done = self._training_set(study_id)  # fails early
            if not outputs:
                raise ValueError("the study's runs have no numeric KPIs to learn")
            worker = "api" if kind == "gp" else self.worker_factory().name
        with self.db.session() as s:
            sg = Surrogate(study_id=study_id, owner_id=user, kind=kind, status="training",
                           inputs=keys, ranges=ranges, outputs=outputs, objectives=objs,
                           training_run_ids=[r.id for r in done], metrics={}, cv={},
                           worker=worker, device="", trained_on={
                               **self._shared(done, keys), "x": _scaled(done, keys, ranges),
                               "left_out": self.studies.left_out(st, keys, done)})
            s.add(sg)
            s.commit()
            s.refresh(sg)
        if self.background:
            threading.Thread(target=self.fit, args=(sg.id,), daemon=True,
                             name=f"surrogate-{sg.id}").start()
        else:
            self.fit(sg.id)
        return sg

    def fit(self, sid: str) -> None:
        with self.db.session() as s:
            sg = s.get(Surrogate, sid)
        try:
            if sg.kind.startswith("field-"):
                t0 = time.monotonic()
                stored = self.fields.fit(sg)
                self._update(sid, status="ready", progress=None, seconds=round(time.monotonic() - t0, 2),
                             finished_at=_now(), **stored)
                log.info("surrogate %s (%s, %d runs) ready in %.1f s on %s", sid, sg.kind,
                         len(sg.training_run_ids), time.monotonic() - t0, stored["device"])
                return
            runs = {r.id: r for r in self.db.list(None, study_id=sg.study_id, limit=5000)}
            done = [runs[i] for i in sg.training_run_ids if i in runs]
            x = np.array([[(r.params[k] - sg.ranges[k][0]) / ((sg.ranges[k][1] - sg.ranges[k][0]) or 1.0)
                           for k in sg.inputs] for r in done])
            y = np.array([[float(r.kpis[k]) for k in sg.outputs] for r in done])
            t0 = time.monotonic()
            if sg.kind == "gp":
                cv = cross_validate(x, y)
                model, device = GPModel.train(x, y), "cpu (API)"
            else:
                out = self.worker_factory().run(
                    {"x": x.tolist(), "y": y.tolist(), "folds": [f.tolist() for f in folds(len(x))],
                     "device": os.environ.get("SIMKIVO_SURROGATE_DEVICE", "auto"), "seed": 1,
                     **gpu_request(), **NN})
                cv = np.array([[np.nan if v is None else v for v in row] for row in out["cv"]], float)
                model = NNModel.from_worker(out["model"])
                device = f"{out['device']}, torch {out['torch']}"
            self.dir.mkdir(parents=True, exist_ok=True)
            np.savez(self.dir / f"{sid}.npz", **model.arrays())
            self._update(sid, status="ready", metrics=metrics(y, cv, sg.outputs),
                         cv={r.id: {k: None if not np.isfinite(cv[i, j]) else float(cv[i, j])
                                    for j, k in enumerate(sg.outputs)} for i, r in enumerate(done)},
                         device=device, seconds=round(time.monotonic() - t0, 2), finished_at=_now())
            log.info("surrogate %s (%s, %d runs) ready in %.1f s on %s", sid, sg.kind, len(done),
                     time.monotonic() - t0, device)
        except Exception as e:  # noqa: BLE001 - recorded on the surrogate
            log.warning("surrogate %s failed: %s", sid, e)
            self._update(sid, status="failed", error=str(e)[:2000], finished_at=_now())

    def training_runs(self, sg: Surrogate) -> list[Run]:
        """The runs it learnt from that still exist, oldest first."""
        runs = [r for i in sg.training_run_ids if (r := self.db.get(i)) is not None]
        return sorted(runs, key=lambda r: r.created_at)

    @staticmethod
    def _shared(runs: list[Run], inputs: list[str]) -> dict:
        return {"options": runs[-1].options, "fixed": background(runs, inputs)[0],
                "mesher_version": mesher_version(runs[-1])}

    def trained_on(self, sg: Surrogate) -> dict | None:
        """The options and other parameters of its training runs ({options, fixed, ...}); None:
        they differ in their conditions or in parameters that are no inputs, or it is not known any more."""
        if sg.trained_on:
            if "mesher_version" in sg.trained_on:
                return sg.trained_on
            # from before versions were told apart (0.9.0): what its runs say
            runs = self.training_runs(sg)
            versions = {mesher_version(r) for r in runs}
            if len(runs) < len(sg.training_run_ids) or len(versions) != 1:
                return None
            return {**sg.trained_on, "mesher_version": versions.pop()}
        runs = self.training_runs(sg)
        if not runs or len(runs) < len(sg.training_run_ids) or len(split(runs)) > 1 \
                or len(split_params(runs, sg.inputs)) > 1:
            return None
        return self._shared(runs, sg.inputs)

    def cautions(self, st: Study, sg: Surrogate) -> list[str]:
        """What a prediction of the model must not be taken for."""
        screening = PRODUCTS[st.product].screening
        if screening is None:
            return []
        unsure = [set(screening.unsure(r.kpis)) & set(sg.outputs) for r in self.training_runs(sg)]
        # a new model learns from none; one of an earlier version may have
        n, keys = sum(map(bool, unsure)), sorted(set().union(*unsure))
        return ([f"in {n} of its {len(unsure)} training runs, {', '.join(keys)} is not reliable (it depends on the mesh)"]
                if n else []) + [screening.text]

    def screen_objectives(self, st: Study, sg: Surrogate) -> list[str]:
        """What designs are picked by: the study's objectives where the model knows them all, else
        those it was trained for."""
        objs = self.studies.objectives(st)
        return objs if objs and all(o in sg.outputs for o in objs) else list(sg.objectives)

    # use ------------------------------------------------------------------------------------

    def model(self, sg: Surrogate) -> GPModel | NNModel:
        if sg.kind.startswith("field-"):
            raise ValueError("a field surrogate predicts surface fields: use its field view (predict_field)")
        if sg.status != "ready":
            raise ValueError(f"surrogate {sg.id} is {sg.status}" + (f": {sg.error}" if sg.error else ""))
        with self._lock:
            if sg.id not in self._cache:
                with np.load(self.dir / f"{sg.id}.npz") as f:
                    self._cache[sg.id] = MODELS[sg.kind].from_arrays(dict(f))
                while len(self._cache) > 8:
                    self._cache.pop(next(iter(self._cache)))
            return self._cache[sg.id]

    def _x_train(self, sg: Surrogate) -> np.ndarray:
        x = (sg.trained_on or {}).get("x")
        if not x:  # made before they were kept
            runs = {r.id: r for r in self.db.list(None, study_id=sg.study_id, limit=5000)}
            x = _scaled([runs[i] for i in sg.training_run_ids if i in runs], sg.inputs, sg.ranges)
        if not x:
            raise ValueError("the surrogate's training runs no longer exist, so it is not known where its "
                             "predictions hold: train a new surrogate")
        return np.array(x, float)

    def trust_of(self, sg: Surrogate, xs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(novelty, extrapolated) of scaled designs against the surrogate's training runs."""
        return trust(xs, self._x_train(sg))

    def _predict_x(self, sg: Surrogate, xs: np.ndarray) -> list[dict]:
        mean, sd = self.model(sg).predict(xs)
        novelty, extra = trust(xs, self._x_train(sg))
        return [{"pred": {k: [float(mean[i, j]), float(sd[i, j])] for j, k in enumerate(sg.outputs)},
                 "novelty": round(float(novelty[i]), 3), "extrapolated": bool(extra[i])}
                for i in range(len(xs))]

    def predict(self, user: str, study_id: str, sid: str, designs: list[dict]) -> list[dict]:
        """Per design ({parameter: value} for every input): {params, pred: {KPI: [mean, sd]},
        novelty, extrapolated}."""
        sg = self.get(user, study_id, sid)
        if not designs:
            return []
        rows = []
        for i, d in enumerate(designs, 1):
            if missing := [k for k in sg.inputs if not isinstance(d.get(k), (int, float))]:
                raise ValueError(f"design {i} lacks {missing} (the surrogate's inputs: {sg.inputs})")
            rows.append([(float(d[k]) - sg.ranges[k][0]) / ((sg.ranges[k][1] - sg.ranges[k][0]) or 1.0)
                         for k in sg.inputs])
        out = self._predict_x(sg, np.array(rows))
        return [{"params": {k: d[k] for k in sg.inputs}} | p for d, p in zip(designs, out, strict=True)]

    def screen(self, user: str, study_id: str, sid: str, n: int = 20000, seed: int = 1, top: int = 10,
               valid: Callable[[dict], bool] | None = None) -> dict:
        """Predict n random designs inside the trained ranges and pick the best `top` (spread along
        the predicted Pareto front for two objectives; not closer than MIN_GAP to each other), by
        the study's objectives and among designs that probably (feasible_p >= 0.5) meet its
        constraints, for a screening product with what another mesh can change to spare; while none does,
        those that come closest to it."""
        sg = self.get(user, study_id, sid)
        if not 1 <= n <= MAX_SCREEN:
            raise ValueError(f"n must be between 1 and {MAX_SCREEN}")
        if not 1 <= top <= 30:
            raise ValueError("top must be between 1 and 30")
        model = self.model(sg)
        rng = np.random.default_rng(seed)
        xs = rng.random((n, len(sg.inputs)))
        t0 = time.perf_counter()
        mean, sd = model.predict(xs)
        ms = (time.perf_counter() - t0) * 1000
        novelty, extra = trust(xs, self._x_train(sg))
        st = self.studies.get(user, study_id)
        better = PRODUCTS[st.product].better
        cons = self.studies.constraints(st)
        known = [c for c in cons if c["kpi"] in sg.outputs]
        cols = [sg.outputs.index(c["kpi"]) for c in known]
        prob, broken = constraint_probability(mean[:, cols], sd[:, cols], with_margin(PRODUCTS[st.product].screening, known))
        trusted = ~np.asarray(extra, bool)  # designs beyond the training runs are never picked
        among = np.flatnonzero(trusted & (prob >= 0.5))
        objs = self.screen_objectives(st, sg)  # none: nothing to pick, but the sample and sensitivities still help
        f = mean[:, [sg.outputs.index(o) for o in objs]] * np.array(
            [1.0 if better[o] == "lower" else -1.0 for o in objs])  # minimised
        if len(objs) == 2:
            front = [int(among[i]) for i in pareto_front(f[among])]
            # evenly along the front first; denser points of it, then the rest, stand in for
            # designs that are invalid or too close to one already chosen
            order = list(dict.fromkeys(front[round(i)] for k in (top, 4 * top)
                                       for i in np.linspace(0, len(front) - 1, min(len(front), k))))
            seen = set(order)
            order += [i for i in among[np.argsort(f[among, 0])] if i not in seen]
        else:
            front, order = [], list(among[np.argsort(f[among, 0])]) if objs else []
        lo = np.array([sg.ranges[k][0] for k in sg.inputs])
        span = np.array([sg.ranges[k][1] - sg.ranges[k][0] for k in sg.inputs])

        def params(i: int) -> dict:
            return {k: round(float(v), 4) for k, v in zip(sg.inputs, lo + xs[i] * span, strict=True)}

        trained = self.trained_on(sg)
        fixed = trained["fixed"] if trained else {}

        def pick_from(order: list[int]) -> tuple[list[int], bool]:
            """The first `top` valid designs that are not too close; whether all could be looked at."""
            chosen: list[int] = []
            checked = 0
            for i in order:
                if len(chosen) >= top:
                    break
                if any(np.linalg.norm(xs[i] - xs[j]) < MIN_GAP for j in chosen):
                    continue
                if checked >= MAX_CHECKS:
                    return chosen, False
                checked += 1
                if valid is None or valid({**fixed, **params(i)}):
                    chosen.append(int(i))
            return chosen, True

        chosen, complete = pick_from(order)
        status = "ok"
        if objs and not chosen:
            if known:  # no valid design probably meets the constraints: the closest valid ones
                # by their predicted means, the more probable first where those are alike
                rest = np.flatnonzero(trusted & (prob < 0.5))
                chosen, complete2 = pick_from(list(rest[np.lexsort((-prob[rest], broken[rest]))]))
                complete = complete and complete2
            status = "closest" if chosen else "none_valid" if complete else "check_limit"
        pick = rng.choice(n, min(n, SAMPLE), replace=False)
        return {
            "surrogate_id": sg.id, "n": n, "predict_ms": round(ms, 1), "objectives": objs,
            # ok | closest (none meets the constraints) | none_valid (every design lies outside the
            # trained data or is no valid shape) | check_limit (stopped after MAX_CHECKS shapes)
            "status": status,
            # false: shapes were left unchecked (MAX_CHECKS), so a better valid design may exist
            "all_checked": complete,
            # whether a trial may check its designs: its training conditions are known and one
            "can_check": trained is not None and trained["mesher_version"] == installed_version(st.product, trained["options"]),
            "cautions": self.cautions(st, sg),
            # set when the model lacks one of the study's objectives (train again to use them)
            "study_objectives": want if (want := self.studies.objectives(st)) != objs else None,
            "with_margin": any(m != c for m, c in zip(with_margin(PRODUCTS[st.product].screening, known), known, strict=True)),
            "constraints": known, "unchecked_constraints": [c for c in cons if c not in known],
            "feasible_designs": len(among) if known else None,
            "training_conditions": [{"label": c["label"], "runs": len(c["run_ids"])}
                                    for c in describe(self.training_runs(sg))],
            "inputs": sg.inputs, "outputs": sg.outputs,
            "designs": [{"params": params(i),
                         "pred": {k: [float(mean[i, j]), float(sd[i, j])] for j, k in enumerate(sg.outputs)},
                         "novelty": round(float(novelty[i]), 3), "extrapolated": bool(extra[i]),
                         **({"feasible_p": round(float(prob[i]), 3)} if known else {})}
                        for i in chosen],
            "front_size": len(front),
            "sample": {"params": np.round(lo + xs[pick] * span, 6).tolist(),
                       "outputs": [[float(v) for v in mean[i]] for i in pick]},
            "sensitivity": {o: dict(zip(sg.inputs, sensitivity(xs, mean[:, sg.outputs.index(o)]).tolist(),
                                        strict=True)) for o in (objs or sg.outputs[:2])},
        }

    def verification(self, sg: Surrogate) -> list[dict]:
        """Designs checked with the solver: the surrogate's prediction next to the computed KPIs."""
        out = []
        for t in self.studies.trials(sg.study_id):
            if t.kind != "surrogate" or t.spec.get("surrogate_id") != sg.id:
                continue
            runs = self.db.list(None, study_id=sg.study_id, trial_id=t.id, limit=500)
            for i, patch in enumerate(t.spec.get("designs") or []):
                run = next((r for r in runs if all(
                    abs(r.params[k] - v) <= 1e-9 * max(1, abs(v))
                    if isinstance(v, (int, float)) and isinstance(r.params.get(k), (int, float)) else r.params.get(k) == v
                    for k, v in patch.items())), None)
                preds = t.spec.get("predictions") or []
                pred = preds[i] if i < len(preds) else {}
                row = {"trial_seq": t.seq, "design": i + 1, "params": patch,
                       "run_id": run.id if run else None, "state": run.state if run else None,
                       "pred": {k: v for k, v in pred.items() if isinstance(v, list)},
                       "actual": {}, "error_pct": {}}
                if run is not None and run.state == "COMPLETED":
                    for k, (m, _sd) in row["pred"].items():
                        a = run.kpis.get(k)
                        if isinstance(a, (int, float)) and not isinstance(a, bool):
                            row["actual"][k] = a
                            row["error_pct"][k] = round((m - a) / abs(a) * 100, 2) if a else None
                out.append(row)
        return out

    def detail(self, user: str, study_id: str, sid: str) -> dict:
        sg = self.get(user, study_id, sid)
        return sg.to_dict() | {"verification": self.verification(sg)}
