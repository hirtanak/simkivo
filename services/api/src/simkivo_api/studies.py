"""Design studies: a study (product + objectives) holds trials, each trial a batch of runs.

Trial kinds:
- doe     Latin hypercube over numeric parameter ranges: {"n", "ranges": {param: [lo, hi]}, "seed"}
- manual  explicit designs: {"designs": [{param: value, ...}, ...]}
- refine  a DOE around the best designs of a parent trial: {"n", "top_k", "shrink", "seed"};
          the new ranges are stored in the trial's spec, so a refinement can be refined again
- suggest designs from Bayesian optimisation over the study's completed runs: {"q", "seed"}
- surrogate  designs picked with a surrogate model, run to check it: {"surrogate_id", "designs"};
          the model's predictions are stored in the spec (surrogate.py compares them)
- import  runs grouped by label in v0.1.0 (made by the migration, never submitted)

All kinds take an optional "base_run_id": the designs change that run's parameters.
Budget: each study has a spending limit (USD) and a run limit; `budget` on the study overrides
the defaults SIMKIVO_STUDY_BUDGET_USD (100) and SIMKIVO_STUDY_MAX_RUNS (1000). Spent = the cost of
finished runs (core-hours x the cluster's price_per_core_hour); committed = the estimate for runs
still queued or running. A trial or retry that would go over either limit is refused before any
run is queued. Clusters without a price cost nothing in this sense; the run limit still applies.
Constraints: limits on result KPIs ([{kpi, op "<=" | ">=", value}], analysis.py). Only runs that
satisfy them are candidates for the best design, refinements and the front; `suggest` models them.

The API routes and the chat tools both go through `Studies`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import random
import statistics
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

import numpy as np
from pydantic import ValidationError
from sqlalchemy import or_, select, update

from . import suggest as suggest_mod
from .analysis import (
    OPS,
    cautions,
    constraint_margin,
    decide,
    feasible,
    objective_value,
    pareto,
    qualified,
    rank,
    reliable,
    violations,
    with_margin,
)
from .conditions import (
    background,
    describe,
    flatten,
    installed_version,
    key_of,
    labels,
    main_group,
    mesher_version,
    run_key,
    split_params,
)
from .db import ChatSession, Database, Run, Study, StudyMember, Trial
from .placement import is_auto
from .products import PRODUCTS

RANK = {"viewer": 1, "read": 1, "editor": 2, "edit": 2, "owner": 3}
MAX_TRIAL = 30  # runs per trial (one approval in chat)
MAX_CONSTRAINTS = 8
KINDS = ("doe", "manual", "refine", "suggest", "surrogate")


class BudgetError(ValueError):
    """A submission would exceed the study's budget."""


def default_budget() -> dict[str, float]:
    return {"max_cost_usd": float(os.environ.get("SIMKIVO_STUDY_BUDGET_USD", "100")),
            "max_runs": int(os.environ.get("SIMKIVO_STUDY_MAX_RUNS", "1000"))}


def walltime_hours(w: str) -> float:
    """"[D-]HH:MM:SS" -> hours."""
    days, _, hms = w.rpartition("-")
    h, m, sec = (int(x) for x in hms.split(":"))
    return (int(days) if days else 0) * 24 + h + m / 60 + sec / 3600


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
                   options: dict | None, base_run_id: str | None,
                   reader: Callable[[str], Run] | None = None) -> tuple[dict, dict]:
    """Complete (params, options): defaults or the base run, with the changes applied.
    `reader` returns a run the user may read (default: their own runs only)."""
    p = PRODUCTS[product]
    base_params, base_options = {}, {}
    if base_run_id:
        base = (reader or (lambda i: owned_run(db, owner, i)))(base_run_id)
        if base.product != product:
            raise ValueError(f"base run {base_run_id} is a {base.product}, not a {product}")
        base_params, base_options = base.params, p.stored(base.options)
    full_params = p.params.model_validate(deep_merge(base_params, params or {})).model_dump()
    full_options = p.options.model_validate(deep_merge(base_options, options or {})).model_dump()
    return full_params, full_options


def numeric_params(product: str) -> set[str]:
    return {k for k, v in PRODUCTS[product].params.model_json_schema()["properties"].items()
            if v.get("type") in ("number", "integer")}


def plan_designs(db: Database, owner: str, product: str, base_run_id: str | None,
                 designs: list[dict] | None, doe: dict | None,
                 reader: Callable[[str], Run] | None = None,
                 fixed: dict | None = None) -> list[tuple[dict, dict]]:
    """(patch, full params) per design, with `fixed` added to each patch that does not set it;
    DOE samples that violate constraints are re-drawn."""
    if bool(designs) == bool(doe):
        raise ValueError("give exactly one of `designs` or `doe`")
    out: list[tuple[dict, dict]] = []
    if designs:
        if len(designs) > MAX_TRIAL:  # before validating each one
            raise ValueError(f"at most {MAX_TRIAL} designs per trial")
        for i, patch in enumerate(designs, 1):
            patch = {**patch, **{k: v for k, v in (fixed or {}).items() if k not in patch}}
            try:
                out.append((patch, resolve_design(db, owner, product, patch, None, base_run_id, reader)[0]))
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
            patch |= {k: v for k, v in (fixed or {}).items() if k not in ranges}
            try:
                out.append((patch, resolve_design(db, owner, product, patch, None, base_run_id, reader)[0]))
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


def violation_total(kpis: dict, constraints: list[dict]) -> float:
    """How far a run is from feasible (sum of scaled violations); inf when a KPI is missing."""
    v = violations(kpis, constraints)
    return math.inf if v is None else sum(x["by"] / (abs(x["value"]) or 1.0) for x in v)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def comparable(run: Run) -> bool:
    """A completed run whose KPIs can be ranked and learnt from (the product's valid_when)."""
    return run.state == "COMPLETED" and feasible(run.kpis, PRODUCTS[run.product].valid_when)


def scaled(runs: list[Run], keys: list[str], ranges: dict[str, list[float]]) -> np.ndarray:
    """The runs' parameters scaled to their ranges ([0, 1] inside)."""
    return np.array([[(r.params[k] - ranges[k][0]) / ((ranges[k][1] - ranges[k][0]) or 1.0)
                      for k in keys] for r in runs])


def _short(patch: dict) -> str:
    return " ".join(f"{k}={v:g}" if isinstance(v, (int, float)) else f"{k}={v}"
                    for k, v in patch.items())[:60]


class Studies:
    def __init__(self, db: Database, runner: Any) -> None:
        self.db, self.runner = db, runner
        self.groups_of: Callable[[str], set[str]] = lambda _user: set()  # set by the app
        self.users_in: Callable[[str], set[str]] = lambda _group: set()  # set by the app
        self._surrogates: Any = None
        self._programs: Any = None

    @property
    def programs(self) -> Any:
        """The study's imported trajectory programs (programs.Programs)."""
        if self._programs is None:
            from .programs import Programs
            self._programs = Programs(self.db, self, self.runner.data_dir)
        return self._programs

    @property
    def surrogates(self) -> Any:
        """The study's surrogate models (surrogate.Surrogates)."""
        if self._surrogates is None:
            from .surrogate import Surrogates
            self._surrogates = Surrogates(self.db, self, self.runner.data_dir)
        return self._surrogates

    # studies ----------------------------------------------------------------------------

    def objectives(self, study: Study) -> list[str]:
        """The study's objectives (stored when it is made, so that a new product default does not
        change it); the product's defaults only where none are stored."""
        return list(study.objectives or PRODUCTS[study.product].objectives)

    @staticmethod
    def constraints(study: Study) -> list[dict]:
        return list(study.constraints or [])

    @staticmethod
    def check_constraints(product: str, constraints: list[dict] | None) -> list[dict] | None:
        """[{kpi, op, value}] on the product's KPIs; None = no constraints."""
        if not constraints:
            return None
        kpis = PRODUCTS[product].better
        if len(constraints) > MAX_CONSTRAINTS:
            raise ValueError(f"at most {MAX_CONSTRAINTS} constraints")
        out = []
        for c in constraints:
            if not isinstance(c, dict) or set(c) - {"kpi", "op", "value"}:
                raise ValueError("a constraint is {kpi, op, value}")
            if c.get("kpi") not in kpis:
                raise ValueError(f"not a KPI of {product}: {c.get('kpi')!r} (choose from {sorted(kpis)})")
            if c.get("op") not in OPS:
                raise ValueError(f"op must be one of {OPS}")
            v = c.get("value")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"the limit of {c['kpi']} must be a number")
            out.append({"kpi": c["kpi"], "op": c["op"], "value": float(v)})
        return out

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
               baseline_run_id: str | None = None, description: str = "",
               budget: dict | None = None, constraints: list[dict] | None = None) -> Study:
        if product not in PRODUCTS:
            raise ValueError(f"unknown product {product!r} (known: {', '.join(PRODUCTS)})")
        if not name.strip():
            raise ValueError("a study needs a name")
        if baseline_run_id:
            owned_run(self.db, owner, baseline_run_id)
        with self.db.session() as s:
            st = Study(owner_id=owner, name=name.strip(), product=product,
                       objectives=(self._check_objectives(product, objectives)
                                   or list(PRODUCTS[product].objectives)),
                       objectives_default=not objectives,
                       baseline_run_id=baseline_run_id, description=description, status="active",
                       budget=self._check_budget_fields(budget),
                       constraints=self.check_constraints(product, constraints))
            s.add(st)
            s.commit()
            s.refresh(st)
        if baseline_run_id:
            self.attach(owner, st.id, [baseline_run_id])
        return st

    @staticmethod
    def _check_budget_fields(budget: dict | None) -> dict | None:
        """Only the limits that differ from the defaults are stored; None = defaults."""
        if not budget:
            return None
        if bad := sorted(set(budget) - {"max_cost_usd", "max_runs"}):
            raise ValueError(f"unknown budget fields {bad} (max_cost_usd, max_runs)")
        out = {}
        if budget.get("max_cost_usd") is not None:
            if float(budget["max_cost_usd"]) < 0:
                raise ValueError("max_cost_usd must be >= 0")
            out["max_cost_usd"] = round(float(budget["max_cost_usd"]), 2)
        if budget.get("max_runs") is not None:
            if int(budget["max_runs"]) < 1:
                raise ValueError("max_runs must be >= 1")
            out["max_runs"] = int(budget["max_runs"])
        return out or None

    # budget -----------------------------------------------------------------------------

    def limits(self, study: Study) -> dict:
        return default_budget() | (study.budget or {})

    def estimate(self, owner: str, product: str, cluster: str, ntasks: int,
                 walltime: str | None = None) -> dict:
        """Core-hours and cost of one run: the median wall time of this owner's completed runs of
        the product on the cluster, else the wall-clock limit (an upper bound)."""
        walls = [r.kpis["_usage"]["wall_s"] for r in self.db.list(owner, product, 2000)
                 if r.cluster == cluster and r.state == "COMPLETED"
                 and isinstance((r.kpis or {}).get("_usage"), dict) and r.kpis["_usage"].get("wall_s")]
        if walls:
            hours, basis = statistics.median(walls) / 3600, f"median of {len(walls)} completed runs"
        else:
            hours = walltime_hours(walltime or PRODUCTS[product].walltime)
            basis = "wall-clock limit (upper bound; no completed runs on this cluster yet)"
        core_hours = hours * ntasks
        price = self.runner.config.clusters[cluster].price_per_core_hour
        return {"core_hours": round(core_hours, 3), "basis": basis, "price_per_core_hour": price,
                "cost_usd": round(core_hours * price, 2) if price is not None else None}

    def budget_status(self, owner: str, study: Study, runs: list[Run] | None = None) -> dict:
        runs = runs if runs is not None else self.db.list(None, study_id=study.id, limit=100000)
        spent = committed = core_hours = 0.0
        for r in runs:
            usage = (r.kpis or {}).get("_usage") or {}
            if r.is_terminal:
                spent += usage.get("cost_usd") or 0.0
                core_hours += usage.get("core_hours") or 0.0
            else:
                est = self.estimate(owner, r.product, r.cluster, r.ntasks, r.walltime)
                committed += est["cost_usd"] or 0.0
        lim = self.limits(study)
        return {**lim, "custom": bool(study.budget), "runs": len(runs),
                "spent_usd": round(spent, 2), "committed_usd": round(committed, 2),
                "remaining_usd": round(lim["max_cost_usd"] - spent - committed, 2),
                "core_hours": round(core_hours, 2)}

    def check_budget(self, owner: str, study: Study, cluster: str, ntasks: int, n: int,
                     walltime: str | None = None, raise_error: bool = True) -> dict:
        """Estimate for n more runs and whether the study's limits allow them."""
        status = self.budget_status(owner, study)
        est = self.estimate(owner, study.product, cluster, ntasks, walltime)
        cost = round(est["cost_usd"] * n, 2) if est["cost_usd"] is not None else None
        problems = []
        if status["runs"] + n > status["max_runs"]:
            problems.append(f"{status['runs']} runs + {n} new would exceed the study's limit of "
                            f"{status['max_runs']} runs")
        if cost is not None and cost > status["remaining_usd"]:
            problems.append(f"the estimated ${cost:,.2f} for {n} runs would exceed the remaining "
                            f"${max(status['remaining_usd'], 0):,.2f} of the ${status['max_cost_usd']:,.2f} "
                            f"budget (spent ${status['spent_usd']:,.2f}, running ${status['committed_usd']:,.2f})")
        out = {"runs": n, "core_hours": round(est["core_hours"] * n, 2), "cost_usd": cost,
               "basis": est["basis"], "priced": est["price_per_core_hour"] is not None,
               "budget": status, "ok": not problems, "problems": problems}
        if problems and raise_error:
            raise BudgetError("; ".join(problems) + ". Raise the study's budget to continue.")
        return out

    # access -----------------------------------------------------------------------------

    def role(self, user: str, study: Study) -> str | None:
        """owner | editor | viewer | None: the owner, else the best role shared with the user
        or one of their groups."""
        if study.owner_id == user:
            return "owner"
        groups = self.groups_of(user)
        with self.db.session() as s:
            roles = {m.role for m in s.scalars(select(StudyMember).where(StudyMember.study_id == study.id))
                     if (m.principal_type == "user" and m.principal == user)
                     or (m.principal_type == "group" and m.principal in groups)}
        return "editor" if "editor" in roles else "viewer" if "viewer" in roles else None

    def readers(self, study_id: str) -> set[str]:
        """Everyone who may read the study: its owner and the users and groups it is shared with."""
        with self.db.session() as s:
            st = s.get(Study, study_id)
            if st is None:
                return set()
            out = {st.owner_id}
            for m in s.scalars(select(StudyMember).where(StudyMember.study_id == study_id)):
                out |= {m.principal} if m.principal_type == "user" else self.users_in(m.principal)
        return out

    def get(self, owner: str, study_id: str, need: str = "read") -> Study:
        """The study if the user may `need` (read | edit | owner) it. Not shared at all looks
        like not there (404); shared with too weak a role is PermissionError (403)."""
        with self.db.session() as s:
            st = s.get(Study, study_id)
        role = self.role(owner, st) if st is not None else None
        if role is None:
            raise KeyError(f"study {study_id!r} not found")
        if RANK[role] < RANK[need]:
            raise PermissionError(f"study {st.name!r} is shared with you as {role}; "
                                  f"this needs {'the owner' if need == 'owner' else 'an editor'}")
        return st

    def list(self, owner: str) -> list[Study]:
        """Own studies and those shared with the user or their groups."""
        groups = self.groups_of(owner)
        with self.db.session() as s:
            shared = {m.study_id for m in s.scalars(select(StudyMember))
                      if (m.principal_type == "user" and m.principal == owner)
                      or (m.principal_type == "group" and m.principal in groups)}
            return list(s.scalars(select(Study).where(or_(Study.owner_id == owner, Study.id.in_(shared)))
                                  .order_by(Study.updated_at.desc())))

    def members(self, user: str, study_id: str) -> list[dict]:
        self.get(user, study_id)
        with self.db.session() as s:
            return [m.to_dict() for m in s.scalars(select(StudyMember)
                                                   .where(StudyMember.study_id == study_id)
                                                   .order_by(StudyMember.created_at))]

    def set_members(self, user: str, study_id: str, members: list[dict]) -> list[dict]:
        """Replace who the study is shared with (owner only)."""
        st = self.get(user, study_id, "owner")
        clean = {}
        for m in members:
            kind, who, role = m.get("type"), str(m.get("principal", "")).strip(), m.get("role")
            if kind not in ("user", "group") or not who or role not in ("viewer", "editor"):
                raise ValueError("each member needs type user|group, principal and role viewer|editor")
            if kind == "user" and who == st.owner_id:
                continue  # the owner is always the owner
            clean[(kind, who)] = role
        with self.db.session() as s:
            for m in s.scalars(select(StudyMember).where(StudyMember.study_id == study_id)):
                s.delete(m)
            for (kind, who), role in clean.items():
                s.add(StudyMember(study_id=study_id, principal_type=kind, principal=who, role=role,
                                  created_by=user))
            s.commit()
        return self.members(user, study_id)

    def _reader(self, user: str) -> Callable[[str], Run]:
        return lambda run_id: self.readable_run(user, run_id)

    def readable_run(self, user: str, run_id: str) -> Run:
        """A run the user may read: their own, or one in a study shared with them."""
        run = self.db.get(run_id)
        if run is not None and run.owner_id != user and run.study_id:
            with self.db.session() as s:
                st = s.get(Study, run.study_id)
            if st is not None and self.role(user, st) is not None:
                return run
        if run is None or run.owner_id != user:
            raise ValueError(f"run {run_id!r} not found")
        return run

    def update(self, owner: str, study_id: str, **fields: Any) -> Study:
        st = self.get(owner, study_id, "owner" if "budget" in fields else "edit")
        if "objectives" in fields:
            # none given: back to the product's current defaults
            fields["objectives_default"] = not fields["objectives"]
            fields["objectives"] = (self._check_objectives(st.product, fields["objectives"])
                                    or list(PRODUCTS[st.product].objectives))
        if "budget" in fields:
            fields["budget"] = self._check_budget_fields(fields["budget"])
        if "constraints" in fields:
            fields["constraints"] = self.check_constraints(st.product, fields["constraints"])
        if fields.get("status") not in (None, "active", "done", "archived"):
            raise ValueError("status must be active, done or archived")
        if fields.get("baseline_run_id"):
            run = self.readable_run(owner, fields["baseline_run_id"])
            if run.product != st.product:
                raise ValueError("the baseline must be a run of the study's product")
        with self.db.session() as s:
            st = s.get(Study, study_id)
            for k, v in fields.items():
                setattr(st, k, v)
            s.commit()
            s.refresh(st)
        if fields.get("baseline_run_id") and run.study_id != study_id:
            self.attach(owner, study_id, [fields["baseline_run_id"]], keep_trial=True)
        return st

    def delete(self, owner: str, study_id: str) -> None:
        """Removes the study, its trials, surrogates and programs; runs and chats stay, unlinked."""
        self.get(owner, study_id, "owner")
        for sg in self.surrogates.list(owner, study_id):
            self.surrogates.delete(owner, study_id, sg.id)
        for p in self.programs.list(owner, study_id):
            self.programs.delete(owner, study_id, p.id)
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
        self.get(owner, study_id, "edit")
        self.trial(study_id, trial_id)
        with self.db.session() as s:
            t = s.get(Trial, trial_id)
            for k, v in fields.items():
                setattr(t, k, v)
            s.commit()
            s.refresh(t)
            return t

    def decided_by(self, study: Study) -> list[str]:
        """The KPIs designs of the study are chosen by: its objectives and constrained KPIs."""
        return list(dict.fromkeys([*self.objectives(study), *(c["kpi"] for c in self.constraints(study))]))

    def unreliable(self, study: Study, runs: Iterable[Run]) -> list[Run]:
        """The comparable runs that choose no designs and teach no model of the study."""
        screening, keys = PRODUCTS[study.product].screening, self.decided_by(study)
        return [r for r in runs if comparable(r) and not reliable(screening, r.kpis, keys)]

    def _why_unreliable(self, study: Study, runs: Iterable[Run]) -> str:
        """Said to whoever plans designs; empty when none is left out."""
        if not (bad := self.unreliable(study, runs)):
            return ""
        whys = [w for r in bad for k, w in PRODUCTS[study.product].uncertain(r.kpis).items() if k in self.decided_by(study)]
        return f"{len(bad)} completed {'run is' if len(bad) == 1 else 'runs are'} left out, e.g. {bad[0].label}: {whys[0]}"

    def _elite(self, study: Study, runs: list[Run], top_k: int) -> list[Run]:
        """Designs a refinement centres on: for two objectives the Pareto front (if it has at
        least two designs), else the ranking of the first objective; at most top_k, best first
        objective first (a front spanning the whole parent range would not narrow anything).
        Only designs computed under the same conditions (the most
        frequent ones) and whose KPIs may order designs. With constraints: the designs that meet them
        for certain; while none does, those that come closest to it."""
        better = PRODUCTS[study.product].better
        objs = self.objectives(study)
        screening, cons = PRODUCTS[study.product].screening, self.constraints(study)
        every = main_group(r for r in runs if comparable(r) and r.id != study.baseline_run_id)
        done = [r for r in every if reliable(screening, r.kpis, self.decided_by(study))]
        if every and not done:
            raise ValueError(f"no design to refine on: {self._why_unreliable(study, every)}")
        if cons:
            ok = [r for r in done if decide(screening, r.kpis, cons) == "feasible"]
            if not ok:
                return sorted(done, key=lambda r: violation_total(r.kpis, with_margin(screening, cons)))[:top_k]
            done = ok
        if not objs:
            raise ValueError("the study has no objectives to refine on")
        if len(objs) == 2:
            front = [done[i] for i in pareto([r.kpis for r in done], {k: better[k] for k in objs})]
            if len(front) >= 2:
                return front[:top_k]  # pareto() sorts by the first objective
        return [done[i] for i in rank([r.kpis for r in done], objs[0], better[objs[0]])][:top_k]

    def plan(self, owner: str, study_id: str, kind: str, spec: dict,
             parent_trial_id: str | None = None, options: dict | None = None) -> dict:
        """What a trial would submit: {"designs": [patch, ...], "spec": completed spec, "options":
        complete options of the runs, "conditions": those that decide what they compare with,
        "plan_id": changes when the designs, conditions, parent or training runs do. It does not
        cover the predictions shown, nor where the runs go and what they cost (cluster, ranks)}."""
        out = self._plan(owner, study_id, kind, spec, parent_trial_id, options)
        product = self.get(owner, study_id).product
        out["options"] = self._options(owner, product, out["options"], out["spec"].get("base_run_id") or None)
        PRODUCTS[product].require_mesher(out["options"])
        cond = PRODUCTS[product].condition
        version = installed_version(product, out["options"])
        out["conditions"] = (flatten(cond(out["options"])) if cond else {}) | (
            {"mesher_version": version} if version else {}) or None
        out["cautions"] = self._plan_cautions(self.get(owner, study_id), out["spec"], version, parent_trial_id)
        fixed = {k: v for k, v in out["spec"].items() if k != "predictions"}
        text = json.dumps([kind, parent_trial_id, out["designs"], out["options"], fixed, version], sort_keys=True, default=str)
        out["plan_id"] = hashlib.sha256(text.encode()).hexdigest()[:16]
        return out

    def _plan_cautions(self, st: Study, spec: dict, version: str | None, parent: str | None) -> list[str]:
        """What to know before a trial that builds on earlier runs is submitted."""
        ids = spec.get("elite_run_ids") or spec.get("training_run_ids") or []
        runs = [r for i in ids if (r := self.db.get(i))]
        out = []
        if other := sorted({v for r in runs if (v := mesher_version(r)) != version and v}):
            out.append(f"the runs it is based on were meshed with version {', '.join(other)} of the mesher, the new ones "
                       f"with {version}: they are compared among themselves, not with the earlier ones")
        screening = PRODUCTS[st.product].screening
        if screening and runs:
            trials = [parent] if spec.get("elite_run_ids") else spec.get("trial_ids")
            if why := self._why_unreliable(st, [r for r in self.db.list(None, study_id=st.id, limit=2000)
                                                if not trials or r.trial_id in trials]):
                out.append(why)
            cons = self.constraints(st)
            if cons and not any(decide(screening, r.kpis, cons) == "feasible" for r in runs):
                out.append("no run it is based on meets the constraints for certain: the designs aim at doing so")
        return out + ([screening.text] if screening else [])

    def _carry(self, owner: str, product: str, runs: list[Run], inputs: list[str], base: str | None,
               spec: dict) -> dict:
        """The parameters of `runs` that a new design would lose: not varied by the trial, and
        different from its base (else the product's defaults)."""
        typical, varied = background(runs, inputs)
        ref = resolve_design(self.db, owner, product, None, None, base, self._reader(owner))[0]
        if varied:  # the runs differ in more than the inputs: the most frequent value is used
            spec["ignored_params"] = varied
        return {k: v for k, v in typical.items() if k in ref and ref[k] != v}

    def _plan(self, owner: str, study_id: str, kind: str, spec: dict,
              parent_trial_id: str | None = None, options: dict | None = None) -> dict:
        """A trial that learns from earlier runs (refine, suggest, surrogate) and gives neither
        options nor a base run is run under those runs' conditions, and without a base run it keeps
        their other parameters."""
        st = self.get(owner, study_id, "edit")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        spec = dict(spec or {})
        base = spec.get("base_run_id") or None
        options = dict(options or {})
        given_base, fixed = base, {}
        inherit = not options and not base and PRODUCTS[st.product].condition is not None
        if kind == "refine":
            if not parent_trial_id:
                raise ValueError("a refinement needs parent_trial_id")
            parent = self.trial(study_id, parent_trial_id)
            runs = self.db.list(None, study_id=study_id, trial_id=parent.id, limit=500)
            elite = self._elite(st, runs, int(spec.get("top_k", 3)))
            if not elite:
                raise ValueError("the parent trial has no completed designs yet")
            parent_ranges = parent.spec.get("ranges") or self._observed_ranges(st.product, runs)
            if not parent_ranges:
                raise ValueError("the parent trial varied no numeric parameter")
            spec["ranges"] = refine_ranges(parent_ranges, [r.params for r in elite],
                                           float(spec.get("shrink", 0.5)))
            spec["elite_run_ids"] = [r.id for r in elite]
            spec.update(objectives=self.objectives(st), constraints=self.constraints(st))  # chosen by
            if inherit:
                options = PRODUCTS[st.product].stored(elite[0].options)
            base = base or parent.spec.get("base_run_id")
            spec["base_run_id"] = base
            if not given_base:
                fixed = self._carry(owner, st.product, elite, list(parent_ranges), base, spec)
            spec.setdefault("n", 8)
        if kind == "surrogate":
            planned, options = self._surrogate(owner, st, spec, base, options, inherit)
            if len(planned) + bool(spec.get("include_baseline")) > MAX_TRIAL:
                raise ValueError(f"at most {MAX_TRIAL} runs per trial")
            return {"designs": [patch for patch, _ in planned], "spec": spec, "options": options}
        if kind == "suggest":
            planned, options = self._suggest(owner, st, spec, base, options, inherit)
            if len(planned) + bool(spec.get("include_baseline")) > MAX_TRIAL:
                raise ValueError(f"at most {MAX_TRIAL} runs per trial")
            return {"designs": [patch for patch, _ in planned], "spec": spec, "options": options}
        if kind in ("doe", "refine"):
            planned = plan_designs(self.db, owner, st.product, base, None,
                                   {"n": spec.get("n", 8), "ranges": spec.get("ranges") or {},
                                    "seed": spec.get("seed", 1)}, self._reader(owner), fixed)
        else:
            planned = plan_designs(self.db, owner, st.product, base, spec.get("designs"), None,
                                   self._reader(owner))
        if len(planned) + bool(spec.get("include_baseline")) > MAX_TRIAL:
            raise ValueError(f"at most {MAX_TRIAL} runs per trial")
        return {"designs": [patch for patch, _ in planned], "spec": spec, "options": options}

    def _suggest(self, owner: str, st: Study, spec: dict, base: str | None, options: dict,
                 inherit: bool) -> tuple[list[tuple[dict, dict]], dict]:
        """Designs from Bayesian optimisation over the study's completed runs (suggest.py).
        spec: q (designs, default 4), ranges (default: those of the study's trials, else the
        observed ones), trial_ids (default: all trials), seed. Fills in what it used and the
        model's predictions (per design and objective: mean and standard deviation). Learns only
        from runs under the conditions the designs will be computed with; returns them as options."""
        better = PRODUCTS[st.product].better
        objs = self.objectives(st)
        if not objs:
            raise ValueError("the study has no objectives to optimise")
        cons = self.constraints(st)
        keys, ranges, done = self.dataset(st, spec.get("ranges"), spec.get("trial_ids"),
                                          [*objs, *(c["kpi"] for c in cons)],
                                          None if inherit else self._options(owner, st.product, options, base),
                                          for_new_runs=True)
        if inherit:
            options = PRODUCTS[st.product].stored(done[-1].options)
        fixed = self._fixed(owner, st.product, background(done, keys)[0], base)
        if left := self.left_out(st, keys, done, spec.get("trial_ids")):
            spec["left_out"] = left
        x = scaled(done, keys, ranges)
        y = np.array([[objective_value(r.kpis, o, better[o]) for o in objs] for r in done])
        # designs are to meet the limits for certain: with what another mesh can change to spare
        clear = with_margin(PRODUCTS[st.product].screening, cons)
        g = np.array([[constraint_margin(r.kpis, c) for c in clear] for r in done]) if cons else None
        q = int(spec.get("q", 4))
        if not 1 <= q <= MAX_TRIAL:
            raise ValueError(f"q must be between 1 and {MAX_TRIAL}")
        seed = int(spec.get("seed", 1))

        def patch_of(p: np.ndarray) -> dict:
            return {k: round(ranges[k][0] + float(v) * (ranges[k][1] - ranges[k][0]), 4)
                    for k, v in zip(keys, p, strict=True)} | fixed

        def valid(p: np.ndarray) -> bool:  # product constraints (e.g. geometry) hold
            try:
                resolve_design(self.db, owner, st.product, patch_of(p), None, base, self._reader(owner))
                return True
            except (ValidationError, ValueError):
                return False
        found = suggest_mod.suggest(x, y, q, seed=seed, valid=valid, g=g,
                                    kinds=[(c["kpi"], c["op"]) for c in cons])
        if not found:
            raise ValueError("no valid new design found inside the ranges")
        sign = {o: (1 if better[o] == "lower" else -1) for o in objs}
        spec.update(q=q, seed=seed, ranges=ranges, training_runs=len(done),
                    training_run_ids=sorted(r.id for r in done), objectives=objs, constraints=cons,
                    predictions=[{o: [round(sign[o] * s.mean[j], 6), round(s.sd[j], 6)]
                                  for j, o in enumerate(objs)} | {"ei": round(s.ei, 6)}
                                 | ({"feasible_p": round(s.feasible_p, 3)} if cons else {})
                                 for s in found],
                    feasible_runs=sum(feasible(r.kpis, clear) for r in done) if cons else None)
        return [(patch_of(s.x), resolve_design(self.db, owner, st.product, patch_of(s.x), None, base,
                                                     self._reader(owner))[0])
                for s in found], options

    def _fixed(self, owner: str, product: str, typical: dict, base: str | None) -> dict:
        """What a model's designs need besides its inputs so that they are like the runs it learnt
        from. A base run that differs from what all of those share is refused."""
        ref = resolve_design(self.db, owner, product, None, None, base, self._reader(owner))[0]
        differ = {k: v for k, v in typical.items() if k in ref and ref[k] != v}
        if base and differ:
            raise ValueError(f"the base run differs from the runs the model learnt from in {', '.join(sorted(differ))}, "
                             "which the model does not know: leave out base_run_id, or run a DOE from that base")
        return {} if base else differ

    def _options(self, owner: str, product: str, options: dict, base: str | None) -> dict:
        """The complete options of a trial's runs."""
        return resolve_design(self.db, owner, product, None, options, base, self._reader(owner))[1]

    def dataset(self, st: Study, ranges: dict | None = None, trial_ids: list[str] | None = None,
                outputs: list[str] = (), options: dict | None = None, for_new_runs: bool = False) -> tuple[list[str], dict[str, list[float]], list[Run]]:
        """What a model of the study learns from: the parameter keys (sorted), their ranges
        (given; else the union of the study's trial ranges; else what the runs varied) and the
        completed, comparable runs that have every parameter and every KPI in `outputs`, and reliable
        values of what the study decides by, all under the same
        conditions: those of `options` (default: the most frequent ones), and one version of the
        mesher: the installed one `for_new_runs` (their results must compare with the model's) and
        otherwise wherever enough runs have it. They also agree in every
        parameter that is no key (the most frequent combination); where too few do and no ranges
        were given, the numeric parameters in which they differ become keys."""
        runs = self.db.list(None, study_id=st.id, limit=2000)
        if trial_ids:
            runs = [r for r in runs if r.trial_id in set(trial_ids)]
        why = self._why_unreliable(st, runs)
        out = {r.id for r in self.unreliable(st, runs)}
        runs = [r for r in runs if r.id not in out]
        every = [r for r in runs if comparable(r)]
        if why and not every:
            raise ValueError(f"no run to learn from: {why}")
        now = [r for r in every if mesher_version(r) == installed_version(st.product, r.options)]
        if len(now) < len(every) and not for_new_runs and options is None:
            try:  # enough runs of the installed mesher: a model of those can also be checked
                return self._dataset(st, runs, every, main_group(now), ranges, outputs, None)
            except ValueError:
                pass
            now = every
        group = main_group(now) if options is None else [
            r for r in every if run_key(r) == key_of(st.product, options, installed_version(st.product, options))]
        try:
            return self._dataset(st, runs, every, group, ranges, outputs, options)
        except ValueError as e:
            if not why:
                raise
            raise ValueError(f"{e} ({why})") from e

    def _dataset(self, st: Study, runs: list[Run], every: list[Run], group: list[Run], ranges: dict | None,
                 outputs: list[str], options: dict | None) -> tuple[list[str], dict[str, list[float]], list[Run]]:
        given = bool(ranges)
        if not ranges:
            ranges, learnt = {}, {r.trial_id for r in group}
            for t in self.trials(st.id):
                if t.id not in learnt:  # a trial under other conditions says nothing about these
                    continue
                for k, (lo, hi) in (t.spec.get("ranges") or {}).items():
                    a, b = ranges.get(k, (lo, hi))
                    ranges[k] = [min(a, lo), max(b, hi)]
            # what runs under other conditions varied only serves the message about too few runs
            ranges = (ranges or self._observed_ranges(st.product, group)
                      or (self._observed_ranges(st.product, runs) if len(group) < 2 else {}))
        ranges = {k: [float(v[0]), float(v[1])] for k, v in ranges.items()}
        if not ranges:
            raise ValueError("no numeric parameter varies in this study yet: run a DOE first")
        if bad := sorted(set(ranges) - numeric_params(st.product)):
            raise ValueError(f"not numeric parameters of {st.product}: {bad}")

        def usable(keys: list[str]) -> list[list[Run]]:
            return split_params([r for r in group if all(isinstance(r.params.get(k), (int, float)) for k in keys)
                                 and all(_number(r.kpis.get(o)) for o in outputs)], keys)

        keys = sorted(ranges)
        alike = usable(keys)
        need = suggest_mod.min_runs(len(keys))
        if len(alike) > 1 and len(alike[0]) < need and not given:
            wider = {**self._observed_ranges(st.product, [r for g in alike for r in g]), **ranges}
            more = usable(sorted(wider))
            if more and len(more[0]) >= suggest_mod.min_runs(len(wider)):
                ranges, keys, alike = wider, sorted(wider), more
                need = suggest_mod.min_runs(len(keys))
        done = alike[0] if alike else []
        if len(done) < need:
            other = ""
            if len(alike) > 1:
                differ = background([r for g in alike for r in g], keys)[1]
                other = (f" (of {sum(map(len, alike))}) that agree in the parameters the model would not know "
                         f"({', '.join(differ)}; give ranges for the numeric ones to learn them as well);")
            if len(group) < len(every):  # say what the runs that do not count were computed with
                rest = describe(every) or [{"label": self._differs(every[0], options), "run_ids": [r.id for r in every]}]
                other = (" under the same conditions (the study's runs: "
                         + "; ".join(f"{len(c['run_ids'])} with {c['label']}" for c in rest)
                         + "). Give the trial the options of the runs to learn from, or")
            raise ValueError(f"{len(done)} completed runs{other or ';'} a model of {len(keys)} parameters needs "
                             f"at least {need}: run a DOE first")
        return keys, ranges, done

    @staticmethod
    def _differs(run: Run, options: dict | None) -> str:
        """What the conditions of a run and of new runs with these options differ in."""
        opts = run.options if options is None else options
        was, now = mesher_version(run), installed_version(run.product, opts)
        text = labels(run.product, [run.options, opts])[0]
        return ", ".join(filter(None, (text, f"mesher version {was} (installed: {now})" if was != now else "")))

    def left_out(self, st: Study, keys: list[str], done: list[Run], trial_ids: list[str] | None = None) -> dict | None:
        """The runs under the conditions of `done` that a model of `keys` could not learn from too,
        because they differ in other parameters: {"runs": number, "differ_in": [parameters]}."""
        used = {r.id for r in done}
        cond = run_key(done[0])
        rest = [r for r in self.db.list(None, study_id=st.id, limit=2000)
                if r.id not in used and comparable(r) and run_key(r) == cond and not self.unreliable(st, [r])
                and (not trial_ids or r.trial_id in trial_ids) and background([done[0], r], keys)[1]]
        return {"runs": len(rest), "differ_in": background([*done, *rest], keys)[1]} if rest else None

    def design_check(self, owner: str, study_id: str, base: str | None = None) -> Callable[[dict], bool]:
        """Whether a design (parameter changes) satisfies the product's constraints."""
        st = self.get(owner, study_id)

        def ok(patch: dict) -> bool:
            try:
                resolve_design(self.db, owner, st.product, patch, None, base, self._reader(owner))
                return True
            except (ValidationError, ValueError):
                return False
        return ok

    def _surrogate(self, owner: str, st: Study, spec: dict, base: str | None, options: dict,
                   inherit: bool) -> tuple[list[tuple[dict, dict]], dict]:
        """Designs to check a surrogate with: spec {surrogate_id, designs}. Fills in the model's
        predictions (per design: {KPI: [mean, sd]}, extrapolated). The designs are computed under
        the conditions the surrogate learnt from: elsewhere its predictions say nothing."""
        sg = self.surrogates.get(owner, st.id, str(spec.get("surrogate_id") or ""))
        trained = self.surrogates.trained_on(sg)
        if trained is None:
            raise ValueError("the surrogate learnt from runs under different conditions, from runs that differ in "
                             "parameters it does not know, or from runs that no longer exist, so its designs cannot be checked: train a new surrogate")
        if inherit:
            options = PRODUCTS[st.product].stored(trained["options"])
        else:
            asked = self._options(owner, st.product, options, base)
            if key_of(st.product, trained["options"], None) != key_of(st.product, asked, None):
                a, b = labels(st.product, [asked, trained["options"]])
                raise ValueError(f"the surrogate learnt from runs with {b}, these designs would run with {a}: "
                                 "give the same options, or train a surrogate on such runs")
        was, now = trained.get("mesher_version"), installed_version(st.product, trained["options"])
        if was != now:
            raise ValueError(f"the surrogate learnt from runs meshed with version {was} of the mesher, and {now} is installed: "
                             "its predictions cannot be checked with other meshes. Run a DOE and train a new surrogate")
        fixed = self._fixed(owner, st.product, trained["fixed"], base)
        planned = plan_designs(self.db, owner, st.product, base, spec.get("designs"), None,
                               self._reader(owner), fixed)
        for i, (_, params) in enumerate(planned, 1):
            if bad := [k for k, v in trained["fixed"].items() 
                       if k in params and params[k] != v]:
                raise ValueError(f"design {i} changes {', '.join(bad)}, which the surrogate does not know "
                                 f"(its inputs: {', '.join(sg.inputs)})")
        preds = self.surrogates.predict(owner, st.id, sg.id, [patch for patch, _ in planned])
        spec.update(surrogate_kind=sg.kind, training_runs=len(sg.training_run_ids),
                    objectives=self.surrogates.screen_objectives(st, sg) or sg.outputs[:1],
                    predictions=[{k: [round(m, 6), round(sd, 6)] for k, (m, sd) in p["pred"].items()}
                                 | {"extrapolated": p["extrapolated"]} for p in preds])
        return planned, options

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
               chat_session_id: str | None = None, array: bool = True,
               plan_id: str | None = None) -> tuple[Trial, list[Run]]:
        """plan_id: of the preview the user agreed to; refused when the trial would now differ."""
        st = self.get(owner, study_id, "edit")
        planned = self.plan(owner, study_id, kind, {**spec, "include_baseline": include_baseline},
                            parent_trial_id, options)
        if plan_id and plan_id != planned["plan_id"]:
            raise ValueError("the study has changed since the preview (e.g. more runs completed), and the "
                             "trial's designs, conditions or training runs with it: preview it again")
        options = planned["options"]
        placement = None
        if is_auto(cluster):  # one cluster for the whole trial (one job array)
            cluster, placement = self.runner.placer.choose(
                owner, st.product, ntasks, cluster, count=len(planned["designs"]) + bool(include_baseline))
        spec = {**planned["spec"], "cluster": cluster, "ntasks": ntasks, "options": options or {}}
        self.runner.require_cluster(owner, cluster)
        self.runner.check_ranks(cluster, ntasks)
        base = spec.get("base_run_id")
        # validate everything before the first run is queued
        designs = [(patch, *resolve_design(self.db, owner, st.product, patch, options, base,
                                           self._reader(owner)))
                   for patch in planned["designs"]]
        self.check_budget(owner, st, cluster, ntasks, len(designs) + bool(include_baseline))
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
        # several designs on a scheduler with job arrays: one job, each design an element
        as_array = array and self.runner.uses_arrays(cluster, n + bool(include_baseline), ntasks)
        links = {"study_id": study_id, "trial_id": trial.id, "start": not as_array, "placement": placement}
        if include_baseline:
            params, opts = resolve_design(self.db, owner, st.product, None, options, base,
                                          self._reader(owner))
            run = self.runner.create(owner, st.product, cluster, params, opts, ntasks,
                                     f"{st.name} T{seq} baseline", **links)
            runs.append(run)
            if not st.baseline_run_id:
                self.update(owner, study_id, baseline_run_id=run.id)
        for i, (patch, params, opts) in enumerate(designs, 1):
            runs.append(self.runner.create(owner, st.product, cluster, params, opts, ntasks,
                                           f"{st.name} T{seq} D{i:02d} {_short(patch)}".strip(),
                                           **links))
        if as_array:
            self.runner.start_array([r.id for r in runs])
        self._touch(study_id)
        return trial, runs

    # runs -------------------------------------------------------------------------------

    def attach(self, owner: str, study_id: str, run_ids: list[str], trial_id: str | None = None,
               keep_trial: bool = False) -> int:
        st = self.get(owner, study_id, "edit")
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
        self.get(owner, study_id, "edit")
        run = self.db.get(run_id)
        if run is None:
            raise KeyError(f"run {run_id!r} not found")
        if run.study_id != study_id:
            raise KeyError("run not in this study")
        self.db.update(run_id, study_id=None, trial_id=None)
        st = self.get(owner, study_id)
        if st.baseline_run_id == run_id:
            self.update(owner, study_id, baseline_run_id=None)

    # summaries --------------------------------------------------------------------------

    def summary(self, owner: str, study: Study, detail: bool = False) -> dict:
        runs = self.db.list(None, study_id=study.id, limit=2000)
        objs = self.objectives(study)
        better = PRODUCTS[study.product].better

        # a failed run that was retried or resumed is superseded, not an open failure
        superseded = {r.restart_of for r in runs if r.restart_of}
        cons = self.constraints(study)

        screening = PRODUCTS[study.product].screening

        def counts(rs: list[Run]) -> dict:
            done = [r for r in rs if r.state == "COMPLETED"]
            judged = [decide(screening, r.kpis, cons) for r in done if comparable(r)] if cons else None
            return {"runs": len(rs), "completed": len(done),
                    "feasible": None if judged is None else judged.count("feasible"),
                    # near a limit, or by a value that depends on the mesh: neither met nor broken
                    "undecided": None if judged is None else judged.count("undecided"),
                    "not_comparable": sum(not comparable(r) for r in done),
                    "failed": sum(r.state in ("FAILED", "ERROR", "CANCELLED")
                                  and r.id not in superseded for r in rs),
                    "active": sum(not r.is_terminal for r in rs)}

        def best(rs: list[Run]) -> dict | None:
            if not objs:
                return None
            designs = main_group(r for r in rs if comparable(r) and r.id != study.baseline_run_id)
            designs = [designs[i] for i in qualified(screening, [r.kpis for r in designs], objs[:1], cons)]
            order = rank([r.kpis for r in designs], objs[0], better[objs[0]])
            if not order:
                return None
            r = designs[order[0]]
            return {"run_id": r.id, "label": r.label, "kpi": objs[0], "value": r.kpis[objs[0]],
                    "cautions": cautions(screening, r.kpis, objs, cons)}

        d = study.to_dict() | {"role": self.role(owner, study), "objectives": objs, "constraints": cons,
                               "screening": screening and screening.text,
                               "objectives_set": bool(study.objectives) and not study.objectives_default,
                               **counts(runs), "best": best(runs),
                               "budget": self.budget_status(owner, study, runs)}
        trials = self.trials(study.id)
        d["trials_count"] = len(trials)
        d["trial_seq"] = {t.id: t.seq for t in trials}  # T1, T2 ... for run lists
        if detail:
            d["trials"] = [t.to_dict() | counts(rs) | {"best": best(rs)}
                           for t in trials
                           for rs in [[r for r in runs if r.trial_id == t.id]]]
            # computed under different conditions: compared only within each (most runs first)
            d["conditions"] = describe((r for r in runs if r.state == "COMPLETED"), single=True)
            # what not to conclude from the runs' objectives and constraints: {run id: [text]}
            d["cautions"] = {r.id: c for r in runs if comparable(r)
                             and (c := cautions(screening, r.kpis, objs, cons))}
            d["unassigned_runs"] = sum(r.trial_id is None for r in runs)
        return d
