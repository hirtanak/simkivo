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
   (with enough designs) are enabled. A subgroup (crashbox: the faces holding the beads) with
   enough designs that fails is taken out of its group, which is judged on the rest, and stays out
   of scope; smaller subgroups follow their group. The code, state, input spec, runtime and this scope are bound
   into one hash; a change of any of them stops the program from predicting.
4. predict (study reader) in a new process, from the saved state (`fit` is not called again).
   Designs outside the enabled groups or the training ranges get a prediction marked out of scope.
   The GP / POD+GP baseline on the same training rows is returned next to it; models are never
   switched automatically (15.2).
5. combine (memo 20)       several programs of one study can be enabled for different groups (or, on
   its own, a subgroup that passed): one group or subgroup is served by one program at most, and
   enabling a program for a group another one serves is refused. Administrators can take groups off a
   program again (disable). The study's prediction sends each design to the program serving its group;
   the assignment is the administrators', fixed at enabling, and never chosen from the errors.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from sqlalchemy import select

from . import autosim, program_worker, scoring
from .conditions import UNKNOWN, mesher_version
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
MAX_POOL = 50_000  # random designs a proposal screens
POOL_CHUNK = 1000  # designs per worker process when screening (L3 V8: ~26 ms a design)
POOL_WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))  # worker processes at once when screening
PROPOSE_GAP = 0.15  # least distance between proposed designs, in scalars scaled to the pool's ranges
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
                       seed: int = 0, scalars: list[str] | None = None,
                       condition: str | None = None) -> TrajectoryProgram:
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
                               split=split, seed=seed, condition=condition)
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
                "options": man["condition"]["options"], "mesher_version": man["condition"].get("mesher_version"),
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

    def _trained_version(self, b: autosim.Bundle) -> str | None:
        found = {mesher_version(r) if (r := self.db.get(str(i))) else UNKNOWN for i in b.run_id}
        return found.pop() if len(found) == 1 else "mixed"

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
        # programs from before versions were told apart: what their training runs say
        trained = p.input_spec["mesher_version"] if "mesher_version" in p.input_spec else self._trained_version(b)
        if ex.manifest["condition"].get("mesher_version") != trained:
            raise ValueError(f"the acceptance runs were meshed with version {ex.manifest['condition'].get('mesher_version')} "
                             f"of the mesher, the training data with {trained}")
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

    def enable(self, admin: str, study_id: str, pid: str, groups: list[str] | None = None,
               subgroups: list[str] | None = None) -> TrajectoryProgram:
        """Enable the passing groups (all of them by default; [] for none) and, on their own, passing
        subgroups of groups this program is not enabled for (a program made for one bead face)."""
        p = self.get(admin, study_id, pid)
        if p.status != "evaluated":
            raise ProgramError(f"the program is {p.status}; enable needs an evaluated program")
        v = p.validation
        if not v.get("repeat_identical"):
            raise ProgramError("two predictions of the same designs differed: fix the seed before enabling")
        if not v.get("initial_check", {}).get("ok"):
            raise ProgramError("the prediction changes when the first frame is the product's own "
                               f"({v.get('initial_check')}): designs nobody computed cannot be predicted")
        # subgroups (the bead faces of crashbox) are judged when they have MIN_GROUP designs or more;
        # one that fails is taken out of its group and the group is judged on the rest. Smaller
        # subgroups (and those the acceptance never saw) follow their group
        acc = v["acceptance"]["program"]
        designs = acc["designs"]
        parent = {d["subgroup"]: d["group"] for d in designs}
        subs = {k: x for k, x in acc.get("subgroups", {}).items() if k in parent and k != parent[k]}
        failed = {k for k, x in subs.items() if x["verdict"] == "fail"}
        scope_groups = {}
        for g in sorted({d["group"] for d in designs}):
            rest = [d for d in designs if d["group"] == g and d["subgroup"] not in failed]
            s = scoring.summarize(rest) if rest else acc["groups"][g]  # all of it failed: as a whole
            ok = s["verdict"] == "pass" and (groups is None or g in groups)
            scope_groups[g] = {"enabled": ok, "n": s["n"], "verdict": s["verdict"],
                               "excluded_subgroups": sorted(k for k in failed if parent[k] == g),
                               "reason": _reason(s) if s["verdict"] != "pass" else
                               ("accepted" if ok else "passed, not enabled by the administrator")}
        if groups and (bad := [g for g in groups if scope_groups.get(g, {}).get("verdict") != "pass"]):
            raise ProgramError(f"only groups that passed the acceptance can be enabled, not {', '.join(bad)}")
        own = list(dict.fromkeys(subgroups or []))
        for k in own:
            if k not in subs:
                raise ProgramError(f"no subgroup {k!r} in the acceptance (it has {', '.join(sorted(subs)) or 'none'})")
            if subs[k]["verdict"] != "pass":
                raise ProgramError(f"only subgroups that passed the acceptance can be enabled, not {k}")
            if scope_groups[parent[k]]["enabled"]:
                raise ProgramError(f"subgroup {k!r} is already served with its group {parent[k]!r}")
        if not any(x["enabled"] for x in scope_groups.values()) and not own:
            raise ProgramError("no design group passed the acceptance: nothing to enable")
        scope_subs = {}
        for k, x in subs.items():
            g = parent[k]
            on = scope_groups[g]["enabled"] and k not in failed or k in own
            scope_subs[k] = {"group": g, "enabled": on, "n": x["n"], "verdict": x["verdict"],
                             "explicit": k in own,
                             "reason": "accepted on its own" if k in own else _reason(x) if k in failed else
                             f"too few designs to judge: follows group {g!r}" if x["verdict"] == "insufficient" else
                             "accepted" if on else f"group {g!r} is not enabled"}
        b = autosim.load(self.dir / pid / "train")
        scope = {"groups": scope_groups, "subgroups": scope_subs, "ranges": _ranges(b, p.input_spec["scalars"])}
        self._check_combination(study_id, p, scope)
        p = self._update(pid, scope=scope)
        return self._update(pid, status="enabled", enabled_by=admin, enabled_at=_now(),
                            approval_sha256=approval_hash(p))

    def _enabled(self, study_id: str, but: str | None = None) -> list[TrajectoryProgram]:
        with self.db.session() as s:
            return [p for p in s.scalars(select(TrajectoryProgram).where(
                TrajectoryProgram.study_id == study_id, TrajectoryProgram.status == "enabled")
                .order_by(TrajectoryProgram.created_at)) if p.id != but]

    def _check_combination(self, study_id: str, p: TrajectoryProgram, scope: dict) -> None:
        """Refuse a scope that serves a group or subgroup another enabled program of the study serves,
        or a program whose trajectories are not those of the programs already enabled."""
        for q in self._enabled(study_id, but=p.id):
            for key in ("product", "fields", "dt", "window", "frames"):
                if q.input_spec.get(key) != p.input_spec.get(key):
                    raise ProgramError(f"program {q.id} ({q.name}) is enabled with another {key} "
                                       f"({q.input_spec.get(key)} here {p.input_spec.get(key)}): "
                                       "programs combined in one study predict the same trajectories")
            both = sorted(u for u in _units(scope) | _units(q.scope)
                          if _serves(scope, *u) and _serves(q.scope, *u))
            if both:
                names = sorted({sub if sub != OTHER else g for g, sub in both})
                raise ProgramError(f"program {q.id} ({q.name}) already serves {', '.join(names)} in this study: "
                                   "take it off that program first (disable), or enable other groups")

    def disable(self, admin: str, study_id: str, pid: str, groups: list[str] | None = None,
                subgroups: list[str] | None = None) -> TrajectoryProgram:
        """Take groups (all by default) or subgroups off an enabled program; with nothing left it is
        evaluated again and can be enabled anew."""
        p = self.get(admin, study_id, pid)
        if p.status != "enabled":
            raise ProgramError(f"the program is {p.status}, not enabled")
        scope = copy.deepcopy(p.scope)
        gs, ss = scope["groups"], scope.get("subgroups", {})
        if groups is None and subgroups is None:
            groups = [g for g, x in gs.items() if x["enabled"]]
        for g in groups or []:
            if g not in gs:
                raise ValueError(f"no group {g!r} in the program's scope")
            gs[g] |= {"enabled": False, "reason": "disabled by the administrator"}
            for x in ss.values():
                if x["group"] == g and not x.get("explicit"):
                    x |= {"enabled": False, "reason": f"group {g!r} is not enabled"}
        for k in subgroups or []:
            if k not in ss:
                raise ValueError(f"no subgroup {k!r} in the program's scope")
            ss[k] |= {"enabled": False, "disabled": True, "reason": "disabled by the administrator"}
        if not any(_serves(scope, *u) for u in _units(scope)):
            return self._update(pid, status="evaluated", scope={}, approval_sha256="",
                                enabled_by=None, enabled_at=None)
        p = self._update(pid, scope=scope)
        return self._update(pid, approval_sha256=approval_hash(p))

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

    def _designs(self, p: TrajectoryProgram, b: autosim.Bundle, designs: list[dict]) -> tuple[list[dict], np.ndarray]:
        """Validated params, group, first frame and the reasons a design is out of scope, and the
        designs as the program's scalars."""
        spec = p.input_spec
        prod = PRODUCTS[spec["product"]]
        tr = prod.trajectory
        ranges = (p.scope or {}).get("ranges") or _ranges(b, spec["scalars"])
        groups = (p.scope or {}).get("groups")
        rows, X = [], []
        for d in designs:
            params = prod.params.model_validate(d).model_dump()
            sc = tr.scalars(params)  # ValueError: not representable
            x = [float(sc[n]) for n in spec["scalars"]]
            g, sub = tr.groups(params)
            reasons = []
            gs = groups.get(g) if groups is not None else None
            ss = ((p.scope or {}).get("subgroups") or {}).get(sub)
            if groups is None:
                reasons.append("the program is not enabled for any group yet")
            elif _serves(p.scope, g, sub):
                pass
            elif ss is not None and (ss.get("explicit") or ss.get("disabled") or ss["verdict"] == "fail"):
                reasons.append(f"subgroup {sub!r}: {ss['reason']}")
            elif gs is None:
                reasons.append(f"group {g!r} was not in the acceptance evaluation")
            else:
                reasons.append(f"group {g!r}: {gs['reason']}")
            for n, v in zip(spec["scalars"], x, strict=True):
                lo, hi = ranges[n]
                if not lo - 1e-9 <= v <= hi + 1e-9:
                    reasons.append(f"{n} = {v:g} outside the training range {lo:g}-{hi:g}")
            rows.append({"params": params, "group": g, "subgroup": sub,
                         "initial": [tr.initial(params, spec["options"])], "reasons": reasons})
            X.append(x)
        return rows, np.array(X, float)

    def predict(self, user: str, study_id: str, pid: str, designs: list[dict]) -> dict:
        p = self.get(user, study_id, pid)
        self.verify(p)
        if not 0 < len(designs) <= MAX_PREDICT:
            raise ValueError(f"1 to {MAX_PREDICT} designs")
        spec = p.input_spec
        tr = PRODUCTS[spec["product"]].trajectory
        b = autosim.load(self.dir / p.id / "train")
        autosim.configure_scoring(b)
        sel = [b.manifest["scalars"].index(n) for n in spec["scalars"]]
        rows, X = self._designs(p, b, designs)
        n = int(spec["frames"]) - int(spec["window"])
        P = self._rollout(p, [{"initial": r["initial"], "scalars": x.tolist()} for r, x in zip(rows, X, strict=True)],
                          n, runtime=p.runtime)
        k, f, sd = autosim.baseline_gp(b.Y, b.X[:, sel], b.split == "train", None, X_at=X,
                                       window=b.window, std=True)
        kp = np.array([scoring.kpis(P[i]) for i in range(len(P))])
        ind = indicators(kp, k, sd, X, b.X[b.split == "train"][:, sel])
        val = p.validation["acceptance"]
        t = ((np.arange(n) + int(spec["window"])) * float(spec["dt"])).round(9).tolist()
        out = []
        for i, r in enumerate(rows):
            out.append({
                "params": r["params"], "group": r["group"], "subgroup": r["subgroup"],
                "out_of_scope": bool(r["reasons"]), "reasons": r["reasons"], "indicators": ind[i],
                "program": {"kpis": dict(zip(KPI_NAMES, kp[i].tolist(), strict=True)),
                            "trajectory": {fld: P[i][:, j].tolist() for j, fld in enumerate(spec["fields"])},
                            "validation": val["program"]["groups"].get(r["group"])},
                "gp": {"kpis": dict(zip(KPI_NAMES, map(float, k[i]), strict=True)),
                       "kpi_sd": dict(zip(KPI_NAMES, map(float, sd[i]), strict=True)),
                       "force": f[i].tolist(), "validation": val["gp"]["groups"].get(r["group"])},
            })
        return {"program_id": p.id, "time": t, "time_unit": b.manifest["grid"]["unit"],
                "fields": spec["fields"], "units": {k: v for k, v in tr.fields.items()},
                "initial_unknown": list(tr.initial_unknown), "designs": out}

    def predict_study(self, user: str, study_id: str, designs: list[dict]) -> dict:
        """Each design from the enabled program serving its group or subgroup (memo 20). Designs no
        program serves get the GP baseline only, on the training rows of the earliest enabled program."""
        self.studies.get(user, study_id)
        progs = self._enabled(study_id)
        if not progs:
            raise ProgramError("no program is enabled in this study")
        if not 0 < len(designs) <= MAX_PREDICT:
            raise ValueError(f"1 to {MAX_PREDICT} designs")
        prod = PRODUCTS[progs[0].input_spec["product"]]
        route, where = [], []
        for d in designs:
            g, sub = prod.trajectory.groups(prod.params.model_validate(d).model_dump())
            route.append(next((q.id for q in progs if _serves(q.scope, g, sub)), None))
            where.append((g, sub))
        out: list[dict | None] = [None] * len(designs)
        meta: dict = {}
        for pid in dict.fromkeys(route):
            idx = [i for i, r in enumerate(route) if r == pid]
            res = self.predict(user, study_id, pid or progs[0].id, [designs[i] for i in idx])
            meta = {k: v for k, v in res.items() if k not in ("designs", "program_id")}
            for i, r in zip(idx, res["designs"], strict=True):
                if pid is None:
                    g, sub = where[i]
                    r = {**r, "program": None, "out_of_scope": True,
                         "reasons": [f"no program of this study serves group {g!r}"
                                     + (f" (subgroup {sub!r})" if sub != g else "")]}
                out[i] = {**r, "program_id": pid, "gp_from": pid or progs[0].id}
        served = {q.id: {"name": q.name,
                         "groups": sorted(g for g, x in q.scope["groups"].items() if x["enabled"]),
                         "subgroups": sorted(k for k, x in q.scope.get("subgroups", {}).items()
                                             if x.get("explicit") and x["enabled"]),
                         "excluded_subgroups": sorted(k for k, x in q.scope.get("subgroups", {}).items()
                                                      if not x.get("explicit") and not x["enabled"]
                                                      and q.scope["groups"].get(x["group"], {}).get("enabled"))}
                  for q in progs}
        return {**meta, "programs": served, "designs": out}

    # 5. propose (memo 15.7) -----------------------------------------------------------------

    def propose(self, user: str, study_id: str, pid: str, n: int = 8, pool: int = 20000, seed: int = 1,
                by: str = "disagreement", random_fraction: float = 0.2) -> dict:
        """Designs worth computing next: `pool` random designs like the training ones are rolled out
        (KPIs only) next to the GP baseline; the share 1 - random_fraction of the `n` designs with the
        largest indicator `by` (not closer than PROPOSE_GAP to each other in the scaled scalars) and
        the rest drawn at random from the pool, so that later runs show whether the indicator finds
        large errors more often than chance. Designs of every group are proposed, out of scope too."""
        p = self.get(user, study_id, pid)
        if p.status == "enabled":
            self.verify(p)
        elif p.status != "evaluated":
            raise ProgramError(f"the program is {p.status}; proposals need an evaluated or enabled program")
        if by not in INDICATORS:
            raise ValueError(f"by must be one of {', '.join(INDICATORS)}")
        if not 1 <= n <= 50 or not 1 <= pool <= MAX_POOL or not 0 <= random_fraction <= 1:
            raise ValueError(f"n 1-50, pool 1-{MAX_POOL}, random_fraction 0-1")
        spec = p.input_spec
        tr = PRODUCTS[spec["product"]].trajectory
        if tr.sample is None:
            raise ProgramError(f"{spec['product']} offers no random designs to propose from")
        b = autosim.load(self.dir / p.id / "train")
        autosim.configure_scoring(b)
        sel = [b.manifest["scalars"].index(n_) for n_ in spec["scalars"]]
        train = b.split == "train"
        rng = np.random.default_rng(seed)
        cols = {name: b.X[train, j] for j, name in enumerate(b.manifest["scalars"])}
        t0 = time.perf_counter()
        rows, X = self._designs(p, b, [tr.sample(rng, cols) for _ in range(pool)])
        t_sample = time.perf_counter() - t0
        steps = int(spec["frames"]) - int(spec["window"])
        t0 = time.perf_counter()
        chunks = [[{"initial": r["initial"], "scalars": x.tolist()} for r, x in
                   zip(rows[i:i + POOL_CHUNK], X[i:i + POOL_CHUNK], strict=True)] for i in range(0, pool, POOL_CHUNK)]
        with ThreadPoolExecutor(POOL_WORKERS) as ex:
            answers = list(ex.map(lambda c: self._rollout_extremes(p, c, steps), chunks))
        kp = np.concatenate([a["kpis"] for a in answers])
        worker_s = sum(a["seconds"] for a in answers)
        t_rollout = time.perf_counter() - t0
        t0 = time.perf_counter()
        k, _, sd = autosim.baseline_gp(b.Y, b.X[:, sel], train, None, X_at=X, window=b.window,
                                       std=True, force=False)
        t_gp = time.perf_counter() - t0
        ind = indicators(kp, k, sd, X, b.X[train][:, sel])
        score = np.array([d[by] for d in ind])
        lo, span = X.min(0), np.ptp(X, 0)
        xs = (X - lo) / np.where(span > 0, span, 1.0)
        n_random = round(n * random_fraction)
        chosen: list[int] = []
        for i in np.argsort(-score):
            if len(chosen) >= n - n_random:
                break
            if all(np.linalg.norm(xs[i] - xs[j]) >= PROPOSE_GAP for j in chosen):
                chosen.append(int(i))
        rest = np.setdiff1d(np.arange(pool), chosen)
        drawn = [int(i) for i in rng.choice(rest, min(n_random, len(rest)), replace=False)]

        def design(i: int, how: str) -> dict:
            r = rows[i]
            return {"params": r["params"], "group": r["group"], "subgroup": r["subgroup"], "picked_by": how,
                    "out_of_scope": bool(r["reasons"]), "reasons": r["reasons"], "indicators": ind[i],
                    "program": dict(zip(KPI_NAMES, kp[i].tolist(), strict=True)),
                    "gp": dict(zip(KPI_NAMES, map(float, k[i]), strict=True))}

        rank = np.argsort(np.argsort(-score))
        groups: dict[str, int] = {}
        for r in rows:
            groups[r["group"]] = groups.get(r["group"], 0) + 1
        return {"program_id": p.id, "pool": pool, "seed": seed, "by": by, "random_fraction": random_fraction,
                "designs": [design(i, by) for i in chosen] + [design(i, "random") for i in drawn],
                "pool_groups": groups,
                "pool_rank": {str(i): int(rank[i]) for i in chosen + drawn},
                "timing_s": {"sample": round(t_sample, 2), "rollout": round(t_rollout, 2),
                             "rollout_worker": round(worker_s, 2), "gp": round(t_gp, 2)},
                "workers": POOL_WORKERS}

    def _rollout_extremes(self, p: TrajectoryProgram, designs: list[dict], n_steps: int) -> dict:
        """KPIs of many designs from each field's max and last value, without the trajectories."""
        state = json.loads((self.dir / p.id / "state.json").read_text())
        ans = run_worker({"mode": "rollout", "code": p.code, "state": state, "designs": designs,
                          "dt": float(p.input_spec["dt"]), "n_steps": n_steps, "reduce": "extremes",
                          "runtime": p.runtime if p.status == "enabled" else None},
                         ROLLOUT_TIMEOUT, self.python)
        top, last = np.array(ans["max"], float), np.array(ans["last"], float)
        r = scoring.ROLES
        return {"kpis": np.stack([top[:, r["force"]], top[:, r["crush"]], last[:, r["energy"]]], 1),
                "seconds": float(ans["seconds"])}


INDICATORS = ("disagreement", "gp_sd", "novelty")


def indicators(kp: np.ndarray, gp: np.ndarray, gp_sd: np.ndarray, X: np.ndarray, X_train: np.ndarray) -> list[dict]:
    """Per design, how far a prediction may be off (memo 15.7), from the peak force and max crush:
    disagreement = largest |program - GP| / |program|; gp_sd = largest GP standard deviation /
    |GP|; novelty = distance to the nearest training design in typical spacings between them (the
    scalars scaled to the training ranges; those that do not vary in training left out)."""
    from .surrogate import trust

    j = [0, 1]  # peak force, max crush
    dis = (np.abs(kp[:, j] - gp[:, j]) / np.maximum(np.abs(kp[:, j]), 1e-12)).max(1)
    rel_sd = (gp_sd[:, j] / np.maximum(np.abs(gp[:, j]), 1e-12)).max(1)
    keep = np.ptp(X_train, 0) > 0
    lo, span = X_train[:, keep].min(0), np.ptp(X_train[:, keep], 0)
    novelty, _ = trust((X[:, keep] - lo) / span, (X_train[:, keep] - lo) / span)
    return [{"disagreement": round(float(a), 4), "gp_sd": round(float(c), 4), "novelty": round(float(v), 3)}
            for a, c, v in zip(dis, rel_sd, novelty, strict=True)]


OTHER = "\x00other"  # a subgroup the scope does not list: it follows its group


def _serves(scope: dict | None, g: str, sub: str) -> bool:
    """Whether a program with this scope predicts designs of group g, subgroup sub."""
    scope = scope or {}
    ss = (scope.get("subgroups") or {}).get(sub)
    if ss is not None and (ss.get("explicit") or ss.get("disabled")):
        return bool(ss["enabled"])
    gs = (scope.get("groups") or {}).get(g)
    if not gs or not gs["enabled"]:
        return False
    return not (ss is not None and ss["verdict"] == "fail")


def _units(scope: dict | None) -> set[tuple[str, str]]:
    """(group, subgroup) pairs to compare two scopes on: the listed subgroups and, per group, the rest."""
    scope = scope or {}
    out = {(g, OTHER) for g in scope.get("groups") or {}}
    out |= {(x["group"], k) for k, x in (scope.get("subgroups") or {}).items()}
    return out


def _ranges(b: autosim.Bundle, names: list[str]) -> dict[str, list[float]]:
    tr = b.split == "train"
    return {n: [float(b.X[tr, b.manifest["scalars"].index(n)].min()),
                float(b.X[tr, b.manifest["scalars"].index(n)].max())] for n in names}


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
