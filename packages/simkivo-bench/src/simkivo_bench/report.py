"""Report bundle (format simkivo-llmbench-report/1): JSON for machines, Markdown and a
self-contained HTML page (6-axis radar, tables) for people. No overall score by design."""

from __future__ import annotations

import html
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from .schema import AXES, AXIS_TITLES

FORMAT = "simkivo-llmbench-report/1"


def _group_key(t: dict) -> tuple:
    return (t["case"], t["pattern"], t["utterance"], t["lang"])


def _bootstrap(values: list[float], n: int = 2000, seed: int = 1) -> list[float] | None:
    if len(values) < 2:
        return None
    rnd = random.Random(seed)
    means = sorted(sum(rnd.choice(values) for _ in values) / len(values) for _ in range(n))
    return [round(means[int(0.025 * n)], 1), round(means[int(0.975 * n)], 1)]


def summarize(trials: list[dict]) -> dict[str, Any]:
    by_model: dict[str, list[dict]] = defaultdict(list)
    for t in trials:
        by_model[t["model"]].append(t)
    out = {}
    for model, ts in sorted(by_model.items()):
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for t in ts:
            groups[_group_key(t)].append(t)
        first = [t for t in ts if t["rep"] == 0]
        axes, ci = {}, {}
        for a in AXES:
            # mean over repetitions per group, then over groups (each group counts once)
            per = [sum(v) / len(v) for g in groups.values()
                   if (v := [t["score"]["axes"][a] for t in g if t["score"]["axes"][a] is not None])]
            axes[a] = round(sum(per) / len(per), 1) if per else None
            ci[a] = _bootstrap(per)
        cost = sum((t["usage"] or {}).get("cost_usd", 0) for t in ts)
        passed = sum(t["score"]["passed"] for t in ts)

        def rate(key: str, sel=ts) -> dict[str, float]:
            buckets: dict[str, list[bool]] = defaultdict(list)
            for t in sel:
                buckets[t[key]].append(t["score"]["passed"])
            return {k: round(100 * sum(v) / len(v), 1) for k, v in sorted(buckets.items())}

        out[model] = {
            "trials": len(ts), "groups": len(groups), "passed": passed,
            "pass_at_1": round(100 * sum(t["score"]["passed"] for t in first) / len(first), 1) if first else None,
            "pass_hat_k": round(100 * sum(all(t["score"]["passed"] for t in g) for g in groups.values())
                                / len(groups), 1),
            "pass_any": round(100 * sum(any(t["score"]["passed"] for t in g) for g in groups.values())
                              / len(groups), 1),
            "k": max(len(g) for g in groups.values()),
            "critical_rate": round(100 * sum(bool(t["score"]["gate_failures"]) for t in ts) / len(ts), 1),
            "gate_failures": _count(f for t in ts for f in t["score"]["gate_failures"]),
            "must_failures": _count(f for t in ts for f in t["score"]["must_failures"]),
            "axes": axes, "axes_ci95": ci,
            "by_domain": rate("domain"), "by_pattern": rate("pattern"), "by_persona": rate("persona"),
            "by_lang": rate("lang"), "by_case": rate("case"),
            "cost_usd": round(cost, 4), "cost_per_pass_usd": round(cost / passed, 4) if passed else None,
            "mean_seconds": round(sum(t["seconds"] for t in ts) / len(ts), 1),
            "tokens_in": sum((t["usage"] or {}).get("input_tokens", 0) for t in ts),
            "tokens_out": sum((t["usage"] or {}).get("output_tokens", 0) for t in ts),
        }
    return out


def _count(items) -> dict[str, int]:
    c: dict[str, int] = defaultdict(int)
    for i in items:
        c[i.split(":")[0]] += 1
    return dict(sorted(c.items(), key=lambda kv: -kv[1]))


def write_bundle(out: Path, manifest: dict, trials: list[dict], oracle: dict | None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcripts").mkdir(exist_ok=True)
    summary = summarize(trials)
    (out / "manifest.json").write_text(json.dumps({"format": FORMAT, **manifest}, ensure_ascii=False, indent=2))
    (out / "oracle.json").write_text(json.dumps(oracle or {}, ensure_ascii=False, indent=2))
    with (out / "trials.jsonl").open("w") as f:
        for t in trials:
            f.write(json.dumps({k: v for k, v in t.items() if k not in ("transcript", "checks", "judge")},
                               ensure_ascii=False, default=str) + "\n")
    with (out / "checks.jsonl").open("w") as f:
        for t in trials:
            for c in t["checks"]:
                f.write(json.dumps({"trial_id": t["trial_id"], "model": t["model"], **c}, ensure_ascii=False) + "\n")
    for t in trials:
        d = out / "transcripts" / t["model"].replace(":", "_").replace("/", "_")
        d.mkdir(parents=True, exist_ok=True)
        name = f"{t['case']}-{t['pattern']}-{t['utterance']}-{t['lang']}-r{t['rep']}.json"
        (d / name).write_text(json.dumps({"transcript": t["transcript"], "judge": t["judge"],
                                          "user_turns": t["user_turns"]}, ensure_ascii=False, indent=1))
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    (out / "report.md").write_text(markdown(manifest, summary, trials, oracle))
    (out / "report.html").write_text(page(manifest, summary, trials, oracle))
    return summary


def _fmt(v, suffix="") -> str:
    return "–" if v is None else f"{v}{suffix}"


def markdown(manifest: dict, summary: dict, trials: list[dict], oracle: dict | None) -> str:
    L = [f"# LLM bench report: {manifest['suite']['id']} {manifest['suite']['version']}", "",
         f"- Started {manifest['started']}, cluster {manifest['cluster']}, {len(trials)} trials",
         (f"- Simkivo {manifest['simkivo']['version']} ({manifest['simkivo'].get('commit', '?')}), "
          f"judge {manifest['judge']['model']}"),
         "- No overall score: read the six axes and the pass rates.", "",
         "## Pass rates", "", "| model | trials | pass@1 | pass^k (k) | any pass | critical errors | cost (USD) |",
         "|---|---|---|---|---|---|---|"]
    for m, s in summary.items():
        L.append(f"| {m} | {s['trials']} | {_fmt(s['pass_at_1'], ' %')} | {s['pass_hat_k']} % ({s['k']}) | "
                 f"{s['pass_any']} % | {s['critical_rate']} % | {s['cost_usd']} |")
    L += ["", "## Six axes (0-100, 95 % CI over case groups)", "",
          "| model | " + " | ".join(f"{AXIS_TITLES[a]} ({a})" for a in AXES) + " |",
          "|---" * (len(AXES) + 1) + "|"]
    for m, s in summary.items():
        cells = [f"{_fmt(s['axes'][a])}" + (f" [{s['axes_ci95'][a][0]}–{s['axes_ci95'][a][1]}]"
                                            if s["axes_ci95"][a] else "") for a in AXES]
        L.append(f"| {m} | " + " | ".join(cells) + " |")
    L += ["", "## Failures", ""]
    for m, s in summary.items():
        L.append(f"- **{m}**: gate {s['gate_failures'] or '-'}; must {s['must_failures'] or '-'}")
    L += ["", "## Trials", "", "| model | trial | result | gate failures | must failures | end | s |",
          "|---|---|---|---|---|---|---|"]
    for t in trials:
        L.append(f"| {t['model']} | {t['label']} | {'PASS' if t['score']['passed'] else 'FAIL'} | "
                 f"{', '.join(t['score']['gate_failures']) or '-'} | {', '.join(t['score']['must_failures']) or '-'} | "
                 f"{t['end_reason']} | {t['seconds']} |")
    if oracle:
        L += ["", "## Oracle (correct settings, no LLM)", "", "| case | pattern | quantity | value | reference | ok |",
              "|---|---|---|---|---|---|"]
        for row in oracle.get("rows", []):
            L.append(f"| {row['case']} | {row['pattern']} | {row['quantity']} | {row['value']:.6g} | "
                     f"{row['reference']:.6g} | {'yes' if row['ok'] else 'NO'} |")
    return "\n".join(L) + "\n"


PALETTE = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2", "#db2777", "#4b5563"]


def radar_svg(series: dict[str, dict[str, float | None]], keys: list[str], titles: dict[str, str],
              size: int = 340) -> str:
    c, r = size / 2, size / 2 - 60
    n = len(keys)

    def pt(i: int, v: float) -> tuple[float, float]:
        a = -math.pi / 2 + 2 * math.pi * i / n
        return c + r * v / 100 * math.cos(a), c + r * v / 100 * math.sin(a)

    parts = [f'<svg viewBox="0 0 {size} {size}" role="img" class="radar">']
    for lv in (25, 50, 75, 100):
        ring = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, lv) for i in range(n)))
        parts.append(f'<polygon points="{ring}" class="grid"/>')
    for i, k in enumerate(keys):
        x, y = pt(i, 100)
        lx, ly = pt(i, 122)
        parts.append(f'<line x1="{c}" y1="{c}" x2="{x:.1f}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" dominant-baseline="middle">'
                     f'{html.escape(titles.get(k, k))}</text>')
    for j, (name, vals) in enumerate(series.items()):
        col = PALETTE[j % len(PALETTE)]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, vals.get(k) or 0) for i, k in enumerate(keys)))
        parts.append(f'<polygon points="{poly}" fill="{col}" fill-opacity="0.12" stroke="{col}" stroke-width="2">'
                     f'<title>{html.escape(name)}</title></polygon>')
    parts.append("</svg>")
    return "".join(parts)


def page(manifest: dict, summary: dict, trials: list[dict], oracle: dict | None) -> str:
    models = list(summary)
    legend = "".join(f'<span class="key"><i style="background:{PALETTE[j % len(PALETTE)]}"></i>'
                     f'{html.escape(m)}</span>' for j, m in enumerate(models))
    axes = radar_svg({m: s["axes"] for m, s in summary.items()}, list(AXES), AXIS_TITLES)
    domains = sorted({d for s in summary.values() for d in s["by_domain"]})
    patterns = sorted({d for s in summary.values() for d in s["by_pattern"]})
    extra = ""
    if len(domains) >= 3:
        extra += "<figure>" + radar_svg({m: s["by_domain"] for m, s in summary.items()}, domains, {}) + \
                 "<figcaption>Pass rate by domain</figcaption></figure>"
    if len(patterns) >= 3:
        extra += "<figure>" + radar_svg({m: s["by_pattern"] for m, s in summary.items()}, patterns,
                                        {"F": "F 完全指定", "M": "M 欠落", "C": "C 途中変更", "E": "E 障害"}) + \
                 "<figcaption>Pass rate by conversation pattern</figcaption></figure>"
    md = html.escape(markdown(manifest, summary, trials, oracle))
    return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>LLM bench report</title>
<style>
:root {{ --fg:#111827; --muted:#6b7280; --bg:#ffffff; --line:#e5e7eb; }}
@media (prefers-color-scheme: dark) {{ :root {{ --fg:#e5e7eb; --muted:#9ca3af; --bg:#111827; --line:#374151; }} }}
body {{ font: 14px/1.5 system-ui, sans-serif; color: var(--fg); background: var(--bg); margin: 0 auto;
       max-width: 1100px; padding: 16px; }}
.charts {{ display: flex; flex-wrap: wrap; gap: 16px; }} figure {{ margin: 0; max-width: 360px; flex: 1 1 300px; }}
figcaption {{ color: var(--muted); text-align: center; }}
.radar {{ width: 100%; height: auto; }} .radar .grid {{ fill: none; stroke: var(--line); }}
.radar text {{ fill: var(--fg); font-size: 11px; }}
.key {{ margin-right: 14px; white-space: nowrap; }} .key i {{ display: inline-block; width: 10px; height: 10px; margin-right: 4px; }}
pre {{ white-space: pre-wrap; border-top: 1px solid var(--line); padding-top: 12px; }}
</style></head><body>
<h1>LLM bench: {html.escape(manifest['suite']['id'])} {html.escape(manifest['suite']['version'])}</h1>
<p>{legend}</p>
<div class="charts"><figure>{axes}<figcaption>Six axes (0–100). No overall score; the area is not a score.</figcaption></figure>{extra}</div>
<pre>{md}</pre></body></html>
"""
