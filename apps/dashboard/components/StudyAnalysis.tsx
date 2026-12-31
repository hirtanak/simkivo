"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import ScatterChart, { type ScatterGroup, type ScatterPoint } from "@/components/ScatterChart";
import { TERMINAL, type Condition, type Constraint, type Product, type Run } from "@/lib/api";
import { fmt, kpiLabel } from "@/lib/format";
import { betterOf, changePct, comparable, constraintText, feasible, isImprovement, isObjective, num, objectiveKeys, pareto, rank, violations } from "@/lib/study";

// Reference palette: the first three categorical slots validate for scatter (all pairs).
const GROUPS: ScatterGroup[] = [
  { name: "Design", color: "var(--series-1)" },
  { name: "Pareto-optimal", color: "var(--series-2)" },
  { name: "Baseline", color: "var(--series-3)" },
  { name: "Breaks a constraint", color: "var(--text-muted)", r: 4 },
];

/** Scatter / Pareto, sensitivity and ranking for a set of runs of one product.
 *  `objectives` (most important first) set the initial axes and ranking; with `constraints`
 *  only the designs that meet them can be best or Pareto-optimal. */
export default function StudyAnalysis({ product, runs, baselineId, objectives, constraints = [], conditions = [], cautions, trialLabel }: {
  product: Product;
  runs: Run[];
  baselineId: string | null;
  objectives: string[];
  constraints?: Constraint[];
  /** runs computed under different conditions: only those of one are compared at a time */
  conditions?: Condition[];
  /** run id -> what not to conclude from its values; without it, the runs' own warnings */
  cautions?: Record<string, string[]>;
  /** short trial name per run (e.g. "T2"), shown in the ranking */
  trialLabel?: (r: Run) => string | undefined;
}) {
  const router = useRouter();
  const better = betterOf(product);
  const goals = objectiveKeys(product);
  const kpiKeys = product.kpi_columns.map((c) => c.key);
  const objs = objectives.filter((k) => goals.includes(k));
  const first = objs[0] ?? goals[0] ?? kpiKeys[0];
  const second = objs[1] ?? goals.find((k) => k !== first) ?? first;
  const [xKey, setXKey] = useState(first);
  const [yKey, setYKey] = useState(second);
  const [rankKey, setRankKey] = useState(first);
  const [condition, setCondition] = useState("");
  const [selected, setSelected] = useState<string[]>([]);

  const isBaseline = (r: Run) => (baselineId ? r.id === baselineId
    : r.params?.stock === true || /\bbaseline\b/i.test(r.label));
  const completed = runs.filter((r) => r.state === "COMPLETED");
  const valid = completed.filter((r) => comparable(r, product));
  const unranked = completed.length - valid.length;
  // as in the API: the condition most designs in view were computed under, unless one is chosen
  const inView = conditions.map((c) => {
    const ids = new Set(c.run_ids);
    return { id: c.id, label: c.label, ids, n: valid.filter((r) => ids.has(r.id) && !isBaseline(r)).length };
  }).filter((c) => c.n > 0).sort((a, b) => b.n - a.n);
  const group = inView.find((c) => c.id === condition) ?? inView[0] ?? null;
  const done = valid.filter((r) => !group || group.ids.has(r.id));
  const pending = runs.filter((r) => !TERMINAL.includes(r.state));
  const failed = runs.filter((r) => TERMINAL.includes(r.state) && r.state !== "COMPLETED");
  const numericParams = Object.entries(product.params_schema.properties ?? {})
    .filter(([, s]) => s.type === "number").map(([k]) => k);
  const anyBase = completed.find(isBaseline);
  // a baseline computed under other conditions is no reference for these designs
  const baseValid = !!anyBase && comparable(anyBase, product);
  const base = anyBase && baseValid && (!group || group.ids.has(anyBase.id)) ? anyBase : undefined;
  const labelOf = (r: Run) => { const l = conditions.find((c) => c.run_ids.includes(r.id))?.label; return l ? ` (${l})` : ""; };
  const designs = done.filter((r) => !isBaseline(r));
  const ok = (r: Run) => feasible(r.kpis, constraints);
  const candidates = designs.filter(ok);
  // a front needs two objectives; a parameter on X gives a plain scatter
  const front = isObjective(better[xKey]) && isObjective(better[yKey]) && xKey !== yKey
    ? pareto(candidates, [[xKey, better[xKey]], [yKey, better[yKey]]]) : [];
  const frontIds = new Set(front.map((r) => r.id));
  // with several trials on one chart, "D04" alone is ambiguous: prefix the trial ("T2 D04")
  const short = (r: Run) => {
    if (isBaseline(r)) return "base";
    const d = r.label.match(/D\d+/)?.[0] ?? r.label.slice(0, 8);
    const t = trialLabel?.(r);
    return t ? `${t} ${d}` : d;
  };

  const points: ScatterPoint[] = done.flatMap((r) => {
    const x = num(r.kpis[xKey] ?? r.params[xKey]), y = num(r.kpis[yKey]);
    if (x === null || y === null) return [];
    const group = isBaseline(r) ? "Baseline" : frontIds.has(r.id) ? "Pareto-optimal"
      : constraints.length && !ok(r) ? "Breaks a constraint" : "Design";
    return [{ id: r.id, label: r.label, x, y, group, href: `/runs/${r.id}`,
              short: group === "Design" ? undefined : short(r) }];
  });

  const rankBetter = better[rankKey] ?? "lower";
  const sortedRuns = isObjective(rankBetter) ? rank(done, rankKey, rankBetter) : [];
  // designs that meet the constraints first, as in the API's rank_runs
  const ranked = constraints.length
    ? [...sortedRuns.filter(ok), ...sortedRuns.filter((r) => !ok(r))] : sortedRuns;
  const best = ranked.find((r) => !isBaseline(r) && ok(r));
  const delta = (r: Run, k: string) => changePct(r.kpis[k], base?.kpis[k]);
  // parameters that actually vary between designs (constant ones only widen the table)
  const varied = numericParams.filter((k) => new Set(designs.map((r) => r.params[k])).size > 1);
  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length < 8 ? [...s, id] : s));
  const label = (k: string) => (numericParams.includes(k) ? (product.params_schema.properties?.[k]?.title ?? k) : kpiLabel(k));
  const dir = (k: string) => (better[k] === "lower" ? " ↓" : better[k] === "higher" ? " ↑" : "");
  const cautionsOf = (r: Run) => cautions ? cautions[r.id] ?? [] : (r.kpis?._warnings ?? []) as unknown as string[];
  const bestDelta = best ? delta(best, rankKey) : null;
  const bestGood = bestDelta === null ? null : isImprovement(bestDelta, rankBetter);

  return (
    <div className="stack">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <span className="muted">
          {completed.length} completed{pending.length ? `, ${pending.length} running or queued` : ""}
          {failed.length ? `, ${failed.length} failed` : ""}
          {unranked > 0 && ` · ${unranked} not ranked (needs ${product.valid_when.map(constraintText).join(", ")})`}
          {constraints.length > 0 && ` · ${candidates.length} of ${designs.length} designs meet ${constraints.map(constraintText).join(", ")}`}
          {base ? ` · baseline: ${base.label}` : anyBase && !baseValid ? ` · the baseline ${anyBase.label} cannot be compared with (needs ${product.valid_when.map(constraintText).join(", ")})`
            : anyBase ? ` · the baseline ${anyBase.label} was computed under other conditions${labelOf(anyBase)}: not compared` : " · no completed baseline"}
        </span>
        <button className="primary" disabled={selected.length < 2}
                onClick={() => router.push(`/compare?ids=${selected.join(",")}`)}>
          Compare selected {selected.length ? `(${selected.length})` : ""}
        </button>
      </div>

      {group && inView.length > 1 && (
        <label className="row secondary" style={{ gap: 6 }}>Computed with
          <select value={group.id} onChange={(e) => setCondition(e.target.value)} aria-label="Conditions">
            {inView.map((c) => <option key={c.id} value={c.id}>{c.label} ({c.n})</option>)}
          </select>
          <span className="muted" style={{ fontSize: 12 }}>Runs under other conditions are not compared with these.</span>
        </label>
      )}

      {product.screening && <span className="secondary" style={{ fontSize: 13 }}>⚠ {product.screening}</span>}

      {best && (
        <div className="tiles">
          <div className="tile"><div className="label">Best design by {kpiLabel(rankKey)} (excluding baseline)</div>
            <div className="value" style={{ fontSize: 18 }}><Link href={`/runs/${best.id}`}>{best.label}</Link></div>
            {cautionsOf(best).map((c) => <div key={c} className="error" style={{ fontSize: 12 }}>⚠ {c}</div>)}</div>
          <div className="tile"><div className="label">Its {kpiLabel(rankKey)}{base ? " vs baseline" : ""}</div>
            <div className="value num">{fmt(best.kpis[rankKey])}
              {bestDelta !== null && (
                <span className="unit" style={{ color: bestGood === null ? undefined : bestGood ? "var(--delta-good)" : "var(--delta-bad)" }}>
                  {bestDelta > 0 ? "▲ +" : "▼ "}{Math.abs(bestDelta).toFixed(1)}%
                  {bestGood === null ? "" : bestGood ? " better" : " worse"}
                </span>)}</div></div>
          <div className="tile"><div className="label">Pareto-optimal designs</div>
            <div className="value num">{front.length}<span className="unit">of {candidates.length}</span></div></div>
        </div>
      )}

      <div className="card">
        <div className="row" style={{ gap: 16, marginBottom: 8 }}>
          <label className="row secondary" style={{ gap: 6 }}>X
            <select value={xKey} onChange={(e) => setXKey(e.target.value)}>
              {[...kpiKeys, ...numericParams].map((k) => <option key={k} value={k}>{label(k)}{dir(k)}</option>)}
            </select>
          </label>
          <label className="row secondary" style={{ gap: 6 }}>Y
            <select value={yKey} onChange={(e) => setYKey(e.target.value)}>
              {kpiKeys.map((k) => <option key={k} value={k}>{label(k)}{dir(k)}</option>)}
            </select>
          </label>
          <span className="muted" style={{ fontSize: 12 }}>
            {front.length > 0
              ? "Pareto front: designs no other design beats on both axes (↓ lower / ↑ higher is better)."
              : "Pick two objectives (↓ or ↑) for X and Y to see the Pareto front."}
          </span>
        </div>
        <ScatterChart title={`${label(yKey)} vs ${label(xKey)}`} xLabel={label(xKey)} yLabel={label(yKey)}
                      points={points} groups={GROUPS}
                      frontier={front.length ? front.map((r) => r.id) : undefined} />
      </div>

      {varied.length > 0 && isObjective(rankBetter) && (
        <div className="grid-3">
          {varied.map((k) => (
            <div key={k} className="card">
              <ScatterChart compact height={200} title={`${kpiLabel(rankKey)} vs ${label(k)}`} xLabel={label(k)}
                            yLabel={kpiLabel(rankKey)} groups={GROUPS} points={designs.flatMap((r) => {
                              const x = num(r.params[k]), y = num(r.kpis[rankKey]);
                              return x === null || y === null ? [] : [{
                                id: r.id, label: r.label, x, y, href: `/runs/${r.id}`,
                                group: frontIds.has(r.id) ? "Pareto-optimal"
                                  : constraints.length && !ok(r) ? "Breaks a constraint" : "Design" }];
                            })} />
            </div>
          ))}
        </div>
      )}

      <div className="card table-wrap">
        <div className="row" style={{ gap: 12 }}>
          <h2>Ranking by</h2>
          <select value={rankKey} onChange={(e) => setRankKey(e.target.value)} aria-label="Rank by">
            {goals.map((k) => <option key={k} value={k}>{kpiLabel(k)}{dir(k)}</option>)}
          </select>
        </div>
        <table className="data">
          <thead>
            <tr>
              <th />
              <th className="num">#</th><th>Run</th>
              {trialLabel && <th>Trial</th>}
              {varied.map((k) => <th key={k} className="num">{label(k)}</th>)}
              {kpiKeys.map((k) => <th key={k} className="num">{kpiLabel(k)}</th>)}
              <th className="num">{kpiLabel(rankKey)} vs baseline</th>
            </tr>
          </thead>
          <tbody>
            {ranked.map((r, i) => {
              const d = delta(r, rankKey);
              const good = d === null ? null : isImprovement(d, rankBetter);
              const broken = constraints.length ? violations(r.kpis, constraints) : [];
              return (
                <tr key={r.id} style={broken?.length === 0 ? undefined : { opacity: 0.55 }}>
                  <td><input type="checkbox" checked={selected.includes(r.id)} onChange={() => toggle(r.id)}
                             aria-label={`Select ${r.label}`} /></td>
                  <td className="num">{i + 1}</td>
                  <td><Link href={`/runs/${r.id}`}>{r.label}</Link>
                    {isBaseline(r) && <span className="muted"> · baseline</span>}
                    {frontIds.has(r.id) && <span className="muted"> · Pareto</span>}
                    {cautionsOf(r).length > 0 && <span className="error" style={{ fontSize: 12 }} title={cautionsOf(r).join("\n")}
                      aria-label={cautionsOf(r).join(" ")}> · ⚠ not decided</span>}
                    {broken === null && <span className="muted"> · constraint KPI missing</span>}
                    {broken && broken.length > 0 && <span className="error" style={{ fontSize: 12 }}>
                      {" · breaks "}{broken.map((v) => `${constraintText(v)} (${fmt(v.actual)})`).join(", ")}</span>}</td>
                  {trialLabel && <td className="secondary">{trialLabel(r) ?? "–"}</td>}
                  {varied.map((k) => (
                    <td key={k} className="num">{isBaseline(r) ? "–" : fmt(r.params[k])}</td>))}
                  {kpiKeys.map((k) => <td key={k} className="num">{fmt(r.kpis[k])}</td>)}
                  <td className="num" style={{ color: good === null || isBaseline(r) ? undefined
                    : good ? "var(--delta-good)" : "var(--delta-bad)" }}>
                    {d === null || isBaseline(r) ? "–" : `${d > 0 ? "▲" : "▼"} ${Math.abs(d).toFixed(1)}%`}
                  </td>
                </tr>
              );
            })}
            {ranked.length === 0 && (
              <tr><td colSpan={99} className="muted">No completed runs yet.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
