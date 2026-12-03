"""Chat agent: an LLM that designs, submits and compares simulation runs through tools.

The loop runs server-side and is persisted after every step. Tools that start or stop
cluster work (submit_run, cancel_run) pause the loop until the user approves in the UI.
Progress is pushed through the SSE broker as {"type": "chat", "chat_id", "event": {...}}.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import os
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from simkivo_llm import LLMError, LLMProvider, Message, ToolCall, ToolSpec, argument_errors
from simkivo_llm import create_provider as _create_provider
from pydantic import ValidationError

from .db import ChatSession, ChatStore, Run
from .events import Broker
from .products import PRODUCTS
from .runner import Runner, _public

log = logging.getLogger(__name__)
MAX_STEPS = 12
MAX_STUDY = 30
WAIT_LIMIT_S = 900


def _now() -> str:
    return datetime.now(UTC).isoformat()


DEFAULT_MODEL = os.environ.get("SIMKIVO_LLM_MODEL", "qwen3.5:35b-a3b-q4_K_M")


def default_provider(model: str | None = None) -> LLMProvider:
    return _create_provider({
        "type": os.environ.get("SIMKIVO_LLM_TYPE", "ollama"),
        "model": model or DEFAULT_MODEL,
        "base_url": os.environ.get("SIMKIVO_OLLAMA_URL"),
        "num_ctx": int(os.environ.get("SIMKIVO_LLM_CTX", "32768")),
    })


# --- helpers -----------------------------------------------------------------------------

def deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _schema_summary(schema: dict) -> dict:
    """Compact, LLM-friendly view of a pydantic JSON schema (nested refs resolved)."""
    defs = schema.get("$defs", {})

    def resolve(s: dict) -> dict:
        if "$ref" in s:
            return resolve(defs[s["$ref"].split("/")[-1]])
        if "anyOf" in s:
            return resolve(next(x for x in s["anyOf"] if x.get("type") != "null"))
        return s

    def walk(s: dict) -> dict:
        out = {}
        for name, raw in resolve(s).get("properties", {}).items():
            p = resolve(raw)
            if p.get("type") == "object" and "properties" in p:
                out[name] = walk(p)
                continue
            if p.get("type") == "array" and "items" in p:
                out[name] = {"type": "array", "default": raw.get("default", []),
                             "items": walk(p["items"])}
                continue
            entry = {k: v for k, v in {
                "type": p.get("type"), "default": raw.get("default"),
                "title": raw.get("title"), "description": raw.get("description") or p.get("description"),
                "min": p.get("minimum", p.get("exclusiveMinimum")),
                "max": p.get("maximum", p.get("exclusiveMaximum")),
                "pattern": p.get("pattern"), "enum": p.get("enum"),
            }.items() if v is not None}
            out[name] = entry
        return out

    return walk(schema)


def _derived(product: str, params: dict) -> dict:
    """Cheap engineering quantities so the model can reason before spending cluster time."""
    if product == "crashbox":
        perim = 2 * (params["width"] + params["depth"])
        area = perim * params["thickness"]  # mm^2
        mass_kg = area * params["length"] * 7.85e-6
        # Wierzbicki-Abramowicz mean crush force for a square tube, flow stress ~ 550 MPa
        c = (params["width"] + params["depth"]) / 2
        pm = 9.56 * 550 * params["thickness"] ** (5 / 3) * c ** (1 / 3) / 1000
        return {"section_area_mm2": round(area, 1), "tube_mass_kg": round(mass_kg, 3),
                "estimated_mean_crush_force_kN": round(pm, 1),
                "note": "estimate from the Wierzbicki-Abramowicz formula, not a simulation"}
    if product == "ahmed":
        return {"frontal_area_m2": round(params["width"] * params["height"] * 1e-6, 5),
                "slant_drop_mm": round(params["slant_length"]
                                       * math.sin(math.radians(params["slant_angle"])), 1)}
    return {}


def _run_brief(run: Run, full: bool = False) -> dict:
    d = {"id": run.id, "label": run.label, "product": run.product, "state": run.state,
         "cluster": run.cluster, "kpis": {k: v for k, v in (run.kpis or {}).items()
                                          if not isinstance(v, bool)},
         "url": f"/runs/{run.id}"}
    if full:
        d |= {"params": run.params, "options": run.options, "ntasks": run.ntasks,
              "error": (run.error or "")[-600:] or None, "created_at": _public(run)["created_at"]}
    else:
        d["params"] = run.params
    return d


# --- tools -------------------------------------------------------------------------------

@dataclass
class ChatTool:
    spec: ToolSpec
    handler: Callable[..., Awaitable[Any]]
    needs_approval: bool = False


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [],
            "additionalProperties": False}


class Toolbox:
    def __init__(self, runner: Runner, owner: str) -> None:
        self.runner, self.owner = runner, owner
        products = list(PRODUCTS)
        clusters = list(runner.config.clusters)
        params_any = {"type": "object", "description": "parameter values; omitted keys keep defaults"}
        self.tools: dict[str, ChatTool] = {t.spec.name: t for t in [
            ChatTool(ToolSpec("get_product", "Parameter schema, solver options and KPI meaning of a product.",
                              _obj({"product": {"type": "string", "enum": products}}, ["product"])),
                     self.get_product),
            ChatTool(ToolSpec(
                "list_runs",
                "Runs (newest first) with parameters and KPIs. Use `query` to find a run by "
                "(part of) its label, e.g. when the user names one.",
                _obj({"product": {"type": "string", "enum": products},
                      "query": {"type": "string", "description": "case-insensitive label substring"},
                      "limit": {"type": "integer", "minimum": 1, "maximum": 100}})),
                     self.list_runs),
            ChatTool(ToolSpec("get_run", "One run in full: state, parameters, options, KPIs, error.",
                              _obj({"run_id": {"type": "string"}}, ["run_id"])), self.get_run),
            ChatTool(ToolSpec(
                "compare_runs",
                "KPIs of runs side by side with the % change of each run against the baseline run.",
                _obj({"baseline_run_id": {"type": "string",
                                          "description": "the reference design (usually the original)"},
                      "run_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                                  "maxItems": 7, "description": "designs compared to the baseline"}},
                     ["baseline_run_id", "run_ids"])),
                     self.compare_runs),
            ChatTool(ToolSpec(
                "check_design",
                "Validate parameters (optionally as changes on top of a base run) and return the "
                "complete parameter set plus quick engineering estimates. Costs no cluster time. "
                "Always call this before submit_run.",
                _obj({"product": {"type": "string", "enum": products}, "params": params_any,
                      "base_run_id": {"type": "string", "description": "start from this run's parameters"}},
                     ["product"])), self.check_design),
            ChatTool(ToolSpec(
                "submit_run",
                "Build the CAD/mesh/solver case and submit it to a cluster. Needs the user's approval. "
                "With base_run_id, params and options are changes on top of that run.",
                _obj({"product": {"type": "string", "enum": products}, "params": params_any,
                      "options": {"type": "object", "description": "solver options; omitted keys keep defaults"},
                      "base_run_id": {"type": "string"},
                      "cluster": {"type": "string", "enum": clusters},
                      "ntasks": {"type": "integer", "minimum": 1, "maximum": 512},
                      "label": {"type": "string", "description": "short name shown in the dashboard"}},
                     ["product", "cluster", "label"])), self.submit_run, needs_approval=True),
            ChatTool(ToolSpec(
                "wait_for_runs",
                "Wait until the given runs finish (or the timeout passes) and return their KPIs.",
                _obj({"run_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                      "timeout_s": {"type": "integer", "minimum": 10, "maximum": WAIT_LIMIT_S}},
                     ["run_ids"])), self.wait_for_runs),
            ChatTool(ToolSpec(
                "submit_study",
                "Submit a parameter study (design of experiments) in one go, with ONE approval: either "
                "explicit `designs` (parameter changes per design) or `doe` (Latin hypercube over numeric "
                "parameter ranges). Designs violating product constraints are re-drawn. Optionally adds "
                "an unchanged baseline run. Returns run ids and the study page URL.",
                _obj({"product": {"type": "string", "enum": products},
                      "cluster": {"type": "string", "enum": clusters},
                      "label_prefix": {"type": "string", "description": "e.g. 'Screen study A'; runs "
                                       "are labelled '<prefix> D01 ...'"},
                      "base_run_id": {"type": "string", "description": "designs change this run"},
                      "designs": {"type": "array", "items": {"type": "object"}, "minItems": 1,
                                  "maxItems": MAX_STUDY},
                      "doe": {"type": "object", "description": "{\"n\": 10, \"ranges\": {\"param\": "
                              "[low, high], ...}, \"seed\": 1}",
                              "properties": {"n": {"type": "integer", "minimum": 2, "maximum": MAX_STUDY},
                                             "ranges": {"type": "object"},
                                             "seed": {"type": "integer"}},
                              "required": ["n", "ranges"]},
                      "include_baseline": {"type": "boolean"},
                      "options": {"type": "object"},
                      "ntasks": {"type": "integer", "minimum": 1, "maximum": 512}},
                     ["product", "cluster", "label_prefix"])), self.submit_study, needs_approval=True),
            ChatTool(ToolSpec(
                "rank_runs",
                "Rank many runs of one product by a KPI (e.g. a whole study), with % change against a "
                "baseline and the Pareto-optimal set for two objectives. Select runs by ids or label prefix.",
                _obj({"product": {"type": "string", "enum": products},
                      "run_ids": {"type": "array", "items": {"type": "string"}},
                      "label_prefix": {"type": "string"},
                      "sort_by": {"type": "string", "description": "KPI key"},
                      "second_objective": {"type": "string", "description": "KPI key for the Pareto front"},
                      "baseline_run_id": {"type": "string"}},
                     ["product", "sort_by"])), self.rank_runs),
            ChatTool(ToolSpec("cancel_run", "Cancel a queued or running run. Needs the user's approval.",
                              _obj({"run_id": {"type": "string"}}, ["run_id"])),
                     self.cancel_run, needs_approval=True),
        ]}

    def _run(self, run_id: str) -> Run:
        run = self.runner.db.get(run_id)
        if run is None or run.owner_id != self.owner:
            raise ValueError(f"run {run_id!r} not found; use list_runs to find ids")
        return run

    def _resolve(self, product: str, params: dict | None, options: dict | None,
                 base_run_id: str | None) -> tuple[dict, dict]:
        p = PRODUCTS[product]
        base_params, base_options = {}, {}
        if base_run_id:
            base = self._run(base_run_id)
            if base.product != product:
                raise ValueError(f"base run {base_run_id} is a {base.product}, not a {product}")
            base_params, base_options = base.params, base.options
        full_params = p.params.model_validate(deep_merge(base_params, params or {})).model_dump()
        full_options = p.options.model_validate(deep_merge(base_options, options or {})).model_dump()
        return full_params, full_options

    async def get_product(self, product: str) -> dict:
        p = PRODUCTS[product]
        return {"name": p.name, "title": p.title, "solver": p.solver,
                "params": _schema_summary(p.params.model_json_schema()),
                "options": _schema_summary(p.options.model_json_schema()),
                "kpis": [{"key": k, "unit": u, "better": b} for k, u, b in p.kpi_columns]}

    async def list_runs(self, product: str | None = None, query: str | None = None,
                        limit: int = 20) -> list[dict]:
        runs = self.runner.db.list(self.owner, product, 500)
        if query:
            q = query.casefold()
            runs = [r for r in runs if q in r.label.casefold()]
        return [_run_brief(r) for r in runs[:limit]]

    async def get_run(self, run_id: str) -> dict:
        return _run_brief(self._run(run_id), full=True)

    async def compare_runs(self, baseline_run_id: str, run_ids: list[str]) -> dict:
        base = self._run(baseline_run_id)
        others = [self._run(i) for i in run_ids if i != baseline_run_id]
        if any(r.product != base.product for r in others):
            raise ValueError("runs belong to different products")
        kpis = []
        for key, unit, better in PRODUCTS[base.product].kpi_columns:
            b = base.kpis.get(key)
            row = {"kpi": key, "unit": unit, "better": better, "baseline": b, "designs": []}
            for r in others:
                v = r.kpis.get(key)
                pct = (round((v - b) / abs(b) * 100, 1)
                       if isinstance(v, (int, float)) and isinstance(b, (int, float)) and b else None)
                verdict = None if pct is None or abs(pct) < 0.05 else (
                    "better" if (pct > 0) == (better == "higher") else "worse")
                row["designs"].append({"run": r.label, "value": v, "change_vs_baseline_pct": pct,
                                       "verdict": verdict})
            kpis.append(row)
        ids = [base.id, *(r.id for r in others)]
        return {"baseline": {"id": base.id, "label": base.label, "params": base.params},
                "designs": [{"id": r.id, "label": r.label, "state": r.state,
                             "changed_params": {k: v for k, v in r.params.items()
                                                if base.params.get(k) != v}} for r in others],
                "kpis": kpis, "compare_url": "/compare?ids=" + ",".join(ids)}

    async def check_design(self, product: str, params: dict | None = None,
                           base_run_id: str | None = None) -> dict:
        full, _ = self._resolve(product, params, None, base_run_id)
        return {"valid": True, "params": full, "estimates": _derived(product, full)}

    async def submit_run(self, product: str, cluster: str, label: str, params: dict | None = None,
                         options: dict | None = None, base_run_id: str | None = None,
                         ntasks: int = 4) -> dict:
        full_params, full_options = self._resolve(product, params, options, base_run_id)
        run = self.runner.create(self.owner, product, cluster, full_params, full_options, ntasks, label)
        return {"submitted": True, "run_id": run.id, "label": run.label, "url": f"/runs/{run.id}",
                "hint": "call wait_for_runs to get the KPIs once it finishes"}

    async def wait_for_runs(self, run_ids: list[str], timeout_s: int = 600) -> dict:
        deadline = asyncio.get_running_loop().time() + min(timeout_s, WAIT_LIMIT_S)
        while True:
            runs = [self._run(i) for i in run_ids]
            if all(r.is_terminal for r in runs) or asyncio.get_running_loop().time() > deadline:
                return {"all_finished": all(r.is_terminal for r in runs),
                        "runs": [_run_brief(r, full=True) for r in runs]}
            await asyncio.sleep(3)

    def _study_designs(self, product: str, base_run_id: str | None, designs: list[dict] | None,
                       doe: dict | None) -> list[tuple[dict, dict]]:
        """(patch, full params) per design; DOE samples that violate constraints are re-drawn."""
        if bool(designs) == bool(doe):
            raise ValueError("give exactly one of `designs` or `doe`")
        out: list[tuple[dict, dict]] = []
        if designs:
            for i, patch in enumerate(designs, 1):
                try:
                    out.append((patch, self._resolve(product, patch, None, base_run_id)[0]))
                except (ValidationError, ValueError) as e:
                    raise ValueError(f"design {i} {patch}: {e}") from e
            return out
        ranges = {k: (float(v[0]), float(v[1])) for k, v in doe["ranges"].items()}
        numeric = {k for k, v in PRODUCTS[product].params.model_json_schema()["properties"].items()
                   if v.get("type") in ("number", "integer")}
        if bad := sorted(set(ranges) - numeric):
            raise ValueError(f"not numeric parameters of {product}: {bad} (numeric: {sorted(numeric)})")
        rng = random.Random(doe.get("seed", 1))
        n = int(doe["n"])
        strata = {k: rng.sample(range(n), n) for k in ranges}
        for i in range(n):
            for attempt in range(60):
                # stratified (Latin hypercube) first, then uniform re-draws if constrained out
                patch = {k: round(lo + ((strata[k][i] + rng.random()) / n if attempt == 0
                                        else rng.random()) * (hi - lo), 4)
                         for k, (lo, hi) in ranges.items()}
                try:
                    out.append((patch, self._resolve(product, patch, None, base_run_id)[0]))
                    break
                except (ValidationError, ValueError):
                    continue
            else:
                raise ValueError(f"could not find a valid design {i + 1} inside the ranges {doe['ranges']}")
        return out

    async def submit_study(self, product: str, cluster: str, label_prefix: str,
                           base_run_id: str | None = None, designs: list[dict] | None = None,
                           doe: dict | None = None, include_baseline: bool = False,
                           options: dict | None = None, ntasks: int = 4) -> dict:
        planned = self._study_designs(product, base_run_id, designs, doe)
        if len(planned) + include_baseline > MAX_STUDY:
            raise ValueError(f"at most {MAX_STUDY} runs per study")
        submitted = []
        if include_baseline:
            params, opts = self._resolve(product, None, options, base_run_id)
            run = self.runner.create(self.owner, product, cluster, params, opts, ntasks,
                                     f"{label_prefix} baseline")
            submitted.append({"run_id": run.id, "label": run.label})
        for i, (patch, _) in enumerate(planned, 1):
            params, opts = self._resolve(product, patch, options, base_run_id)
            short = " ".join(f"{k}={v:g}" if isinstance(v, (int, float)) else f"{k}={v}"
                             for k, v in patch.items())[:60]
            run = self.runner.create(self.owner, product, cluster, params, opts, ntasks,
                                     f"{label_prefix} D{i:02d} {short}".strip())
            submitted.append({"run_id": run.id, "label": run.label, "changes": patch})
        return {"submitted": len(submitted), "runs": submitted,
                "study_url": f"/study?product={product}&prefix={quote(label_prefix)}",
                "hint": "runs queue on the cluster; call wait_for_runs (repeatedly for long studies), "
                        "then rank_runs"}

    async def rank_runs(self, product: str, sort_by: str, run_ids: list[str] | None = None,
                        label_prefix: str | None = None, second_objective: str | None = None,
                        baseline_run_id: str | None = None) -> dict:
        if run_ids:
            runs = [self._run(i) for i in run_ids]
        elif label_prefix:
            runs = [r for r in self.runner.db.list(self.owner, product, 500)
                    if r.label.startswith(label_prefix)]
        else:
            raise ValueError("give run_ids or label_prefix")
        better = {k: b for k, _, b in PRODUCTS[product].kpi_columns}
        if sort_by not in better:
            raise ValueError(f"unknown KPI {sort_by!r}; choose from {sorted(better)}")
        done = [r for r in runs if isinstance(r.kpis.get(sort_by), (int, float))]
        done.sort(key=lambda r: r.kpis[sort_by], reverse=better[sort_by] == "higher")
        base = (self._run(baseline_run_id) if baseline_run_id
                else next((r for r in done if "baseline" in r.label.lower()), None))

        def pct(r: Run, k: str):
            v, b = r.kpis.get(k), base.kpis.get(k) if base else None
            return round((v - b) / abs(b) * 100, 2) if isinstance(v, (int, float)) and b else None

        pareto: list[str] = []
        if second_objective in better:
            # both objectives as "lower is better"; dominated = another run is no worse on both
            # and strictly better on one
            def obj(r: Run) -> tuple[float, float]:
                return tuple(r.kpis[k] * (1 if better[k] == "lower" else -1)
                             for k in (sort_by, second_objective))
            pts = [r for r in done if isinstance(r.kpis.get(second_objective), (int, float))]
            for r in pts:
                a = obj(r)
                dominated = any(all(x <= y for x, y in zip(obj(o), a, strict=True)) and obj(o) != a
                                for o in pts if o is not r)
                if not dominated:
                    pareto.append(r.label)
        return {
            "sort_by": sort_by, "better": better[sort_by], "baseline": base.label if base else None,
            "pending": [r.label for r in runs if not r.is_terminal],
            "ranking": [{"rank": i + 1, "label": r.label, "id": r.id, sort_by: r.kpis[sort_by],
                         **({second_objective: r.kpis.get(second_objective)} if second_objective else {}),
                         "change_vs_baseline_pct": pct(r, sort_by), "params": r.params}
                        for i, r in enumerate(done[:30])],
            "pareto_optimal": pareto,
            "study_url": f"/study?product={product}" + (f"&prefix={quote(label_prefix)}" if label_prefix else ""),
        }

    async def cancel_run(self, run_id: str) -> dict:
        run = await self.runner.cancel(self._run(run_id).id)
        return {"run_id": run.id, "state": run.state}

    def preview(self, call: ToolCall) -> dict:
        """What the approval card shows: the resolved spec, not the model's raw arguments."""
        a = call.arguments
        if call.name == "submit_run":
            try:
                params, options = self._resolve(a["product"], a.get("params"), a.get("options"),
                                                a.get("base_run_id"))
            except (ValidationError, ValueError) as e:
                return {"error": str(e)}
            base = self._run(a["base_run_id"]) if a.get("base_run_id") else None
            # without a base run, show what differs from the product defaults
            ref = base.params if base else PRODUCTS[a["product"]].params().model_dump()
            changed = {k: v for k, v in params.items() if ref.get(k) != v}
            return {"action": "Submit run", "product": a["product"], "label": a.get("label"),
                    "cluster": a["cluster"], "ntasks": a.get("ntasks", 4),
                    "base_run": base.label if base else None, "changed_params": changed,
                    "params": params, "options": options}
        if call.name == "submit_study":
            try:
                planned = self._study_designs(a["product"], a.get("base_run_id"), a.get("designs"),
                                              a.get("doe"))
            except (ValidationError, ValueError) as e:
                return {"error": str(e)}
            base = self._run(a["base_run_id"]) if a.get("base_run_id") else None
            return {"action": "Submit study", "product": a["product"], "label": a["label_prefix"],
                    "cluster": a["cluster"], "ntasks": a.get("ntasks", 4),
                    "base_run": base.label if base else None,
                    "count": len(planned) + bool(a.get("include_baseline")),
                    "include_baseline": bool(a.get("include_baseline")),
                    "designs": [patch for patch, _ in planned]}
        if call.name == "cancel_run":
            run = self.runner.db.get(a["run_id"])
            return {"action": "Cancel run", "run": run.label if run else a["run_id"]}
        return {"action": call.name, "arguments": a}


def system_prompt(runner: Runner) -> str:
    products = "\n".join(f"- {p.name}: {p.title} (solver {p.solver}); KPIs: "
                         + ", ".join(f"{k} [{u or '-'}] {b} is better" for k, u, b in p.kpi_columns)
                         for p in PRODUCTS.values())
    clusters = "\n".join(f"- {n}: {c.scheduler}, {c.description}"
                         for n, c in runner.config.clusters.items())
    return f"""You are the simulation engineer inside the simkivo dashboard. You design products,
run crash and CFD simulations on HPC clusters, and explain the results.

Products:
{products}

Clusters:
{clusters}

How to work:
- Use tools for every fact about runs and parameters; never invent run ids, parameters or KPIs.
- To create or modify a design: get_product (once) -> check_design -> submit_run. To modify an
  existing run, pass base_run_id and only the changed values.
- When the user refers to a run by name, find it with list_runs(query=<name>). If it cannot be
  found, say so and ask instead of picking a different run as the baseline.
- For a parameter study / optimisation / "N designs" use submit_study (one approval for all
  runs, `doe` with ranges or explicit `designs`, include_baseline for comparison) instead of many
  submit_run calls. Then wait_for_runs (call again if not all finished) and rank_runs; give the
  study_url so the user can open the scatter / Pareto view.
- submit_run, submit_study and cancel_run ask the user for approval; if rejected, ask what to change.
- After submitting, call wait_for_runs, then report the KPIs with units and compare against the
  baseline with compare_runs (baseline_run_id = the original design). Quote the
  change_vs_baseline_pct values as given; do not recompute them.
- Units: crash box geometry in mm, impact speed in m/s, mass in kg; Ahmed body geometry in mm.
- Say when a number is an estimate (check_design) rather than a simulation result.
- Mention dashboard links as plain paths like /runs/<id> or /compare?ids=a,b.
- Answer in the user's language (Japanese if they write Japanese). Be concise.
"""


# --- agent -------------------------------------------------------------------------------

def _to_message(m: dict) -> Message:
    return Message(
        role=m["role"], content=m.get("content", ""),
        tool_calls=[ToolCall(c["id"], c["name"], c["arguments"]) for c in m.get("tool_calls") or []],
        tool_call_id=m.get("tool_call_id"), name=m.get("name"))


class ChatService:
    def __init__(self, store: ChatStore, runner: Runner, broker: Broker,
                 provider_factory: Callable[..., LLMProvider] = default_provider) -> None:
        self.store, self.runner, self.broker = store, runner, broker
        self._provider_factory = provider_factory
        self._providers: dict[str | None, LLMProvider] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def provider_for(self, model: str | None = None) -> LLMProvider:
        """One provider per model; `None` is the configured default."""
        if model not in self._providers:
            p = self._provider_factory(model) if model else self._provider_factory()
            self._providers[model] = p
        return self._providers[model]

    @property
    def provider(self) -> LLMProvider:
        return self.provider_for(None)

    def _emit(self, chat_id: str, **event: Any) -> None:
        chat = self.store.get(chat_id)
        self.broker.publish({"type": "chat", "chat_id": chat_id, "event": event,
                             "owner": chat.owner_id if chat else None})

    def _append(self, chat: ChatSession, msg: dict, **fields: Any) -> ChatSession:
        msg = {"id": uuid.uuid4().hex[:10], "ts": _now(), **msg}
        chat = self.store.update(chat.id, messages=[*chat.messages, msg], **fields)
        self._emit(chat.id, kind="message", message=msg)
        return chat

    def _set_status(self, chat: ChatSession, status: str, **fields: Any) -> ChatSession:
        chat = self.store.update(chat.id, status=status, **fields)
        self._emit(chat.id, kind="status", status=status, pending=chat.pending, usage=chat.usage)
        return chat

    def busy(self, chat_id: str) -> bool:
        t = self._tasks.get(chat_id)
        return t is not None and not t.done()

    # entry points ------------------------------------------------------------------------

    def send(self, chat: ChatSession, text: str) -> None:
        if self.busy(chat.id) or chat.pending:
            raise RuntimeError("the assistant is still working or waiting for approval")
        title = chat.title if chat.messages else text.strip().splitlines()[0][:60]
        chat = self._append(chat, {"role": "user", "content": text}, title=title)
        self._tasks[chat.id] = asyncio.create_task(self._loop(chat.id))

    def decide(self, chat: ChatSession, approved: bool, note: str = "") -> None:
        if not chat.pending or self.busy(chat.id):
            raise RuntimeError("nothing is waiting for approval")
        self._tasks[chat.id] = asyncio.create_task(self._resume(chat.id, approved, note))

    # loop --------------------------------------------------------------------------------

    async def _resume(self, chat_id: str, approved: bool, note: str) -> None:
        chat = self.store.get(chat_id)
        calls = [ToolCall(c["id"], c["name"], c["arguments"]) for c in chat.pending["calls"]]
        chat = self.store.update(chat_id, pending=None)
        toolbox = Toolbox(self.runner, chat.owner_id)
        first, rest = calls[0], calls[1:]
        if approved:
            chat = await self._execute(chat, toolbox, first)
        else:
            reason = f" Reason: {note}" if note else ""
            chat = self._append(chat, {"role": "tool", "tool_call_id": first.id, "name": first.name,
                                       "content": f"error: the user rejected this action.{reason}",
                                       "rejected": True})
        if not await self._run_calls(chat_id, toolbox, rest):
            return
        await self._loop(chat_id)

    async def _run_calls(self, chat_id: str, toolbox: Toolbox, calls: list[ToolCall]) -> bool:
        """Execute calls in order; stop (False) at the first one that needs approval."""
        for i, call in enumerate(calls):
            chat = self.store.get(chat_id)
            tool = toolbox.tools.get(call.name)
            if tool and tool.needs_approval and not argument_errors(tool.spec, call.arguments):
                preview = toolbox.preview(call)
                # an invalid request goes straight back to the model (it fails without side
                # effects); only something that would really run is put to the user
                if "error" not in preview:
                    pending = {"calls": [{"id": c.id, "name": c.name, "arguments": c.arguments}
                                         for c in calls[i:]],
                               "preview": preview}
                    self._set_status(chat, "waiting_approval", pending=pending)
                    return False
            await self._execute(chat, toolbox, call)
        return True

    async def _execute(self, chat: ChatSession, toolbox: Toolbox, call: ToolCall) -> ChatSession:
        tool = toolbox.tools.get(call.name)
        self._emit(chat.id, kind="tool_start", call={"id": call.id, "name": call.name,
                                                     "arguments": call.arguments})
        if tool is None:
            content = f"error: unknown tool {call.name!r}"
        elif errs := argument_errors(tool.spec, call.arguments):
            content = f"error: invalid arguments: {'; '.join(errs)}. Fix and call again."
        else:
            try:
                out = await tool.handler(**call.arguments)
                content = json.dumps(out, ensure_ascii=False, default=str)
            except ValidationError as e:
                content = "error: invalid parameters: " + "; ".join(
                    f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors(include_url=False))
            except Exception as e:  # noqa: BLE001 - the model sees the error and can recover
                content = f"error: {type(e).__name__}: {e}"
        return self._append(chat, {"role": "tool", "tool_call_id": call.id, "name": call.name,
                                   "content": content})

    async def _loop(self, chat_id: str) -> None:
        chat = self.store.get(chat_id)
        toolbox = Toolbox(self.runner, chat.owner_id)
        specs = [t.spec for t in toolbox.tools.values()]
        system = system_prompt(self.runner)
        try:
            for _ in range(MAX_STEPS):
                chat = self._set_status(self.store.get(chat_id), "thinking")
                provider = self.provider_for(chat.model or None)
                resp = await provider.chat([_to_message(m) for m in chat.messages],
                                                tools=specs, system=system)
                usage = dict(chat.usage or {})
                usage["input_tokens"] = usage.get("input_tokens", 0) + resp.usage.input_tokens
                usage["output_tokens"] = usage.get("output_tokens", 0) + resp.usage.output_tokens
                usage["cost_usd"] = round(usage.get("cost_usd", 0.0)
                                          + provider.pricing.cost(resp.usage), 6)
                calls = resp.message.tool_calls
                chat = self._append(chat, {
                    "role": "assistant", "content": resp.message.content,
                    "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls],
                    "model": resp.model,
                }, usage=usage)
                if not calls:
                    self._set_status(chat, "idle")
                    return
                if not await self._run_calls(chat_id, toolbox, calls):
                    return
            self._append(self.store.get(chat_id), {
                "role": "assistant", "content": f"(stopped after {MAX_STEPS} steps)"})
            self._set_status(self.store.get(chat_id), "idle")
        except LLMError as e:
            self._set_status(self.store.get(chat_id), "error")
            self._emit(chat_id, kind="error", error=str(e))
            log.warning("chat %s: %s", chat_id, e)
        except Exception as e:
            log.exception("chat %s failed", chat_id)
            self._set_status(self.store.get(chat_id), "error")
            self._emit(chat_id, kind="error", error=f"{type(e).__name__}: {e}")

    async def close(self) -> None:
        for t in self._tasks.values():
            t.cancel()
        for p in self._providers.values():
            await p.aclose()
