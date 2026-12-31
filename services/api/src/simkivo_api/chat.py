"""Chat agent: an LLM that designs, submits and compares simulation runs through tools.

The loop runs server-side and is persisted after every step. Tools that start or stop
cluster work (submit_run, cancel_run) pause the loop until the user approves in the UI.
Progress is pushed through the SSE broker as {"type": "chat", "chat_id", "event": {...}}.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import ValidationError
from simkivo_llm import (
    Image,
    LLMError,
    LLMProvider,
    Message,
    ModeError,
    ToolCall,
    ToolSpec,
    allowed,
    allowed_kinds,
    argument_errors,
    current_mode,
)
from simkivo_llm import create_provider as _create_provider
from simkivo_model import meshers
from simkivo_model.products import bench_beam, bench_channel, bench_cylinder

from . import logs
from .analysis import (
    cautions,
    change_pct,
    decide,
    pareto,
    qualified,
    rank,
    reliable,
    verdict,
    violations,
)
from .conditions import describe, main_group, run_key
from .db import ChatSession, ChatStore, LlmUsage, Run, Study
from .events import Broker
from .placement import AUTO, is_auto
from .products import PRODUCTS
from .runner import Runner, _public
from .studies import MAX_TRIAL as MAX_STUDY
from .studies import Studies, comparable, plan_designs, resolve_design

log = logging.getLogger(__name__)
llm_log = logging.getLogger("simkivo.llm")  # llm.jsonl: one record per LLM call
MAX_STEPS = 12
MCP = "mcp"  # provider of the chats that hold MCP clients' requests for approval (no LLM)
# reading a run's result files from the chat
MAX_LISTED_FILES = 300
MAX_READ_BYTES = 20_000_000
MAX_LINES = 400
MAX_CAUTIONS = 10  # runs whose cautions get_study lists
MAX_READ_CHARS = 16_000  # per reply: a solver log line is ~100 characters
MAX_IMAGE_BYTES = 3_000_000
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
IMAGES_KEY = "_images"  # a tool result's pictures, stored in the chat as references only
WAIT_LIMIT_S = 900
EMPTY_RETRIES = 2
CONTINUE = ("(Your last answer was empty. Continue with the task: call the next tool, or answer "
            "the user if it is done.)")


def _now() -> str:
    return datetime.now(UTC).isoformat()


DEFAULT_MODEL = os.environ.get("SIMKIVO_LLM_MODEL", "qwen4-ja:35b-a3b-iq4xs")


def default_kind() -> str:
    """The provider new chats use: SIMKIVO_LLM_TYPE if the mode allows it, else the first one the
    mode allows (Ollama offline and hybrid, the Claude API online)."""
    kind = os.environ.get("SIMKIVO_LLM_TYPE")
    if kind and kind in chat_kinds():
        return kind
    return "anthropic" if current_mode() == "online" else "ollama"


def chat_kinds() -> list[str]:
    """The providers a chat can use: those the mode allows; a server with an OpenAI-compatible API
    only once its address is set (its default is this API's own port)."""
    return [k for k in allowed_kinds() if k != "openai_compat" or os.environ.get("SIMKIVO_OPENAI_COMPAT_URL")]


def default_model(kind: str) -> str:
    if kind == "anthropic":
        return os.environ.get("SIMKIVO_CLAUDE_MODEL", "claude-opus-5-5")
    if kind == "openai":
        return os.environ.get("SIMKIVO_OPENAI_MODEL", "gpt-6.2-sol")
    if kind == "openai_compat":  # no usual name: "" = as the server lists them
        return os.environ.get("SIMKIVO_OPENAI_COMPAT_MODEL", "")
    return DEFAULT_MODEL


def default_provider(kind: str | None = None, model: str | None = None) -> LLMProvider:
    """Settings from the environment; `create_provider` refuses kinds the LLM mode does not allow."""
    kind = kind or default_kind()
    model = model or default_model(kind)
    if kind == "anthropic":
        return _create_provider({"type": kind, "model": model,
                                 "effort": os.environ.get("SIMKIVO_CLAUDE_EFFORT", "medium") or None})
    if kind == "openai":
        return _create_provider({"type": kind, "model": model,
                                 "effort": os.environ.get("SIMKIVO_OPENAI_EFFORT", "medium") or None})
    if kind == "openai_compat":
        return _create_provider({"type": kind, "model": model,
                                 "base_url": os.environ.get("SIMKIVO_OPENAI_COMPAT_URL"),
                                 "max_tokens": int(os.environ.get("SIMKIVO_OPENAI_COMPAT_MAX_TOKENS", "8192"))})
    return _create_provider({
        "type": kind, "model": model,
        "base_url": os.environ.get("SIMKIVO_OLLAMA_URL"),
        "num_ctx": int(os.environ.get("SIMKIVO_LLM_CTX", "32768")),
        "max_tokens": int(os.environ.get("SIMKIVO_LLM_MAX_TOKENS", "16000")),
    })


# --- helpers -----------------------------------------------------------------------------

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


BENCH_ESTIMATES = {"bench_beam": (bench_beam, bench_beam.BeamParams),
                   "bench_channel": (bench_channel, bench_channel.ChannelParams),
                   "bench_cylinder": (bench_cylinder, bench_cylinder.CylinderParams)}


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
    if product in BENCH_ESTIMATES:
        mod, model = BENCH_ESTIMATES[product]
        return {k: float(f"{v:.4g}") for k, v in mod.estimates(model.model_validate(params)).items()}
    return {}


def _run_brief(run: Run, full: bool = False) -> dict:
    d = {"id": run.id, "label": run.label, "product": run.product, "state": run.state,
         "cluster": run.cluster, "kpis": {k: v for k, v in (run.kpis or {}).items()
                                          if not isinstance(v, bool)},
         "url": f"/runs/{run.id}"}
    if run.state == "COMPLETED" and (unsure := PRODUCTS[run.product].uncertain(run.kpis or {})):
        d["not_reliable"] = list(unsure)
    if full:
        d |= {"params": run.params, "options": run.options, "ntasks": run.ntasks,
              "error": (run.error or "")[-600:] or None, "created_at": _public(run)["created_at"],
              "failure": run.failure, "walltime": run.walltime or PRODUCTS[run.product].walltime,
              "resumable": PRODUCTS[run.product].resumable,
              "restart_of": run.restart_of, "restart_mode": run.restart_mode}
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


def _no_reference(run: Run) -> str | None:
    """Why a run's KPIs are no reference for others; None: they are one."""
    if comparable(run):
        return None
    if run.state != "COMPLETED":
        return f"it is {run.state}"
    return "its KPIs do not meet " + ", ".join(
        f"{v['kpi']} {v['op']} {v['value']:g}" for v in violations(run.kpis, PRODUCTS[run.product].valid_when) or [])


class Toolbox:
    def __init__(self, runner: Runner, owner: str, chat: ChatSession | None = None) -> None:
        self.runner, self.owner = runner, owner
        self.studies = Studies(runner.db, runner)
        # a chat opened from a study works in that study unless told otherwise
        self.chat_id = chat.id if chat else None
        self.study_id = chat.study_id if chat else None
        self.approved_plan_id: str | None = None  # create_trial: the plan the user agreed to
        products = list(PRODUCTS)
        # "auto": Simkivo chooses the cluster that can finish soonest (placement.Placer)
        usable = runner.clusters_for(owner)
        clusters = [*usable, AUTO] if usable else []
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
                "list_run_files",
                "The result files of a finished run that were brought back from the cluster (logs, "
                "histories, results, pictures), with their sizes. Read them with read_run_file.",
                _obj({"run_id": {"type": "string"}}, ["run_id"])), self.list_run_files),
            ChatTool(ToolSpec(
                "read_run_file",
                "Read a text result file of a run (a solver log, a convergence history, a results file): "
                "the last lines by default, or lines matching a regular expression, or a range of lines.",
                _obj({"run_id": {"type": "string"},
                      "path": {"type": "string", "description": "as list_run_files shows it"},
                      "tail": {"type": "integer", "minimum": 1, "maximum": 400,
                               "description": "last N lines (default 80)"},
                      "grep": {"type": "string", "description": "regular expression; matching lines only"},
                      "start": {"type": "integer", "minimum": 1, "description": "first line of a range"},
                      "count": {"type": "integer", "minimum": 1, "maximum": 400}},
                     ["run_id", "path"])), self.read_run_file),
            ChatTool(ToolSpec(
                "view_run_image",
                "Look at a picture among a run's result files (e.g. a mesh plot, PNG or JPEG). Models "
                "that read images see it; others get only its name and size.",
                _obj({"run_id": {"type": "string"}, "path": {"type": "string"}}, ["run_id", "path"])),
                     self.view_run_image),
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
                "cluster_status",
                "What each cluster can take now: usable nodes, free CPUs and MPI ranks, jobs waiting in "
                "its queue, installed solvers, and Simkivo's own limit and ranks in use there. Use it to "
                "choose a cluster, or pass cluster 'auto' to let Simkivo choose.",
                _obj({}, [])), self.cluster_status),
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
                      "label_prefix": {"type": "string", "description": "study name when a new study "
                                       "is created, e.g. 'Screen study A'"},
                      "study_id": {"type": "string", "description": "add the runs as a new trial of "
                                   "this study instead of creating a study"},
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
                "baseline and the Pareto-optimal set for two objectives. Select runs by study (and "
                "trial), ids or label prefix. Without sort_by, a study's objectives are used. With "
                "constraints (the study's, or given here) only runs that satisfy them are ranked "
                "first and form the Pareto set; the others follow with their violations. rank null, feasible null "
                "and not_reliable mean not decided: such a run is never the best design. Failed runs, and "
                "runs whose KPIs cannot be compared (e.g. the crash was not over), are in not_ranked.",
                _obj({"product": {"type": "string", "enum": products},
                      "study_id": {"type": "string"},
                      "trial_id": {"type": "string", "description": "only this trial of the study"},
                      "run_ids": {"type": "array", "items": {"type": "string"}},
                      "label_prefix": {"type": "string"},
                      "sort_by": {"type": "string", "description": "KPI key"},
                      "second_objective": {"type": "string", "description": "KPI key for the Pareto front"},
                      "baseline_run_id": {"type": "string"},
                      "constraints": {"type": "array", "maxItems": 8, "description": "limits on result KPIs (default: the study's), e.g. "
                     "[{kpi: 'max_stress_mpa', op: '<=', value: 200}] in the KPI's unit",
                     "items": {"type": "object", "properties": {
                         "kpi": {"type": "string"}, "op": {"type": "string", "enum": ["<=", ">="]},
                         "value": {"type": "number"}}, "required": ["kpi", "op", "value"],
                         "additionalProperties": False}}})), self.rank_runs),
            ChatTool(ToolSpec(
                "list_studies", "Design studies (newest activity first) with objectives, run counts "
                "and the best design so far.",
                _obj({"product": {"type": "string", "enum": products},
                      "include_archived": {"type": "boolean"}})), self.list_studies),
            ChatTool(ToolSpec(
                "get_study", "One study: objectives, constraints, baseline, and its trials (T1, T2, ...) "
                "with run counts, best design and the ranges/designs each trial used.",
                _obj({"study_id": {"type": "string"}}, ["study_id"])), self.get_study),
            ChatTool(ToolSpec(
                "create_study", "Create an empty design study (no runs, no cluster time). Add runs "
                "with create_trial.",
                _obj({"name": {"type": "string"}, "product": {"type": "string", "enum": products},
                      "objectives": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                                     "maxItems": 2, "description": "KPI keys to optimise, most "
                                     "important first; omit for the product defaults"},
                      "baseline_run_id": {"type": "string"},
                      "description": {"type": "string"},
                      "max_cost_usd": {"type": "number", "minimum": 0,
                                       "description": "spending limit; omit for the default"},
                      "max_runs": {"type": "integer", "minimum": 1},
                      "constraints": {"type": "array", "maxItems": 8, "description": "limits on result KPIs, e.g. "
                     "[{kpi: 'max_stress_mpa', op: '<=', value: 200}] in the KPI's unit",
                     "items": {"type": "object", "properties": {
                         "kpi": {"type": "string"}, "op": {"type": "string", "enum": ["<=", ">="]},
                         "value": {"type": "number"}}, "required": ["kpi", "op", "value"],
                         "additionalProperties": False}}}, ["name", "product"])),
                     self.create_study),
            ChatTool(ToolSpec(
                "set_study_constraints",
                "Replace a study's constraints on result KPIs (no cluster time; the runs stay). "
                "Best designs, rank_runs, the Pareto set, refine and suggest then use the new limits "
                "on all existing runs. An empty list removes the constraints.",
                _obj({"study_id": {"type": "string"}, "constraints": {"type": "array", "maxItems": 8, "description": "limits on result KPIs, e.g. "
                     "[{kpi: 'max_stress_mpa', op: '<=', value: 200}] in the KPI's unit",
                     "items": {"type": "object", "properties": {
                         "kpi": {"type": "string"}, "op": {"type": "string", "enum": ["<=", ">="]},
                         "value": {"type": "number"}}, "required": ["kpi", "op", "value"],
                         "additionalProperties": False}}},
                     ["constraints"])), self.set_study_constraints),
            ChatTool(ToolSpec(
                "create_trial",
                "Add a trial (one batch of runs, ONE approval) to a study. kind 'doe': Latin hypercube, "
                "spec {n, ranges: {param: [lo, hi]}, seed}. kind 'manual': spec {designs: [{param: "
                "value}, ...]}. kind 'refine': a DOE around the best designs of parent_trial_id, spec "
                "{n, top_k, shrink (0-1, new width vs parent)}. kind 'suggest': q designs proposed by "
                "Bayesian optimisation (Gaussian process) from the study's completed runs, spec {q, "
                "ranges (optional), seed}; needs a DOE first; the approval card shows the predicted KPIs. "
                "kind 'surrogate': run designs picked with a surrogate (screen_surrogate) to check "
                "it, spec {surrogate_id, designs}. spec.base_run_id: designs change that run. refine, "
                "suggest and surrogate use the options (load, mesh) of the runs they learn from unless "
                "options are given.",
                _obj({"study_id": {"type": "string"},
                      "kind": {"type": "string", "enum": ["doe", "manual", "refine", "suggest", "surrogate"]},
                      "spec": {"type": "object"},
                      "parent_trial_id": {"type": "string"},
                      "cluster": {"type": "string", "enum": clusters},
                      "ntasks": {"type": "integer", "minimum": 1, "maximum": 512},
                      "include_baseline": {"type": "boolean"},
                      "options": {"type": "object"},
                      "note": {"type": "string", "description": "why this trial (shown in the study)"}},
                     ["kind", "spec", "cluster"])), self.create_trial, needs_approval=True),
            ChatTool(ToolSpec(
                "train_surrogate",
                "Fit a surrogate model of a study's KPIs to its completed runs (no cluster time; "
                "needs a DOE first) and return its cross-validated accuracy per KPI (r2, err_pct). "
                "kind 'gp' (Gaussian processes, default) or 'nn' (neural-network ensemble, trained "
                "on the GPU host if one is configured). kind 'field-pod' / 'field-nn' learn the "
                "surface pressure field instead (products that keep it; field-nn takes about 30 min "
                "on the GPU host: it returns while training, look again with get_surrogate later). "
                "Waits up to timeout_s.",
                _obj({"study_id": {"type": "string"},
                      "kind": {"type": "string", "enum": ["gp", "nn", "field-pod", "field-nn"]},
                      "timeout_s": {"type": "integer", "minimum": 10, "maximum": 600}})),
                     self.train_surrogate),
            ChatTool(ToolSpec(
                "screen_surrogate",
                "Predict many designs (default 20000) with the study's newest ready surrogate in "
                "a fraction of a second and return the best `top` (spread along the predicted "
                "Pareto front for two objectives), each parameter's sensitivity and the model's "
                "accuracy. The best are chosen by the study's objectives among designs predicted to meet "
                "its constraints (feasible_p; unchecked_constraints: KPIs the model does not know, train "
                "again). Predictions are not results: check the best with create_trial kind "
                "'surrogate'.",
                _obj({"study_id": {"type": "string"}, "surrogate_id": {"type": "string"},
                      "n": {"type": "integer", "minimum": 100, "maximum": 100000},
                      "top": {"type": "integer", "minimum": 1, "maximum": 30},
                      "seed": {"type": "integer"}})), self.screen_surrogate),
            ChatTool(ToolSpec(
                "predict_designs",
                "Predicted KPIs (mean and standard deviation) of given designs from the study's "
                "newest ready surrogate, with an `extrapolated` flag where it should not be trusted.",
                _obj({"study_id": {"type": "string"}, "surrogate_id": {"type": "string"},
                      "designs": {"type": "array", "items": {"type": "object"}, "minItems": 1,
                                  "maxItems": 50, "description": "[{parameter: value}] for every "
                                  "parameter the surrogate uses"}}, ["designs"])), self.predict_designs),
            ChatTool(ToolSpec(
                "predict_field",
                "The surface pressure (Cp on every face of the body) of a design that has not been "
                "computed, from the study's newest ready field surrogate (no mesh, no solver), "
                "summarised as the pressure drag per surface group (e.g. screen, helmet, rider, "
                "bike) with the model's accuracy; the user sees the field in 3D at the returned url. "
                "An estimate: check it with a run before relying on it.",
                _obj({"design": {"type": "object", "description": "{parameter: value} for every "
                                 "parameter the field surrogate uses"},
                      "study_id": {"type": "string"}, "surrogate_id": {"type": "string"}},
                     ["design"])), self.predict_field),
            ChatTool(ToolSpec(
                "get_surrogate",
                "One surrogate of a study: status (training with its progress, ready, failed), "
                "kind, accuracy and the device it was trained on.",
                _obj({"surrogate_id": {"type": "string"}, "study_id": {"type": "string"}},
                     ["surrogate_id"])), self.get_surrogate),
            ChatTool(ToolSpec(
                "restart_run",
                "Run a finished (usually failed) run again. mode 'retry': fresh case and job. mode "
                "'resume': the same job directory continues from its last checkpoint (only products "
                "that support it, e.g. a long transient run stopped at its wall-clock limit). "
                "walltime HH:MM:SS overrides the limit. Needs the user's approval.",
                _obj({"run_id": {"type": "string"},
                      "mode": {"type": "string", "enum": ["retry", "resume"]},
                      "walltime": {"type": "string", "pattern": "^(\\d+-)?\\d{1,4}:[0-5]\\d:[0-5]\\d$"}},
                     ["run_id", "mode"])), self.restart_run, needs_approval=True),
            ChatTool(ToolSpec("cancel_run", "Cancel a queued or running run. Needs the user's approval.",
                              _obj({"run_id": {"type": "string"}}, ["run_id"])),
                     self.cancel_run, needs_approval=True),
        ]}

    def _run(self, run_id: str) -> Run:
        try:  # the user's runs and those of studies shared with them
            return self.studies.readable_run(self.owner, run_id)
        except ValueError:
            raise ValueError(f"run {run_id!r} not found; use list_runs to find ids") from None

    def _resolve(self, product: str, params: dict | None, options: dict | None,
                 base_run_id: str | None) -> tuple[dict, dict]:
        return resolve_design(self.runner.db, self.owner, product, params, options, base_run_id)

    def _study(self, study_id: str | None) -> Study:
        study_id = study_id or self.study_id
        if not study_id:
            raise ValueError("give study_id (list_studies shows them) or create_study first")
        try:
            return self.studies.get(self.owner, study_id)
        except KeyError:
            raise ValueError(f"study {study_id!r} not found; use list_studies") from None

    def _require_mesher(self, product: str, options: dict | None, base_run_id: str | None) -> None:
        PRODUCTS[product].require_mesher(self._resolve(product, None, options, base_run_id)[1])

    async def get_product(self, product: str) -> dict:
        p = PRODUCTS[product]
        missing = {m: why for m in p.meshers if (why := meshers.problem(m))}
        return {"name": p.name, "title": p.title, "solver": p.solver,
                **({"meshers_not_installed": missing} if missing else {}),
                **({"scope": p.screening.text} if p.screening else {}),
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

    def _results_dir(self, run_id: str) -> Path:
        run = self._run(run_id)
        return self.runner.run_dir(run.id) / "results"

    def _result_file(self, run_id: str, path: str) -> Path:
        """A file inside the run's results; refuses anything that leads out of them."""
        root = self._results_dir(run_id).resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError(f"{path!r} is not a result file of this run; use list_run_files")
        return target

    async def list_run_files(self, run_id: str) -> dict:
        root = self._results_dir(run_id)
        if not root.is_dir():
            return {"run_id": run_id, "files": [], "note": "no results brought back yet"}
        files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith("_simkivo"))
        return {"run_id": run_id, "files": [{"path": str(p.relative_to(root)), "bytes": p.stat().st_size}
                                            for p in files[:MAX_LISTED_FILES]],
                **({"more": len(files) - MAX_LISTED_FILES} if len(files) > MAX_LISTED_FILES else {})}

    async def read_run_file(self, run_id: str, path: str, tail: int | None = None, grep: str | None = None,
                            start: int | None = None, count: int | None = None) -> dict:
        f = self._result_file(run_id, path)
        if f.stat().st_size > MAX_READ_BYTES:
            raise ValueError(f"{path} is {f.stat().st_size} bytes; the limit is {MAX_READ_BYTES}")
        raw = f.read_bytes()
        if b"\0" in raw[:4096]:
            raise ValueError(f"{path} is not a text file")
        lines = raw.decode(errors="replace").splitlines()
        if grep:
            try:
                pat = re.compile(grep)
            except re.error as e:
                raise ValueError(f"grep is not a valid regular expression: {e}") from None
            hits = [(i + 1, ln) for i, ln in enumerate(lines) if pat.search(ln)]
            shown = hits[-(tail or MAX_LINES):]
            out = {"matches": len(hits), "lines": [f"{n}: {ln}" for n, ln in shown]}
        elif start:
            first = start - 1
            out = {"lines": [f"{first + i + 1}: {ln}" for i, ln in enumerate(lines[first:first + (count or MAX_LINES)])]}
        else:
            n = min(tail or 80, MAX_LINES)
            out = {"lines": [f"{len(lines) - n + i + 1}: {ln}" for i, ln in enumerate(lines[-n:])] if lines else []}
        text = "\n".join(out["lines"])
        if len(text) > MAX_READ_CHARS:  # keep the reply small: drop lines from the top
            keep, size = [], 0
            for ln in reversed(out["lines"]):
                size += len(ln) + 1
                if size > MAX_READ_CHARS:
                    break
                keep.append(ln)
            out["lines"], out["truncated"] = keep[::-1], True
        return {"run_id": run_id, "path": path, "total_lines": len(lines), **out}

    async def view_run_image(self, run_id: str, path: str) -> dict:
        f = self._result_file(run_id, path)
        kind = IMAGE_TYPES.get(f.suffix.lower())
        if kind is None:
            raise ValueError(f"{path} is not a PNG or JPEG picture")
        if f.stat().st_size > MAX_IMAGE_BYTES:
            raise ValueError(f"{path} is {f.stat().st_size} bytes; the limit is {MAX_IMAGE_BYTES}")
        run = self._run(run_id)
        return {"run_id": run_id, "path": path, "bytes": f.stat().st_size,
                IMAGES_KEY: [{"run_id": run.id, "path": path, "media_type": kind}]}

    async def compare_runs(self, baseline_run_id: str, run_ids: list[str]) -> dict:
        base = self._run(baseline_run_id)
        others = [self._run(i) for i in run_ids if i != baseline_run_id]
        if any(r.product != base.product for r in others):
            raise ValueError("runs belong to different products")
        base_out = _no_reference(base)
        out = [r.label for r in others if not comparable(r)]
        kpis, screening = [], PRODUCTS[base.product].screening
        for key, unit, better in PRODUCTS[base.product].kpi_columns:
            b = base.kpis.get(key)
            row = {"kpi": key, "unit": unit, "better": better, "baseline": b, "designs": []}
            for r in others:
                v = r.kpis.get(key)
                pct = change_pct(v, b) if not base_out and comparable(r) else None
                pct = round(pct, 1) if pct is not None else None
                sure = all(reliable(screening, x.kpis, [key]) for x in (base, r))
                row["designs"].append({"run": r.label, "value": v, "change_vs_baseline_pct": pct,
                                       "verdict": verdict(pct, better) if sure or pct is None else "not decided"})
            kpis.append(row)
        ids = [base.id, *(r.id for r in others)]
        return {"baseline": {"id": base.id, "label": base.label, "params": base.params},
                "designs": [{"id": r.id, "label": r.label, "state": r.state,
                             "changed_params": {k: v for k, v in r.params.items()
                                                if base.params.get(k) != v}} for r in others],
                **({"baseline_note": "no change is given, the baseline cannot be compared with: " + base_out}
                   if base_out else {}),
                **({"not_comparable": out} if out else {}),
                **({"conditions": [{"differs_in": c["label"], "runs": [r.label for r in (base, *others) if r.id in c["run_ids"]]}
                                   for c in groups],
                    "conditions_note": "computed under different conditions: differences are not only due to the designs"}
                   if (groups := describe([base, *others])) else {}),
                **({"scope": screening.text} if screening else {}),
                **({"cautions": say} if (say := {r.label: c for r in (base, *others) if comparable(r) and (
                    c := cautions(screening, r.kpis, list(PRODUCTS[base.product].better)))}) else {}),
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

    async def submit_study(self, product: str, cluster: str, label_prefix: str,
                           base_run_id: str | None = None, designs: list[dict] | None = None,
                           doe: dict | None = None, include_baseline: bool = False,
                           options: dict | None = None, ntasks: int = 4,
                           study_id: str | None = None) -> dict:
        if study_id:
            study = self._study(study_id)
            if study.product != product:
                raise ValueError(f"study {study.name!r} is a {study.product} study")
        else:
            plan_designs(self.runner.db, self.owner, product, base_run_id, designs, doe)  # fail early
            self._require_mesher(product, options, base_run_id)
            study = self.studies.create(self.owner, label_prefix, product)
        kind, spec = ("manual", {"designs": designs}) if designs else ("doe", dict(doe or {}))
        return await self.create_trial(kind, {**spec, "base_run_id": base_run_id}, cluster,
                                       study_id=study.id, ntasks=ntasks,
                                       include_baseline=include_baseline, options=options)

    async def list_studies(self, product: str | None = None, include_archived: bool = False) -> list[dict]:
        out = []
        for st in self.studies.list(self.owner):
            if (product and st.product != product) or (st.status == "archived" and not include_archived):
                continue
            d = self.studies.summary(self.owner, st)
            out.append({k: d[k] for k in ("id", "name", "product", "status", "objectives",
                                          "constraints", "runs", "completed", "feasible", "undecided", "active",
                                          "trials_count", "best")}
                       | {"url": f"/studies?id={st.id}"})
        return out

    async def get_study(self, study_id: str) -> dict:
        st = self._study(study_id)
        d = self.studies.summary(self.owner, st, detail=True)
        base = self.runner.db.get(st.baseline_run_id) if st.baseline_run_id else None
        return {"id": st.id, "name": st.name, "product": st.product, "status": st.status,
                "description": st.description, "objectives": d["objectives"],
                "constraints": d["constraints"], **({"scope": d["screening"]} if d["screening"] else {}),
                **({"cautions": say[:MAX_CAUTIONS], "runs_with_cautions": len(say)} if (say := [
                    {"run_id": i, "cautions": c} for i, c in d["cautions"].items()]) else {}),
                "baseline": {"id": base.id, "label": base.label} if base else None,
                "trials_count": d["trials_count"], "runs_total": d["runs"],
                "runs_completed": d["completed"], "runs_feasible": d["feasible"], "runs_undecided": d["undecided"], "best": d["best"],
                "budget": d["budget"],
                "trials": [{k: t.get(k) for k in ("id", "seq", "label", "kind", "parent_trial_id",
                                                   "note", "runs", "completed", "active", "best")}
                           | {"spec": {k: v for k, v in t["spec"].items()
                                       if k in ("n", "ranges", "designs", "base_run_id", "top_k",
                                                "shrink", "label_prefix", "q", "predictions",
                                                "surrogate_id", "feasible_runs")}}
                           for t in d["trials"]],
                "url": f"/studies?id={st.id}"}

    def _surrogate(self, st: Study, surrogate_id: str | None, field: bool = False) -> Any:
        """The given surrogate, else the study's newest ready one of the right family (field or
        KPI surrogates)."""
        svc = self.studies.surrogates
        if surrogate_id:
            return svc.get(self.owner, st.id, surrogate_id)
        ready = [sg for sg in svc.list(self.owner, st.id)
                 if sg.status == "ready" and sg.kind.startswith("field-") == field]
        if not ready:
            raise ValueError(f"the study has no ready {'field ' if field else ''}surrogate: call "
                             f"train_surrogate{' with kind field-pod or field-nn' if field else ''} first")
        return ready[0]

    @staticmethod
    def _accuracy(sg: Any) -> dict:
        if sg.kind.startswith("field-"):
            m = sg.metrics
            return {"cp_error_pct_median": m.get("field"), "pressure_drag_error_pct": m.get("cd"),
                    "held_out_runs": m.get("holdout")}
        return {k: {"r2": m["r2"], "err_pct": m["err_pct"], "spread_pct": m.get("spread_pct"),
                    "grade": m["grade"]}
                for k, m in sg.metrics.items()}

    async def get_surrogate(self, surrogate_id: str, study_id: str | None = None) -> dict:
        st = self._study(study_id)
        sg = self.studies.surrogates.get(self.owner, st.id, surrogate_id)
        out = {"surrogate_id": sg.id, "kind": sg.kind, "status": sg.status, "device": sg.device,
               "url": f"/studies?id={st.id}&tab=surrogate"}
        if sg.status == "training" and sg.progress:
            out["progress"] = sg.progress
        if sg.status == "ready":
            out["accuracy"] = self._accuracy(sg)
        if sg.error:
            out["error"] = sg.error
        return out

    async def predict_field(self, design: dict, study_id: str | None = None,
                            surrogate_id: str | None = None) -> dict:
        st = self._study(study_id)
        sg = self._surrogate(st, surrogate_id, field=True)
        p = await asyncio.to_thread(self.studies.surrogates.fields.predict_design, self.owner, st.id,
                                    sg.id, design)
        return {"surrogate_id": sg.id, "kind": sg.kind, "design": design,
                "pressure_drag": p["cd_pressure"], "pressure_drag_by_group": p["cd_parts"],
                "extrapolated": p["extrapolated"], "accuracy": self._accuracy(sg),
                "note": "pressure part of the drag coefficient integrated from the predicted field "
                        "(the solver's Cd adds a few % of friction); an estimate, not a result",
                "url": f"/studies?id={st.id}&tab=surrogate"}

    async def train_surrogate(self, study_id: str | None = None, kind: str = "gp",
                              timeout_s: int = 300) -> dict:
        st = self._study(study_id)
        sg = self.studies.surrogates.train(self.owner, st.id, kind)
        deadline = time.monotonic() + timeout_s
        while sg.status == "training" and time.monotonic() < deadline:
            await asyncio.sleep(1.0)
            sg = self.studies.surrogates.get(self.owner, st.id, sg.id)
        out = {"surrogate_id": sg.id, "kind": sg.kind, "status": sg.status, "inputs": sg.inputs,
               "training_runs": len(sg.training_run_ids), "device": sg.device,
               "url": f"/studies?id={st.id}&tab=surrogate"}
        if sg.status == "ready":
            out["accuracy"] = self._accuracy(sg)
            out["note"] = ("accuracy from cross-validation: r2 near 1 and a small err_pct mean the "
                           "model reproduces runs it did not see; grade poor = do not rely on it; "
                           "flat = the KPI hardly varies in this study")
        elif sg.status == "failed":
            out["error"] = sg.error
        return out

    async def screen_surrogate(self, study_id: str | None = None, surrogate_id: str | None = None,
                               n: int = 20000, top: int = 5, seed: int = 1) -> dict:
        st = self._study(study_id)
        sg = self._surrogate(st, surrogate_id)
        r = self.studies.surrogates.screen(self.owner, st.id, sg.id, n, seed, top,
                                           self.studies.design_check(self.owner, st.id))
        return {"surrogate_id": sg.id, "kind": sg.kind, "screened": r["n"], "predict_ms": r["predict_ms"],
                "objectives": r["objectives"], "accuracy": self._accuracy(sg),
                **{k: r[k] for k in ("status", "all_checked", "study_objectives", "constraints", "feasible_designs",
                                     "unchecked_constraints", "training_conditions", "can_check", "cautions") if r.get(k) is not None and r[k] != []},
                "best_designs": [{"params": d["params"],
                                  **({"feasible_p": d["feasible_p"]} if "feasible_p" in d else {}),
                                  "predicted": {k: {"mean": round(m, 6), "sd": round(s, 6)}
                                                for k, (m, s) in d["pred"].items()}} for d in r["designs"]],
                "sensitivity": r["sensitivity"],
                "next": "check these designs with create_trial kind 'surrogate', spec "
                        f"{{surrogate_id: '{sg.id}', designs: [params, ...]}}"}

    async def predict_designs(self, designs: list[dict], study_id: str | None = None,
                              surrogate_id: str | None = None) -> dict:
        st = self._study(study_id)
        sg = self._surrogate(st, surrogate_id)
        return {"surrogate_id": sg.id, "accuracy": self._accuracy(sg),
                **({"cautions": say} if (say := self.studies.surrogates.cautions(st, sg)) else {}),
                "predictions": self.studies.surrogates.predict(self.owner, st.id, sg.id, designs)}

    async def create_study(self, name: str, product: str, objectives: list[str] | None = None,
                           baseline_run_id: str | None = None, description: str = "",
                           max_cost_usd: float | None = None, max_runs: int | None = None,
                           constraints: list[dict] | None = None) -> dict:
        budget = {"max_cost_usd": max_cost_usd, "max_runs": max_runs}
        st = self.studies.create(self.owner, name, product, objectives, baseline_run_id, description,
                                 budget if any(v is not None for v in budget.values()) else None,
                                 constraints)
        return {"study_id": st.id, "name": st.name, "objectives": self.studies.objectives(st),
                "constraints": self.studies.constraints(st),
                "budget": self.studies.limits(st), "url": f"/studies?id={st.id}"}

    async def set_study_constraints(self, constraints: list[dict], study_id: str | None = None) -> dict:
        st = self._study(study_id)
        st = self.studies.update(self.owner, st.id, constraints=constraints)
        d = self.studies.summary(self.owner, st)
        return {"study_id": st.id, "constraints": d["constraints"], "runs_completed": d["completed"],
                "runs_feasible": d["feasible"], "best": d["best"], "url": f"/studies?id={st.id}"}

    async def create_trial(self, kind: str, spec: dict, cluster: str, study_id: str | None = None,
                           parent_trial_id: str | None = None, ntasks: int = 4,
                           include_baseline: bool = False, options: dict | None = None,
                           note: str = "") -> dict:
        st = self._study(study_id)
        trial, runs = self.studies.submit(
            self.owner, st.id, kind, spec, cluster, ntasks, options, include_baseline,
            parent_trial_id, note=note, chat_session_id=self.chat_id, plan_id=self.approved_plan_id)
        return {"study_id": st.id, "trial_id": trial.id, "trial": trial.label,
                "submitted": len(runs), "runs": [{"run_id": r.id, "label": r.label} for r in runs],
                "ranges": trial.spec.get("ranges"),
                "study_url": f"/studies?id={st.id}&trial={trial.id}",
                "hint": "runs queue on the cluster; call wait_for_runs (repeatedly for long studies), "
                        "then rank_runs with study_id and trial_id"}

    async def rank_runs(self, product: str | None = None, sort_by: str | None = None,
                        run_ids: list[str] | None = None, label_prefix: str | None = None,
                        second_objective: str | None = None, baseline_run_id: str | None = None,
                        study_id: str | None = None, trial_id: str | None = None,
                        constraints: list[dict] | None = None) -> dict:
        # an explicit study, or the chat's study unless other runs were named
        use_study = study_id or (self.study_id and not run_ids and not label_prefix)
        study = self._study(study_id) if use_study else None
        if study:
            product = study.product
            objs = self.studies.objectives(study)
            sort_by = sort_by or (objs[0] if objs else None)
            if second_objective is None and len(objs) > 1 and sort_by == objs[0]:
                second_objective = objs[1]
            baseline_run_id = baseline_run_id or study.baseline_run_id
            if constraints is None:
                constraints = self.studies.constraints(study)
        if not product or not sort_by:
            raise ValueError("give product and sort_by (or study_id)")
        if study:
            # everyone's runs of the study (_study checked that this user may read it)
            runs = self.runner.db.list(None, study_id=study.id, trial_id=trial_id, limit=2000)
            if trial_id and baseline_run_id and all(r.id != baseline_run_id for r in runs):
                runs.append(self._run(baseline_run_id))
        elif run_ids:
            runs = [self._run(i) for i in run_ids]
        elif label_prefix:
            runs = [r for r in self.runner.db.list(self.owner, product, 500)
                    if r.label.startswith(label_prefix)]
        else:
            raise ValueError("give study_id, run_ids or label_prefix")
        better = PRODUCTS[product].better
        goals = sorted(k for k, b in better.items() if b != "none")
        for k in filter(None, (sort_by, second_objective)):
            if better.get(k, "none") == "none":
                raise ValueError(f"{k!r} is not an objective of {product}; choose from {goals}")
        cons = self.studies.check_constraints(product, constraints) or []
        # only completed runs whose KPIs can be compared; a stopped run's KPIs are those so far
        cands = [r for r in runs if comparable(r)]
        base = (self._run(baseline_run_id) if baseline_run_id
                else next((r for r in runs if r.state == "COMPLETED" and "baseline" in r.label.lower()), None))

        def same_as_base(r: Run) -> bool:
            return base is not None and comparable(base) and run_key(r) == run_key(base)
        # a study compares only runs under the same conditions; runs named by the user are all
        # ranked, with the differences said
        designs = [r for r in cands if not base or r.id != base.id]
        conditions = describe(cands)
        other: set[str] = set()
        if study and conditions and designs:
            main = main_group(designs)
            keep = {r.id for r in main} | ({base.id} if base and same_as_base(main[0]) else set())
            other = {r.id for r in cands if r.id not in keep}
            cands = [r for r in cands if r.id not in other]
        done = [cands[i] for i in rank([r.kpis for r in cands], sort_by, better[sort_by])]
        # what may be ranked first, then what is not decided, then what breaks a constraint, each in KPI order
        screening, used = PRODUCTS[product].screening, list(filter(None, (sort_by, second_objective)))
        state = {r.id: decide(screening, r.kpis, cons) for r in done}
        first = {done[i].id for i in qualified(screening, [r.kpis for r in done], [sort_by], cons)}
        done.sort(key=lambda r: 0 if r.id in first else 2 if state[r.id] == "infeasible" else 1)
        base_out = _no_reference(base) if base else None

        def pct(r: Run, k: str):
            p = change_pct(r.kpis.get(k), base.kpis.get(k) if base else None)
            return round(p, 2) if p is not None else None

        def change(r: Run, k: str) -> dict:
            sure = all(reliable(screening, x.kpis, [k]) for x in (base, r))
            return {"pct": (p := pct(r, k)), "verdict": verdict(p, better[k]) if sure or p is None else "not decided"}

        front: list[str] = []
        raw: list[str] = []
        if second_objective:
            objs = {sort_by: better[sort_by], second_objective: better[second_objective]}
            # designs only, as on the study page: the baseline is the reference, not a candidate
            cands = [r for r in done if not base or r.id != base.id]
            sure = [cands[i] for i in qualified(screening, [r.kpis for r in cands], used, cons)]
            front = [sure[i].label for i in pareto([r.kpis for r in sure], objs)]
            every = [r for r in cands if not violations(r.kpis, cons)]
            raw = [every[i].label for i in pareto([r.kpis for r in every], objs)]
        return {
            "sort_by": sort_by, "better": better[sort_by], "baseline": base.label if base else None,
            "baseline_kpis": ({k: base.kpis.get(k) for k in filter(None, (sort_by, second_objective))}
                              if base and not base_out else None),
            "pending": [r.label for r in runs if not r.is_terminal],
            "not_ranked": [{"label": r.label, "id": r.id, "state": r.state,
                            "violations": [{k: v[k] for k in ("kpi", "op", "value", "actual")}
                                           for v in violations(r.kpis, PRODUCTS[product].valid_when) or []]}
                           for r in runs if r.is_terminal and not comparable(r)][:30],
            **({"conditions": [{"differs_in": c["label"], "runs": len(c["run_ids"]),
                                "ranked": not other & set(c["run_ids"])} for c in conditions],
                "conditions_note": ("the study's runs were computed under different conditions, so only the "
                                    "most frequent ones are ranked; give trial_id for another"
                                    if other else "these runs were computed under different conditions: "
                                    "differences are not only due to the designs")} if conditions else {}),
            **({"baseline_note": "the baseline cannot be compared with: " + base_out} if base_out
               else {"baseline_note": "the baseline was computed under other conditions than ranked runs: "
                                 "do not compare those with it, and no change is given for them"}
               if base and done and any(not same_as_base(r) for r in done) else {}),
            **({"scope": screening.text} if screening else {}),
            "ranking": [{"rank": i + 1 if r.id in first else None, "label": r.label, "id": r.id, sort_by: r.kpis[sort_by],
                         **({second_objective: r.kpis.get(second_objective)} if second_objective else {}),
                         # per objective: % change and whether that is better or worse, so the
                         # answer never has to work out the sign itself
                         "vs_baseline": {k: change(r, k)
                                         for k in filter(None, (sort_by, second_objective))}
                         if same_as_base(r) and r.id != base.id else None,
                         "params": r.params,
                         **({"cautions": say} if (say := cautions(screening, r.kpis, used, cons)) else {}),
                         **({"not_reliable": bad} if (bad := [k for k in dict.fromkeys([*used, *(c["kpi"] for c in cons)])
                                                             if not reliable(screening, r.kpis, [k])]) else {}),
                         # None: not decided (a value near its limit, or one that depends on the mesh)
                         **({"feasible": {"feasible": True, "infeasible": False}.get(state[r.id]),
                             "violations": [{k: v[k] for k in ("kpi", "op", "value", "actual")}
                                            for v in violations(r.kpis, cons) or []]}
                            if cons else {}),
                         **({"mass_kg": est["tube_mass_kg"]}
                            if (est := _derived(product, r.params)).get("tube_mass_kg") else {})}
                        for i, r in enumerate(done[:30])],
            "pareto_optimal": front,
            **({"pareto_exploratory": raw, "pareto_exploratory_note": "also counts values and limits that are not "
                "decided: for exploring only, never the answer"} if raw != front else {}),
            **({"constraints": cons, "feasible_runs": list(state.values()).count("feasible"),
                "undecided_runs": list(state.values()).count("undecided")}
               if cons else {}),
            "study_url": (f"/studies?id={study.id}" + (f"&trial={trial_id}" if trial_id else "")
                          if study else f"/study?product={product}"
                          + (f"&prefix={quote(label_prefix)}" if label_prefix else "")),
        }

    def _run_to_change(self, run_id: str) -> Run:
        """Cancel and retry: the user's own run, or one in a study they edit."""
        run = self._run(run_id)
        if run.owner_id != self.owner:
            st = self._study(run.study_id) if run.study_id else None
            if st is None or self.studies.role(self.owner, st) not in ("owner", "editor"):
                raise ValueError(f"run {run.label!r} belongs to {run.owner_id}; "
                                 "only they or an editor of its study can change it")
        return run

    async def restart_run(self, run_id: str, mode: str, walltime: str | None = None) -> dict:
        old = self._run_to_change(run_id)
        if old.study_id:
            self.studies.check_budget(self.owner, self._study(old.study_id), old.cluster,
                                      old.ntasks, 1, walltime or old.walltime)
        run = self.runner.restart(old.id, mode, walltime)
        return {"run_id": run.id, "label": run.label, "mode": mode, "url": f"/runs/{run.id}",
                "hint": "call wait_for_runs to get the KPIs once it finishes"}

    async def cancel_run(self, run_id: str) -> dict:
        run = await self.runner.cancel(self._run_to_change(run_id).id)
        return {"run_id": run.id, "state": run.state}

    def _place(self, a: dict, product: str, count: int = 1) -> tuple[str, dict | None]:
        """The cluster a call names, or the one "auto" chooses now (chosen again when it runs)."""
        cluster = a.get("cluster", "")
        if is_auto(cluster):
            return self.runner.placer.choose(self.owner, product, a.get("ntasks", 4), cluster, count)
        return cluster, None

    async def cluster_status(self) -> dict:
        mon = self.runner.placer.monitor
        out = []
        for name in self.runner.clusters_for(self.owner):
            st = mon.state(name).to_dict() if mon else {"name": name, "status": "unknown"}
            st = {k: st.get(k) for k in ("name", "status", "error", "nodes_up", "nodes_total", "cpus_free",
                                         "cpus_total", "free_ranks", "pending_jobs", "solvers", "checked_at")}
            st["max_ranks_per_node"] = self.runner.config.clusters[name].max_tasks_per_node
            st["simkivo_limit"] = self.runner.admission.limit(name)
            st["simkivo_ranks_in_use"] = self.runner.admission.used(name)
            out.append(st)
        return {"clusters": out, "hint": "cluster 'auto' in submit_run / create_trial chooses the cluster "
                                         "that can finish soonest from these readings"}

    def preview(self, call: ToolCall) -> dict:
        """What the approval card shows: the resolved spec, not the model's raw arguments."""
        a = call.arguments
        if call.name == "submit_run":
            try:
                params, options = self._resolve(a["product"], a.get("params"), a.get("options"),
                                                a.get("base_run_id"))
                PRODUCTS[a["product"]].require_mesher(options)
                cluster, placement = self._place(a, a["product"])
                self.runner.require_cluster(self.owner, cluster)
                self.runner.check_ranks(cluster, a.get("ntasks", 4))
            except (ValidationError, ValueError) as e:
                return {"error": str(e)}
            base = self._run(a["base_run_id"]) if a.get("base_run_id") else None
            # without a base run, show what differs from the product defaults
            ref = base.params if base else PRODUCTS[a["product"]].params().model_dump()
            changed = {k: v for k, v in params.items() if ref.get(k) != v}
            return {"action": "Submit run", "product": a["product"], "label": a.get("label"),
                    "cluster": cluster, "ntasks": a.get("ntasks", 4), **_placement_note(placement),
                    "base_run": base.label if base else None, "changed_params": changed,
                    "params": params, "options": options}
        if call.name in ("submit_study", "create_trial"):
            try:
                if call.name == "submit_study":
                    designs = plan_designs(self.runner.db, self.owner, a["product"],
                                           a.get("base_run_id"), a.get("designs"), a.get("doe"))
                    self._require_mesher(a["product"], a.get("options"), a.get("base_run_id"))
                    patches, study, spec = [p for p, _ in designs], None, {}
                    if a.get("study_id"):
                        study = self._study(a["study_id"])
                else:
                    study = self._study(a.get("study_id"))
                    planned = self.studies.plan(self.owner, study.id, a["kind"],
                                                {**a["spec"], "include_baseline": bool(a.get("include_baseline"))},
                                                a.get("parent_trial_id"), a.get("options"))
                    patches, spec = planned["designs"], planned["spec"]
                n = len(patches) + bool(a.get("include_baseline"))
                cluster, placement = self._place(a, study.product if study else a["product"], n)
                self.runner.require_cluster(self.owner, cluster)
                self.runner.check_ranks(cluster, a.get("ntasks", 4))
            except (ValidationError, ValueError, KeyError) as e:
                return {"error": str(e)}
            if study is not None:  # an existing study: the trial must fit its budget
                est = self.studies.check_budget(self.owner, study, cluster, a.get("ntasks", 4),
                                                n, raise_error=False)
            else:
                est = {"cost_usd": None, "ok": True, "problems": [], **self.studies.estimate(
                    self.owner, a["product"], cluster, a.get("ntasks", 4))}
                est["cost_usd"] = round(est["cost_usd"] * n, 2) if est["cost_usd"] is not None else None
            if not est["ok"]:
                return {"error": "; ".join(est["problems"]) + ". Ask the user to raise the budget."}
            base_id = spec.get("base_run_id") or a.get("base_run_id") or (a.get("spec") or {}).get("base_run_id")
            base = self._run(base_id) if base_id else None
            return {"action": "Submit study" if call.name == "submit_study" else "Add trial",
                    "product": study.product if study else a["product"],
                    "study": study.name if study else f"{a['label_prefix']} (new study)",
                    "label": study.name if study else a["label_prefix"],
                    "kind": a.get("kind") or ("manual" if a.get("designs") else "doe"),
                    "cluster": cluster, "ntasks": a.get("ntasks", 4), **_placement_note(placement),
                    "base_run": base.label if base else None,
                    **({k: planned[k] for k in ("conditions", "plan_id", "cautions")} if call.name == "create_trial" else {}),
                    "ignored_params": spec.get("ignored_params"), "left_out": spec.get("left_out"),
                    "count": len(patches) + bool(a.get("include_baseline")),
                    "include_baseline": bool(a.get("include_baseline")),
                    "ranges": spec.get("ranges"), "designs": patches,
                    # suggest / surrogate: the model's mean and standard deviation per design
                    # and objective
                    "predictions": [{k: v for k, v in p.items()
                                     if (k in (spec.get("objectives") or p) or k == "feasible_p")
                                     and k != "extrapolated"}
                                    for p in spec["predictions"]] if spec.get("predictions") else None,
                    "estimated_cost_usd": est.get("cost_usd"),
                    "budget_remaining_usd": (est.get("budget") or {}).get("remaining_usd")}
        if call.name == "restart_run":
            try:
                run = self._run(a["run_id"])
            except ValueError as e:
                return {"error": str(e)}
            p = PRODUCTS[run.product]
            if a["mode"] == "resume" and not p.resumable:
                return {"error": f"{p.title} cannot resume; use mode retry"}
            return {"action": "Resume run" if a["mode"] == "resume" else "Retry run",
                    "run": run.label, "label": run.label, "product": run.product,
                    "cluster": run.cluster, "ntasks": run.ntasks, "state": run.state,
                    "failure": run.failure, "walltime": a.get("walltime") or run.walltime or p.walltime}
        if call.name == "cancel_run":
            run = self.runner.db.get(a["run_id"])
            return {"action": "Cancel run", "run": run.label if run else a["run_id"]}
        return {"action": call.name, "arguments": a}


def study_context(toolbox: Toolbox) -> str:
    """Short brief of the chat's study for the system prompt ("" for a chat outside a study)."""
    if not toolbox.study_id:
        return ""
    try:
        st = toolbox.studies.get(toolbox.owner, toolbox.study_id)
    except KeyError:
        return ""
    d = toolbox.studies.summary(toolbox.owner, st, detail=True)
    trials = "\n".join(
        f"  - {t['label']} (id {t['id']}, {t['kind']}, {t['completed']}/{t['runs']} done"
        + (f", best {t['best']['kpi']}={t['best']['value']:g} in {t['best']['label']}" if t["best"] else "")
        + ")" for t in d["trials"]) or "  (no trials yet)"
    b = d["budget"]
    cons = ", ".join(f"{c['kpi']} {c['op']} {c['value']:g}" for c in d["constraints"]) or "none"
    return f"""
This chat belongs to the study "{st.name}" (study_id {st.id}, product {st.product}, objectives
{", ".join(d["objectives"]) or "none"}, constraints {cons}, baseline run {st.baseline_run_id or "none"}). Tools that
take study_id use this study when it is omitted. Runs: {d["runs"]} ({d["completed"]} completed).
Budget: ${b["spent_usd"]:.2f} spent + ${b["committed_usd"]:.2f} running of ${b["max_cost_usd"]:.2f};
{b["runs"]} of {b["max_runs"]} runs; {b["core_hours"]} core-hours. This brief was written when the
turn started: call get_study for current numbers. Trials so far:
{trials}
"""


# how to diagnose a failure: the product's chats get it, the LLM bench leaves it out (it measures
# whether a model finds this on its own; ChatService.diagnosis_hint)
DIAGNOSIS_HINT = """- Before changing settings because a run failed or its result looks wrong, read what happened:
  list_run_files and read_run_file show the solver logs and histories (use grep for residuals or
  errors), view_run_image the pictures a product writes (e.g. a mesh plot).
"""


def system_prompt(runner: Runner, study: str = "", owner: str | None = None, hint: bool = True) -> str:
    products = "\n".join(f"- {p.name}: {p.title} (solver {p.solver}); KPIs: "
                         + ", ".join(f"{k} [{u or '-'}] " + (f"{b} is better" if b != "none"
                                                             else "diagnostic")
                                     for k, u, b in p.kpi_columns)
                         for p in PRODUCTS.values())
    names = runner.clusters_for(owner) if owner is not None else list(runner.config.clusters)
    clusters = "\n".join(f"- {n}: {runner.config.clusters[n].scheduler}, "
                         f"{runner.config.clusters[n].description}" for n in names)
    return f"""You are the simulation engineer inside the simkivo dashboard. You design products,
run crash and CFD simulations on HPC clusters, and explain the results.

Products:
{products}

Clusters:
{clusters}
- auto: Simkivo chooses the cluster that can finish soonest (free ranks, queue, earlier run times);
  cluster_status shows what each cluster can take now

How to work:
- Use tools for every fact about runs and parameters; never invent run ids, parameters or KPIs.
- To create or modify a design: get_product (once) -> check_design -> submit_run. To modify an
  existing run, pass base_run_id and only the changed values.
- When the user refers to a run by name, find it with list_runs(query=<name>). If it cannot be
  found, say so and ask instead of picking a different run as the baseline.
- For a parameter study / optimisation / "N designs" work in a study: find it with list_studies
  or make one with create_study, then add runs with create_trial (one approval for all runs:
  kind doe with ranges, manual with explicit designs, include_baseline for comparison) instead of
  many submit_run calls. To continue from a finished trial, use kind refine with
  parent_trial_id, or kind suggest (Bayesian optimisation over all completed runs of the study)
  when the user asks for the next best designs. A surrogate (train_surrogate, then
  screen_surrogate / predict_designs) predicts KPIs of many designs at once from the completed
  runs; quote its cross-validated accuracy with its predictions, never present predictions as
  results, and check the promising designs with create_trial kind surrogate. For where the
  drag comes from (screen, helmet, rider, bike), a field surrogate (train_surrogate kind
  field-pod or field-nn) predicts the surface pressure of a design with predict_field; give its
  url so the user can see the field in 3D. submit_study (new study + first trial in one call) also works. Then
  wait_for_runs (call again if not all finished) and rank_runs with study_id/trial_id; give the
  study_url so the user can open the scatter / Pareto view.
- Limits on results the user states (e.g. "stress at most 200 MPa", "deflection within 2 mm")
  are study constraints: pass them to create_study or set_study_constraints in the KPI's unit, so
  the best design, rank_runs, the Pareto set, refine and suggest only count designs that meet
  them. A design that breaks a constraint is never the answer, however good its objectives, and
  neither is one that is "undecided" or "not_reliable": say that it needs an independent check.
{DIAGNOSIS_HINT if hint else ""}- A run that failed at its wall-clock limit (failure "walltime" in get_run) can continue with
  restart_run mode resume if its product supports it, usually with a longer walltime; any other
  failed run is retried with mode retry. Explain the failure (error, failure) first.
- submit_run, submit_study, create_trial, restart_run and cancel_run show the user an approval card with the
  exact designs; that card IS the confirmation. When the user has asked for runs, call the tool
  right away - never ask "shall I proceed?" in text first. If rejected, ask what to change.
- Words: a trial is one batch of runs (T1, T2, ...); a run is one simulation. Count them apart.
  Trial kinds: doe (ranges), manual (explicit designs the user lists), refine (narrow around
  the best designs of a parent trial), suggest (model-based proposals; quote its predictions as
  predictions, not results), surrogate (designs a surrogate picked, run to check it). Designs the user spells out are a manual trial.
- After submitting, call wait_for_runs, then report the KPIs with units and compare against the
  baseline with compare_runs (baseline_run_id = the original design). Quote the
  change_vs_baseline_pct / vs_baseline values and verdicts as given; do not recompute them
  (a higher peak force is worse even when it is "+%").
- Judge differences honestly: KPI changes below about 0.5 % are within noise; say so rather
  than calling them improvements. In the crash box the absorbed energy is capped by the impact
  energy (initial_kinetic_energy_J), so peak force, crush length and mass usually decide. A design that throws the impactor back
  absorbs little: when the task needs absorption, constrain energy_absorption_ratio (>=)
  or residual_energy_ratio (<=, the impactor's remaining kinetic energy).
  For an allowable stroke constrain crush_stroke_mm (<=, from the first contact); max_crush_mm
  also counts the initial gap.
- Where a tool gives `cautions` or a `scope`, tell the user: a run with a caution on peak_force_kN is not
  the best design, nor within or over a peak force limit, by that value. Say that chosen designs and those near a limit need an independent check.
- Units: crash box geometry in mm, impact speed in m/s, mass in kg; Ahmed body geometry in mm.
- Say when a number is an estimate (check_design) rather than a simulation result.
- Mention dashboard links as plain paths like /runs/<id> or /compare?ids=a,b.
- Answer in the user's language (Japanese if they write Japanese). Be concise.
{study}"""


def _ids(content: str) -> dict:
    """The ids an action's result names (for the audit trail)."""
    try:
        out = json.loads(content)
    except ValueError:
        return {}
    if not isinstance(out, dict):
        return {}
    keep = {k: out[k] for k in ("run_id", "study_id", "trial_id", "submitted", "state") if k in out}
    if isinstance(out.get("runs"), list):
        keep["run_ids"] = [r.get("run_id") for r in out["runs"] if isinstance(r, dict)][:50]
    return keep


# --- agent -------------------------------------------------------------------------------

def _to_message(m: dict, image: Callable[[dict], Image | None] | None = None) -> Message:
    pictures = [im for ref in m.get("images") or [] if image and (im := image(ref))]
    return Message(
        role=m["role"], content=m.get("content", ""),
        tool_calls=[ToolCall(c["id"], c["name"], c["arguments"]) for c in m.get("tool_calls") or []],
        tool_call_id=m.get("tool_call_id"), name=m.get("name"),
        raw=m.get("raw"), raw_provider=m.get("raw_provider"), images=pictures)


class ChatService:
    def __init__(self, store: ChatStore, runner: Runner, broker: Broker,
                 provider_factory: Callable[..., LLMProvider] = default_provider) -> None:
        self.store, self.runner, self.broker = store, runner, broker
        self.groups_of = lambda _user: set()  # set by the app: shared studies via groups
        self.diagnosis_hint = True  # the LLM bench turns it off
        self._provider_factory = provider_factory
        self._providers: dict[tuple[str, str], LLMProvider] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self.audit = None  # set by the app: actions that ran after an approval are recorded
        # extra tools and system-prompt text for a chat (the LLM bench adds report_result)
        self.extend: Callable[[ChatSession, Toolbox], tuple[list[ChatTool], str]] | None = None

    def _toolbox(self, chat: ChatSession) -> tuple[Toolbox, str]:
        toolbox = Toolbox(self.runner, chat.owner_id, chat)
        toolbox.studies.groups_of = self.groups_of
        suffix = ""
        if self.extend:
            extra, suffix = self.extend(chat, toolbox)
            toolbox.tools |= {t.spec.name: t for t in extra}
        return toolbox, suffix

    def toolbox_for(self, owner: str) -> Toolbox:
        """The tools outside a chat (MCP read tools)."""
        toolbox = Toolbox(self.runner, owner)
        toolbox.studies.groups_of = self.groups_of
        return toolbox

    def provider_for(self, kind: str | None = None, model: str | None = None) -> LLMProvider:
        """One provider per (kind, model). The LLM mode is checked on every call, also for a
        chat stored while the server ran in another mode."""
        kind = kind or default_kind()
        if not allowed(kind):
            raise ModeError(f"this chat uses '{kind}', which SIMKIVO_LLM_MODE={current_mode()} does "
                            "not allow" + (" (it would send the conversation outside the site)"
                                           if kind == "anthropic" else ""))
        key = (kind, model or default_model(kind))
        if key not in self._providers:
            self._providers[key] = self._provider_factory(*key)
        return self._providers[key]

    @property
    def provider(self) -> LLMProvider:
        return self.provider_for()

    def _emit(self, chat_id: str, **event: Any) -> None:
        chat = self.store.get(chat_id)
        self.broker.publish({"type": "chat", "chat_id": chat_id, "event": event,
                             "owner": chat.owner_id if chat else None,
                             # a shared study chat: also to the study's readers
                             "study_id": chat.study_id if chat and chat.shared else None})

    def _append(self, chat: ChatSession, msg: dict, **fields: Any) -> ChatSession:
        msg = {"id": uuid.uuid4().hex[:10], "ts": _now(), **msg}
        chat = self.store.update(chat.id, messages=[*chat.messages, msg], **fields)
        self._emit(chat.id, kind="message", message=msg)
        return chat

    def _set_status(self, chat: ChatSession, status: str, **fields: Any) -> ChatSession:
        chat = self.store.update(chat.id, status=status, **fields)
        self._emit(chat.id, kind="status", status=status, pending=chat.pending, usage=chat.usage)
        return chat

    async def wait(self, chat_id: str) -> None:
        """Until the chat's current turn (or approval resume) has finished."""
        t = self._tasks.get(chat_id)
        if t is not None:
            await asyncio.shield(t)

    def busy(self, chat_id: str) -> bool:
        t = self._tasks.get(chat_id)
        return t is not None and not t.done()

    # entry points ------------------------------------------------------------------------

    def send(self, chat: ChatSession, text: str) -> None:
        if self.busy(chat.id) or chat.pending:
            raise RuntimeError("the assistant is still working or waiting for approval")
        if chat.provider == MCP:
            raise RuntimeError("this chat holds an MCP client's requests; it takes no messages")
        if not allowed(chat.provider):
            raise RuntimeError(f"this chat uses '{chat.provider}', which the server's LLM mode "
                               f"({current_mode()}) does not allow; start a new chat")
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
        plan_id = (chat.pending.get("preview") or {}).get("plan_id")
        chat = self.store.update(chat_id, pending=None)
        toolbox, _ = self._toolbox(chat)
        first, rest = calls[0], calls[1:]
        if approved:
            toolbox.approved_plan_id = plan_id  # what was approved, not what it would be by now
            chat = await self._execute(chat, toolbox, first)
            toolbox.approved_plan_id = None
        else:
            reason = f" Reason: {note}" if note else ""
            chat = self._append(chat, {"role": "tool", "tool_call_id": first.id, "name": first.name,
                                       "content": f"error: the user rejected this action.{reason}",
                                       "rejected": True})
        if chat.provider == MCP:  # an MCP client's request: it reads the result, no model runs
            self._set_status(self.store.get(chat_id), "idle")
            return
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
        images: list[dict] | None = None
        self._emit(chat.id, kind="tool_start", call={"id": call.id, "name": call.name,
                                                     "arguments": call.arguments})
        if tool is None:
            content = f"error: unknown tool {call.name!r}"
        elif errs := argument_errors(tool.spec, call.arguments):
            content = f"error: invalid arguments: {'; '.join(errs)}. Fix and call again."
        else:
            try:
                out = await tool.handler(**call.arguments)
                if isinstance(out, dict) and IMAGES_KEY in out:  # pictures: kept as references
                    images = out.pop(IMAGES_KEY)
                content = json.dumps(out, ensure_ascii=False, default=str)
            except ValidationError as e:
                content = "error: invalid parameters: " + "; ".join(
                    f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors(include_url=False))
            except Exception as e:  # noqa: BLE001 - the model sees the error and can recover
                content = f"error: {type(e).__name__}: {e}"
        if tool is not None and tool.needs_approval and self.audit is not None:
            failed = content.startswith("error")
            self.audit.record(f"chat.tool.{call.name}", actor=chat.owner_id,
                              via=MCP if chat.provider == MCP else "chat", target_type="chat",
                              target_id=chat.id, outcome="failed" if failed else "ok",
                              arguments=call.arguments,
                              **({"error": content[:500]} if failed else {"result": _ids(content)}))
        return self._append(chat, {"role": "tool", "tool_call_id": call.id, "name": call.name,
                                   "content": content, **({"images": images} if images else {})})

    def _image(self, ref: dict) -> Image | None:
        """A picture a tool returned, read from the run's results when the history is sent (the
        chat stores only the reference); None when the file is gone."""
        try:
            root = (self.runner.run_dir(ref["run_id"]) / "results").resolve()
            f = (root / ref["path"]).resolve()
            if not f.is_relative_to(root) or not f.is_file():
                return None
            return Image(ref["media_type"], f.read_bytes())
        except (KeyError, OSError):
            return None

    # MCP: requests for approval -------------------------------------------------------------

    def mcp_chat(self, owner: str, token_id: str, token_name: str) -> ChatSession:
        """The chat that holds one token's requests (a new one if the user deleted it)."""
        for c in self.store.list(owner, limit=500):
            if c.provider == MCP and c.model == token_id:
                return c
        chat = self.store.create(owner, token_id, provider=MCP)
        return self.store.update(chat.id, title=f"MCP: {token_name}"[:200])

    def propose(self, chat: ChatSession, name: str, arguments: dict, client: str = "") -> dict:
        """Put one action to the user as an approval card, as the chat does for the model.
        Returns {"call_id", "preview"} or {"error"}; nothing runs until the user approves."""
        if chat.pending or self.busy(chat.id):
            return {"error": "another request of this client is waiting for approval: ask the user "
                             f"to approve or reject it first (/chat?id={chat.id})"}
        toolbox, _ = self._toolbox(chat)
        tool = toolbox.tools.get(name)
        if tool is None or not tool.needs_approval:
            return {"error": f"{name} does not need an approval"}
        if errs := argument_errors(tool.spec, arguments):
            return {"error": "invalid arguments: " + "; ".join(errs)}
        call = ToolCall("mcp-" + uuid.uuid4().hex[:10], name, arguments)
        preview = toolbox.preview(call)
        if "error" in preview:
            return {"error": preview["error"]}
        chat = self._append(chat, {
            "role": "assistant", "content": f"Request from the MCP client{f' {client}' if client else ''}.",
            "tool_calls": [{"id": call.id, "name": name, "arguments": arguments}], "model": MCP})
        self._set_status(chat, "waiting_approval", pending={
            "calls": [{"id": call.id, "name": name, "arguments": arguments}], "preview": preview})
        return {"call_id": call.id, "preview": preview}

    def approval(self, chat: ChatSession | None, call_id: str) -> dict:
        """State of a request made with `propose`."""
        if chat is None or not any(c["id"] == call_id for m in chat.messages
                                   for c in m.get("tool_calls") or []):
            return {"status": "not_found", "detail": "unknown request, or its chat was deleted"}
        if chat.pending and any(c["id"] == call_id for c in chat.pending["calls"]):
            return {"status": "pending_approval", "preview": chat.pending.get("preview")}
        res = next((m for m in chat.messages if m.get("tool_call_id") == call_id), None)
        if res is None:
            return {"status": "running"}
        if res.get("rejected"):
            note = res["content"].split("Reason:", 1)
            return {"status": "rejected", "reason": note[1].strip() if len(note) > 1 else ""}
        if res["content"].startswith("error"):
            return {"status": "failed", "error": res["content"]}
        try:
            return {"status": "approved", "result": json.loads(res["content"])}
        except ValueError:
            return {"status": "approved", "result": res["content"]}

    def _record_usage(self, chat: ChatSession, provider: LLMProvider, resp, started: float,
                      messages: list[Message]) -> None:
        latency = round((time.monotonic() - started) * 1000)
        cost = provider.pricing.cost(resp.usage)
        try:
            with self.store.db.session() as s:
                s.add(LlmUsage(user_id=chat.owner_id, chat_id=chat.id, provider=chat.provider,
                               model=resp.model or chat.model, input_tokens=resp.usage.input_tokens,
                               output_tokens=resp.usage.output_tokens, cost_usd=cost,
                               latency_ms=latency))
                s.commit()
        except Exception:
            log.exception("LLM usage not recorded")
        extra = {"event": "llm.call", "actor": chat.owner_id, "chat_id": chat.id,
                 "provider": chat.provider, "model": resp.model or chat.model,
                 "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
                 "cost_usd": round(cost, 6), "latency_ms": latency,
                 "tool_calls": [c.name for c in resp.message.tool_calls]}
        if logs.llm_content_enabled():  # off by default: conversations stay out of the logs
            last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
            extra |= {"prompt": last_user[:4000], "answer": resp.message.content[:4000]}
        llm_log.info("%s %s: %d in / %d out, %d ms", chat.provider, extra["model"],
                     resp.usage.input_tokens, resp.usage.output_tokens, latency, extra=extra)

    async def _loop(self, chat_id: str) -> None:
        chat = self.store.get(chat_id)
        toolbox, suffix = self._toolbox(chat)
        specs = [t.spec for t in toolbox.tools.values()]
        system = system_prompt(self.runner, study_context(toolbox), chat.owner_id,
                               self.diagnosis_hint) + suffix
        try:
            for _ in range(MAX_STEPS):
                chat = self._set_status(self.store.get(chat_id), "thinking")
                provider = self.provider_for(chat.provider, chat.model or None)
                messages = [_to_message(m, self._image) for m in chat.messages]
                started = time.monotonic()
                resp = await provider.chat(messages, tools=specs, system=system)
                self._record_usage(chat, provider, resp, started, messages)
                usage = dict(chat.usage or {})
                # a local model sometimes stops after tool results with neither text nor a call;
                # ask again (not saved) instead of ending the turn silently
                for _ in range(EMPTY_RETRIES):
                    if resp.message.tool_calls or resp.message.content.strip():
                        break
                    log.info("chat %s: empty answer, asking again", chat_id)
                    usage["input_tokens"] = usage.get("input_tokens", 0) + resp.usage.input_tokens
                    usage["output_tokens"] = usage.get("output_tokens", 0) + resp.usage.output_tokens
                    started = time.monotonic()
                    resp = await provider.chat(messages + [Message(role="user", content=CONTINUE)],
                                               tools=specs, system=system)
                    self._record_usage(chat, provider, resp, started, messages)
                usage["input_tokens"] = usage.get("input_tokens", 0) + resp.usage.input_tokens
                usage["output_tokens"] = usage.get("output_tokens", 0) + resp.usage.output_tokens
                usage["cost_usd"] = round(usage.get("cost_usd", 0.0)
                                          + provider.pricing.cost(resp.usage), 6)
                calls = resp.message.tool_calls
                chat = self._append(chat, {
                    "role": "assistant", "content": resp.message.content,
                    "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls],
                    "model": resp.model,
                    # provider-native turn (Claude's blocks with thinking signatures), replayed as is
                    **({"raw": resp.message.raw, "raw_provider": resp.message.raw_provider}
                       if resp.message.raw is not None else {}),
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


def _placement_note(placement: dict | None) -> dict:
    """For the approval card: why "auto" chose the cluster."""
    if not placement:
        return {}
    c = placement["candidates"][placement["chosen"]]
    why = ("can start now" if c["fits_now"] else "waits for free ranks") + (
        f", expected {round(c['expected_s'] / 60)} min" if c.get("expected_s") is not None else "")
    others = [n for n in placement["candidates"] if n != placement["chosen"]]
    return {"placement": f"auto: {placement['chosen']} ({why})" + (f"; also possible: {', '.join(others)}" if others else "")
            + "; chosen again from the latest readings when it is submitted"}

