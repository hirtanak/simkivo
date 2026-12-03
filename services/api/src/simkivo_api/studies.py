"""Design studies: a study (product + objectives) holds trials, each trial a batch of runs.

Trial kinds:
- doe     Latin hypercube over numeric parameter ranges: {"n", "ranges": {param: [lo, hi]}, "seed"}
- manual  explicit designs: {"designs": [{param: value, ...}, ...]}
- refine  a DOE around the best designs of a parent trial: {"n", "top_k", "shrink", "seed"};
          the new ranges are stored in the trial's spec, so a refinement can be refined again
- import  runs grouped by label in v0.1.0 (made by the migration, never submitted)

All kinds take an optional "base_run_id": the designs change that run's parameters.
The API routes and the chat tools both go through `Studies`.
"""

from __future__ import annotations

import copy
import random
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update

from .analysis import pareto, rank
from .db import ChatSession, Database, Run, Study, Trial
from .products import PRODUCTS

MAX_TRIAL = 30  # runs per trial (one approval in chat)
KINDS = ("doe", "manual", "refine")


def deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def owned_run(db: Database, owner: str, run_id: str) -> Run:
    run = db.get(run_id)
    if run is None or run.owner_id != owner:
        raise ValueError(f"run {run_id!r} not found")
    return run


def resolve_design(db: Database, owner: str, product: str, params: dict | None,
                   options: dict | None, base_run_id: str | None) -> tuple[dict, dict]:
    """Complete (params, options): defaults or the base run, with the changes applied."""
    p = PRODUCTS[product]
    base_params, base_options = {}, {}
    if base_run_id:
        base = owned_run(db, owner, base_run_id)
        if base.product != product:
            raise ValueError(f"base run {base_run_id} is a {base.product}, not a {product}")
        base_params, base_options = base.params, base.options
    full_params = p.params.model_validate(deep_merge(base_params, params or {})).model_dump()
    full_options = p.options.model_validate(deep_merge(base_options, options or {})).model_dump()
    return full_params, full_options


def numeric_params(product: str) -> set[str]:
    return {k for k, v in PRODUCTS[product].params.model_json_schema()["properties"].items()
            if v.get("type") in ("number", "integer")}


def plan_designs(db: Database, owner: str, product: str, base_run_id: str | None,
                 designs: list[dict] | None, doe: dict | None) -> list[tuple[dict, dict]]:
    """(patch, full params) per design; DOE samples that violate constraints are re-drawn."""
    if bool(designs) == bool(doe):
        raise ValueError("give exactly one of `designs` or `doe`")
    out: list[tuple[dict, dict]] = []
    if designs:
        for i, patch in enumerate(designs, 1):
            try:
                out.append((patch, resolve_design(db, owner, product, patch, None, base_run_id)[0]))
            except (ValidationError, ValueError) as e:
                raise ValueError(f"design {i} {patch}: {e}") from e
        return out
    ranges = {k: (float(v[0]), float(v[1])) for k, v in doe["ranges"].items()}
    if not ranges:
        raise ValueError("doe.ranges is empty")
    if bad := sorted(set(ranges) - numeric_params(product)):
        raise ValueError(f"not numeric parameters of {product}: {bad} "
                         f"(numeric: {sorted(numeric_params(product))})")
    rng = random.Random(doe.get("seed", 1))
    n = int(doe["n"])
    if not 1 <= n <= MAX_TRIAL:
        raise ValueError(f"doe.n must be between 1 and {MAX_TRIAL}")
    strata = {k: rng.sample(range(n), n) for k in ranges}
    for i in range(n):
        for attempt in range(60):
            # stratified (Latin hypercube) first, then uniform re-draws if constrained out
            patch = {k: round(lo + ((strata[k][i] + rng.random()) / n if attempt == 0
                                    else rng.random()) * (hi - lo), 4)
                     for k, (lo, hi) in ranges.items()}
            try:
                out.append((patch, resolve_design(db, owner, product, patch, None, base_run_id)[0]))
                break
            except (ValidationError, ValueError):
                continue
        else:
            raise ValueError(f"could not find a valid design {i + 1} inside the ranges {doe['ranges']}")
    return out


def refine_ranges(parent_ranges: dict[str, list[float]], elite: list[dict],
                  shrink: float) -> dict[str, list[float]]:
    """Ranges around the elite designs: their span, at least `shrink` x the parent width, centred
    on them and kept inside the parent range."""
    out = {}
    for k, (lo, hi) in parent_ranges.items():
        vals = [float(p[k]) for p in elite if isinstance(p.get(k), (int, float))]
        if not vals:
            out[k] = [lo, hi]
            continue
        width = max(max(vals) - min(vals), shrink * (hi - lo))
        mid = (max(vals) + min(vals)) / 2
        a, b = mid - width / 2, mid + width / 2
        if a < lo:
            a, b = lo, min(hi, lo + width)
        if b > hi:
            a, b = max(lo, hi - width), hi
        out[k] = [round(a, 6), round(b, 6)]
    return out


def _short(patch: dict) -> str:
    return " ".join(f"{k}={v:g}" if isinstance(v, (int, float)) else f"{k}={v}"
                    for k, v in patch.items())[:60]


class Studies:
    def __init__(self, db: Database, runner: Any) -> None:
        self.db, self.runner = db, runner

    # studies ----------------------------------------------------------------------------

    def objectives(self, study: Study) -> list[str]:
        """The study's objectives, or the product's defaults."""
        return list(study.objectives or PRODUCTS[study.product].objectives)

    def _check_objectives(self, product: str, objectives: list[str] | None) -> list[str]:
        if not objectives:
            return []
        better = PRODUCTS[product].better
        if bad := [k for k in objectives if better.get(k, "none") == "none"]:
            raise ValueError(f"not objectives of {product}: {bad} "
                             f"(choose from {sorted(k for k, b in better.items() if b != 'none')})")
        if len(objectives) > 2:
            raise ValueError("at most two objectives")
        return list(objectives)

    def create(self, owner: str, name: str, product: str, objectives: list[str] | None = None,
               baseline_run_id: str | None = None, description: str = "") -> Study:
        if product not in PRODUCTS:
            raise ValueError(f"unknown product {product!r} (known: {', '.join(PRODUCTS)})")
        if not name.strip():
            raise ValueError("a study needs a name")
        if baseline_run_id:
            owned_run(self.db, owner, baseline_run_id)
        with self.db.session() as s:
            st = Study(owner_id=owner, name=name.strip(), product=product,
                       objectives=self._check_objectives(product, objectives),
                       baseline_run_id=baseline_run_id, description=description, status="active")
            s.add(st)
            s.commit()
            s.refresh(st)
        if baseline_run_id:
            self.attach(owner, st.id, [baseline_run_id])
        return st

    def get(self, owner: str, study_id: str) -> Study:
        with self.db.session() as s:
            st = s.get(Study, study_id)
        if st is None or st.owner_id != owner:
            raise KeyError(f"study {study_id!r} not found")
        return st

    def list(self, owner: str) -> list[Study]:
        with self.db.session() as s:
            return list(s.scalars(select(Study).where(Study.owner_id == owner)
                                  .order_by(Study.updated_at.desc())))

    def update(self, owner: str, study_id: str, **fields: Any) -> Study:
        st = self.get(owner, study_id)
        if "objectives" in fields:
            fields["objectives"] = self._check_objectives(st.product, fields["objectives"])
        if fields.get("status") not in (None, "active", "done", "archived"):
            raise ValueError("status must be active, done or archived")
        if fields.get("baseline_run_id"):
            run = owned_run(self.db, owner, fields["baseline_run_id"])
            if run.product != st.product:
                raise ValueError("the baseline must be a run of the study's product")
        with self.db.session() as s:
            st = s.get(Study, study_id)
            for k, v in fields.items():
                setattr(st, k, v)
            s.commit()
            s.refresh(st)
        if fields.get("baseline_run_id"):
            self.attach(owner, study_id, [fields["baseline_run_id"]], keep_trial=True)
        return st

    def delete(self, owner: str, study_id: str) -> None:
        """Removes the study and its trials; runs and chats stay, unlinked."""
        self.get(owner, study_id)
        with self.db.session() as s:
            s.execute(update(Run).where(Run.study_id == study_id).values(study_id=None, trial_id=None))
            s.execute(update(ChatSession).where(ChatSession.study_id == study_id).values(study_id=None))
            for t in s.scalars(select(Trial).where(Trial.study_id == study_id)):
                s.delete(t)
            s.delete(s.get(Study, study_id))
            s.commit()

    def _touch(self, study_id: str) -> None:
        with self.db.session() as s:
            s.execute(update(Study).where(Study.id == study_id).values(updated_at=datetime.now(UTC)))
            s.commit()

    # trials -----------------------------------------------------------------------------

    def trials(self, study_id: str) -> list[Trial]:
        with self.db.session() as s:
            return list(s.scalars(select(Trial).where(Trial.study_id == study_id).order_by(Trial.seq)))

    def trial(self, study_id: str, trial_id: str) -> Trial:
        with self.db.session() as s:
            t = s.get(Trial, trial_id)
        if t is None or t.study_id != study_id:
            raise KeyError(f"trial {trial_id!r} not found in this study")
        return t

    def update_trial(self, owner: str, study_id: str, trial_id: str, **fields: Any) -> Trial:
        self.get(owner, study_id)
        self.trial(study_id, trial_id)
        with self.db.session() as s:
            t = s.get(Trial, trial_id)
            for k, v in fields.items():
                setattr(t, k, v)
            s.commit()
            s.refresh(t)
            return t

    def _elite(self, study: Study, runs: list[Run], top_k: int) -> list[Run]:
        """Designs a refinement centres on: for two objectives the Pareto front (if it has at
        least two designs), else the ranking of the first objective; at most top_k, best first
        objective first (a front spanning the whole parent range would not narrow anything)."""
        better = PRODUCTS[study.product].better
        objs = self.objectives(study)
        done = [r for r in runs if r.state == "COMPLETED" and r.id != study.baseline_run_id]
        if not objs:
            raise ValueError("the study has no objectives to refine on")
        if len(objs) == 2:
            front = [done[i] for i in pareto([r.kpis for r in done], {k: better[k] for k in objs})]
            if len(front) >= 2:
                return front[:top_k]  # pareto() sorts by the first objective
        return [done[i] for i in rank([r.kpis for r in done], objs[0], better[objs[0]])][:top_k]

    def plan(self, owner: str, study_id: str, kind: str, spec: dict,
             parent_trial_id: str | None = None) -> dict:
        """What a trial would submit: {"designs": [patch, ...], "spec": completed spec}."""
        st = self.get(owner, study_id)
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        spec = dict(spec or {})
        base = spec.get("base_run_id") or None
        if kind == "refine":
            if not parent_trial_id:
                raise ValueError("a refinement needs parent_trial_id")
            parent = self.trial(study_id, parent_trial_id)
            runs = self.db.list(owner, study_id=study_id, trial_id=parent.id, limit=500)
            elite = self._elite(st, runs, int(spec.get("top_k", 3)))
            if not elite:
                raise ValueError("the parent trial has no completed designs yet")
            parent_ranges = parent.spec.get("ranges") or self._observed_ranges(st.product, runs)
            if not parent_ranges:
                raise ValueError("the parent trial varied no numeric parameter")
            spec["ranges"] = refine_ranges(parent_ranges, [r.params for r in elite],
                                           float(spec.get("shrink", 0.5)))
            spec["elite_run_ids"] = [r.id for r in elite]
            base = base or parent.spec.get("base_run_id")
            spec["base_run_id"] = base
            spec.setdefault("n", 8)
        if kind in ("doe", "refine"):
            planned = plan_designs(self.db, owner, st.product, base, None,
                                   {"n": spec.get("n", 8), "ranges": spec.get("ranges") or {},
                                    "seed": spec.get("seed", 1)})
        else:
            planned = plan_designs(self.db, owner, st.product, base, spec.get("designs"), None)
        if len(planned) + bool(spec.get("include_baseline")) > MAX_TRIAL:
            raise ValueError(f"at most {MAX_TRIAL} runs per trial")
        return {"designs": [patch for patch, _ in planned], "spec": spec}

    def _observed_ranges(self, product: str, runs: list[Run]) -> dict[str, list[float]]:
        out = {}
        for k in sorted(numeric_params(product)):
            vals = {r.params.get(k) for r in runs if isinstance(r.params.get(k), (int, float))}
            if len(vals) > 1:
                out[k] = [min(vals), max(vals)]
        return out

    def submit(self, owner: str, study_id: str, kind: str, spec: dict, cluster: str,
               ntasks: int = 4, options: dict | None = None, include_baseline: bool = False,
               parent_trial_id: str | None = None, label: str = "", note: str = "",
               chat_session_id: str | None = None) -> tuple[Trial, list[Run]]:
        st = self.get(owner, study_id)
        planned = self.plan(owner, study_id, kind, {**spec, "include_baseline": include_baseline},
                            parent_trial_id)
        spec = {**planned["spec"], "cluster": cluster, "ntasks": ntasks, "options": options or {}}
        if cluster not in self.runner.config.clusters:
            raise ValueError(f"unknown cluster {cluster!r} (known: {', '.join(self.runner.config.clusters)})")
        base = spec.get("base_run_id")
        # validate everything before the first run is queued
        designs = [(patch, *resolve_design(self.db, owner, st.product, patch, options, base))
                   for patch in planned["designs"]]
        seq = max((t.seq for t in self.trials(study_id)), default=0) + 1
        n = len(designs)
        with self.db.session() as s:
            trial = Trial(study_id=study_id, parent_trial_id=parent_trial_id, seq=seq, kind=kind,
                          label=label or f"T{seq} {kind} ({n} designs)", spec=spec, note=note,
                          chat_session_id=chat_session_id)
            s.add(trial)
            s.commit()
            s.refresh(trial)
        runs = []
        links = {"study_id": study_id, "trial_id": trial.id}
        if include_baseline:
            params, opts = resolve_design(self.db, owner, st.product, None, options, base)
            run = self.runner.create(owner, st.product, cluster, params, opts, ntasks,
                                     f"{st.name} T{seq} baseline", **links)
            runs.append(run)
            if not st.baseline_run_id:
                self.update(owner, study_id, baseline_run_id=run.id)
        for i, (patch, params, opts) in enumerate(designs, 1):
            runs.append(self.runner.create(owner, st.product, cluster, params, opts, ntasks,
                                           f"{st.name} T{seq} D{i:02d} {_short(patch)}".strip(),
                                           **links))
        self._touch(study_id)
        return trial, runs

    # runs -------------------------------------------------------------------------------

    def attach(self, owner: str, study_id: str, run_ids: list[str], trial_id: str | None = None,
               keep_trial: bool = False) -> int:
        st = self.get(owner, study_id)
        if trial_id:
            self.trial(study_id, trial_id)
        runs = [owned_run(self.db, owner, i) for i in run_ids]
        if bad := [r.id for r in runs if r.product != st.product]:
            raise ValueError(f"runs of another product: {bad}")
        for r in runs:
            fields: dict[str, Any] = {"study_id": study_id}
            if not (keep_trial and r.study_id == study_id):
                fields["trial_id"] = trial_id
            self.db.update(r.id, **fields)
        return len(runs)

    def detach(self, owner: str, study_id: str, run_id: str) -> None:
        self.get(owner, study_id)
        run = owned_run(self.db, owner, run_id)
        if run.study_id != study_id:
            raise KeyError("run not in this study")
        self.db.update(run_id, study_id=None, trial_id=None)
        st = self.get(owner, study_id)
        if st.baseline_run_id == run_id:
            self.update(owner, study_id, baseline_run_id=None)

    # summaries --------------------------------------------------------------------------

    def summary(self, owner: str, study: Study, detail: bool = False) -> dict:
        runs = self.db.list(owner, study_id=study.id, limit=2000)
        objs = self.objectives(study)
        better = PRODUCTS[study.product].better

        # a failed run that was retried or resumed is superseded, not an open failure
        superseded = {r.restart_of for r in runs if r.restart_of}

        def counts(rs: list[Run]) -> dict:
            return {"runs": len(rs), "completed": sum(r.state == "COMPLETED" for r in rs),
                    "failed": sum(r.state in ("FAILED", "ERROR", "CANCELLED")
                                  and r.id not in superseded for r in rs),
                    "active": sum(not r.is_terminal for r in rs)}

        def best(rs: list[Run]) -> dict | None:
            if not objs:
                return None
            designs = [r for r in rs if r.id != study.baseline_run_id]
            order = rank([r.kpis for r in designs], objs[0], better[objs[0]])
            if not order:
                return None
            r = designs[order[0]]
            return {"run_id": r.id, "label": r.label, "kpi": objs[0], "value": r.kpis[objs[0]]}

        d = study.to_dict() | {"objectives": objs, "objectives_set": bool(study.objectives),
                               **counts(runs), "best": best(runs)}
        trials = self.trials(study.id)
        d["trials_count"] = len(trials)
        d["trial_seq"] = {t.id: t.seq for t in trials}  # T1, T2 ... for run lists
        if detail:
            d["trials"] = [t.to_dict() | counts(rs) | {"best": best(rs)}
                           for t in trials
                           for rs in [[r for r in runs if r.trial_id == t.id]]]
            d["unassigned_runs"] = sum(r.trial_id is None for r in runs)
        return d
