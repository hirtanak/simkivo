"""AutoSim export: a study's time histories as an AutoSim problem (trajectories.npz, draft.json,
the shared scoring as custom metrics, and a manifest), plus the GP / POD+GP baselines scored the
same way. AutoSim itself runs outside Simkivo; this only writes files.

What goes in (design memo 15.5): the completed runs of the given studies only (never a search by
product), unless runs outside any study are asked for explicitly. Runs of one study must share the
load case (else an error, or the differing numbers become scalars when mixing is allowed). Every
history is checked before interpolation (fields present, finite, time increasing, covering the
whole grid); a run that fails is left out with the reason. Runs of the same design stay together
(same split side) unless only the oldest is kept. The split is stratified by the product's design
group. The grid's peak / crush are compared with the solver's KPIs and differences above 1 % are
warned about, since a smoothed teacher value shifts every model's error.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from sqlalchemy import select

from . import scoring
from .conditions import describe, flatten, mesher_version, run_condition_id
from .db import Database, Run, Study
from .products import PRODUCTS, Product, Trajectory

SCHEMA = "simkivo-autosim-export/1"
SOURCES = ("csv", "series")
DEDUP = ("none", "oldest")
FRACTIONS = {"train": 0.6, "val": 0.2, "test": 0.2}
SPLITS = ("train", "val", "test")
INTERP_WARN = 0.01  # relative difference between the grid's and the solver's KPI
METRICS_FILE = "simkivo_metrics.py"
SCORING_SOURCE = Path(scoring.__file__)


@dataclass
class Export:
    product: str
    arrays: dict[str, np.ndarray]
    draft: dict
    manifest: dict
    metrics_source: str
    warnings: list[str] = field(default_factory=list)


# --- which runs -------------------------------------------------------------------------------

def collect(db: Database, study_ids: list[str], product: str | None = None,
            include_unassigned: bool = False) -> tuple[str, list[Run], list[Study]]:
    """The completed runs of the studies (and, when asked, of no study), oldest first."""
    with db.session() as s:
        studies = [s.get(Study, sid) for sid in study_ids]
        if missing := [sid for sid, st in zip(study_ids, studies, strict=True) if st is None]:
            raise KeyError(f"no study {', '.join(missing)}")
        products = {st.product for st in studies if st is not None} | ({product} if product else set())
        if include_unassigned and not product:
            raise ValueError("runs outside any study need the product named (--product)")
        if len(products) != 1:
            raise ValueError(f"one product per export (got {', '.join(sorted(products)) or 'none'})")
        (name,) = products
        q = select(Run).where(Run.product == name, Run.state == "COMPLETED")
        cond = Run.study_id.in_(study_ids) if study_ids else None
        if include_unassigned:
            cond = Run.study_id.is_(None) if cond is None else (cond | Run.study_id.is_(None))
        if cond is None:
            raise ValueError("name at least one study, or ask for the runs outside any study")
        runs = list(s.scalars(q.where(cond).order_by(Run.created_at)))
    return name, runs, [st for st in studies if st is not None]


# --- checks and the grid ----------------------------------------------------------------------

def _history(tr: Trajectory, res: Path, options: dict, source: str) -> tuple[dict | None, str | None]:
    """The fields on the common grid, or why the run is left out."""
    try:
        a = tr.read(res, options, source)
    except Exception as e:  # noqa: BLE001 - an unreadable history excludes the run, with the reason
        return None, f"history not readable ({type(e).__name__}: {e})"
    if not a:
        return None, f"no time history (source {source})"
    missing = [f for f in [tr.time, *tr.fields] if f not in a]
    if missing:
        return None, (f"no {', '.join(missing)} in the history (expected {tr.time} and "
                      f"{', '.join(tr.fields)}: other names mean other units)")
    t = np.asarray(a[tr.time], float)
    bad = []
    if len(t) < 2 or not np.all(np.diff(t) > 0):
        bad.append("time not increasing")
    end = (tr.frames - 1) * tr.dt
    if len(t) and not (t[0] <= 1e-9 and t[-1] >= end - 1e-9):
        bad.append(f"covers {t[0]:g}-{t[-1]:g} {tr.time_unit} only (grid 0-{end:g})")
    bad += [f"{f} not finite" for f in tr.fields if not np.all(np.isfinite(np.asarray(a[f], float)))]
    bad += [f"{f} and time differ in length" for f in tr.fields if len(np.asarray(a[f])) != len(t)]
    if bad:
        return None, "; ".join(bad)
    grid = np.arange(tr.frames) * tr.dt
    return {f: np.interp(grid, t, np.asarray(a[f], float)) for f in tr.fields}, None


def _choices(groups: list[dict]) -> str:
    return "; ".join(f"{g['id']} ({g['label'] or 'all'}, {len(g['run_ids'])} runs)" for g in groups)


def _condition_scalars(conds: list[dict]) -> list[str]:
    """The condition entries that differ between runs; numbers only (else no export)."""
    flat = [flatten(c) for c in conds]
    keys = sorted({k for f in flat for k in f})
    differ = [k for k in keys if len({json.dumps(f.get(k)) for f in flat}) > 1]
    if bad := [k for k in differ if not all(isinstance(f.get(k), (int, float))
                                            and not isinstance(f.get(k), bool) for f in flat)]:
        raise ValueError(f"the runs differ in {', '.join(bad)}, which is not a number: export "
                         "each condition separately")
    return differ


def _split_stratified(designs: list[tuple[str, str]], seed: int,
                      fractions: dict[str, float]) -> dict[str, str]:
    """design id -> split; designs (id, group) are shuffled within each group, at least one per
    group goes to train and, from two designs on, one to val."""
    rng = np.random.default_rng(seed)
    by_group: dict[str, list[str]] = defaultdict(list)
    for did, g in designs:
        by_group[g].append(did)
    out: dict[str, str] = {}
    for g in sorted(by_group):
        ids = list(by_group[g])
        rng.shuffle(ids)
        n = len(ids)
        n_val = max(1, round(n * fractions["val"])) if n >= 2 else 0
        n_test = round(n * fractions["test"]) if n >= 3 else 0
        while n - n_val - n_test < 1:
            n_test -= 1
        for i, did in enumerate(ids):
            out[did] = "val" if i < n_val else "test" if i < n_val + n_test else "train"
    return out


def _split_file(path: Path, runs: list[Run], design_of: dict[str, str]) -> dict[str, str]:
    """design id -> split from a JSON {run_id: train | val | test}; a design's runs must agree."""
    labels = json.loads(Path(path).read_text())
    out: dict[str, str] = {}
    for r in runs:
        lab = labels.get(r.id)
        if lab not in SPLITS:
            raise ValueError(f"the split file gives run {r.id} {lab!r} (train, val or test needed)")
        did = design_of[r.id]
        if out.setdefault(did, lab) != lab:
            raise ValueError(f"runs of the same design ({did}) are on different sides of the split")
    return out


# --- the export -------------------------------------------------------------------------------

def build(product: str, runs: list[Run], data_dir: Path, *, studies: list[str] | None = None,
          include_unassigned: bool = False, source: str = "csv", dedup: str = "none",
          split: str = "stratified", seed: int = 0, allow_mixed: bool = False,
          condition: str | None = None) -> Export:
    """condition: only the runs of one condition (`id` in the study's conditions)."""
    prod: Product = PRODUCTS[product]
    tr = prod.trajectory
    if tr is None:
        raise ValueError(f"{product} has no time histories for trajectory models")
    if source not in SOURCES or dedup not in DEDUP:
        raise ValueError(f"source must be one of {SOURCES}, dedup one of {DEDUP}")
    groups = describe(runs, single=True)
    if condition:
        runs = [r for r in runs if run_condition_id(r) == condition]
        if not runs:
            raise ValueError(f"no run has the condition {condition!r}: " + _choices(groups))
    elif len({mesher_version(r) for r in runs}) > 1:  # not even as a scalar: it is no number of the case
        raise ValueError("the runs were meshed with different versions of the mesher, whose results are not "
                         "mixed: export one condition, " + _choices(groups))
    excluded: list[dict] = []
    kept: list[tuple[Run, dict, dict[str, float], tuple[str, str], dict]] = []
    for r in runs:
        try:
            sc = tr.scalars(r.params)
        except ValueError as e:
            excluded.append({"run_id": r.id, "reason": f"design not representable: {e}"})
            continue
        y, why = _history(tr, data_dir / "runs" / r.id / "results", r.options, source)
        if y is None:
            excluded.append({"run_id": r.id, "reason": why})
            continue
        cond = {"options": tr.condition(r.options), "solver": r.build_info.get("solver")}
        if version := mesher_version(r):
            cond["mesher_version"] = version
        kept.append((r, y, sc, tr.groups(r.params), cond))
    if not kept:
        raise ValueError("no run with a usable time history" + (
            f" ({excluded[0]['reason']}, ...)" if excluded else ""))

    # one load case, unless the differences become scalars
    cond_keys: list[str] = []
    if len({json.dumps(c, sort_keys=True) for *_, c in kept}) > 1:
        cond_keys = _condition_scalars([c for *_, c in kept])
        if not allow_mixed:
            raise ValueError(f"the runs differ in {', '.join(cond_keys)}: export each condition "
                             "separately, or allow mixing to give them as scalars")

    # designs: same params and condition; oldest first (runs come ordered by creation)
    design_of: dict[str, str] = {}
    members: dict[str, list[Run]] = defaultdict(list)
    ids: dict[str, str] = {}
    for r, *_, cond in kept:
        key = json.dumps([r.params, cond], sort_keys=True)
        did = ids.setdefault(key, f"d{len(ids):03d}")
        design_of[r.id] = did
        members[did].append(r)
    if dedup == "oldest":
        drop = {r.id: did for did, rs in members.items() for r in rs[1:]}
        for rid, did in drop.items():
            excluded.append({"run_id": rid, "reason": f"duplicate of {members[did][0].id} (dedup oldest)"})
        kept = [k for k in kept if k[0].id not in drop]
    runs_kept = [k[0] for k in kept]
    group_of = {design_of[r.id]: g[0] for r, _, _, g, _ in kept}

    if split == "stratified":
        side = _split_stratified(list(group_of.items()), seed, FRACTIONS)
    elif split.startswith("file:"):
        side = _split_file(Path(split[5:]), runs_kept, design_of)
    else:
        raise ValueError("split must be 'stratified' or 'file:<path>'")

    warnings: list[str] = []
    rows = []
    for r, y, _sc, (g, sub), _cond in kept:
        check = {}
        for k, f in tr.kpi_checks.items():
            ref = r.kpis.get(k)
            if isinstance(ref, (int, float)) and ref:
                check[k] = float(y[f].max() / ref - 1)
                if abs(check[k]) > INTERP_WARN:
                    warnings.append(f"run {r.id}: {k} on the grid differs from the solver's by "
                                    f"{check[k]:+.2%}")
        rows.append({"run_id": r.id, "study_id": r.study_id, "design_id": design_of[r.id],
                     "group": g, "subgroup": sub, "split": side[design_of[r.id]],
                     "interp_vs_kpi": check,
                     "kpis": {k: v for k, v in r.kpis.items() if not k.startswith("_")}})

    duplicates = []
    for did, rs in members.items():
        if len(rs) < 2:
            continue
        spread = {}
        for k in tr.kpi_checks:
            vals = [x.kpis.get(k) for x in rs if isinstance(x.kpis.get(k), (int, float))]
            if len(vals) > 1:
                spread[k] = float((max(vals) - min(vals)) / abs(np.mean(vals)))
        duplicates.append({"design_id": did, "run_ids": [x.id for x in rs], "kpi_spread": spread})

    scalar_names = list(kept[0][2])
    arrays: dict[str, np.ndarray] = {f: np.stack([y[f] for _, y, *_ in kept]) for f in tr.fields}
    for n in scalar_names:
        arrays[n] = np.array([sc[n] for _, _, sc, *_ in kept], float)
    cond_names = []
    for k in cond_keys:
        name = "cond_" + k.replace("options.", "").replace(".", "_")
        cond_names.append(name)
        arrays[name] = np.array([flatten(c)[k] for *_, c in kept], float)
    arrays["split_label"] = np.array([row["split"] for row in rows])
    arrays["design_group"] = np.array([row["group"] for row in rows])
    arrays["design_subgroup"] = np.array([row["subgroup"] for row in rows])
    arrays["design_id"] = np.array([row["design_id"] for row in rows])
    arrays["run_id"] = np.array([row["run_id"] for row in rows])

    metrics_source = metrics_file(tr)
    fields = list(tr.fields)
    counts = Counter(row["split"] for row in rows)
    manifest = {
        "schema": SCHEMA,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "product": product,
        "studies": studies or [],
        "include_unassigned": include_unassigned,
        "source": source, "dedup": dedup,
        "split": {"method": split if split == "stratified" else "file", "seed": seed,
                  "fractions": FRACTIONS if split == "stratified" else None,
                  "by": "design group", "counts": {s: counts.get(s, 0) for s in SPLITS}},
        "grid": {"time": tr.time, "unit": tr.time_unit, "dt": tr.dt, "frames": tr.frames,
                 "window": tr.window},
        "fields": tr.fields, "scalars": scalar_names + cond_names,
        "condition": kept[0][4] if not cond_keys else {"differs": cond_keys},
        "runs": rows, "excluded": excluded, "duplicates": duplicates, "warnings": warnings,
        "data": {"run_ids_sha256": _sha(json.dumps([row["run_id"] for row in rows]).encode()),
                 "arrays_sha256": arrays_sha256(arrays)},
        "scoring": {"file": METRICS_FILE, "scoring_sha256": _sha(SCORING_SOURCE.read_bytes()),
                    "file_sha256": _sha(metrics_source.encode()), "names": scoring.NAMES,
                    "worst": scoring.WORST, "gates": {**scoring.GATES, **tr.gates},
                    "min_group": scoring.MIN_GROUP},
    }
    draft = _draft(prod, tr, kept[0][0].options, fields, scalar_names + cond_names)
    return Export(product, arrays, draft, manifest, metrics_source, warnings)


def metrics_file(tr: Trajectory) -> str:
    """scoring.py unchanged, then the product's field roles and gates."""
    fields = list(tr.fields)
    roles = {r: fields.index(f) for r, f in tr.roles.items()}
    return (SCORING_SOURCE.read_text() + "\n\n# set by the Simkivo export for this product\n"
            f"configure(crush={roles['crush']}, force={roles['force']}, energy={roles['energy']}, "
            f"gates={tr.gates!r})\n")


def _draft(prod: Product, tr: Trajectory, options: dict, fields: list[str], scalars: list[str]) -> dict:
    gates = {**scoring.GATES, **tr.gates}
    n = scoring.NAMES
    metric = [
        (n["force_rmse_kN"], "force_rmse", tr.fields[tr.roles["force"]], "Force RMSE", "mean"),
        (n["peak_force_rel"], "peak_force_err", "fraction", "Peak force rel. error", "mean"),
        (n["final_energy_rel"], "final_energy_err", "fraction", "Final energy rel. error", "mean"),
        (n["max_crush_rel"], "max_crush_err", "fraction", "Max crush rel. error", "mean"),
        (scoring.WORST, "max_crush_err", "fraction", "Max crush rel. error (worst design)", "max"),
    ]
    return {
        "schema": "autosim-problem/1",
        "id": f"{prod.name}_trajectories",
        "displayName": prod.title,
        "description": tr.problem(options),
        "fields": {f: {"unit": tr.fields[f]} for f in fields},
        "scalars": {s: {} for s in scalars},
        "dt": tr.dt,
        "windows": {"input": tr.window, "horizon": tr.frames - tr.window, "perTrajectory": "first"},
        "split": {"rule": "column", "key": "split_label"},
        "defaultMetric": n["force_rmse_kN"],
        "metrics": {"file": METRICS_FILE, "functions": [
            {"name": name, "function": fn, "direction": "lower", "unit": unit, "title": title,
             **({"aggregate": agg} if agg != "mean" else {})} for name, fn, unit, title, agg in metric]},
        "goal": {
            "question": "Can a compact, physically interpretable simulator predict the response of a "
                        "new design from its numbers?",
            "hypothesis": "",
            "criteria": [
                f"{n['peak_force_rel']} below {gates['peak']:g}",
                f"{n['max_crush_rel']} below {gates['crush']:g}",
                f"{scoring.WORST} below {gates['crush_worst']:g}: no design group may be left unmodelled",
                f"{n['final_energy_rel']} below {gates['energy']:g} (a consistency check, not a ranking term)",
                (f"among versions within these limits, the lower {n['force_rmse_kN']} wins (the objective "
                "encodes this)"),
            ],
        },
    }


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def arrays_sha256(arrays: dict[str, np.ndarray]) -> str:
    """The data version: a hash of the arrays' names, dtypes, shapes and bytes (npz files carry
    timestamps, so their own hash changes with every write)."""
    h = hashlib.sha256()
    for k in sorted(arrays):
        a = np.ascontiguousarray(arrays[k])
        h.update(f"{k}|{a.dtype.str}|{a.shape}|".encode())
        h.update(a.tobytes())
    return h.hexdigest()


def files(ex: Export) -> dict[str, bytes]:
    buf = io.BytesIO()
    np.savez(buf, **ex.arrays)
    dump = lambda d: (json.dumps(d, indent=1, ensure_ascii=False) + "\n").encode()
    return {"trajectories.npz": buf.getvalue(), "draft.json": dump(ex.draft),
            "simkivo_meta.json": dump(ex.manifest), METRICS_FILE: ex.metrics_source.encode()}


def write(ex: Export, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, data in files(ex).items():
        (out / name).write_bytes(data)
        paths.append(out / name)
    return paths


def zip_bytes(ex: Export) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files(ex).items():
            z.writestr(name, data)
    return buf.getvalue()


# --- reading a bundle back, baselines and scoring ----------------------------------------------

@dataclass
class Bundle:
    Y: np.ndarray  # [n, frames, fields]
    X: np.ndarray  # [n, scalars]
    split: np.ndarray
    group: np.ndarray
    subgroup: np.ndarray
    run_id: np.ndarray
    manifest: dict

    @property
    def window(self) -> int:
        return int(self.manifest["grid"]["window"])


def load(out: Path) -> Bundle:
    man = json.loads((out / "simkivo_meta.json").read_text())
    with np.load(out / "trajectories.npz") as d:
        Y = np.stack([d[f] for f in man["fields"]], -1)
        X = np.stack([d[s] for s in man["scalars"]], 1)
        return Bundle(Y, X, d["split_label"], d["design_group"], d["design_subgroup"], d["run_id"], man)


def configure_scoring(b: Bundle) -> None:
    fields = list(b.manifest["fields"])
    tr = PRODUCTS[b.manifest["product"]].trajectory
    assert tr is not None
    scoring.configure(**{r: fields.index(f) for r, f in tr.roles.items()}, gates=b.manifest["scoring"]["gates"])


def baseline_gp(Y: np.ndarray, X: np.ndarray, train: np.ndarray, at: np.ndarray, X_at: np.ndarray | None = None,
                modes: int = 8, window: int = 1, std: bool = False, force: bool = True) -> tuple:
    """GP on the KPIs (peak, crush, final energy) and POD (`modes`) + GP on the force history,
    trained on `train` rows, predicted for `at` rows (or the designs X_at). Inputs that do not vary
    in training are left out (a GP cannot scale them). Returns (kpi [m, 3], force [m, frames-window]),
    the force None when not `force`, and the KPIs' standard deviations [m, 3] last when `std`."""
    from .surrogate import GPModel

    T = Y[:, window:]
    tr = np.flatnonzero(train)
    keep = np.ptp(X[tr], axis=0) > 0
    # scaled to the training ranges, as GPModel's length-scale bounds (0.03-5) assume
    lo, span = X[tr][:, keep].min(0), np.ptp(X[tr][:, keep], axis=0)
    xs = ((X[at] if X_at is None else X_at)[:, keep] - lo) / span
    xt = (X[tr][:, keep] - lo) / span
    kp = np.array([scoring.kpis(T[i]) for i in tr])
    K, S = GPModel.train(xt, kp).predict(xs)
    if not force:
        return (K, None, S) if std else (K, None)
    F = T[tr, :, scoring.ROLES["force"]]
    mu = F.mean(0)
    _, _, Vt = np.linalg.svd(F - mu, full_matrices=False)
    cp, _ = GPModel.train(xt, (F - mu) @ Vt[:modes].T).predict(xs)
    return (K, mu + cp @ Vt[:modes], S) if std else (K, mu + cp @ Vt[:modes])


def score_rows(b: Bundle, rows: np.ndarray, pred: np.ndarray | None = None,
               kpi: np.ndarray | None = None, force: np.ndarray | None = None) -> list[dict]:
    """Per-design errors of `rows` (indices); pred [n_rows, frames-window, fields] or kpi / force."""
    out = []
    for j, i in enumerate(rows):
        truth = b.Y[i, b.window:]
        out.append(scoring.per_design(truth, pred[j] if pred is not None else None,
                                      tuple(kpi[j]) if kpi is not None else None,
                                      force[j] if force is not None else None))
    return out
