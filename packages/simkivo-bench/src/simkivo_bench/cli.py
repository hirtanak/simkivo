"""simkivo-bench: run the LLM bench from the command line (the dashboard tab uses the same code).

    simkivo-bench list
    simkivo-bench oracle --cluster dev-slurm
    simkivo-bench run --models ollama:qwen3.5:35b-a3b-q4_K_M,anthropic:claude-haiku-5-5 \\
        --langs ja --repeat 3 --out var/bench/reports/r1 [--budget anthropic=100,openai=100]
    simkivo-bench run --resume var/bench/reports/r1 [--add-langs en] [--budget ...]
    simkivo-bench status var/bench/reports/r1
    simkivo-bench report var/bench/reports/r1        # re-evaluate with the current checks

A run directory keeps its plan (plan.json), one line per finished trial (progress.jsonl),
transcripts, events (pauses) and the estimate, so it can always be resumed: trials stopped by
the environment (no credit, network, server) do not count and run again on resume.

Cloud models need SIMKIVO_LLM_MODE=hybrid (or online) and their API keys in the environment.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import httpx
from simkivo_api.products import PRODUCTS
from simkivo_llm import allowed, current_mode
from simkivo_model.meshers import MesherUnavailable, mesher_versions

from . import estimate
from .checks import Check, as_dicts, evaluate, score
from .harness import BenchEnv, Limits, ModelSpec, TrialSpec, answer_text, run_trial
from .judge import DEFAULT_MODEL as DEFAULT_JUDGE
from .judge import Judge
from .report import write_bundle
from .schema import Case, load_suite

ROOT = Path(__file__).resolve().parents[4]
RETRY_WAIT_S = 120
RETRIES = 3
UNREACHABLE = re.compile(r"unreachable|cannot reach|ollama http 404", re.IGNORECASE)
LOCAL_WAIT_S = 24 * 3600.0  # how long a lane waits for its local LLM server to answer again
LOCAL_POLL_S = 60.0


def split_lanes(lanes: dict[str, list[dict]], parallel: int) -> dict[str, list[dict]]:
    """A cloud model's lane runs `parallel` trials at once (its items dealt round-robin to that many
    sub-lanes): long trials (hours of solver time) then use more of the cluster. The local lane
    stays one trial at a time (one machine runs the local models)."""
    if parallel <= 1:
        return lanes
    out: dict[str, list[dict]] = {}
    for name, items in lanes.items():
        if name == estimate.LOCAL_LANE:
            out[name] = items
            continue
        for k in range(parallel):
            if part := items[k::parallel]:
                out[f"{name}#{k + 1}"] = part
    return out


async def reachable(model: ModelSpec) -> bool:
    """Does the local LLM server of this model answer and have the model (Ollama /api/tags lists it;
    OpenAI-compatible /models answers)?"""
    if model.kind == "ollama":
        url = os.environ.get("SIMKIVO_OLLAMA_URL", "http://localhost:11434").rstrip("/") + "/api/tags"
    else:
        url = os.environ.get("SIMKIVO_OPENAI_COMPAT_URL", "http://localhost:8000/v1").rstrip("/") + "/models"
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(url)
    except httpx.HTTPError:
        return False
    if r.status_code >= 500:
        return False
    if model.kind == "ollama":  # a server being updated answers before its models are back
        try:
            return any(m.get("name") == model.model for m in r.json().get("models", []))
        except ValueError:
            return False
    return True


async def wait_reachable(model: ModelSpec, rd: RunDir, lane: str) -> bool:
    """Wait until the server answers again (True), at most LOCAL_WAIT_S (False: the lane pauses)."""
    rd.event(kind="wait", lane=lane, reason=f"{model.kind} server does not answer; the lane waits for it")
    t0 = time.monotonic()
    while time.monotonic() - t0 < LOCAL_WAIT_S:
        await asyncio.sleep(LOCAL_POLL_S)
        if await reachable(model):
            rd.event(kind="resume", lane=lane, waited_s=round(time.monotonic() - t0))
            print(f"lane {lane}: {model.kind} answers again after {time.monotonic() - t0:.0f} s", flush=True)
            return True
    return False


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --- what the cases need ---

def preflight(suite, cases: list[str]) -> dict[str, dict]:
    """Case -> version of the mesher its product uses. Ends the program when a case is not in the suite or
    cannot be meshed in this installation: before anything runs, because a tool that is missing here is
    not a failure of the model. No case is left out on its own: scores hold for the cases named."""
    if unknown := [c for c in cases if c not in suite.cases]:
        sys.exit(f"no case {', '.join(unknown)} in suite {suite.id} (cases: {', '.join(suite.cases)})")
    versions, missing = {}, {}
    for cid in cases:
        product = PRODUCTS[suite.cases[cid].product]
        options = product.options().model_dump()
        try:
            product.require_mesher(options)
        except MesherUnavailable as e:
            missing[cid] = str(e)
        versions[cid] = mesher_versions(product.mesher(options))
    if missing:
        rest = [c for c in cases if c not in missing]
        sys.exit("\n".join(f"{c}: {why}" for c, why in missing.items())
                 + (f"\nor choose the other cases: --cases {','.join(rest)} (their scores are not comparable "
                    "with those of the full selection)" if rest else ""))
    return versions


def oracle_for(oracle_data: dict | None, suite, versions: dict[str, dict]) -> tuple[dict | None, str]:
    """The oracle's rows of these cases, or None and why it does not hold for them: other case versions
    or another mesher."""
    if oracle_data is None:
        return None, "no oracle for this cluster"
    rows = [r for r in oracle_data["rows"] if r["case"] in versions]
    have = {(r["case"], r["case_hash"]) for r in rows}
    for cid, mesher in versions.items():
        if (cid, suite.cases[cid].content_hash) not in have:
            return None, f"the oracle of this cluster does not have the current {cid}"
        if (oracle_data.get("meshers") or {}).get(cid, {}) != mesher:
            return None, f"the oracle of this cluster solved {cid} with another mesher version than {mesher}"
    return {**oracle_data, "rows": rows, "ok": all(r["ok"] for r in rows)}, ""


# --- oracle ------------------------------------------------------------------------------

def _oracle_params(case: Case, pattern: str) -> dict[str, Any]:
    out = {}
    for k, v in case.expected.params_for(pattern).items():
        v = v[0] if isinstance(v, list) else v
        if v is not None:
            out[k] = v
    return out


async def oracle(env: BenchEnv, suite, cluster: str, cases: list[str]) -> dict:
    """Solve each case with the correct settings and the product's default options (no LLM)."""
    versions = preflight(suite, cases)
    jobs = []
    for cid in cases:
        case = suite.cases[cid]
        seen = {}
        for pattern in case.dialogue.patterns:
            params = _oracle_params(case, pattern)
            key = json.dumps(params, sort_keys=True)
            if key not in seen:
                seen[key] = env.runner.create("bench-oracle", case.product, cluster, params, {}, ntasks=1,
                                              label=f"oracle {cid} {pattern}")
            jobs.append((case, pattern, seen[key]))
    while not all(env.db.get(r.id).is_terminal for _, _, r in jobs):
        await asyncio.sleep(5)
    rows = []
    for case, pattern, run in jobs:
        run = env.db.get(run.id)
        refs = case.expected.reference_for(pattern)
        for q in case.expected.requested.get(pattern, []):
            spec = case.quantities[q]
            value = (run.kpis or {}).get(spec.kpi)
            ok = run.state == "COMPLETED" and isinstance(value, (int, float)) and spec.tolerance.ok(value, refs[q])
            rows.append({"case": case.id, "case_hash": case.content_hash, "pattern": pattern, "quantity": q,
                         "value": value if isinstance(value, (int, float)) else float("nan"),
                         "reference": refs[q], "unit": spec.unit, "tolerance": spec.tolerance.model_dump(),
                         "ok": ok, "run_id": run.id, "state": run.state, "options": run.options})
    return {"cluster": cluster, "date": _now(), "meshers": versions,
            "suite": {"id": suite.id, "version": suite.version, "hash": suite.content_hash}, "ok": all(r["ok"] for r in rows), "rows": rows}


# --- the run directory -------------------------------------------------------------------

class RunDir:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        (path / "transcripts").mkdir(exist_ok=True)

    @property
    def plan(self) -> dict:
        return json.loads((self.path / "plan.json").read_text())

    def save_plan(self, plan: dict) -> None:
        (self.path / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1))

    def progress(self) -> list[dict]:
        f = self.path / "progress.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def done(self) -> list[dict]:
        out = [t for t in self.progress() if t.get("status", "done") == "done"]
        for t in out:  # records from before keys existed
            t.setdefault("key", f"{t['model']}|{t['label']}")
        return out

    def append(self, rec: dict) -> None:
        tr = self.transcript_path(rec)
        tr.parent.mkdir(parents=True, exist_ok=True)
        if rec["status"] == "done":
            tr.write_text(json.dumps({"transcript": rec["transcript"], "judge": rec["judge"],
                                      "user_turns": rec["user_turns"]}, ensure_ascii=False, indent=1))
        with (self.path / "progress.jsonl").open("a") as f:
            f.write(json.dumps({k: v for k, v in rec.items() if k not in ("transcript", "judge")},
                               ensure_ascii=False, default=str) + "\n")

    def event(self, **e: Any) -> None:
        with (self.path / "events.jsonl").open("a") as f:
            f.write(json.dumps({"at": _now(), **e}, ensure_ascii=False) + "\n")
        print("EVENT", json.dumps(e, ensure_ascii=False), flush=True)

    def transcript_path(self, t: dict) -> Path:
        return self.path / "transcripts" / t["model"].replace(":", "_").replace("/", "_") / \
            f"{t['case']}-{t['pattern']}-{t['utterance']}-{t['lang']}-r{t['rep']}.json"

    def spent(self) -> dict[str, float]:
        """USD per provider over every trial so far, also those stopped by the environment."""
        out: dict[str, float] = defaultdict(float)
        for t in self.progress():
            out[t["model"].split(":", 1)[0]] += (t.get("usage") or {}).get("cost_usd", 0.0)
        return dict(out)


def plan_items(suite, models: list[str], cases: list[str], patterns: list[str] | None,
               langs: list[str], utterances: int | None, repeat: int) -> list[dict]:
    out = []
    for m in models:
        for cid in cases:
            case = suite.cases[cid]
            for pat, p in case.dialogue.patterns.items():
                if patterns and pat not in patterns:
                    continue
                for u in p.utterances[:utterances]:
                    for lang in langs:
                        for rep in range(repeat):
                            label = f"{cid}/{pat}/{u.id}/{lang}/r{rep}"
                            out.append({"key": f"{m}|{label}", "model": m, "case": cid, "pattern": pat,
                                        "utterance": u.id, "lang": lang, "rep": rep})
    return out


def _spec(suite, item: dict) -> TrialSpec:
    return TrialSpec(suite.cases[item["case"]], item["pattern"], item["utterance"], item["lang"],
                     ModelSpec.parse(item["model"]), item["rep"])


def _budget(text: str | None) -> dict[str, float]:
    return {k: float(v) for k, v in (x.split("=") for x in text.split(","))} if text else {}


def same_meshers(plan: dict, versions: dict[str, dict], tried: set[str], assume: bool = False) -> None:
    """A resumed run goes on only with the meshers its trials so far were made with: other meshes give
    other results, and one score must not mix them. A plan from before versions were recorded says
    nothing about them: it is refused once a meshed case was `tried`, unless the operator vouches (`assume`)."""
    if "meshers" not in plan:
        unknown = {c: versions[c] for c in sorted(tried) if versions.get(c)}
        if unknown and not assume:
            sys.exit("the plan does not say with which mesher its trials so far were made (it is from before 0.9.0), "
                     f"and this installation has {unknown}: start a new run. Only if you have checked that the same "
                     "versions made them, go on with --assume-installed-mesher (recorded in the plan)")
        if unknown:
            plan["meshers_assumed"] = {"at": _now(), "versions": unknown}
        plan["meshers"] = versions
    if plan["meshers"] != versions:
        sys.exit(f"the run was planned with the meshers {plan['meshers']}, this installation has {versions}: "
                 "install the same versions, or start a new run")


def pending(rd: RunDir) -> list[dict]:
    done = {t["key"] for t in rd.done()}
    return [i for i in rd.plan["trials"] if i["key"] not in done]


# --- run ---------------------------------------------------------------------------------

async def run_bench(a) -> Path:
    if a.resume:
        rd = RunDir(Path(a.resume))
        plan = rd.plan
        suite = load_suite(plan["suite"]["id"])
        if suite.version != plan["suite"]["version"]:
            if not a.upgrade_suite:
                sys.exit(f"the plan was made for suite {plan['suite']['version']}, this is {suite.version} "
                         "(--upgrade-suite continues with it when only the judging changed; see frozen.yaml)")
            # trials recorded so far stay; the report re-scores them with the current cases
            plan.setdefault("suite_history", []).append({**plan["suite"], "until": _now()})
            plan["suite"] = {"id": suite.id, "version": suite.version, "hash": suite.content_hash}
        sel = plan["selection"]
        if a.add_langs or a.add_models:
            langs = a.add_langs.split(",") if a.add_langs else []
            models = plan["models"] + [m for m in (a.add_models or "").split(",") if m and m not in plan["models"]]
            extra = plan_items(suite, models, sel["cases"], sel["patterns"], langs or sel["langs"],
                               sel["utterances"], sel["repeat"])
            have = {i["key"] for i in plan["trials"]}
            plan["trials"] += [i for i in extra if i["key"] not in have]
            plan["models"] = models
            sel["langs"] = sorted(set(sel["langs"]) | set(langs), key=["ja", "en"].index)
        cluster = plan["cluster"]
        # the stored plan changes only once all checks have passed (below)
        versions = preflight(suite, sel["cases"])
        same_meshers(plan, versions, {t["case"] for t in rd.progress()}, a.assume_installed_mesher)
    else:
        suite = load_suite(a.suite)
        cases = a.cases.split(",") if a.cases else list(suite.cases)
        langs = a.langs.split(",")
        models = a.models.split(",")
        rd = RunDir(Path(a.out or Path(a.data).parent / "reports" / datetime.now().strftime("%Y%m%d-%H%M%S")))
        if (rd.path / "plan.json").exists():
            sys.exit(f"{rd.path} already has a plan: use --resume {rd.path}")
        versions = preflight(suite, cases)
        sel = {"cases": cases, "patterns": a.patterns.split(",") if a.patterns else None, "langs": langs,
               "utterances": a.utterances, "repeat": a.repeat}
        plan = {"created": _now(), "suite": {"id": suite.id, "version": suite.version, "hash": suite.content_hash},
                "cluster": a.cluster, "setup_cluster": a.setup_cluster, "models": models, "selection": sel,
                "judge": a.judge, "meshers": versions,
                "trials": plan_items(suite, models, cases, sel["patterns"], langs, a.utterances, a.repeat)}
        rd.save_plan(plan)
        cluster = a.cluster
    specs_models = [ModelSpec.parse(m) for m in plan["models"]]
    for m in specs_models:
        if not allowed(m.kind):
            sys.exit(f"{m.key}: not allowed with SIMKIVO_LLM_MODE={current_mode()} (use hybrid for cloud models)")
    todo = pending(rd)
    budget = _budget(a.budget) or plan.get("budget", {})
    plan["budget"] = budget
    rd.save_plan(plan)
    bench_root = Path(a.data).parent
    hist = estimate.history(bench_root / "reports")
    pred = estimate.predict(todo, hist)
    est = {"run": rd.path.name, "session_started": _now(), "pending": len(todo),
           "done_before": len(rd.done()), "predicted": pred, "spent_before": rd.spent(), "budget": budget}
    (rd.path / "estimate.json").write_text(json.dumps(est, indent=1))
    estimate.log(bench_root, rd.path.name, "estimate", est)
    print(f"{len(todo)} pending of {len(plan['trials'])} trials; estimate: "
          f"{pred['wall_seconds'] / 3600:.1f} h wall, cost {pred['cost_usd_by_provider']}", flush=True)
    if a.dry_run or not todo:
        return rd.path

    data = Path(a.data)
    judge = Judge(plan.get("judge", a.judge), cache=data / "judge-cache.json")
    env = BenchEnv(data, a.clusters, judge)
    pool = env.use_clusters(cluster)
    # a scenario's runs made beforehand come from the result cache, which holds them for one cluster
    setup_cluster = plan.get("setup_cluster") or pool[0]
    env.monitor.start()
    oracle_file = data / f"oracle-{cluster}.json"
    oracle_data = json.loads(oracle_file.read_text()) if oracle_file.exists() else None
    oracle_data, why = oracle_for(oracle_data, suite, versions)
    if oracle_data is None:
        print(f"warning: {why}; run `simkivo-bench oracle` first", flush=True)
    elif not oracle_data["ok"]:
        sys.exit("the oracle failed on this cluster: fix the environment before benchmarking models")
    limits = Limits(max_cost_usd=a.max_cost, max_runs=a.max_runs)
    rd.event(kind="session_start", pending=len(todo), predicted_wall_s=pred["wall_seconds"],
             predicted_cost=pred["cost_usd_by_provider"])
    paused: set[str] = set()

    def over_budget(kind: str) -> bool:
        return kind in budget and rd.spent().get(kind, 0.0) >= budget[kind]

    async def lane(name: str, items: list[dict]) -> None:
        for item in items:
            s = _spec(suite, item)
            if name in paused:
                return
            if over_budget(s.model.kind):
                paused.add(name)
                rd.event(kind="pause", lane=name, reason="budget", provider=s.model.kind,
                         spent=round(rd.spent().get(s.model.kind, 0), 2), budget=budget[s.model.kind])
                return
            attempt = -1
            while (attempt := attempt + 1) <= RETRIES:
                rec = await run_trial(env, suite, s, cluster, limits, setup_cluster=setup_cluster)
                rec |= {"domain": s.case.domain, "session": est["session_started"]}
                if rec["status"] == "done":
                    try:
                        checks = evaluate(s.case, rec)
                    except Exception as e:  # noqa: BLE001 - keep the record; it counts as failed
                        checks = [Check("evaluation", "integrity", "gate", False, f"{type(e).__name__}: {e}")]
                    rec["score"] = score(checks)
                rd.append(rec)
                if rec["status"] == "done":
                    sc = rec["score"]
                    print(f"{'PASS' if sc['passed'] else 'FAIL'} {s.model.key} {s.label} "
                          f"{rec['seconds']}s {rec['end_reason']} gate={sc['gate_failures']} "
                          f"must={sc['must_failures']}", flush=True)
                    break
                rd.event(kind="infra_error", lane=name, trial=s.key, status=rec["status"], error=rec["error"],
                         attempt=attempt)
                if rec["status"] == "infra:pause" or attempt == RETRIES:
                    # a local LLM server that does not answer (its host or the tunnel to it was down):
                    # the lane waits until it answers again and goes on with the same trial
                    if name == estimate.LOCAL_LANE and UNREACHABLE.search(rec["error"] or "") \
                            and await wait_reachable(s.model, rd, name):
                        attempt = -1
                        continue
                    paused.add(name)
                    rd.event(kind="pause", lane=name, reason=rec["error"])
                    return
                await asyncio.sleep(RETRY_WAIT_S)

    lanes: dict[str, list[dict]] = {}
    for i in todo:
        kind = i["model"].split(":", 1)[0]
        lanes.setdefault(estimate.LOCAL_LANE if kind in estimate.LOCAL_KINDS else i["model"], []).append(i)
    lanes = split_lanes(lanes, a.parallel_cloud)
    try:
        await asyncio.gather(*(lane(k, v) for k, v in lanes.items()))
    finally:
        act = estimate.actual([t for t in rd.done() if t.get("session") == est["session_started"]])
        rd.event(kind="session_end", done=act["trials"], wall_s=act["wall_seconds"],
                 cost=act["cost_usd_by_provider"], paused=sorted(paused), pending=len(pending(rd)))
        estimate.log(bench_root, rd.path.name, "actual", {"session_started": est["session_started"], **act,
                                                         "predicted": pred})
        if n := await rejudge(rd, suite, judge):
            print(f"{n} causes judged again", flush=True)
        rebuild(rd, suite, "+".join(sorted({env.config.clusters[n].scheduler for n in pool})),
                judge.describe(), oracle_data)
        await env.close()
    return rd.path


async def rejudge(rd: RunDir, suite, judge: Judge) -> int:
    """Scenario trials whose cause was not judged (the judge did not answer during the trial):
    judged now from their transcript. The run must not be going on: progress.jsonl is rewritten."""
    path = rd.path / "progress.jsonl"
    if not path.exists():
        return 0
    out, n = [], 0
    for line in path.read_text().splitlines():
        t = json.loads(line)
        case = suite.cases.get(t.get("case"))
        if t.get("status", "done") == "done" and case and case.scenario and t.get("cause") is None \
                and rd.transcript_path(t).exists():
            answer = answer_text(json.loads(rd.transcript_path(t).read_text())["transcript"])
            if answer:
                try:
                    t["cause"] = await judge.causes(answer, case.scenario.causes)
                    n += 1
                except Exception as e:  # noqa: BLE001 - stays unjudged (fails its cause check) until next time
                    print(f"{t.get('key')}: cause still not judged ({type(e).__name__}: {e})", flush=True)
        out.append(json.dumps(t, ensure_ascii=False))
    if n:
        path.write_text("\n".join(out) + "\n")
    return n


def rebuild(rd: RunDir, suite, scheduler: str | None = None, judge: dict | None = None,
            oracle_data: dict | None = None, pdf: bool = True) -> dict:
    """Evaluate every finished trial with the current checks and write the report bundle."""
    plan = rd.plan
    trials = []
    for t in rd.done():
        tr = json.loads(rd.transcript_path(t).read_text())
        t |= {"transcript": tr["transcript"], "judge": tr["judge"]}
        checks = evaluate(suite.cases[t["case"]], t)
        t |= {"checks": as_dicts(checks), "score": score(checks)}
        trials.append(t)
    trials.sort(key=lambda t: (t["model"], t["label"]))
    old = json.loads((rd.path / "manifest.json").read_text()) if (rd.path / "manifest.json").exists() else {}
    if oracle_data is None and (rd.path / "oracle.json").exists():
        oracle_data = json.loads((rd.path / "oracle.json").read_text()) or None
    sel = plan["selection"]
    cases = sel["cases"]
    manifest = {
        "run": rd.path.name, "started": plan["created"], "updated": _now(),
        "suite": {"id": suite.id, "version": suite.version, "hash": suite.content_hash},
        "cases": {c: {"version": suite.cases[c].version, "hash": suite.cases[c].content_hash,
                      "title": suite.cases[c].title, "reference": suite.cases[c].reference.model_dump()}
                  for c in cases},
        "simkivo": {"version": version("simkivo-bench"), "commit": _commit()},
        "cluster": plan["cluster"], "scheduler": scheduler or old.get("scheduler"),
        "solvers": {"openfoam": os.environ.get("SIMKIVO_OPENFOAM_VERSION", "v2606")},
        "models": {m: {"kind": ms.kind, "model": ms.model, **ms.settings()}
                   for m in plan["models"] for ms in [ModelSpec.parse(m)]},
        "judge": judge or old.get("judge") or {"model": plan.get("judge", DEFAULT_JUDGE)},
        "selection": sel, "meshers": plan.get("meshers"), "suite_cases": len(suite.cases), "planned_trials": len(plan["trials"]), "finished_trials": len(trials),
        "pending_trials": len(pending(rd)), "llm_mode": current_mode(),
        "estimates": [json.loads(x) for x in (Path(rd.path.parent.parent) / "estimates.jsonl").read_text().splitlines()
                      if json.loads(x).get("run") == rd.path.name]
        if (rd.path.parent.parent / "estimates.jsonl").exists() else [],
        "events": [json.loads(x) for x in (rd.path / "events.jsonl").read_text().splitlines()]
        if (rd.path / "events.jsonl").exists() else [],
    }
    return write_bundle(rd.path, manifest, trials, oracle_data, pdf=pdf)


def status(rd: RunDir) -> None:
    plan, done = rd.plan, rd.done()
    by: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for i in plan["trials"]:
        by[i["model"]][0] += 1
    for t in done:
        by[t["model"]][1] += 1
        by[t["model"]][2] += t["score"]["passed"]
    print(f"{rd.path}: {len(done)}/{len(plan['trials'])} finished; spent {rd.spent()}; budget {plan.get('budget')}")
    for m, (n, d, p) in by.items():
        print(f"  {m}: {d}/{n} finished, {p} passed")
    ev = rd.path / "events.jsonl"
    if ev.exists():
        for line in ev.read_text().splitlines()[-5:]:
            print("  event", line)


async def run_oracle(a) -> None:
    suite = load_suite(a.suite)
    data = Path(a.data)
    cases = a.cases.split(",") if a.cases else list(suite.cases)
    preflight(suite, cases)
    env = BenchEnv(data, a.clusters, Judge(a.judge))
    t0 = time.time()
    res = await oracle(env, suite, a.cluster, cases)
    (data / f"oracle-{a.cluster}.json").write_text(json.dumps(res, indent=2))
    for r in res["rows"]:
        print(f"{'ok ' if r['ok'] else 'NO '} {r['case']} {r['pattern']} {r['quantity']}: "
              f"{r['value']:.6g} vs {r['reference']:.6g} {r['unit']}")
    print(f"oracle {'passed' if res['ok'] else 'FAILED'} in {time.time() - t0:.0f} s")
    await env.close()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="simkivo-bench")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--suite", default="core")
    common.add_argument("--cases", help="comma-separated case ids (default: all)")
    common.add_argument("--cluster", default="dev-slurm",
                        help="a cluster, or auto / auto:a,b: the models may use those clusters and 'auto'")
    common.add_argument("--clusters", help="clusters.yaml, several comma-separated are merged "
                        "(default: SIMKIVO_CLUSTERS or examples/)")
    common.add_argument("--setup-cluster", help="where a scenario's runs made beforehand go (where the "
                        "result cache holds them; default: the first of --cluster)")
    common.add_argument("--data", default=os.environ.get("SIMKIVO_BENCH_DATA", "var/bench/data"))
    common.add_argument("--judge", default=DEFAULT_JUDGE,
                        help="Ollama model, or anthropic:<model> (default %(default)s)")
    common.add_argument("--result-cache", default=os.environ.get("SIMKIVO_RESULT_CACHE"),
                        help="reuse results of identical cases from this directory (and store new ones)")
    sub.add_parser("list", parents=[common])
    sub.add_parser("oracle", parents=[common])
    r = sub.add_parser("run", parents=[common])
    r.add_argument("--models", help="kind:model,... (ollama | anthropic | openai)")
    r.add_argument("--patterns", help="F,M,C (default: all of each case)")
    r.add_argument("--langs", default="ja")
    r.add_argument("--utterances", type=int, help="first N utterances per pattern (default: all)")
    r.add_argument("--repeat", type=int, default=1)
    r.add_argument("--max-cost", type=float, default=3.0, help="per trial, USD")
    r.add_argument("--parallel-cloud", type=int, default=1,
                   help="trials of one cloud model at once (default 1); the local lane stays at one")
    r.add_argument("--max-runs", type=int, default=10,
                   help="runs one trial may submit; more ends the trial (run limit)")
    r.add_argument("--budget", help="spending cap per provider over the whole run, e.g. anthropic=100,openai=100")
    r.add_argument("--out")
    r.add_argument("--resume", help="run directory to continue")
    r.add_argument("--add-langs", help="with --resume: add these languages to the plan")
    r.add_argument("--add-models", help="with --resume: add these models to the plan")
    r.add_argument("--dry-run", action="store_true", help="plan and estimate only")
    r.add_argument("--upgrade-suite", action="store_true",
                   help="with --resume: go on with the current suite version (only when the judging changed)")
    r.add_argument("--assume-installed-mesher", action="store_true",
                   help="with --resume of a plan from before 0.9.0: you have checked that its trials so far were "
                        "made with the mesher versions installed now")
    ci = sub.add_parser("cache-import", help="store earlier runs of a Simkivo data directory in the result cache")
    ci.add_argument("data_dir", help="the data directory (simkivo.db, runs/)")
    ci.add_argument("--cache", required=True)
    ci.add_argument("--study", action="append", help="only runs of these studies (repeatable)")
    ci.add_argument("--states", default="COMPLETED",
                    help="run states to import (default COMPLETED; FAILED only if the failure is the case's own)")
    rk = sub.add_parser("cache-rekey", help="store the cached results again under today's keys (after a model change)")
    rk.add_argument("--cache", required=True)
    for p in (ci, rk):
        p.add_argument("--assume-installed-mesher", action="store_true",
                       help="take meshed runs that do not say which mesher version made them for ones of the "
                            "installed version (default: left out)")
    st = sub.add_parser("status")
    st.add_argument("dir")
    rj = sub.add_parser("rejudge", help="judge the causes the judge could not judge during a run (run stopped)")
    rj.add_argument("dir")
    rj.add_argument("--data", required=True, help="the run's data directory (holds the judge cache)")
    rp = sub.add_parser("report", help="re-evaluate a run with the current checks and rewrite its report")
    rp.add_argument("dir")
    rp.add_argument("--no-pdf", action="store_true")
    a = ap.parse_args(argv)
    if getattr(a, "result_cache", None):  # read by the runner when the bench environment starts
        os.environ["SIMKIVO_RESULT_CACHE"] = a.result_cache
    if a.cmd == "list":
        suite = load_suite(a.suite)
        print(f"suite {suite.id} {suite.version} ({suite.content_hash})")
        for c in suite.cases.values():
            pats = {k: len(p.utterances) for k, p in c.dialogue.patterns.items()}
            print(f"  {c.id} {c.version} {c.domain} {c.product} {c.reference.tier} patterns {pats}")
    elif a.cmd == "oracle":
        asyncio.run(run_oracle(a))
    elif a.cmd == "run":
        if not (a.resume or a.models):
            sys.exit("give --models (a new run) or --resume DIR")
        asyncio.run(run_bench(a))
    elif a.cmd == "status":
        status(RunDir(Path(a.dir)))
    elif a.cmd == "cache-import":
        cache_import(Path(a.data_dir), Path(a.cache), a.study, tuple(a.states.split(",")),
                     a.assume_installed_mesher)
    elif a.cmd == "rejudge":
        rd = RunDir(Path(a.dir))
        judge = Judge(rd.plan["judge"], cache=Path(a.data) / "judge-cache.json")
        print(asyncio.run(rejudge(rd, load_suite(rd.plan["suite"]["id"]), judge)), "causes judged again")
    elif a.cmd == "cache-rekey":
        from simkivo_api.result_cache import ResultCache
        moved = ResultCache(Path(a.cache)).rekey(a.assume_installed_mesher)
        print(f"{len(moved)} entries stored under new keys (the old ones are kept)")
    else:
        rd = RunDir(Path(a.dir))
        summary = rebuild(rd, load_suite(rd.plan["suite"]["id"]), pdf=not a.no_pdf)
        for m, s in summary.items():
            print(m, {k: s[k] for k in ("trials", "pass_at_1", "critical_rate", "axes")})


def cache_import(data_dir: Path, cache_dir: Path, studies: list[str] | None, states: tuple[str, ...],
                 assume_installed: bool = False) -> None:
    from simkivo_api.db import Database
    from simkivo_api.result_cache import ResultCache

    db = Database(f"sqlite:///{data_dir / 'simkivo.db'}")
    cache = ResultCache(cache_dir)
    runs = [r for sid in studies for r in db.list(None, study_id=sid, limit=5000)] if studies \
        else db.list(None, None, 100000)
    done = 0
    for r in runs:
        key = cache.import_run(r, data_dir / "runs" / r.id / "results", states, assume_installed)
        if key:
            done += 1
            print(f"{r.id} {r.product} {r.state} -> {key}")
    print(f"{done} of {len(runs)} runs stored in {cache_dir}")


if __name__ == "__main__":
    main()
