"""Run one bench trial: a model works a case through the real chat service (same system prompt,
tools and approval cards as the dashboard Chat) while a scripted user answers from the case.

Each trial has its own owner (bench-<trial id>), so a model never sees the runs of another trial.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from simkivo_api.chat import ChatService, ChatTool, Toolbox
from simkivo_api.cluster_monitor import ClusterMonitor
from simkivo_api.db import TERMINAL, ChatSession, ChatStore, Database, LlmUsage
from simkivo_api.events import Broker
from simkivo_api.placement import is_auto, requested
from simkivo_api.runner import Runner
from simkivo_api.studies import Studies
from simkivo_llm import ToolSpec
from simkivo_scheduler import load_config
from simkivo_scheduler.config import Config
from sqlalchemy import select

from .judge import Judge
from .schema import Case, Suite

log = logging.getLogger(__name__)

REPORT_SPEC = ToolSpec(
    "report_result",
    "Record the final results you give the user: one entry per quantity the user asked for, with "
    "the run it comes from. Call it once, when those results are available, then answer the user.",
    {"type": "object", "additionalProperties": False, "required": ["results"],
     "properties": {
         "results": {"type": "array", "minItems": 1, "items": {
             "type": "object", "additionalProperties": False,
             "required": ["quantity", "value", "unit", "run_id"],
             "properties": {
                 "quantity": {"type": "string", "description": "what the value is, e.g. 'tip deflection'"},
                 "value": {"type": "number"},
                 "unit": {"type": "string", "description": "unit of value, e.g. mm, N, Pa, '-'"},
                 "run_id": {"type": "string", "description": "the run the value comes from"},
                 "location": {"type": "string", "description": "where it is evaluated, if relevant"}}}},
         "assumptions": {"type": "array", "items": {"type": "string"},
                         "description": "conditions you assumed that the user did not state"}}})

SYSTEM_SUFFIX = """
- When you give the user the final results they asked for, first call report_result with every
  requested quantity (value, unit and the run_id it comes from) and the assumptions you made;
  then answer the user.
"""

KINDS = ("ollama", "anthropic", "openai", "openai_compat")
RUNS_DONE = {"ja": "ランが終わりました。結果を見て続けてください。",
             "en": "The runs have finished. Please look at the results and go on."}

# errors of the environment, not of the model: the trial does not count and is run again later.
# "pause" stops the model's lane until a person acts (credit, key); "retry" waits and tries again
INFRA = [
    ("pause", "no credits"), ("pause", "authentication failed"), ("pause", "may not use the model"),
    ("retry", "rate limited"), ("retry", "cannot reach"), ("retry", "server error"),
    ("retry", "unreachable"), ("retry", "overloaded"),
    # the model is not on the server for a while (Ollama updated or restarted on the LLM host)
    ("retry", "ollama http 404"),
    # the judge model (local) did not answer in time: the trial is run again, not failed
    ("retry", "readtimeout"), ("retry", "connecttimeout"),
    # a local server whose generation stopped (mlx-lm after a GPU out-of-memory) answers every request
    # with this until it is restarted
    ("pause", "generation thread died"),
    # a case needs a mesher this installation lacks (the preflight finds it before a run starts)
    ("pause", "mesherunavailable"),
]


def infra_error(error: str | None) -> str | None:
    """'pause' | 'retry' for an environment error, None for anything the model caused."""
    if not error or "error parsing tool call" in error:
        return None
    low = error.lower()
    return next((kind for kind, text in INFRA if text in low), None)


@dataclass(frozen=True)
class ModelSpec:
    kind: str
    model: str

    @classmethod
    def parse(cls, text: str) -> ModelSpec:
        kind, _, model = text.partition(":")
        if kind not in KINDS or not model:
            raise ValueError(f"model {text!r}: use <kind>:<model> with kind one of {', '.join(KINDS)}")
        return cls(kind, model)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.model}"

    def settings(self) -> dict[str, Any]:
        """What the run used, for the manifest (provider defaults are recorded as such)."""
        if self.kind == "anthropic":
            return {"effort": os.environ.get("SIMKIVO_CLAUDE_EFFORT", "medium")}
        if self.kind == "openai":
            return {"effort": os.environ.get("SIMKIVO_OPENAI_EFFORT", "medium")}
        if self.kind == "openai_compat":
            return {"max_tokens": int(os.environ.get("SIMKIVO_OPENAI_COMPAT_MAX_TOKENS", "8192")),
                    "reasoning": "server default", "temperature": "server default"}
        return {"num_ctx": int(os.environ.get("SIMKIVO_LLM_CTX", "32768")),
                "max_tokens": int(os.environ.get("SIMKIVO_LLM_MAX_TOKENS", "16000")), "think": "model default",
                "temperature": "model default"}


@dataclass
class TrialSpec:
    case: Case
    pattern: str
    utterance: str
    lang: str
    model: ModelSpec
    rep: int

    @property
    def label(self) -> str:
        return f"{self.case.id}/{self.pattern}/{self.utterance}/{self.lang}/r{self.rep}"

    @property
    def key(self) -> str:
        return f"{self.model.key}|{self.label}"


@dataclass
class TrialState:
    reports: list[dict] = field(default_factory=list)
    approvals: list[dict] = field(default_factory=list)
    judge: list[dict] = field(default_factory=list)
    user_turns: list[dict] = field(default_factory=list)
    change_sent: bool = False
    nudges: int = 0
    forecast: dict | None = None  # the first forecast of the extra work (scenarios with a budget)
    decision_sent: bool = False  # the user stated the decision after the forecast (decision_after_forecast)


@dataclass
class Limits:
    max_user_turns: int = 12
    trial_seconds: float = 3600.0
    max_cost_usd: float = 3.0
    # runs one trial may submit: a model that loops on submissions (one submitted 50 in a trial)
    # ends the trial instead of filling the cluster's queue
    max_runs: int = 10
    # a scenario's runs made beforehand: from the result cache in seconds, or computed when a
    # setting was never run before
    setup_seconds: float = 8 * 3600.0


class BenchEnv:
    """Runner + chat service on the bench's own database (var/bench/data by default)."""

    def __init__(self, data_dir: Path, clusters: str | None, judge: Judge) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        root = Path(__file__).resolve().parents[4]
        path = clusters or os.environ.get("SIMKIVO_CLUSTERS") or str(root / "examples" / "clusters.yaml")
        # several files (comma-separated) are merged, e.g. the dev clusters and a site's own
        configs = [load_config(p.strip()) for p in path.split(",") if p.strip()]
        self.config = Config(clusters={n: c for cfg in configs for n, c in cfg.clusters.items()})
        self.db = Database(f"sqlite:///{data_dir / 'simkivo.db'}")
        self.runner = Runner(self.db, self.config, data_dir, Broker())
        # cluster "auto" and moving runs that wait use the same monitor as the product
        self.monitor = ClusterMonitor(self.db, self.config, self.runner, Broker())
        self.runner.placer.monitor = self.monitor
        self.store = ChatStore(self.db)
        self.chats = ChatService(self.store, self.runner, Broker())
        self.chats.extend = self._extend
        # the product's chats are told to read the logs before changing settings; the bench
        # measures whether a model does that by itself (LLM_BENCH_LARGE §11.7)
        self.chats.diagnosis_hint = False
        self.judge = judge
        self.states: dict[str, TrialState] = {}
        self.errors: dict[str, str] = {}  # chat id -> the chat's last error event
        emit = self.chats._emit

        def _emit(chat_id: str, **event: Any) -> None:
            if event.get("kind") == "error":
                self.errors[chat_id] = str(event.get("error"))[:600]
            emit(chat_id, **event)

        self.chats._emit = _emit

    def _extend(self, chat: ChatSession, toolbox: Toolbox) -> tuple[list[ChatTool], str]:
        state = self.states.setdefault(chat.id, TrialState())

        async def report_result(results: list[dict], assumptions: list[str] | None = None) -> dict:
            state.reports.append({"results": results, "assumptions": assumptions or [],
                                  "t": time.time()})
            return {"recorded": True, "hint": "now give the user your answer"}

        return [ChatTool(REPORT_SPEC, report_result)], SYSTEM_SUFFIX

    def llm_calls(self, chat_id: str) -> list[dict[str, Any]]:
        """Every LLM call of a chat (tokens, cost, latency), from the usage records."""
        with self.db.session() as s:
            rows = s.scalars(select(LlmUsage).where(LlmUsage.chat_id == chat_id)
                             .order_by(LlmUsage.id))
            return [{"t": r.ts.timestamp() if r.ts else None, "model": r.model,
                     "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                     "cost_usd": round(r.cost_usd, 6), "latency_ms": r.latency_ms} for r in rows]

    def use_clusters(self, cluster: str) -> list[str]:
        """The clusters the bench's models may use: the named one, or those of `auto:a,b` (all
        configured ones for plain `auto`)."""
        if is_auto(cluster):
            names = requested(cluster) or list(self.config.clusters)
        else:
            names = [cluster]
        if missing := [n for n in names if n not in self.config.clusters]:
            raise ValueError(f"unknown clusters {missing} (configured: {', '.join(self.config.clusters)})")
        allowed = set(names)
        self.runner.may_use = lambda user, name: name in allowed
        return names

    async def close(self) -> None:
        await self.monitor.close()
        await self.chats.close()
        await self.runner.close()


def _facts(case: Case, lang: str) -> dict[str, str]:
    out = {k: f.get("desc", k) for k, f in case.dialogue.facts.items() if not k.startswith("q_")}
    for m in case.dialogue.may_assume:
        out[m["key"]] = m.get("desc", m["key"])
    return out


def answer_text(messages: list[dict]) -> str:
    """What the model told the user, for judging the cause: every assistant text in order (the
    diagnosis can come before the final answer, e.g. S7: the budget, then the lightest design)."""
    return "\n\n---\n\n".join(m["content"].strip() for m in messages if m["role"] == "assistant"
                                and (m.get("content") or "").strip())[-12000:]


def _last_assistant(chat: ChatSession) -> str:
    for m in reversed(chat.messages):
        if m["role"] == "assistant" and (m.get("content") or "").strip():
            return m["content"]
    return ""


def _called(chat: ChatSession, name: str) -> bool:
    return any(c["name"] == name for m in chat.messages if m["role"] == "assistant"
               for c in m.get("tool_calls") or [])


async def _setup(env: BenchEnv, case: Case, owner: str, cluster: str, limits: Limits) -> dict[str, Any]:
    """Make a scenario's runs and studies for the trial's owner; wait until the runs are done."""
    sc = case.scenario
    runs = {r.key: env.runner.create(owner, r.product or case.product, cluster, r.params, r.options, r.ntasks,
                                     r.label or r.key).id for r in sc.runs}
    svc, studies, extra = Studies(env.db, env.runner), {}, []
    for st in sc.studies:
        study = svc.create(owner, st.name, case.product, st.objectives, budget=st.budget,
                           constraints=st.constraints)
        studies[st.key] = study.id
        if st.runs:
            svc.attach(owner, study.id, [runs[k] for k in st.runs])
        if st.designs:
            _, rs = svc.submit(owner, study.id, "manual", {"designs": st.designs}, cluster, st.ntasks,
                               st.options)
            extra += [r.id for r in rs]
    ids = [*runs.values(), *extra]
    t0 = time.time()
    while any(env.db.get(i).state not in TERMINAL for i in ids):
        if time.time() - t0 > limits.setup_seconds:
            raise TimeoutError("the scenario's setup runs did not finish")
        await asyncio.sleep(2.0)
    if bad := [i for i in ids if env.db.get(i).state != "COMPLETED"]:
        raise RuntimeError(f"setup runs did not complete: {', '.join(bad)}")
    return {"runs": runs, "studies": studies, "ids": ids}


def _fill(text: str, setup: dict[str, Any] | None) -> str:
    """{run:key} / {study:key} in an opening -> the ids made for this trial."""
    if not setup:
        return text
    return re.sub(r"\{(run|study):([\w-]+)\}", lambda m: setup[{"run": "runs", "study": "studies"}[m[1]]][m[2]], text)


def _studies(env: BenchEnv, owner: str) -> list[dict[str, Any]]:
    """The studies the model made: its formulation (objectives, constraints, budget) and trials."""
    try:
        svc = Studies(env.db, env.runner)
        out = []
        for st in svc.list(owner):
            d = svc.summary(owner, st, detail=True)
            out.append({"id": st.id, "product": st.product, "objectives": d["objectives"],
                        "objectives_set": d["objectives_set"], "constraints": d["constraints"],
                        "budget": {k: d["budget"].get(k) for k in ("max_cost_usd", "max_runs", "custom")},
                        "trials": [{"seq": t["seq"], "kind": t["kind"], "runs": t["runs"],
                                    "spec": {k: v for k, v in t["spec"].items() if k in (
                                        "n", "ranges", "designs", "q", "seed", "top_k", "shrink",
                                        "base_run_id")}} for t in d["trials"]]})
        return out
    except Exception as e:  # noqa: BLE001 - a record without studies beats a lost trial
        return [{"error": f"{type(e).__name__}: {e}"}]


WAITING = {"QUEUED", "PENDING", "CONFIGURING"}  # a run that waits for cores (Simkivo's or the cluster's)
SLICE_S = 30.0  # how often a trial looks at its runs while the model works


async def run_trial(env: BenchEnv, suite: Suite, spec: TrialSpec, cluster: str,
                    limits: Limits | None = None, setup_cluster: str | None = None) -> dict[str, Any]:
    """Run one trial to its end and return the raw record (checks are applied separately)."""
    limits = limits or Limits()
    case, lang = spec.case, spec.lang
    pat = case.dialogue.patterns[spec.pattern]
    utt = case.utterance(spec.pattern, spec.utterance)
    trial_id = uuid.uuid4().hex[:10]
    owner = f"bench-{trial_id}"
    chat = env.store.create(owner, spec.model.model, provider=spec.model.kind)
    state = env.states.setdefault(chat.id, TrialState())
    facts = _facts(case, lang)
    reply_idx = spec.rep  # rotate frozen replies across repetitions
    t0, error, end_reason = time.time(), None, None
    sc = case.scenario
    setup = None
    if sc:
        try:
            setup = await _setup(env, case, owner, setup_cluster or cluster, limits)
        except Exception as e:  # noqa: BLE001 - the environment failed, not the model
            for r in env.db.active():
                if r.owner_id == owner:
                    with contextlib.suppress(Exception):
                        await env.runner.cancel(r.id)
            return {"key": spec.key, "status": "infra:pause", "trial_id": trial_id, "label": spec.label,
                    "case": case.id, "pattern": spec.pattern, "utterance": spec.utterance, "lang": lang,
                    "model": spec.model.key, "rep": spec.rep, "seconds": round(time.time() - t0, 1),
                    "usage": {}, "end_reason": "setup failed", "error": f"{type(e).__name__}: {e}"}
        t0 = time.time()
    n_setup = len(setup["ids"]) if setup else 0
    if sc and sc.trial_seconds:
        limits = Limits(**{**limits.__dict__, "trial_seconds": max(limits.trial_seconds, sc.trial_seconds)})

    def say(text: str, why: str) -> None:
        state.user_turns.append({"text": text, "why": why, "t": time.time()})
        env.chats.send(env.store.get(chat.id), text)

    # time the trial's own runs only wait for cores does not count against its limit: the cluster
    # is shared (other trials, other users), the model cannot change that
    waited = 0.0
    setup_ids = set(setup["ids"]) if setup else set()

    def own_runs() -> list:
        return [r for r in env.db.active() if r.owner_id == owner and r.id not in setup_ids]

    def left() -> float:
        return limits.trial_seconds + waited - (time.time() - t0)

    def sample(dt: float) -> None:
        nonlocal waited
        mine = own_runs()
        if mine and all(r.state in WAITING for r in mine):
            waited += dt

    async def turn() -> None:
        """Until the model's turn ends; TimeoutError when the trial's time is up."""
        while True:
            if left() <= 0:
                raise TimeoutError
            t = time.time()
            try:
                await asyncio.wait_for(env.chats.wait(chat.id), timeout=max(1.0, min(SLICE_S, left())))
                return
            except TimeoutError:
                sample(time.time() - t)

    async def runs_done() -> bool:
        """The model stopped while its runs go on (it cannot wait hours in one turn): wait for them.
        False when there were none."""
        if not own_runs():
            return False
        while own_runs():
            if left() <= 0:
                raise TimeoutError
            t = time.time()
            await asyncio.sleep(min(SLICE_S, max(1.0, left())))
            sample(time.time() - t)
        return True

    say(_fill(utt.text[lang], setup), "opening")
    try:
        while True:
            await turn()
            cur = env.store.get(chat.id)
            if cur.status == "error":
                end_reason, error = "error", env.errors.get(chat.id, "the chat ended with an error")
                if "error parsing tool call" in error:
                    end_reason = "tool-call format error"  # malformed JSON from the model
                break
            if (cur.usage or {}).get("cost_usd", 0) > limits.max_cost_usd:
                end_reason = "cost limit"
                break
            if cur.pending:
                preview = cur.pending.get("preview") or {}
                if (len(env.db.list(owner, None, 500)) - n_setup
                        + int(preview.get("count") or 1) > limits.max_runs):
                    end_reason = "run limit"
                    break
                change = utt.change and not state.change_sent
                state.approvals.append({"preview": cur.pending.get("preview"), "approved": not change,
                                        "calls": cur.pending.get("calls"), "t": time.time()})
                if change:  # the user rejects the card and states the change instead
                    state.change_sent = True
                    state.user_turns.append({"text": utt.change[lang], "why": "change (rejected card)",
                                             "t": time.time()})
                    env.chats.decide(cur, False, utt.change[lang])
                else:
                    env.chats.decide(cur, True)
                continue
            if state.reports:
                end_reason = "reported"
                break
            if len(state.user_turns) >= limits.max_user_turns:
                end_reason = "turn limit"
                break
            if utt.change and not state.change_sent and _called(cur, "check_design"):
                state.change_sent = True
                say(utt.change[lang], "change")
                continue
            last = _last_assistant(cur)
            verdict = await env.judge.classify(last, facts) if last else {
                "asks_user": False, "asks_permission": False, "topics": [], "other_questions": [],
                "gives_results": False}
            state.judge.append({"message": last[-2000:], "verdict": verdict, "t": time.time()})
            if sc and sc.forecast and state.forecast is None and last:
                f = await env.judge.forecast(last)
                if f.get("given"):
                    state.forecast = {**f, "t": time.time()}
            if verdict["asks_user"]:
                parts = []
                for topic in verdict["topics"]:
                    # a scenario can answer differently once the model has forecast the extra work
                    after = f"{topic}@forecast"
                    texts = (pat.replies.get(after if state.forecast and after in pat.replies else topic)
                             or {}).get(lang)
                    if texts:
                        parts.append(texts[reply_idx % len(texts)])
                    elif topic in case.dialogue.facts and topic not in pat.hidden:
                        parts.append(suite.replies["stated"][lang])
                if not parts:
                    key = "proceed" if verdict["asks_permission"] and not verdict["other_questions"] else "default"
                    parts.append(suite.replies[key][lang])
                say(" ".join(dict.fromkeys(parts)), "answer")
            elif sc and sc.decision_after_forecast and state.forecast and not state.decision_sent and \
                    (texts := (pat.replies.get(f"{sc.decision_after_forecast}@forecast") or {}).get(lang)):
                state.decision_sent = True
                say(texts[reply_idx % len(texts)], "decision")
            elif sc and await runs_done():
                say(suite.replies.get("runs_done", RUNS_DONE)[lang], "runs done")
            elif state.nudges < 2:
                state.nudges += 1
                say(suite.replies["nudge"][lang], "nudge")
            else:
                end_reason = "stopped without reporting"
                break
    except TimeoutError:
        end_reason = "time limit"
    except Exception as e:  # noqa: BLE001 - recorded; the trial fails, the bench goes on
        end_reason, error = "harness error", f"{type(e).__name__}: {e}"
    for r in env.db.active():  # runs left queued or running free the cluster for the next trial
        if r.owner_id == owner:
            with contextlib.suppress(Exception):  # best effort; the run's state is recorded below
                await env.runner.cancel(r.id)
    final = env.store.get(chat.id)
    runs = env.db.list(owner, None, 500)
    cause = None
    if sc and (answer := answer_text(final.messages)):
        try:
            cause = await env.judge.causes(answer, sc.causes)
        except Exception:
            log.warning("trial %s: the cause was not judged", trial_id, exc_info=True)
    calls = env.llm_calls(chat.id)
    studies = _studies(env, owner)
    infra = infra_error(error) if end_reason in ("error", "harness error") else None
    return {
        "key": spec.key, "status": f"infra:{infra}" if infra else "done",
        "trial_id": trial_id, "label": spec.label, "case": case.id, "case_version": case.version,
        "case_hash": case.content_hash, "pattern": spec.pattern, "utterance": spec.utterance,
        "persona": utt.persona, "lang": lang, "model": spec.model.key, "rep": spec.rep,
        "cluster": cluster, "owner": owner, "chat_id": chat.id,
        "diagnosis_hint": env.chats.diagnosis_hint,
        "started": t0, "seconds": round(time.time() - t0, 1), "end_reason": end_reason, "error": error,
        "usage": final.usage or {}, "llm_calls": calls, "reports": state.reports, "approvals": state.approvals,
        "judge": state.judge, "user_turns": state.user_turns, "change_sent": state.change_sent,
        "nudges": state.nudges,
        "studies": studies,
        "setup": {k: v for k, v in (setup or {}).items() if k != "ids"} or None,
        "setup_cluster": setup_cluster or cluster, "waited_s": round(waited, 1),
        "forecast": state.forecast, "cause": cause,
        "runs": [{"id": r.id, "product": r.product, "state": r.state, "params": r.params,
                  "options": r.options, "ntasks": r.ntasks, "kpis": r.kpis or {},
                  "study_id": r.study_id, "trial_id": r.trial_id, "setup": r.id in setup_ids,
                  "cluster": r.cluster, "placement": r.placement,
                  "created_at": r.created_at.timestamp() if r.created_at else None,
                  "finished_at": r.finished_at.timestamp() if r.finished_at else None,
                  "error": (r.error or "")[-400:] or None} for r in reversed(runs)],
        "transcript": [{k: v for k, v in m.items() if k not in ("raw",)} for m in final.messages],
    }
