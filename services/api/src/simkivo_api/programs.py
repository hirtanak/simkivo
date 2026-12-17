"""Trajectory programs: AutoSim simulators imported into a study as a kind of model (design memo
15.6, 15.16).

The life of a program:
1. import (study editor)  the code is stored with the training data it was written for (an AutoSim
   export of the named studies, kept under <data>/programs/<id>/train) and checked statically. The
   code is never loaded in the API: loading a module runs it. A program that fails the check is
   kept as "rejected" and cannot be approved.
2. approve (admin)        after reading the code. A worker process (program_worker.py) calls `fit`
   once on the training rows and saves the numeric state it leaves; new processes then restore the
   state and roll out the val / test rows and the acceptance studies (computed runs the training
   data does not contain), from the true first frame and from the product's own first frame, and
   once more to see the result repeats. Scored by design group with the shared scoring.
3. enable (admin)         on the scores: only groups that pass the gates on the acceptance studies
   (with enough designs) are enabled. The code, state, input spec, runtime and this scope are bound
   into one hash; a change of any of them stops the program from predicting.
4. predict (study reader) in a new process, from the saved state (`fit` is not called again).
   Designs outside the enabled groups or the training ranges get a prediction marked out of scope.
   The GP / POD+GP baseline on the same training rows is returned next to it; models are never
   switched automatically (15.2).
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from sqlalchemy import select

from . import autosim, program_worker, scoring
from .db import Database, Run, TrajectoryProgram
from .products import PRODUCTS

if TYPE_CHECKING:
    from .studies import Studies

log = logging.getLogger(__name__)

WORKER = Path(program_worker.__file__)
FIT_TIMEOUT = float(os.environ.get("SIMKIVO_PROGRAM_FIT_TIMEOUT", "600"))
ROLLOUT_TIMEOUT = float(os.environ.get("SIMKIVO_PROGRAM_TIMEOUT", "120"))
MEMORY_MB = 4096
MAX_CODE = 200_000  # characters
MAX_PREDICT = 200
INITIAL_TOL = 0.005  # KPI change allowed when the first frame is the product's instead of the solver's
# attributes that read or write files, or reach the interpreter's insides
IO_ATTRS = {"load", "save", "savez", "savez_compressed", "savetxt", "loadtxt", "genfromtxt", "fromfile",
            "tofile", "memmap", "fromregex", "DataSource", "ctypeslib", "f2py", "distutils", "testing",
            "dump", "dumps", "show_config", "system", "popen"}
KPI_NAMES = ("peak_force", "max_crush", "final_energy")


class ProgramError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# --- the static check -------------------------------------------------------------------------

def static_check(code: str) -> dict:
    """{ok, errors, imports}: imports from program_worker.ALLOWED only (not its DENIED parts), no
    blocked builtins, no dunder names or attributes, no file / process attributes, getattr only with
    a literal public name, and top-level fit() and rollout()."""
    errors: list[str] = []
    imports: set[str] = set()
    if len(code) > MAX_CODE:
        return {"ok": False, "errors": [f"the code is longer than {MAX_CODE} characters"], "imports": []}
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return {"ok": False, "errors": [f"syntax error, line {e.lineno}: {e.msg}"], "imports": []}

    def bad(node: ast.AST, msg: str) -> None:
        errors.append(f"line {getattr(node, 'lineno', '?')}: {msg}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                imports.add(a.name)
                if program_worker.denied(a.name):
                    bad(node, f"import {a.name} is not allowed")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                bad(node, "relative import")
                continue
            mod = node.module or ""
            imports.add(mod)
            for a in node.names:
                if a.name == "*":
                    bad(node, f"from {mod} import *")
                elif program_worker.denied(mod) or program_worker.denied(f"{mod}.{a.name}") \
                        or a.name in IO_ATTRS or a.name.startswith("_"):
                    bad(node, f"from {mod} import {a.name} is not allowed")
        elif isinstance(node, ast.Name):
            if node.id in program_worker.BLOCKED_BUILTINS or node.id == "__import__":
                bad(node, f"{node.id} is not allowed")
            elif node.id.startswith("__") and node.id != "__name__":
                bad(node, f"name {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                bad(node, f"attribute {node.attr}")
            elif node.attr in IO_ATTRS:
                bad(node, f"attribute {node.attr} (files or processes)")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
            name = node.args[1] if len(node.args) > 1 else None
            if not (isinstance(name, ast.Constant) and isinstance(name.value, str)
                    and not name.value.startswith("_") and name.value not in IO_ATTRS):
                bad(node, "getattr needs a literal public attribute name")
    top = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    errors += [f"no top-level {fn}()" for fn in ("fit", "rollout") if fn not in top]
    return {"ok": not errors, "errors": errors, "imports": sorted(imports)}


# --- the worker -------------------------------------------------------------------------------

def run_worker(request: dict, timeout: float, python: str = sys.executable) -> dict:
    """program_worker.py in a new process, in an empty directory, with a minimal environment."""
    req = {"cpu_seconds": int(timeout) + 1, "memory_mb": MEMORY_MB, **request}
    env = {"PATH": "/usr/bin:/bin", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
           "MKL_NUM_THREADS": "1", "PYTHONHASHSEED": "0"}
    with tempfile.TemporaryDirectory(prefix="simkivo-program-") as cwd:
        try:
            p = subprocess.run([python, "-I", str(WORKER)], input=json.dumps(req), capture_output=True, check=False,
                               text=True, timeout=timeout, cwd=cwd, env=env)
        except subprocess.TimeoutExpired:
            raise ProgramError(f"the program ran longer than {timeout:g} s and was stopped") from None
    try:
        ans = json.loads(p.stdout)
    except json.JSONDecodeError:
        tail = (p.stderr or "").strip().splitlines()[-3:]
        raise ProgramError(f"the program's process ended without an answer (exit {p.returncode})"
                           + (f": {' | '.join(tail)}" if tail else "")) from None
    if "error" in ans:
        raise ProgramError(ans["error"])
    return ans


# --- the service ------------------------------------------------------------------------------

class Programs:
    def __init__(self, db: Database, studies: Studies, data_dir: Path) -> None:
        self.db, self.studies = db, studies
        self.dir = Path(data_dir) / "programs"
        self.data_dir = Path(data_dir)
        self.background = True  # tests fit inline
        self.python = sys.executable

    # records --------------------------------------------------------------------------------

    def list(self, user: str, study_id: str) -> list[TrajectoryProgram]:
        self.studies.get(user, study_id)
        with self.db.session() as s:
            return list(s.scalars(select(TrajectoryProgram).where(TrajectoryProgram.study_id == study_id)
                                  .order_by(TrajectoryProgram.created_at.desc())))

    def get(self, user: str, study_id: str, pid: str, need: str = "read") -> TrajectoryProgram:
        self.studies.get(user, study_id, need)
        with self.db.session() as s:
            p = s.get(TrajectoryProgram, pid)
        if p is None or p.study_id != study_id:
            raise KeyError(f"program {pid!r} not found in this study")
        return p

    def _update(self, pid: str, **fields: Any) -> TrajectoryProgram:
        with self.db.session() as s:
            p = s.get(TrajectoryProgram, pid)
            for k, v in fields.items():
                setattr(p, k, v)
            s.commit()
            s.refresh(p)
            return p

    def delete(self, user: str, study_id: str, pid: str) -> None:
        self.get(user, study_id, pid, "edit")
        with self.db.session() as s:
            s.delete(s.get(TrajectoryProgram, pid))
            s.commit()
        shutil.rmtree(self.dir / pid, ignore_errors=True)

    def interrupted(self) -> int:
        with self.db.session() as s:
            rows = list(s.scalars(select(TrajectoryProgram).where(TrajectoryProgram.status == "fitting")))
            for p in rows:
                p.status, p.error = "failed", "interrupted by a restart of the API"
            s.commit()
        return len(rows)

    # 1. import ------------------------------------------------------------------------------

    def import_program(self, user: str, study_id: str, name: str, code: str, *, source: str = "",
                       studies: list[str] | None = None, include_unassigned: bool = False,
                       product: str | None = None, history: str = "csv", dedup: str = "none",
                       split: str = "stratified", split_labels: dict[str, str] | None = None,
                       seed: int = 0, scalars: list[str] | None = None) -> TrajectoryProgram:
        """Store the code and its training data; nothing of the code runs."""
        self.studies.get(user, study_id, "edit")
        train_studies = list(dict.fromkeys([study_id, *(studies or [])]))
        for sid in train_studies[1:]:
            self.studies.get(user, sid)
        prod_name, runs, _ = autosim.collect(self.db, train_studies, product, include_unassigned)
        with tempfile.TemporaryDirectory() as tmp:
            if split_labels is not None:
                path = Path(tmp) / "split.json"
                path.write_text(json.dumps(split_labels))
                split = f"file:{path}"
            ex = autosim.build(prod_name, runs, self.data_dir, studies=train_studies,
                               include_unassigned=include_unassigned, source=history, dedup=dedup,
                               split=split, seed=seed)
        man = ex.manifest
        if "differs" in man["condition"]:
            raise ValueError("a program is trained on one load case; the runs differ in "
                             f"{', '.join(man['condition']['differs'])}")
        if not (ex.arrays["split_label"] == "train").any():
            raise ValueError("the export has no training rows")
        names = scalars or man["scalars"]
        if missing := [n for n in names if n not in man["scalars"]]:
            raise ValueError(f"no scalar {', '.join(missing)} in the export (it has {', '.join(man['scalars'])})")
        check = static_check(code)
        spec = {"product": prod_name, "fields": man["fields"], "scalars": names,
                "dt": man["grid"]["dt"], "window": man["grid"]["window"], "frames": man["grid"]["frames"],
                "options": man["condition"]["options"],
                "export": {"studies": train_studies, "include_unassigned": include_unassigned,
                           "source": history, "dedup": dedup, "split": man["split"]["method"],
                           "seed": seed, "counts": man["split"]["counts"]}}
        with self.db.session() as s:
            p = TrajectoryProgram(study_id=study_id, owner_id=user, name=name[:200], source=source[:200],
                                  code=code, code_sha256=_sha(code.encode()),
                                  status="imported" if check["ok"] else "rejected", static_check=check,
                                  input_spec=spec, data_version=man["data"]["arrays_sha256"])
            s.add(p)
            s.commit()
            s.refresh(p)
        autosim.write(ex, self.dir / p.id / "train")
        return p

    # 2. approve: fit once, evaluate ---------------------------------------------------------

    def approve(self, admin: str, study_id: str, pid: str, acceptance: list[str]) -> TrajectoryProgram:
        p = self.get(admin, study_id, pid)
        if p.status == "rejected":
            raise ProgramError("the program failed the static check and cannot be approved: "
                               + "; ".join(p.static_check.get("errors", [])))
        if p.status not in ("imported", "failed"):
            raise ProgramError(f"the program is {p.status}; approve runs it once, from imported")
        if not acceptance:
            raise ValueError("name the acceptance studies: computed runs the training data does not contain")
        for sid in acceptance:
            self.studies.get(admin, sid)
        b = autosim.load(self.dir / pid / "train")
        prod_name, runs, _ = autosim.collect(self.db, acceptance)
        if prod_name != p.input_spec["product"]:
            raise ValueError(f"the acceptance studies are {prod_name}, the program {p.input_spec['product']}")
        if overlap := sorted({r.id for r in runs} & {str(x) for x in b.run_id}):
            raise ValueError(f"acceptance runs are in the training data: {', '.join(overlap[:5])}")
        ex = autosim.build(prod_name, runs, self.data_dir, studies=acceptance,
                           source=p.input_spec["export"]["source"])
        if ex.manifest["condition"].get("options") != p.input_spec["options"]:
            raise ValueError("the acceptance runs have another load case than the training data")
        autosim.write(ex, self.dir / pid / "acceptance")
        p = self._update(pid, status="fitting", fit_approved_by=admin, acceptance_studies=acceptance,
                         error=None, validation={}, scope={}, approval_sha256="")
        if self.background:
            threading.Thread(target=self._fit_and_evaluate, args=(pid,), daemon=True,
                             name=f"program-{pid}").start()
        else:
            self._fit_and_evaluate(pid)
        return p

    def _rows(self, b: autosim.Bundle, sel: list[int], rows, initial: np.ndarray | None = None) -> list[dict]:
        w = b.window
        return [{"initial": (b.Y[i, :w] if initial is None else initial[j]).tolist(),
                 "scalars": b.X[i, sel].tolist()} for j, i in enumerate(rows)]

    def _fit_and_evaluate(self, pid: str) -> None:
        with self.db.session() as s:
            p = s.get(TrajectoryProgram, pid)
        try:
            spec = p.input_spec
            b = autosim.load(self.dir / pid / "train")
            a = autosim.load(self.dir / pid / "acceptance")
            autosim.configure_scoring(b)
            sel = [b.manifest["scalars"].index(n) for n in spec["scalars"]]
            sel_a = [a.manifest["scalars"].index(n) for n in spec["scalars"]]
            w, dt, n = b.window, float(spec["dt"]), int(spec["frames"]) - b.window
            train = [{"data_in": b.Y[i, :w].tolist(), "data_out": b.Y[i, w:].tolist(),
                      "scalars": b.X[i, sel].tolist(), "dt": dt} for i in np.flatnonzero(b.split == "train")]
            fit = run_worker({"mode": "fit", "code": p.code, "train": train}, FIT_TIMEOUT, self.python)
            state = json.dumps(fit["state"], sort_keys=True).encode()
            (self.dir / pid / "state.json").write_bytes(state)
            p = self._update(pid, runtime=fit["runtime"], state_sha256=_sha(state), summary=fit["summary"])

            # a new process: state restored, fit not called
            held = np.flatnonzero(b.split != "train")
            initial = np.array([self._initial(spec, rid) for rid in a.run_id]) if w == 1 else None
            designs = self._rows(b, sel, held) + self._rows(a, sel_a, range(len(a.run_id)))
            if initial is not None:
                designs += self._rows(a, sel_a, range(len(a.run_id)), initial[:, None, :])
            out = self._rollout(p, designs, n)
            again = self._rollout(p, self._rows(a, sel_a, range(len(a.run_id))), n)
            m = len(held)
            P_held, P_acc = out[:m], out[m:m + len(a.run_id)]
            P_init = out[m + len(a.run_id):] if initial is not None else None
            self._update(pid, status="evaluated",
                         validation=self._validation(b, a, sel, held, P_held, P_acc, P_init, again))
            log.info("program %s fitted in %.1f s and evaluated", pid, fit["seconds"])
        except Exception as e:  # noqa: BLE001 - recorded on the program
            log.warning("program %s failed: %s", pid, e)
            self._update(pid, status="failed", error=str(e)[:2000])

    def _initial(self, spec: dict, run_id: str) -> list[float]:
        tr = PRODUCTS[spec["product"]].trajectory
        with self.db.session() as s:
            r = s.get(Run, str(run_id))
        if tr is None or tr.initial is None:
            raise ProgramError(f"{spec['product']} gives no first frame for designs nobody computed")
        return tr.initial(r.params, spec["options"])

    def _rollout(self, p: TrajectoryProgram, designs: list[dict], n_steps: int,
                 runtime: dict | None = None) -> np.ndarray:
        state = json.loads((self.dir / p.id / "state.json").read_text())
        ans = run_worker({"mode": "rollout", "code": p.code, "state": state, "designs": designs,
                          "dt": float(p.input_spec["dt"]), "n_steps": n_steps, "runtime": runtime},
                         ROLLOUT_TIMEOUT, self.python)
        return np.array(ans["trajectories"], float)

    def _validation(self, b, a, sel, held, P_held, P_acc, P_init, again) -> dict:
        def by_group(bundle, rows, **pred):
            res = autosim.score_rows(bundle, np.asarray(rows), **pred)
            return {"groups": scoring.score(res, [str(bundle.group[i]) for i in rows]),
                    "subgroups": scoring.score(res, [str(bundle.subgroup[i]) for i in rows]),
                    "designs": [{"run_id": str(bundle.run_id[i]), "group": str(bundle.group[i]),
                                 "subgroup": str(bundle.subgroup[i]), **r} for i, r in zip(rows, res, strict=True)]}
        acc_rows = list(range(len(a.run_id)))
        out: dict = {"gates": dict(scoring.GATES), "min_group": scoring.MIN_GROUP}
        for split in ("val", "test"):
            rows = [i for i in held if b.split[i] == split]
            if rows:
                idx = [list(held).index(i) for i in rows]
                out[split] = by_group(b, rows, pred=P_held[idx])
        out["acceptance"] = {"program": by_group(a, acc_rows, pred=P_acc)}
        k, f = autosim.baseline_gp(b.Y, b.X[:, sel], b.split == "train", None,
                                   X_at=a.X[:, [a.manifest["scalars"].index(b.manifest["scalars"][j]) for j in sel]],
                                   window=b.window)
        out["acceptance"]["gp"] = by_group(a, acc_rows, kpi=k, force=f)
        out["repeat_identical"] = bool(np.array_equal(P_acc, again))
        if P_init is None:
            out["initial_check"] = {"ok": False, "reason": "the product gives no first frame"}
        else:
            diff = max(abs(x - y) / max(abs(y), 1e-9) for pi, pa in zip(P_init, P_acc, strict=True)
                       for x, y in zip(scoring.kpis(pi), scoring.kpis(pa), strict=True))
            out["initial_check"] = {"ok": bool(diff <= INITIAL_TOL), "max_kpi_change": float(diff),
                                    "tolerance": INITIAL_TOL}
        return out

    # 3. enable ------------------------------------------------------------------------------

    def enable(self, admin: str, study_id: str, pid: str, groups: list[str] | None = None) -> TrajectoryProgram:
        p = self.get(admin, study_id, pid)
        if p.status != "evaluated":
            raise ProgramError(f"the program is {p.status}; enable needs an evaluated program")
        v = p.validation
        if not v.get("repeat_identical"):
            raise ProgramError("two predictions of the same designs differed: fix the seed before enabling")
        if not v.get("initial_check", {}).get("ok"):
            raise ProgramError("the prediction changes when the first frame is the product's own "
                               f"({v.get('initial_check')}): designs nobody computed cannot be predicted")
        acc = v["acceptance"]["program"]["groups"]
        scope_groups = {}
        for g, s in acc.items():
            if g == "all":
                continue
            ok = s["verdict"] == "pass" and (groups is None or g in groups)
            scope_groups[g] = {"enabled": ok, "n": s["n"], "verdict": s["verdict"],
                               "reason": _reason(s) if s["verdict"] != "pass" else
                               ("accepted" if ok else "passed, not enabled by the administrator")}
        if groups and (bad := [g for g in groups if scope_groups.get(g, {}).get("verdict") != "pass"]):
            raise ProgramError(f"only groups that passed the acceptance can be enabled, not {', '.join(bad)}")
        if not any(x["enabled"] for x in scope_groups.values()):
            raise ProgramError("no design group passed the acceptance: nothing to enable")
        b = autosim.load(self.dir / pid / "train")
        tr_rows = b.split == "train"
        ranges = {n: [float(b.X[tr_rows, b.manifest["scalars"].index(n)].min()),
                      float(b.X[tr_rows, b.manifest["scalars"].index(n)].max())] for n in p.input_spec["scalars"]}
        scope = {"groups": scope_groups, "ranges": ranges}
        p = self._update(pid, scope=scope)
        return self._update(pid, status="enabled", enabled_by=admin, enabled_at=_now(),
                            approval_sha256=approval_hash(p))

    # 4. predict -----------------------------------------------------------------------------

    def verify(self, p: TrajectoryProgram) -> None:
        """Refuse a program whose code, state, spec, runtime or scope changed after approval."""
        if p.status != "enabled":
            raise ProgramError(f"the program is {p.status}, not enabled")
        state = self.dir / p.id / "state.json"
        why = []
        if _sha(p.code.encode()) != p.code_sha256:
            why.append("code")
        if not state.exists() or _sha(state.read_bytes()) != p.state_sha256:
            why.append("state")
        if approval_hash(p) != p.approval_sha256:
            why.append("approved settings")
        if why:
            raise ProgramError(f"the program's {', '.join(why)} changed after approval: approve it again")

    def predict(self, user: str, study_id: str, pid: str, designs: list[dict]) -> dict:
        p = self.get(user, study_id, pid)
        self.verify(p)
        if not 0 < len(designs) <= MAX_PREDICT:
            raise ValueError(f"1 to {MAX_PREDICT} designs")
        spec = p.input_spec
        prod = PRODUCTS[spec["product"]]
        tr = prod.trajectory
        b = autosim.load(self.dir / p.id / "train")
        autosim.configure_scoring(b)
        sel = [b.manifest["scalars"].index(n) for n in spec["scalars"]]
        rows, X = [], []
        for d in designs:
            params = prod.params.model_validate(d).model_dump()
            sc = tr.scalars(params)  # ValueError: not representable
            x = [float(sc[n]) for n in spec["scalars"]]
            g, sub = tr.groups(params)
            reasons = []
            gs = p.scope["groups"].get(g)
            if gs is None:
                reasons.append(f"group {g!r} was not in the acceptance evaluation")
            elif not gs["enabled"]:
                reasons.append(f"group {g!r}: {gs['reason']}")
            for n, v in zip(spec["scalars"], x, strict=True):
                lo, hi = p.scope["ranges"][n]
                if not lo - 1e-9 <= v <= hi + 1e-9:
                    reasons.append(f"{n} = {v:g} outside the training range {lo:g}-{hi:g}")
            rows.append({"params": params, "group": g, "subgroup": sub,
                         "initial": [tr.initial(params, spec["options"])], "reasons": reasons})
            X.append(x)
        n = int(spec["frames"]) - int(spec["window"])
        P = self._rollout(p, [{"initial": r["initial"], "scalars": x} for r, x in zip(rows, X, strict=True)],
                          n, runtime=p.runtime)
        k, f = autosim.baseline_gp(b.Y, b.X[:, sel], b.split == "train", None, X_at=np.array(X),
                                   window=b.window)
        val = p.validation["acceptance"]
        t = ((np.arange(n) + int(spec["window"])) * float(spec["dt"])).round(9).tolist()
        out = []
        for i, r in enumerate(rows):
            out.append({
                "params": r["params"], "group": r["group"], "subgroup": r["subgroup"],
                "out_of_scope": bool(r["reasons"]), "reasons": r["reasons"],
                "program": {"kpis": dict(zip(KPI_NAMES, scoring.kpis(P[i]), strict=True)),
                            "trajectory": {fld: P[i][:, j].tolist() for j, fld in enumerate(spec["fields"])},
                            "validation": val["program"]["groups"].get(r["group"])},
                "gp": {"kpis": dict(zip(KPI_NAMES, map(float, k[i]), strict=True)),
                       "force": f[i].tolist(), "validation": val["gp"]["groups"].get(r["group"])},
            })
        return {"program_id": p.id, "time": t, "time_unit": b.manifest["grid"]["unit"],
                "fields": spec["fields"], "units": {k: v for k, v in tr.fields.items()},
                "initial_unknown": list(tr.initial_unknown), "designs": out}


def _reason(s: dict) -> str:
    if s["verdict"] == "insufficient":
        return f"only {s['n']} designs in the acceptance ({scoring.MIN_GROUP} needed)"
    g = scoring.GATES
    parts = []
    if s["peak_force_rel"] > g["peak"]:
        parts.append(f"peak force {s['peak_force_rel']:.1%} (gate {g['peak']:.0%})")
    if s["max_crush_rel"] > g["crush"]:
        parts.append(f"crush mean {s['max_crush_rel']:.1%} (gate {g['crush']:.0%})")
    if s["max_crush_worst"] > g["crush_worst"]:
        parts.append(f"crush worst {s['max_crush_worst']:.1%} (gate {g['crush_worst']:.0%})")
    if s["final_energy_rel"] > g["energy"]:
        parts.append(f"final energy {s['final_energy_rel']:.1%} (gate {g['energy']:.0%})")
    return "failed the acceptance: " + ", ".join(parts)


def approval_hash(p: TrajectoryProgram) -> str:
    """What an approval stands for: code, state, input spec, runtime, training data and scope."""
    return _sha(json.dumps({"code": p.code_sha256, "state": p.state_sha256, "input_spec": p.input_spec,
                            "runtime": p.runtime, "data": p.data_version, "scope": p.scope},
                           sort_keys=True).encode())
