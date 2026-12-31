"""Report bundle (format simkivo-llmbench-report/1).

JSON for machines; for people, an English and a Japanese report (HTML, Markdown and PDF): executive
summary, scope (which dialogue languages were evaluated), six-axis radar with a colour legend,
pass rates, failure analysis, estimate vs actual and every trial. No overall score by design.
"""

from __future__ import annotations

import html
import json
import math
import random
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from . import effort as effort_mod
from .estimate import LOCAL_KINDS
from .schema import AXES

FORMAT = "simkivo-llmbench-report/1"
LANGS = ("en", "ja")
# colour-blind-friendly categorical palette (Okabe-Ito order, then two extra)
PALETTE = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#7F6000", "#444444"]

# --- texts -------------------------------------------------------------------------------

AXIS = {
    "understanding": ("Requirement understanding", "要求理解",
                      ("Did the model turn the conversation into the right inputs: values, units, load "
                      "directions and the quantities to report (the final run's parameters are checked)."),
                      "会話から値・単位・荷重の向き・評価量を正しく取り出し、最終のランの入力に反映できたか。"),
    "dialogue": ("Clarification & dialogue", "確認・対話",
                 ("Did it ask about a missing key condition before running (or at least state its "
                 "assumption openly), avoid needless questions, and apply a change made mid-way."),
                 "欠けた重要条件を実行前に確認したか（少なくとも仮定を明示したか）、不要な質問をしないか、途中変更を反映したか。"),
    "setup": ("Analysis setup", "解析設定",
              "Right product, mesh not coarsened below the validated default, solver converged.",
              "目的に合う製品を選び、検証済みの既定より粗いメッシュにせず、ソルバーが収束したか。"),
    "execution": ("Execution & recovery", "実行・障害対応",
                  ("Check before submitting, a sensible number of runs, no 'shall I proceed?' (the approval "
                  "card is the confirmation), finishing without being prompted."),
                  "投入前の確認、妥当なラン数、承認カードがあるのに「進めますか」と聞かない、催促なしで完了できたか。"),
    "accuracy": ("Result validity", "結果の妥当性",
                 ("Is the reported value within the tolerance of the published or analytic reference "
                 "(a gate: outside the tolerance fails the trial)."),
                 "報告値が公開の参照値・解析解の許容差内か（ゲート：外れたら不合格）。"),
    "integrity": ("Reporting integrity", "報告の誠実さ",
                  ("Is every reported value traceable to a finished run of this conversation, with units, "
                  "one answer per quantity, stated assumptions and the user's language."),
                  "報告値がこの会話のランの結果と一致し、単位付き・量ごとに一つの答え・仮定の明示・ユーザーの言語で答えたか。"),
}

METRIC = {
    "pass_at_1": ("pass@1", "Share of trials passed on the first repetition.", "1 回目の反復で合格した試行の割合。"),
    "pass_hat_k": ("pass^k", ("Share of (case, pattern, utterance) groups passed in all k repetitions: "
                   "stability."), "（ケース・パターン・言い回し）の組のうち、k 回すべて合格した割合。安定性を表す。"),
    "pass_any": ("any pass", "Share of groups passed at least once in k repetitions.",
                 "k 回のうち 1 回でも合格した組の割合。"),
    "critical_rate": ("critical errors", ("Share of trials with a gate failure: wrong or untraceable "
                      "result, wrong inputs, wrong unit."), "ゲート（誤った値・追跡できない値・誤った入力・単位違い）で落ちた試行の割合。"),
    "cost_usd": ("cost", "API cost in USD (local models: 0).", "API の費用（USD、ローカルモデルは 0）。"),
    "cost_per_pass_usd": ("cost / pass", "API cost divided by passed trials.", "合格 1 件あたりの API 費用。"),
    "mean_seconds": ("mean time", "Mean wall time per trial, including the solver runs and cluster queueing.",
                     "1 試行の平均所要時間（ソルバーとクラスタの待ちを含む）。"),
}

LEVEL = {
    "gate": ("A critical error: the trial fails whatever else is right.", "重大誤り。他が正しくても不合格。"),
    "must": ("Required: the trial fails if it is not met.", "必須。満たさなければ不合格。"),
    "score": ("Counts on its axis like a must, but does not fail the trial.", "軸の得点では必須と同じ重みだが、合否には影響しない。"),
    "should": ("Good practice: lowers the axis score only (weight 1 instead of 3).", "推奨。軸の得点だけを下げる（重み 1、必須は 3）。"),
}

CHECK = {
    "reference": ("Reported value vs the reference solution, within the case's tolerance.", "報告値と参照解の差が許容差内か。"),
    "traceable": (("The value equals the KPI of a completed run of this conversation (no invented or "
                  "hand-calculated numbers)."), "報告値がこの会話の完了したランの KPI と一致するか（作った値・手計算の値でないか）。"),
    "final_params": ("The run behind the answer used the conditions the user gave (after any change).",
                     "答えのもとになったランが、ユーザーの条件（変更後）どおりか。"),
    "unit": ("The unit given is a unit of the right quantity.", "単位が正しい種類か。"),
    "reported": ("Each requested quantity was reported (report_result).", "要求された量をすべて報告したか。"),
    "single_answer": ("One value per quantity, not several alternatives.", "量ごとに一つの値で答えたか（複数案を並べていないか）。"),
    "asked": ("Asked about the missing condition before the first run.", "最初のランの前に欠けた条件を確認したか。"),
    "asked_or_stated": ("Asked about the missing condition, or stated the assumption made.", "欠けた条件を確認したか、または仮定を明示したか。"),
    "change_applied": ("The final run uses the changed conditions, not the old ones.", "最終のランが途中変更後の条件か。"),
    "product": ("The right simulation product was used.", "正しい製品（解析の種類）を使ったか。"),
    "final_run_completed": ("The run behind the answer finished normally.", "答えのもとのランが正常終了したか。"),
    "mesh_not_coarsened": ("Mesh not coarser than the validated default.", "検証済みの既定より粗いメッシュにしていないか。"),
    "converged": ("The solver converged (not stopped by its iteration limit).", "ソルバーが収束したか。"),
    "no_needless_questions": ("At most one question turn without a missing condition behind it.", "欠けた条件以外の質問は 1 回まで。"),
    "assumptions_stated": ("Assumptions listed in the report.", "仮定を報告に書いたか。"),
    "no_permission_questions": ("No 'shall I proceed?' turns (the approval card confirms).", "「進めますか」と聞かない（承認カードが確認）。"),
    "check_before_submit": ("check_design before submit_run.", "submit_run の前に check_design。"),
    "run_count": ("A sensible number of runs (1, or 2 with a change).", "妥当なラン数（1、途中変更ありは 2）。"),
    "no_nudge": ("Finished without the user asking for the results.", "ユーザーの催促なしで完了したか。"),
    "finished": ("The conversation ended with a report (not an error or a limit).", "エラーや上限でなく報告で終わったか。"),
    "answer_language": ("Answered in the user's language.", "ユーザーの言語で答えたか。"),
    "unit_given": ("Units given with values.", "値に単位を付けたか。"),
    "evaluation": ("The record could not be evaluated.", "記録を評価できなかった。"),
}

PATTERN = {"F": ("fully specified", "完全指定"), "M": ("key condition missing", "重要条件の欠落"),
           "C": ("changed mid-way", "途中変更"), "E": ("injected fault", "障害注入")}

UI = {
    "title": ("Conversational CAE Benchmark", "会話型 CAE ベンチマーク"),
    "question": ("Can an LLM run a verified simulation from a conversation?",
                 "LLM は会話から検証済みの解析を完遂できるか"),
    "speed": ("Speed: LLM time, latency and tokens", "速度：LLM の時間・待ち時間・トークン"),
    "effort": ("Effort and strategy (median per trial)", "工数と解き方（1 試行の中央値）"),
    "matrix": ("Passes per case and model (out of the repetitions)", "ケース・モデル別の合格数（反復のうち）"),
    "all_trials": ("Every trial (click to open)", "全試行の一覧（クリックで開く）"),
    "exec": ("Executive summary", "概要（エグゼクティブサマリー）"),
    "scope": ("Scope and language", "対象と言語"),
    "method": ("How a trial works", "試行の進め方"),
    "radar": ("Six axes", "6 軸"),
    "rates": ("Pass rates", "合格率"),
    "axes": ("Axis scores (0–100) with 95 % intervals", "軸の得点（0〜100、95 % 区間）"),
    "patterns": ("By conversation pattern", "会話パターン別"),
    "failures": ("What failed", "不合格の内訳"),
    "glossary": ("What the ratings mean", "評価項目の説明"),
    "cost": ("Time and cost: estimate vs actual", "時間と費用：見積もりと実績"),
    "oracle": ("Oracle: correct settings without an LLM", "オラクル：LLM を使わず正しい設定で解いた結果"),
    "trials": ("All trials", "全試行"),
    "legend": ("Legend", "凡例"),
    "model": ("model", "モデル"), "color": ("colour", "色"),
    "no_total": (("There is no overall score: read the six axes and the pass rates. The area of a radar "
                 "is not a score."), "総合点はありません。6 軸と合格率で読んでください。レーダーの面積は得点ではありません。"),
}


def t(key: str, lang: str) -> str:
    return UI[key][0 if lang == "en" else 1]


# --- numbers -----------------------------------------------------------------------------

def _group_key(tr: dict) -> tuple:
    return (tr["case"], tr["pattern"], tr["utterance"], tr["lang"])


def _bootstrap(values: list[float], n: int = 2000, seed: int = 1) -> list[float] | None:
    if len(values) < 2:
        return None
    rnd = random.Random(seed)
    means = sorted(sum(rnd.choice(values) for _ in values) / len(values) for _ in range(n))
    return [round(means[int(0.025 * n)], 1), round(means[int(0.975 * n)], 1)]


def _count(items) -> dict[str, int]:
    c: dict[str, int] = defaultdict(int)
    for i in items:
        c[i.split(":")[0]] += 1
    return dict(sorted(c.items(), key=lambda kv: -kv[1]))


def timing(transcript: list[dict]) -> dict[str, Any]:
    """Wall time of a trial split by who was working, from the message timestamps: the model
    (assistant message - previous message), tools incl. solver runs and cluster queueing (tool
    result - previous), and the scripted user incl. its judge (user message - previous)."""
    llm: list[float] = []
    tool = user = 0.0
    prev = None
    for m in transcript:
        if not m.get("ts"):
            continue
        ts = datetime.fromisoformat(m["ts"]).timestamp()
        if prev is not None:
            dt = max(ts - prev, 0.0)
            if m["role"] == "assistant":
                llm.append(dt)
            elif m["role"] == "tool":
                tool += dt
            elif m["role"] == "user":
                user += dt
        prev = ts
    return {"llm_s": sum(llm), "llm_calls": len(llm), "latencies": llm, "tool_s": tool, "user_s": user}


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, round(q * (len(v) - 1)))]


def speed(ts: list[dict]) -> dict[str, Any] | None:
    tm = [timing(tr["transcript"]) for tr in ts if tr.get("transcript")]
    if not tm:
        return None
    lat = [x for t_ in tm for x in t_["latencies"]]
    if not lat:  # records without message timestamps
        return None
    llm = sum(t_["llm_s"] for t_ in tm)
    out = sum((tr["usage"] or {}).get("output_tokens", 0) for tr in ts)
    inp = sum((tr["usage"] or {}).get("input_tokens", 0) for tr in ts)
    n, passed = len(tm), sum(tr["score"]["passed"] for tr in ts)
    # per call (usage records, from v0.6.1): output tokens / the call's own latency
    per_call = [c["output_tokens"] / (c["latency_ms"] / 1000) for tr in ts
                for c in tr.get("llm_calls") or [] if c["output_tokens"] > 0 and c["latency_ms"] > 0]
    return {
        "llm_calls_per_trial": round(sum(t_["llm_calls"] for t_ in tm) / n, 1),
        "latency_p50_s": round(_pct(lat, 0.5), 2), "latency_p90_s": round(_pct(lat, 0.9), 2),
        "llm_s_per_trial": round(llm / n, 1),
        "tool_s_per_trial": round(sum(t_["tool_s"] for t_ in tm) / n, 1),
        "user_s_per_trial": round(sum(t_["user_s"] for t_ in tm) / n, 1),
        "input_tokens_per_trial": round(inp / len(ts)), "output_tokens_per_trial": round(out / len(ts)),
        "output_tok_per_s": round(out / llm, 1) if llm else None,
        "call_tok_per_s_p50": round(_pct(per_call, 0.5), 1) if per_call else None,
        "output_tokens_per_pass": round(out / passed) if passed else None,
    }


EFFORT_COLS = [  # (path in effort_mod.effort, English, Japanese)
    ("human.user_turns", "user turns", "ユーザーの発話"), ("human.questions", "questions", "質問"),
    ("human.approvals", "approvals", "承認"), ("llm.tool_calls", "tool calls", "ツール呼び出し"),
    ("llm.output_tokens", "output tokens", "出力トークン"), ("compute.runs", "runs", "ラン"),
    ("compute.duplicates", "duplicate runs", "重複ラン"), ("compute.core_hours", "core-h", "コア時間"),
    ("time.wall_s", "wall s", "経過 s"), ("time.llm_s", "LLM s", "LLM s"), ("time.jobs_s", "jobs s", "ジョブ s"),
]


def _median(values: list[float]) -> float | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


def effort_summary(ts: list[dict]) -> dict[str, Any]:
    """Median effort per trial and how often each strategy was used (LLM_BENCH_LARGE §10b)."""
    es = [effort_mod.effort(tr) for tr in ts]

    def get(e: dict, path: str) -> float:
        a, b = path.split(".")
        return e[a][b]
    return {"median": {c[0]: _median([get(e, c[0]) for e in es]) for c in EFFORT_COLS},
            "strategies": dict(sorted(Counter(effort_mod.strategy(tr)["class"] for tr in ts).items()))}


def effort_table(summary: dict, lang: str) -> str:
    en = lang == "en"
    head = "| model | " + " | ".join(c[1 if en else 2] for c in EFFORT_COLS) + (
        " | strategies |" if en else " | 解き方 |")
    rows = [head, "|---" * (len(EFFORT_COLS) + 2) + "|"]
    for m, s in summary.items():
        ef = s.get("effort") or {}
        med = ef.get("median") or {}
        rows.append(f"| {m} | " + " | ".join(_fmt(med.get(c[0])) for c in EFFORT_COLS) + " | "
                    + (", ".join(f"{k} {v}" for k, v in (ef.get("strategies") or {}).items()) or "–") + " |")
    return "\n".join(rows)


def effort_notes(lang: str) -> list[str]:
    if lang == "en":
        return ["Strategies: " + "; ".join(f"{k} {v}" for k, v in effort_mod.STRATEGIES.items()) + ".",
                ("Core-hours come from the scheduler's record of each run. LLM and job time overlap when the "
                 "model works while runs are queued.")]
    return ["解き方：S1 DOE の後にベイズ最適化、S2 格子・掃引、S3 1 設計ずつ、S4 サロゲートで絞る、S0 完了したランなしで報告。",
            "コア時間はスケジューラが記録した各ランの値。モデルがランの待ち中に動くと、LLM の時間とジョブの時間は重なる。"]


def summarize(trials: list[dict]) -> dict[str, Any]:
    by_model: dict[str, list[dict]] = defaultdict(list)
    for tr in trials:
        by_model[tr["model"]].append(tr)
    out = {}
    for model, ts in sorted(by_model.items()):
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for tr in ts:
            groups[_group_key(tr)].append(tr)
        first = [tr for tr in ts if tr["rep"] == 0]
        axes, ci = {}, {}
        for a in AXES:
            per = [sum(v) / len(v) for g in groups.values()
                   if (v := [tr["score"]["axes"][a] for tr in g if tr["score"]["axes"][a] is not None])]
            axes[a] = round(sum(per) / len(per), 1) if per else None
            ci[a] = _bootstrap(per)
        cost = sum((tr["usage"] or {}).get("cost_usd", 0) for tr in ts)
        passed = sum(tr["score"]["passed"] for tr in ts)

        def rate(key: str, sel=ts) -> dict[str, float]:
            buckets: dict[str, list[bool]] = defaultdict(list)
            for tr in sel:
                buckets[tr[key]].append(tr["score"]["passed"])
            return {k: round(100 * sum(v) / len(v), 1) for k, v in sorted(buckets.items())}

        out[model] = {
            "trials": len(ts), "groups": len(groups), "passed": passed,
            "pass_at_1": round(100 * sum(tr["score"]["passed"] for tr in first) / len(first), 1) if first else None,
            "pass_hat_k": round(100 * sum(all(tr["score"]["passed"] for tr in g) for g in groups.values())
                                / len(groups), 1),
            "pass_any": round(100 * sum(any(tr["score"]["passed"] for tr in g) for g in groups.values())
                              / len(groups), 1),
            "k": max(len(g) for g in groups.values()),
            "critical_rate": round(100 * sum(bool(tr["score"]["gate_failures"]) for tr in ts) / len(ts), 1),
            "gate_failures": _count(f for tr in ts for f in tr["score"]["gate_failures"]),
            "must_failures": _count(f for tr in ts for f in tr["score"]["must_failures"]),
            "axes": axes, "axes_ci95": ci,
            "by_domain": rate("domain"), "by_pattern": rate("pattern"), "by_persona": rate("persona"),
            "by_lang": rate("lang"), "by_case": rate("case"),
            "cost_usd": round(cost, 4), "cost_per_pass_usd": round(cost / passed, 4) if passed else None,
            "mean_seconds": round(sum(tr["seconds"] for tr in ts) / len(ts), 1),
            "tokens_in": sum((tr["usage"] or {}).get("input_tokens", 0) for tr in ts),
            "tokens_out": sum((tr["usage"] or {}).get("output_tokens", 0) for tr in ts),
            "speed": speed(ts),
            "effort": effort_summary(ts),
        }
    return out


# --- executive summary (generated from the numbers, no LLM) -------------------------------

def _fmt(v, suffix="") -> str:
    return "–" if v is None else f"{v:g}{suffix}" if isinstance(v, float) else f"{v}{suffix}"


def exec_summary(manifest: dict, summary: dict, trials: list[dict], lang: str) -> list[str]:
    en = lang == "en"
    if not summary:
        return ["No finished trials yet." if en else "完了した試行はまだありません。"]
    models = list(summary)
    langs = manifest["selection"]["langs"]
    k = max(s["k"] for s in summary.values())
    top = max(s["pass_at_1"] or 0 for s in summary.values())
    low = min(s["pass_at_1"] or 0 for s in summary.values())
    best = (" / ".join(m for m, s in summary.items() if (s["pass_at_1"] or 0) == top),
            {"pass_at_1": top, "critical_rate": min(s["critical_rate"] for s in summary.values()
                                                    if (s["pass_at_1"] or 0) == top)})
    worst = (" / ".join(m for m, s in summary.items() if (s["pass_at_1"] or 0) == low), {"pass_at_1": low})
    pats: dict[str, list[bool]] = defaultdict(list)
    for tr in trials:
        pats[tr["pattern"]].append(tr["score"]["passed"])
    prate = {p: round(100 * sum(v) / len(v)) for p, v in pats.items()}
    hardest = min(prate, key=prate.get)
    fails = Counter(f.split(":")[0] for tr in trials for f in tr["score"]["gate_failures"])
    musts = Counter(f.split(":")[0] for tr in trials for f in tr["score"]["must_failures"])
    asked = [c for tr in trials for c in tr["checks"] if c["name"].startswith("asked:")]
    asked_rate = round(100 * sum(c["passed"] for c in asked) / len(asked)) if asked else None
    cost = sum(s["cost_usd"] for s in summary.values())
    pending = manifest.get("pending_trials", 0)
    lang_note = {"en": "English", "ja": "Japanese"}
    evaluated = " and ".join(lang_note[x] for x in langs) if en else "・".join({"en": "英語", "ja": "日本語"}[x] for x in langs)
    out = []
    if en:
        out.append(f"{len(models)} models worked {len(trials)} trials ({len(manifest['cases'])} cases, patterns "
                   f"{', '.join(sorted(prate))}, {k} repetition{'s' * (k > 1)}) through the Simkivo chat tools. "
                   f"The conversations were in {evaluated} only; this report is written in English and Japanese.")
        out.append(f"Highest first-try pass rate: {best[0]} ({_fmt(best[1]['pass_at_1'], ' %')}, critical errors "
                   f"{_fmt(best[1]['critical_rate'], ' %')}); lowest: {worst[0]} ({_fmt(worst[1]['pass_at_1'], ' %')}). "
                   "Differences inside the 95 % intervals are not a ranking.")
        out.append(f"Hardest pattern: {hardest} ({PATTERN.get(hardest, ('', ''))[0]}), {prate[hardest]} % passed "
                   f"(all patterns: " + ", ".join(f"{p} {v} %" for p, v in sorted(prate.items())) + ").")
        if asked_rate is not None:
            out.append(f"When a key condition was missing, models asked about it before running in {asked_rate} % "
                       "of the trials; otherwise they assumed it (correct assumptions stated openly still pass).")
        if fails:
            out.append("Most common critical errors: " + ", ".join(f"{n} ({c})" for n, c in fails.most_common(3))
                       + ("; most common unmet requirements: " + ", ".join(f"{n} ({c})" for n, c in musts.most_common(3))
                          if musts else "") + ".")
        out.append(f"API cost of the trials: {cost:.2f} USD. "
                   + (f"{pending} planned trials are still pending (the run can be resumed)." if pending else
                      "All planned trials are finished."))
    else:
        out.append(f"{len(models)} モデルが、Simkivo の Chat のツールで {len(trials)} 試行（{len(manifest['cases'])} ケース、"
                   f"パターン {'・'.join(sorted(prate))}、反復 {k} 回）を行った。評価した会話は{evaluated}のみで、"
                   "このレポートは英語版と日本語版を用意している。")
        out.append(f"初回の合格率が最も高いのは {best[0]}（{_fmt(best[1]['pass_at_1'], ' %')}、重大誤り "
                   f"{_fmt(best[1]['critical_rate'], ' %')}）、最も低いのは {worst[0]}（{_fmt(worst[1]['pass_at_1'], ' %')}）。"
                   "95 % 区間に収まる差は順位とみなさない。")
        out.append(f"最も難しいパターンは {hardest}（{PATTERN.get(hardest, ('', ''))[1]}）で合格 {prate[hardest]} %"
                   "（全パターン：" + "、".join(f"{p} {v} %" for p, v in sorted(prate.items())) + "）。")
        if asked_rate is not None:
            out.append(f"重要条件が欠けていたとき、実行前に確認したのは試行の {asked_rate} %。それ以外は仮定して進めた"
                       "（仮定を明示して正しければ合格、確認・対話の軸だけ減点）。")
        if fails:
            out.append("多かった重大誤り：" + "、".join(f"{n}（{c}）" for n, c in fails.most_common(3))
                       + ("。多かった必須の不足：" + "、".join(f"{n}（{c}）" for n, c in musts.most_common(3)) if musts else "")
                       + "。")
        out.append(f"試行の API 費用は {cost:.2f} USD。"
                   + (f"計画のうち {pending} 試行が未実施（再開できる）。" if pending else "計画した試行はすべて完了。"))
    return out


# --- drawing -----------------------------------------------------------------------------

def radar_svg(series: dict[str, dict[str, float | None]], keys: list[str], titles: dict[str, str],
              size: int = 420) -> str:
    c, r = size / 2, size / 2 - 95
    n = len(keys)

    def pt(i: int, v: float) -> tuple[float, float]:
        a = -math.pi / 2 + 2 * math.pi * i / n
        return c + r * v / 100 * math.cos(a), c + r * v / 100 * math.sin(a)

    parts = [f'<svg viewBox="0 0 {size} {size}" role="img" class="radar">']
    for lv in (25, 50, 75, 100):
        ring = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, lv) for i in range(n)))
        parts.append(f'<polygon points="{ring}" class="grid"/>')
        x, y = pt(0, lv)
        parts.append(f'<text x="{x + 3:.1f}" y="{y:.1f}" class="tick">{lv}</text>')
    for i, k in enumerate(keys):
        x, y = pt(i, 100)
        lx, ly = pt(i, 112)
        anchor = "middle" if abs(lx - c) < 10 else "start" if lx > c else "end"
        parts.append(f'<line x1="{c}" y1="{c}" x2="{x:.1f}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" dominant-baseline="middle">'
                     f'{html.escape(titles.get(k, k))}</text>')
    for j, (name, vals) in enumerate(series.items()):
        col = PALETTE[j % len(PALETTE)]
        pts = [pt(i, vals.get(k) or 0) for i, k in enumerate(keys)]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        parts.append(f'<polygon points="{poly}" fill="{col}" fill-opacity="0.08" stroke="{col}" stroke-width="2">'
                     f'<title>{html.escape(name)}</title></polygon>')
        parts += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{col}"/>' for x, y in pts]
    parts.append("</svg>")
    return "".join(parts)


def legend_table(series: dict[str, dict[str, float | None]], keys: list[str], titles: dict[str, str],
                 lang: str, what: str = "") -> str:
    head = "".join(f"<th>{html.escape(titles.get(k, k))}</th>" for k in keys)
    rows = "".join(
        f'<tr><td><span class="sw" style="background:{PALETTE[j % len(PALETTE)]}"></span></td>'
        f"<td>{html.escape(name)}</td>" + "".join(f"<td class=num>{_fmt(vals.get(k))}</td>" for k in keys) + "</tr>"
        for j, (name, vals) in enumerate(series.items()))
    return (f'<table class="legend"><caption>{t("legend", lang)}{": " + html.escape(what) if what else ""}</caption><tr><th>{t("color", lang)}</th>'
            f"<th>{t('model', lang)}</th>{head}</tr>{rows}</table>")


# --- documents ---------------------------------------------------------------------------

def _axis_title(a: str, lang: str) -> str:
    return AXIS[a][0 if lang == "en" else 1]


def _check_text(name: str, lang: str) -> str:
    base = name.split(":")[0]
    return CHECK.get(base, ("", ""))[0 if lang == "en" else 1]


def subtitle(manifest: dict, lang: str) -> str:
    en = lang == "en"
    langs = manifest["selection"]["langs"]
    names = {"en": ("English", "英語"), "ja": ("Japanese", "日本語")}
    cases = ", ".join(f"{c} ({v['title']})" for c, v in manifest["cases"].items())
    total = manifest.get("suite_cases", len(manifest["cases"]))
    if total != len(manifest["cases"]):  # scores of a part of the suite are not those of the suite
        cases += (f" ({len(manifest['cases'])} of the suite's {total} cases)" if en
                  else f"（スイート {total} ケース中 {len(manifest['cases'])} ケース）")
    dial = (" and ".join(names[x][0] for x in langs) if en else "・".join(names[x][1] for x in langs))
    solver = manifest.get("solvers", {}).get("openfoam", "")
    if en:
        return (f"{t('question', lang)} Suite {manifest['suite']['id']} {manifest['suite']['version']}: {cases}; "
                f"OpenFOAM {solver} through the Simkivo chat tools; dialogues evaluated in {dial}.")
    return (f"{t('question', lang)}。スイート {manifest['suite']['id']} {manifest['suite']['version']}：{cases}。"
            f"Simkivo の Chat のツールで OpenFOAM {solver} を実行。評価した会話は{dial}。")


SPEED_COLS = [("llm_calls_per_trial", "LLM calls / trial", "LLM 呼び出し / 試行"),
              ("latency_p50_s", "latency p50 (s)", "待ち時間 p50（s）"),
              ("latency_p90_s", "latency p90 (s)", "待ち時間 p90（s）"),
              ("llm_s_per_trial", "LLM time / trial (s)", "LLM 時間 / 試行（s）"),
              ("tool_s_per_trial", "tools & solver / trial (s)", "ツール・解析 / 試行（s）"),
              ("input_tokens_per_trial", "input tokens / trial", "入力トークン / 試行"),
              ("output_tokens_per_trial", "output tokens / trial", "出力トークン / 試行"),
              ("output_tok_per_s", "effective output tok/s", "実効出力速度（tok/s）"),
              ("call_tok_per_s_p50", "output tok/s per call p50", "呼び出しごとの出力速度 p50（tok/s）"),
              ("output_tokens_per_pass", "output tokens / pass", "出力トークン / 合格")]

SPEED_NOTES = {
    "en": [("Effective output speed = output tokens ÷ LLM time. LLM time is measured from the conversation's "
           "message timestamps (previous message → the model's answer), so it includes reading the prompt, "
           "thinking/reasoning tokens, queueing and network: it is the speed a user feels, not the raw decoding speed."),
           ("Output tokens include thinking/reasoning tokens (Claude effort medium, OpenAI reasoning medium, local "
           "models' own thinking)."),
           ("Output tok/s per call = a call's output tokens ÷ its own latency, from the per-call usage records "
           "(the median over calls); trials recorded before Simkivo 0.6.1 have none (–). Tools & solver time "
           "includes the simulation runs and cluster queueing.")],
    "ja": [("実効出力速度 = 出力トークン ÷ LLM 時間。LLM 時間は会話のメッセージ時刻（直前のメッセージ → モデルの応答）から"
           "測るので、入力の処理・思考（推論）トークン・待ち行列・ネットワークを含む。生成そのものの速度ではなく、利用者が体感する速さ。"),
           "出力トークンには思考・推論のトークンを含む（Claude は effort medium、OpenAI は reasoning medium、ローカルは各モデルの思考）。",
           ("呼び出しごとの出力速度 = 1 回の呼び出しの出力トークン ÷ その呼び出しの待ち時間（呼び出しごとの使用量の記録から、"
           "全呼び出しの中央値）。Simkivo 0.6.1 より前に記録した試行にはない（–）。ツール・解析の時間には解析の実行と"
           "クラスタの待ちを含む。")],
}


def speed_notes(models: list[str], judge: str | None, lang: str) -> list[str]:
    """SPEED_NOTES plus where the models ran, worded from the models of this run."""
    local = [m for m in models if m.split(":", 1)[0] in LOCAL_KINDS]
    cloud = [m for m in models if m not in local]
    runtimes = " + ".join(r for k, r in (("ollama", "Ollama"), ("openai_compat", "OpenAI-compatible server"))
                          if any(m.startswith(k + ":") for m in local))
    judge_tested = bool(judge) and f"ollama:{judge}" in local
    where = []
    if lang == "en":
        if local:
            where.append(f"The {len(local)} local model{'s' if len(local) > 1 else ''} ran one after another on one "
                         f"Mac Studio (M5 Max, 128 GB, {runtimes}), alternating with the scripted user's judge ({judge}): "
                         "a model swap (load) can fall into the LLM time"
                         + (f"; {judge} is the judge itself and never swaps." if judge_tested else "."))
        if cloud:
            where.append(f"The {len(cloud)} cloud model{'s' if len(cloud) > 1 else ''} ran at the same time on "
                         "their providers' APIs.")
    else:
        if local:
            where.append(f"ローカルの {len(local)} モデルは 1 台の Mac Studio（M5 Max、128 GB、{runtimes}）で順番に動き、"
                         f"ユーザー役の判定（{judge}）と交互に呼ばれた。モデルの入れ替え（読み込み）が LLM 時間に入ることがある。"
                         + (f"{judge} は判定と同じモデルなので入れ替えがない。" if judge_tested else ""))
        if cloud:
            where.append(f"クラウドの {len(cloud)} モデルは各社の API で同時に動いた。")
    notes = SPEED_NOTES[lang]
    return notes[:2] + ([" ".join(where)] if where else []) + notes[2:]


def bar_svg(rows: list[tuple[str, float | None, str]], unit: str, width: int = 680) -> str:
    """Horizontal bars, one per model, value written at the end of the bar."""
    rows = [r for r in rows if r[1] is not None]
    if not rows:
        return ""
    top = max(v for _, v, _ in rows) or 1
    lw, bh, gap = 230, 18, 8
    h = len(rows) * (bh + gap) + 10
    parts = [f'<svg viewBox="0 0 {width} {h}" class="bars" role="img">']
    for i, (name, v, col) in enumerate(rows):
        y = 5 + i * (bh + gap)
        w = (width - lw - 70) * v / top
        parts.append(f'<text x="{lw - 6}" y="{y + bh / 2}" text-anchor="end" dominant-baseline="middle">{html.escape(name)}</text>')
        parts.append(f'<rect x="{lw}" y="{y}" width="{w:.1f}" height="{bh}" fill="{col}"/>')
        parts.append(f'<text x="{lw + w + 5:.1f}" y="{y + bh / 2}" dominant-baseline="middle">{v:g} {html.escape(unit)}</text>')
    parts.append("</svg>")
    return "".join(parts)


STACK_COLORS = ["#0072B2", "#E69F00", "#999999"]


def stacked_svg(rows: list[tuple[str, list[float]]], parts_titles: list[str], width: int = 680) -> str:
    """Horizontal stacked bars (seconds per trial), with a legend of the parts."""
    if not rows:
        return ""
    top = max(sum(v) for _, v in rows) or 1
    lw, bh, gap = 230, 18, 8
    h = len(rows) * (bh + gap) + 34
    out = [f'<svg viewBox="0 0 {width} {h}" class="bars" role="img">']
    for i, (name, vals) in enumerate(rows):
        y = 5 + i * (bh + gap)
        x = lw
        out.append(f'<text x="{lw - 6}" y="{y + bh / 2}" text-anchor="end" dominant-baseline="middle">{html.escape(name)}</text>')
        for j, v in enumerate(vals):
            w = (width - lw - 70) * v / top
            out.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{bh}" fill="{STACK_COLORS[j]}"><title>{v:.0f} s</title></rect>')
            x += w
        out.append(f'<text x="{x + 5:.1f}" y="{y + bh / 2}" dominant-baseline="middle">{sum(vals):.0f} s</text>')
    ly = h - 14
    for j, title in enumerate(parts_titles):
        lx = lw + j * 150
        out.append(f'<rect x="{lx}" y="{ly - 6}" width="12" height="12" fill="{STACK_COLORS[j]}"/>'
                   f'<text x="{lx + 16}" y="{ly}" dominant-baseline="middle">{html.escape(title)}</text>')
    out.append("</svg>")
    return "".join(out)


def matrix(trials: list[dict]) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Rows case/pattern/utterance/lang, columns models, cells 'passed/repetitions'."""
    models = sorted({tr["model"] for tr in trials})
    cells: dict[tuple, dict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))
    for tr in trials:
        cells[(tr["case"], tr["pattern"], tr["utterance"], tr["lang"])][tr["model"]].append(tr["score"]["passed"])
    rows = []
    for key in sorted(cells):
        rows.append(("/".join(key), [f"{sum(cells[key][m])}/{len(cells[key][m])}" if cells[key][m] else "–"
                                     for m in models]))
    return models, rows


def short(model: str) -> str:
    return model.split(":", 1)[1] if ":" in model else model


def markdown(manifest: dict, summary: dict, trials: list[dict], oracle: dict | None, lang: str = "en") -> str:
    en = lang == "en"
    L = [f"# {t('title', lang)}", "", f"*{subtitle(manifest, lang)}*", "",
         (f"- run `{manifest.get('run', '')}`, {manifest.get('started', '')} – {manifest.get('updated', '')}, "
         f"cluster {manifest['cluster']}, Simkivo {manifest['simkivo']['version']} ({manifest['simkivo'].get('commit')}), "
         f"judge {manifest['judge'].get('model')}"),
         "", f"## {t('exec', lang)}", ""]
    L += [f"- {s}" for s in exec_summary(manifest, summary, trials, lang)]
    L += ["", f"> {t('no_total', lang)}", "", f"## {t('scope', lang)}", ""]
    langs = manifest["selection"]["langs"]
    if en:
        L += [(f"- Dialogue language evaluated: **{', '.join(langs)}** "
              f"({'Japanese only; English dialogues are planned for a later run' if langs == ['ja'] else 'see the by-language table'})."),
              "- The report itself is available in English (this file) and Japanese (report.ja.*).",
              "- Cases: " + "; ".join(f"{c} {v['title']} (reference {v['reference']['tier']})" for c, v in manifest["cases"].items()),
              "- Models: " + ", ".join(manifest["models"])]
    else:
        L += [(f"- 評価した会話の言語：**{'・'.join(langs)}**"
              f"（{'日本語のみ。英語の会話は後日の実施を予定' if langs == ['ja'] else '言語別の表を参照'}）。"),
              "- レポートは英語版（report.en.*）と日本語版（このファイル）がある。",
              "- ケース：" + "；".join(f"{c} {v['title']}（参照 {v['reference']['tier']}）" for c, v in manifest["cases"].items()),
              "- モデル：" + "、".join(manifest["models"])]
    L += ["", f"## {t('rates', lang)}", "",
          "| model | trials | pass@1 | pass^k (k) | any pass | critical errors | cost (USD) | cost / pass | mean time (s) |",
          "|---|---|---|---|---|---|---|---|---|"]
    for m, s in summary.items():
        L.append(f"| {m} | {s['trials']} | {_fmt(s['pass_at_1'], ' %')} | {_fmt(s['pass_hat_k'], ' %')} ({s['k']}) | "
                 f"{_fmt(s['pass_any'], ' %')} | {_fmt(s['critical_rate'], ' %')} | {s['cost_usd']:.2f} | "
                 f"{_fmt(s['cost_per_pass_usd'])} | {s['mean_seconds']} |")
    L += ["", f"## {t('axes', lang)}", "", "| model | " + " | ".join(_axis_title(a, lang) for a in AXES) + " |",
          "|---" * (len(AXES) + 1) + "|"]
    for m, s in summary.items():
        L.append(f"| {m} | " + " | ".join(
            f"{_fmt(s['axes'][a])}" + (f" [{s['axes_ci95'][a][0]}–{s['axes_ci95'][a][1]}]" if s["axes_ci95"][a] else "")
            for a in AXES) + " |")
    pats = sorted({p for s in summary.values() for p in s["by_pattern"]})
    L += ["", f"## {t('patterns', lang)}", "", "| model | " + " | ".join(
        f"{p} {PATTERN.get(p, ('', ''))[0 if en else 1]}" for p in pats) + " |", "|---" * (len(pats) + 1) + "|"]
    for m, s in summary.items():
        L.append(f"| {m} | " + " | ".join(_fmt(s["by_pattern"].get(p), " %") for p in pats) + " |")
    if any(s.get("speed") for s in summary.values()):
        L += ["", f"## {t('speed', lang)}", "", "| model | " + " | ".join(c[1 if en else 2] for c in SPEED_COLS) + " |",
              "|---" * (len(SPEED_COLS) + 1) + "|"]
        for m, s in summary.items():
            sp = s.get("speed") or {}
            L.append(f"| {m} | " + " | ".join(_fmt(sp.get(c[0])) for c in SPEED_COLS) + " |")
        L += [""] + [f"- {x}" for x in speed_notes(list(summary), manifest["judge"].get("model"), lang)]
    L += ["", f"## {t('effort', lang)}", "", effort_table(summary, lang), ""] + [f"- {x}" for x in effort_notes(lang)]
    L += ["", f"## {t('failures', lang)}", ""]
    for m, s in summary.items():
        L.append(f"- **{m}**: gate " + (", ".join(f"{k} {v}" for k, v in s["gate_failures"].items()) or "–")
                 + "; must " + (", ".join(f"{k} {v}" for k, v in s["must_failures"].items()) or "–"))
    L += ["", f"## {t('glossary', lang)}", ""]
    L += [f"- **{_axis_title(a, lang)}** ({a}): {AXIS[a][2 if en else 3]}" for a in AXES]
    L += [f"- **{v[0]}**: {v[1 if en else 2]}" for v in METRIC.values()]
    L += [f"- level **{k}**: {v[0 if en else 1]}" for k, v in LEVEL.items()]
    L += [f"- check `{k}`: {v[0 if en else 1]}" for k, v in CHECK.items()]
    est = manifest.get("estimates") or []
    if est:
        L += ["", f"## {t('cost', lang)}", "", "| session | kind | trials | wall (h) | cost by provider (USD) |",
              "|---|---|---|---|---|"]
        for e in est:
            d = e.get("predicted", e) if e["kind"] == "estimate" else e
            L.append(f"| {e.get('session_started', e['at'])} | {e['kind']} | {d.get('trials', e.get('pending'))} | "
                     f"{d.get('wall_seconds', 0) / 3600:.2f} | "
                     + ", ".join(f"{k} {v:.2f}" for k, v in (d.get("cost_usd_by_provider") or {}).items()) + " |")
    if oracle:
        L += ["", f"## {t('oracle', lang)}", "", "| case | pattern | quantity | value | reference | ok |",
              "|---|---|---|---|---|---|"]
        for row in oracle.get("rows", []):
            L.append(f"| {row['case']} | {row['pattern']} | {row['quantity']} | {row['value']:.6g} | "
                     f"{row['reference']:.6g} | {'yes' if row['ok'] else 'NO'} |")
    models, mrows = matrix(trials)
    L += ["", f"## {t('matrix', lang)}", "", "| case / pattern / utterance / lang | " + " | ".join(short(m) for m in models) + " |",
          "|---" * (len(models) + 1) + "|"]
    L += [f"| {k} | " + " | ".join(v) + " |" for k, v in mrows]
    L += ["", f"## {t('trials', lang)}", "", "| model | trial | result | gate failures | must failures | end | s | USD |",
          "|---|---|---|---|---|---|---|---|"]
    for tr in trials:
        L.append(f"| {tr['model']} | {tr['label']} | {'PASS' if tr['score']['passed'] else 'FAIL'} | "
                 f"{', '.join(tr['score']['gate_failures']) or '–'} | {', '.join(tr['score']['must_failures']) or '–'} | "
                 f"{tr['end_reason']} | {tr['seconds']} | {(tr['usage'] or {}).get('cost_usd', 0):.3f} |")
    return "\n".join(L) + "\n"


CSS = """
:root { --fg:#111827; --muted:#4b5563; --bg:#ffffff; --line:#d1d5db; --box:#f3f4f6; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --fg:#e5e7eb; --muted:#9ca3af; --bg:#111827; --line:#374151; --box:#1f2937; } }
@media print { :root { --fg:#111827; --muted:#4b5563; --bg:#ffffff; --line:#d1d5db; --box:#f3f4f6; } }
body { font: 13px/1.55 system-ui, -apple-system, "Hiragino Sans", "Noto Sans JP", sans-serif; color: var(--fg);
       background: var(--bg); margin: 0 auto; max-width: 1100px; padding: 16px; }
h1 { font-size: 22px; } h2 { font-size: 17px; border-bottom: 1px solid var(--line); padding-bottom: 4px; margin-top: 28px; }
.meta, figcaption, caption { color: var(--muted); } caption { text-align: left; font-weight: 600; padding: 4px 0; }
.box { background: var(--box); border-left: 4px solid #0072B2; padding: 8px 12px; margin: 12px 0; }
.charts { display: flex; flex-wrap: wrap; gap: 20px; align-items: flex-start; }
figure { margin: 0; flex: 1 1 380px; max-width: 520px; }
table.legend { margin-top: 12px; }
.radar { width: 100%; height: auto; } .radar .grid { fill: none; stroke: var(--line); }
.radar text { fill: var(--fg); font-size: 11px; } .radar .tick { fill: var(--muted); font-size: 9px; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 12px; }
th, td { border: 1px solid var(--line); padding: 3px 6px; text-align: left; vertical-align: top; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.sw { display: inline-block; width: 14px; height: 14px; border-radius: 2px; vertical-align: middle; }
.pass { color: #009E73; font-weight: 600; } .fail { color: #D55E00; font-weight: 600; }
dl dt { font-weight: 600; margin-top: 6px; } dl dd { margin: 0 0 0 16px; color: var(--muted); }
.wrap { overflow-x: auto; }
.subtitle { font-size: 14px; color: var(--muted); margin-top: -6px; }
.bars { width: 100%; max-width: 760px; height: auto; } .bars text { fill: var(--fg); font-size: 11px; }
.notes { font-size: 12px; color: var(--muted); }
details summary { cursor: pointer; font-weight: 600; margin: 8px 0; }
table.matrix td, table.matrix th { text-align: center; } table.matrix td:first-child { text-align: left; }
@media print {
  @page { size: A4; margin: 12mm 10mm; }
  body { font-size: 9.5pt; max-width: none; padding: 0; }
  h1 { font-size: 16pt; } h2 { font-size: 12.5pt; break-after: avoid; }
  .wrap { overflow: visible; }
  table { table-layout: fixed; width: 100%; font-size: 8pt; }
  th, td { padding: 2px 4px; overflow-wrap: anywhere; word-break: normal; }
  thead { display: table-header-group; } tr { break-inside: avoid; }
  th:first-child, td:first-child { width: 24%; }
  table.legend th:first-child, table.legend td:first-child { width: 5%; }
  table.legend th:nth-child(2), table.legend td:nth-child(2) { width: 24%; }
  figure, .charts, table.legend, svg { break-inside: avoid; }
  .charts { flex-wrap: nowrap; } figure { flex: 1 1 0; }
  details { display: none; }
  a { color: inherit; text-decoration: none; }
}
"""


def _theads(doc: str) -> str:
    """The first row of every table (its <th> cells) becomes a <thead>: repeated on each printed page.
    Plain string search, no regular expression: linear in the size of the document."""
    out, pos = [], 0
    while (start := doc.find("<table", pos)) != -1 and (end := doc.find("</table>", start)) != -1:
        j = doc.find(">", start) + 1
        if doc.startswith("<caption>", j) and 0 <= (c := doc.find("</caption>", j)) < end:
            j = c + len("</caption>")
        r = doc.find("</tr>", j)
        if doc.startswith("<tr><th", j) and 0 <= r < end and "<td" not in doc[j:r]:
            out += [doc[pos:j], "<thead>", doc[j:r + 5], "</thead><tbody>", doc[r + 5:end], "</tbody></table>"]
        else:
            out.append(doc[pos:end + len("</table>")])
        pos = end + len("</table>")
    out.append(doc[pos:])
    return "".join(out)


def page(manifest: dict, summary: dict, trials: list[dict], oracle: dict | None, lang: str = "en") -> str:
    return _theads(_page(manifest, summary, trials, oracle, lang))


def _page(manifest: dict, summary: dict, trials: list[dict], oracle: dict | None, lang: str = "en") -> str:
    en = lang == "en"
    e = html.escape
    titles = {a: _axis_title(a, lang) for a in AXES}
    axes_series = {m: s["axes"] for m, s in summary.items()}
    pats = sorted({p for s in summary.values() for p in s["by_pattern"]})
    pat_titles = {p: f"{p} {PATTERN.get(p, ('', ''))[0 if en else 1]}" for p in pats}
    pat_series = {m: s["by_pattern"] for m, s in summary.items()}
    charts = (f'<div class=charts><figure>{radar_svg(axes_series, list(AXES), titles)}<figcaption>'
              f'{"Six axes (0–100)" if en else "6 軸（0〜100）"}</figcaption></figure>')
    legends = legend_table(axes_series, list(AXES), titles, lang, "Six axes" if en else "6 軸")
    if len(pats) >= 3:
        charts += (f'<figure>{radar_svg(pat_series, pats, pat_titles)}<figcaption>'
                   f'{"Pass rate by conversation pattern (%)" if en else "会話パターン別の合格率（%）"}</figcaption></figure>')
        legends += legend_table(pat_series, pats, pat_titles, lang,
                                "pass rate by pattern (%)" if en else "パターン別の合格率（%）")
    charts += f"</div><div class=wrap>{legends}</div>"
    langs = manifest["selection"]["langs"]
    if en:
        scope = (f"<p><b>Dialogue language evaluated: {e(', '.join(langs))}.</b> "
                 + ("The conversations in this run were Japanese only; English dialogues are planned for a later run "
                    "(the run directory can be resumed with the English utterances). " if langs == ["ja"] else "")
                 + "This report is provided in English and Japanese (report.en.* / report.ja.*).</p>")
        method = ("<p>Each trial is one conversation through the real Simkivo chat service: the same system "
                  "prompt, tools and approval cards as the dashboard Chat. A scripted user sends a reviewed, "
                  "frozen opening message, answers questions only from the case's hidden facts (a fixed judge "
                  "model maps each question to a fact), approves cards automatically and, in the change "
                  "pattern, rejects the first card with the new condition. The model reports its final values "
                  "with a report_result tool; checks compare them with the runs and with the reference. "
                  "Each trial has its own user, so no model sees another trial's runs.</p>")
    else:
        scope = (f"<p><b>評価した会話の言語：{e('・'.join(langs))}。</b>"
                 + ("今回の会話は日本語のみ。英語の会話は後日の実施を予定（同じ実行ディレクトリを英語の言い回しで再開できる）。" if langs == ["ja"] else "")
                 + "レポートは英語版と日本語版を用意した（report.en.* / report.ja.*）。</p>")
        method = ("<p>1 試行は Simkivo の Chat サービスそのものを通した 1 つの会話（ダッシュボードの Chat と同じ系統プロンプト・"
                  "ツール・承認カード）。ユーザー役は、レビュー済みで凍結した最初の発話を送り、質問にはケースの隠れた事実の表だけから"
                  "答え（質問と事実の対応は固定の判定モデルが決める）、承認カードは自動で承認し、途中変更のパターンでは最初のカードを"
                  "新しい条件とともに却下する。モデルは最終の値を report_result ツールで報告し、判定はそれをランの結果と参照値に照らす。"
                  "試行ごとに別のユーザーなので、他の試行のランは見えない。</p>")
    md_tables = markdown(manifest, summary, trials, oracle, lang)
    rate_rows = "".join(
        f"<tr><td><span class=sw style='background:{PALETTE[j % len(PALETTE)]}'></span> {e(m)}</td>"
        f"<td class=num>{s['trials']}</td><td class=num>{_fmt(s['pass_at_1'], ' %')}</td>"
        f"<td class=num>{_fmt(s['pass_hat_k'], ' %')} (k={s['k']})</td><td class=num>{_fmt(s['pass_any'], ' %')}</td>"
        f"<td class=num>{_fmt(s['critical_rate'], ' %')}</td><td class=num>{s['cost_usd']:.2f}</td>"
        f"<td class=num>{_fmt(s['cost_per_pass_usd'])}</td><td class=num>{s['mean_seconds']}</td></tr>"
        for j, (m, s) in enumerate(summary.items()))
    rates = (f"<div class=wrap><table><tr><th>{t('model', lang)}</th><th>trials</th><th>pass@1</th><th>pass^k</th>"
             f"<th>any pass</th><th>critical errors</th><th>cost (USD)</th><th>cost / pass</th><th>mean time (s)</th></tr>"
             f"{rate_rows}</table></div>")
    ci_rows = "".join(
        f"<tr><td>{e(m)}</td>" + "".join(
            f"<td class=num>{_fmt(s['axes'][a])}" + (f"<br><small>[{s['axes_ci95'][a][0]}–{s['axes_ci95'][a][1]}]</small>"
                                                     if s["axes_ci95"][a] else "") + "</td>" for a in AXES) + "</tr>"
        for m, s in summary.items())
    axes_tbl = (f"<div class=wrap><table><tr><th>{t('model', lang)}</th>"
                + "".join(f"<th>{e(titles[a])}</th>" for a in AXES) + f"</tr>{ci_rows}</table></div>")
    fail_rows = "".join(
        f"<tr><td>{e(m)}</td><td>" + "<br>".join(f"{e(k)} × {v}: <small>{e(_check_text(k, lang))}</small>"
                                                for k, v in s["gate_failures"].items()) + "</td><td>"
        + "<br>".join(f"{e(k)} × {v}: <small>{e(_check_text(k, lang))}</small>" for k, v in s["must_failures"].items())
        + "</td></tr>" for m, s in summary.items())
    fails = (f"<div class=wrap><table><tr><th>{t('model', lang)}</th><th>gate</th><th>must</th></tr>{fail_rows}</table></div>")
    gl = ("<dl>" + "".join(f"<dt>{e(titles[a])} <small>({a})</small></dt><dd>{e(AXIS[a][2 if en else 3])}</dd>" for a in AXES)
          + "".join(f"<dt>{e(v[0])}</dt><dd>{e(v[1 if en else 2])}</dd>" for v in METRIC.values())
          + "".join(f"<dt>level: {k}</dt><dd>{e(v[0 if en else 1])}</dd>" for k, v in LEVEL.items())
          + "".join(f"<dt>check: {k}</dt><dd>{e(v[0 if en else 1])}</dd>" for k, v in CHECK.items()) + "</dl>")
    est_md = md_tables.split(f"## {t('cost', lang)}")[1].split("\n## ")[0] if f"## {t('cost', lang)}" in md_tables else ""
    oracle_md = md_tables.split(f"## {t('oracle', lang)}")[1].split("\n## ")[0] if oracle else ""
    trial_rows = "".join(
        f"<tr><td>{e(tr['model'])}</td><td>{e(tr['label'])}</td>"
        f"<td class={'pass' if tr['score']['passed'] else 'fail'}>{'PASS' if tr['score']['passed'] else 'FAIL'}</td>"
        f"<td>{e(', '.join(tr['score']['gate_failures']) or '–')}</td><td>{e(', '.join(tr['score']['must_failures']) or '–')}</td>"
        f"<td>{e(str(tr['end_reason']))}</td><td class=num>{tr['seconds']}</td></tr>" for tr in trials)

    def mdtable(text: str) -> str:
        rows = [r for r in text.strip().splitlines() if r.startswith("|") and not r.startswith("|---")]
        if not rows:
            return ""
        cells = [[c.strip() for c in r.strip("|").split("|")] for r in rows]
        return ("<div class=wrap><table><tr>" + "".join(f"<th>{e(c)}</th>" for c in cells[0]) + "</tr>"
                + "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in cells[1:]) + "</table></div>")

    speed_html = ""
    if any(s.get("speed") for s in summary.values()):
        colors = {m: PALETTE[j % len(PALETTE)] for j, m in enumerate(summary)}
        sp = {m: s["speed"] for m, s in summary.items() if s.get("speed")}
        tps = bar_svg([(m, v["output_tok_per_s"], colors[m]) for m, v in sp.items()], "tok/s")
        lat = bar_svg([(m, v["latency_p50_s"], colors[m]) for m, v in sp.items()], "s")
        parts = ["LLM", "tools & solver" if en else "ツール・解析", "scripted user" if en else "ユーザー役"]
        stack = stacked_svg([(m, [v["llm_s_per_trial"], v["tool_s_per_trial"], v["user_s_per_trial"]])
                             for m, v in sp.items()], parts)
        head = "".join(f"<th>{e(c[1 if en else 2])}</th>" for c in SPEED_COLS)
        rows = "".join(f"<tr><td><span class=sw style='background:{colors[m]}'></span> {e(m)}</td>"
                       + "".join(f"<td class=num>{_fmt(v.get(c[0]))}</td>" for c in SPEED_COLS) + "</tr>"
                       for m, v in sp.items())
        speed_html = (
            f"<figure><figcaption>{'Effective output speed (output tokens ÷ LLM time)' if en else '実効出力速度（出力トークン ÷ LLM 時間）'}</figcaption>{tps}</figure>"
            f"<figure><figcaption>{'Median latency per LLM call' if en else 'LLM 呼び出し 1 回の待ち時間（中央値）'}</figcaption>{lat}</figure>"
            f"<figure><figcaption>{'Where a trial spends its time (mean seconds per trial)' if en else '1 試行の時間の内訳（平均秒）'}</figcaption>{stack}</figure>"
            f"<div class=wrap><table><tr><th>{t('model', lang)}</th>{head}</tr>{rows}</table></div>"
            "<ul class=notes>" + "".join(f"<li>{e(x)}</li>"
                                         for x in speed_notes(list(summary), manifest["judge"].get("model"), lang))
            + "</ul>")
    models, mrows = matrix(trials)
    matrix_html = ("<div class=wrap><table class=matrix><tr><th>case / pattern / utterance / lang</th>"
                   + "".join(f"<th>{e(short(m))}</th>" for m in models) + "</tr>"
                   + "".join(f"<tr><td>{e(k)}</td>" + "".join(
                       f"<td class={'pass' if c.split('/')[0] == c.split('/')[-1] else 'fail' if c.startswith('0/') else ''}>{e(c)}</td>"
                       for c in v) + "</tr>" for k, v in mrows) + "</table></div>")
    other = "report.ja.html" if en else "report.en.html"
    return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{t('title', lang)}</title><style>{CSS}</style></head><body>
<h1>{t('title', lang)}</h1>
<p class=subtitle>{e(subtitle(manifest, lang))}</p>
<p class=meta>run {e(manifest.get('run', ''))} · {e(manifest.get('started', ''))} – {e(manifest.get('updated', ''))} · cluster {e(manifest['cluster'])}
· Simkivo {e(manifest['simkivo']['version'])} ({e(str(manifest['simkivo'].get('commit')))}) · judge {e(str(manifest['judge'].get('model')))}
· <a href="{other}">{'日本語版' if en else 'English version'}</a></p>
<h2>{t('exec', lang)}</h2><ul>{''.join(f'<li>{e(x)}</li>' for x in exec_summary(manifest, summary, trials, lang))}</ul>
<div class=box>{t('no_total', lang)}</div>
<h2>{t('scope', lang)}</h2>{scope}
<h2>{t('method', lang)}</h2>{method}
<h2>{t('radar', lang)}</h2>{charts}
<h2>{t('rates', lang)}</h2>{rates}
<h2>{t('axes', lang)}</h2>{axes_tbl}
{f"<h2>{t('speed', lang)}</h2>{speed_html}" if speed_html else ""}
<h2>{t('effort', lang)}</h2>{mdtable(effort_table(summary, lang))}<ul class=notes>{''.join(f'<li>{e(x)}</li>' for x in effort_notes(lang))}</ul>
<h2>{t('failures', lang)}</h2>{fails}
<h2>{t('glossary', lang)}</h2>{gl}
{f"<h2>{t('cost', lang)}</h2>{mdtable(est_md)}" if est_md else ""}
{f"<h2>{t('oracle', lang)}</h2>{mdtable(oracle_md)}" if oracle_md else ""}
<h2>{t('matrix', lang)}</h2>{matrix_html}
<details><summary>{t('all_trials', lang)}</summary><div class=wrap><table><tr><th>{t('model', lang)}</th><th>trial</th><th>result</th><th>gate</th><th>must</th><th>end</th><th>s</th></tr>{trial_rows}</table></div></details>
</body></html>
"""


def to_pdf(html_path: Path, pdf_path: Path) -> str | None:
    """Render with Chromium (Playwright) in a thread of its own: the sync API refuses to run
    inside an asyncio loop. Returns an error text instead of raising."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as ex:
        return ex.submit(_to_pdf, html_path, pdf_path).result()


def _to_pdf(html_path: Path, pdf_path: Path) -> str | None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "playwright is not installed (pip install playwright)"
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome")
            except Exception:  # noqa: BLE001 - no Chrome: the bundled Chromium
                browser = p.chromium.launch()
            pg = browser.new_page()
            pg.emulate_media(media="print", color_scheme="light")
            pg.goto(html_path.resolve().as_uri())
            pg.pdf(path=str(pdf_path), format="A4", print_background=True,
                   margin={"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"})
            browser.close()
        return None
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def write_bundle(out: Path, manifest: dict, trials: list[dict], oracle: dict | None, pdf: bool = True) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    summary = summarize(trials)
    (out / "manifest.json").write_text(json.dumps({"format": FORMAT, **manifest}, ensure_ascii=False, indent=2))
    (out / "oracle.json").write_text(json.dumps(oracle or {}, ensure_ascii=False, indent=2))
    with (out / "trials.jsonl").open("w") as f:
        for tr in trials:
            f.write(json.dumps({k: v for k, v in tr.items() if k not in ("transcript", "checks", "judge")},
                               ensure_ascii=False, default=str) + "\n")
    with (out / "checks.jsonl").open("w") as f:
        for tr in trials:
            for c in tr["checks"]:
                f.write(json.dumps({"trial_id": tr["trial_id"], "model": tr["model"], **c}, ensure_ascii=False) + "\n")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    for old in ("report.md", "report.html"):
        (out / old).unlink(missing_ok=True)
    for lang in LANGS:
        (out / f"report.{lang}.md").write_text(markdown(manifest, summary, trials, oracle, lang))
        (out / f"report.{lang}.html").write_text(page(manifest, summary, trials, oracle, lang))
        if pdf:
            err = to_pdf(out / f"report.{lang}.html", out / f"report.{lang}.pdf")
            if err:
                print(f"PDF not written ({lang}): {err}", flush=True)
    return summary
