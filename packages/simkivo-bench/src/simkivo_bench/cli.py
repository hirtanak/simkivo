"""simkivo-bench: run the LLM bench from the command line (the dashboard tab uses the same code).

    simkivo-bench list
    simkivo-bench oracle --cluster dev-slurm
    simkivo-bench run --models ollama:qwen3.5:35b-a3b-q4_K_M,anthropic:claude-haiku-5-5 \\
        --cases ST-BEAM --patterns M --langs ja --repeat 1 --cluster dev-slurm
    simkivo-bench report var/bench/reports/<id>

Cloud models need SIMKIVO_LLM_MODE=hybrid (or online) and their API keys in the environment.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from simkivo_llm import allowed, current_mode

from .checks import Check, as_dicts, evaluate, score
from .harness import BenchEnv, Limits, ModelSpec, TrialSpec, run_trial
from .judge import Judge
from .report import write_bundle
from .schema import Case, load_suite

ROOT = Path(__file__).resolve().parents[4]


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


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
    return {"cluster": cluster, "date": datetime.now(UTC).isoformat(timespec="seconds"),
            "ok": all(r["ok"] for r in rows), "rows": rows}


# --- run ---------------------------------------------------------------------------------

def plan(suite, models: list[ModelSpec], cases: list[str], patterns: list[str] | None,
         langs: list[str], utterances: int | None, repeat: int) -> list[TrialSpec]:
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
                            out.append(TrialSpec(case, pat, u.id, lang, m, rep))
    return out


async def run_bench(a) -> Path:
    suite = load_suite(a.suite)
    models = [ModelSpec.parse(m) for m in a.models.split(",")]
    for m in models:
        if not allowed(m.kind):
            sys.exit(f"{m.key}: not allowed with SIMKIVO_LLM_MODE={current_mode()} (use hybrid for cloud models)")
    cases = a.cases.split(",") if a.cases else list(suite.cases)
    specs = plan(suite, models, cases, a.patterns.split(",") if a.patterns else None,
                 a.langs.split(","), a.utterances, a.repeat)
    print(f"{len(specs)} trials: {len(models)} models x {len(cases)} cases", flush=True)
    if a.dry_run:
        for s in specs:
            print(" ", s.model.key, s.label)
        return Path()
    data = Path(a.data)
    judge = Judge(a.judge, cache=data / "judge-cache.json")
    env = BenchEnv(data, a.clusters, judge)
    started = datetime.now(UTC).isoformat(timespec="seconds")
    out = Path(a.out or data.parent / "reports" / datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    oracle_file = data / f"oracle-{a.cluster}.json"
    oracle_data = json.loads(oracle_file.read_text()) if oracle_file.exists() else None
    if oracle_data is None:
        print("warning: no oracle for this cluster; run `simkivo-bench oracle` first", flush=True)
    elif not oracle_data["ok"]:
        sys.exit("the oracle failed on this cluster: fix the environment before benchmarking models")
    limits = Limits(max_cost_usd=a.max_cost)
    trials: list[dict] = []
    progress = (out / "progress.jsonl").open("a")

    async def lane(items: list[TrialSpec]) -> None:
        for s in items:
            rec = await run_trial(env, suite, s, a.cluster, limits)
            try:
                checks = evaluate(s.case, rec)
            except Exception as e:  # noqa: BLE001 - keep the record; the trial counts as failed
                checks = [Check("evaluation", "integrity", "gate", False, f"{type(e).__name__}: {e}")]
            rec |= {"domain": s.case.domain, "checks": as_dicts(checks), "score": score(checks)}
            trials.append(rec)
            progress.write(json.dumps({k: v for k, v in rec.items() if k != "transcript"},
                                      ensure_ascii=False, default=str) + "\n")
            progress.flush()
            sc = rec["score"]
            print(f"{'PASS' if sc['passed'] else 'FAIL'} {s.model.key} {s.label} "
                  f"{rec['seconds']}s {rec['end_reason']} gate={sc['gate_failures']} must={sc['must_failures']}",
                  flush=True)

    # local models share one machine: one lane; each cloud model has its own lane
    lanes: dict[str, list[TrialSpec]] = {}
    for s in specs:
        lanes.setdefault("local" if s.model.kind == "ollama" else s.model.key, []).append(s)
    try:
        await asyncio.gather(*(lane(v) for v in lanes.values()))
    finally:
        progress.close()
        trials.sort(key=lambda t: (t["model"], t["label"]))
        manifest = {
            "started": started, "finished": datetime.now(UTC).isoformat(timespec="seconds"),
            "suite": {"id": suite.id, "version": suite.version, "hash": suite.content_hash},
            "cases": {c: {"version": suite.cases[c].version, "hash": suite.cases[c].content_hash,
                          "reference": suite.cases[c].reference.model_dump()} for c in cases},
            "simkivo": {"version": version("simkivo-bench"), "commit": _commit()},
            "cluster": a.cluster, "scheduler": env.config.clusters[a.cluster].scheduler,
            "solvers": {"openfoam": os.environ.get("SIMKIVO_OPENFOAM_VERSION", "v2606")},
            "models": {m.key: {"kind": m.kind, "model": m.model, **m.settings()} for m in models},
            "judge": judge.describe(), "limits": vars(limits),
            "selection": {"patterns": a.patterns, "langs": a.langs, "utterances": a.utterances,
                          "repeat": a.repeat},
            "llm_mode": current_mode(),
        }
        summary = write_bundle(out, manifest, trials, oracle_data)
        print(json.dumps({m: {k: s[k] for k in ("trials", "pass_at_1", "pass_hat_k", "critical_rate",
                                                 "cost_usd", "axes")} for m, s in summary.items()},
                         ensure_ascii=False, indent=1))
        print(f"report: {out}/report.html")
        await env.close()
    return out


async def run_oracle(a) -> None:
    suite = load_suite(a.suite)
    data = Path(a.data)
    env = BenchEnv(data, a.clusters, Judge(a.judge))
    cases = a.cases.split(",") if a.cases else list(suite.cases)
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
    common.add_argument("--cluster", default="dev-slurm")
    common.add_argument("--clusters", help="clusters.yaml (default: SIMKIVO_CLUSTERS or examples/)")
    common.add_argument("--data", default=os.environ.get("SIMKIVO_BENCH_DATA", "var/bench/data"))
    common.add_argument("--judge", default="gpt-oss:120b")
    sub.add_parser("list", parents=[common])
    sub.add_parser("oracle", parents=[common])
    r = sub.add_parser("run", parents=[common])
    r.add_argument("--models", required=True, help="kind:model,... (ollama | anthropic | openai)")
    r.add_argument("--patterns", help="F,M,C (default: all of each case)")
    r.add_argument("--langs", default="ja")
    r.add_argument("--utterances", type=int, help="first N utterances per pattern (default: all)")
    r.add_argument("--repeat", type=int, default=1)
    r.add_argument("--max-cost", type=float, default=3.0, help="per trial, USD")
    r.add_argument("--out")
    r.add_argument("--dry-run", action="store_true")
    rp = sub.add_parser("report", help="re-evaluate a bundle with the current checks and rewrite it")
    rp.add_argument("dir")
    rp.add_argument("--suite", default="core")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        suite = load_suite(a.suite)
        print(f"suite {suite.id} {suite.version} ({suite.content_hash})")
        for c in suite.cases.values():
            pats = {k: len(p.utterances) for k, p in c.dialogue.patterns.items()}
            print(f"  {c.id} {c.version} {c.domain} {c.product} {c.reference.tier} patterns {pats}")
    elif a.cmd == "oracle":
        asyncio.run(run_oracle(a))
    elif a.cmd == "run":
        asyncio.run(run_bench(a))
    else:
        rescore(Path(a.dir), load_suite(a.suite))


def rescore(d: Path, suite) -> None:
    """Checks evolve; a bundle keeps everything needed to evaluate it again."""
    manifest = json.loads((d / "manifest.json").read_text())
    manifest.pop("format", None)
    oracle_data = json.loads((d / "oracle.json").read_text()) or None
    trials = []
    for line in (d / "trials.jsonl").read_text().splitlines():
        t = json.loads(line)
        tr = d / "transcripts" / t["model"].replace(":", "_").replace("/", "_") / \
            f"{t['case']}-{t['pattern']}-{t['utterance']}-{t['lang']}-r{t['rep']}.json"
        extra = json.loads(tr.read_text())
        t |= {"transcript": extra["transcript"], "judge": extra["judge"]}
        checks = evaluate(suite.cases[t["case"]], t)
        t |= {"checks": as_dicts(checks), "score": score(checks)}
        trials.append(t)
    manifest["rescored"] = datetime.now(UTC).isoformat(timespec="seconds")
    summary = write_bundle(d, manifest, trials, oracle_data)
    for m, s in summary.items():
        print(m, {k: s[k] for k in ("trials", "pass_at_1", "critical_rate", "axes")})


if __name__ == "__main__":
    main()
