"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import ScatterChart, { type ScatterGroup, type ScatterPoint } from "@/components/ScatterChart";
import { useJson, useRuns, type Product, type Run } from "@/lib/api";
import { fmt, kpiLabel } from "@/lib/format";
import { betterOf, changePct, isImprovement, isObjective, num, objectiveKeys, pareto, rank } from "@/lib/study";

// Reference palette: the first three categorical slots validate for scatter (all pairs).
const GROUPS: ScatterGroup[] = [
  { name: "Design", color: "var(--series-1)" },
  { name: "Pareto-optimal", color: "var(--series-2)" },
  { name: "Baseline", color: "var(--series-3)" },
];

const isBaseline = (r: Run) => r.params?.stock === true || /baseline/i.test(r.label);

export default function StudyView() {
  const params = useSearchParams();
  const productName = params.get("product") ?? "motorbike_screen";
  const prefix = params.get("prefix") ?? "";  // one submitted batch (submit_study label prefix)
  const products = useJson<Product[]>("/products");
  const product = products.data?.find((p) => p.name === productName);
  if (!product) return <p className="muted">{products.error ? `API unreachable: ${products.error}` : "Loading…"}</p>;
  // remount on a product change so the axis choices start from that product's objectives
  return <Study key={`${productName}|${prefix}`} product={product} prefix={prefix} />;
}

function Study({ product, prefix }: { product: Product; prefix: string }) {
  const router = useRouter();
  const { runs } = useRuns();
  const better = betterOf(product);
  const goals = objectiveKeys(product);
  const kpiKeys = product.kpi_columns.map((c) => c.key);
  const [first, second] = [product.objectives?.[0] ?? goals[0], product.objectives?.[1] ?? goals.find((k) => k !== goals[0])];
  const [xKey, setXKey] = useState(first ?? kpiKeys[0]);
  const [yKey, setYKey] = useState(second ?? first ?? kpiKeys[0]);
  const [rankKey, setRankKey] = useState(first ?? kpiKeys[0]);
  const [selected, setSelected] = useState<string[]>([]);

  const inStudy = (r: Run) => r.product === product.name && (!prefix || r.label.startsWith(prefix));
  const done = useMemo(() => (runs ?? []).filter((r) => inStudy(r) && r.state === "COMPLETED"),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runs, product.name, prefix]);
  const pending = (runs ?? []).filter((r) => inStudy(r) && !["COMPLETED", "FAILED", "CANCELLED", "ERROR"].includes(r.state));
  const numericParams = Object.entries(product.params_schema.properties ?? {})
    .filter(([, s]) => s.type === "number").map(([k]) => k);
  const base = done.find(isBaseline);
  const designs = done.filter((r) => !isBaseline(r));
  // a front needs two objectives; a parameter on X gives a plain scatter
  const front = isObjective(better[xKey]) && isObjective(better[yKey]) && xKey !== yKey
    ? pareto(designs, [[xKey, better[xKey]], [yKey, better[yKey]]]) : [];
  const frontIds = new Set(front.map((r) => r.id));
  const short = (r: Run) => (isBaseline(r) ? "stock" : r.label.match(/D\d+/)?.[0] ?? r.label.slice(0, 8));

  const points: ScatterPoint[] = done.flatMap((r) => {
    const x = num(r.kpis[xKey] ?? r.params[xKey]), y = num(r.kpis[yKey]);
    if (x === null || y === null) return [];
    const group = isBaseline(r) ? "Baseline" : frontIds.has(r.id) ? "Pareto-optimal" : "Design";
    return [{ id: r.id, label: r.label, x, y, group, href: `/runs/${r.id}`,
              short: group === "Design" ? undefined : short(r) }];
  });

  const rankBetter = better[rankKey] ?? "lower";
  const ranked = isObjective(rankBetter) ? rank(done, rankKey, rankBetter) : [];
  const best = ranked.find((r) => !isBaseline(r));
  const delta = (r: Run, k: string) => changePct(r.kpis[k], base?.kpis[k]);
  // parameters that actually vary between designs (constant ones only widen the table)
  const varied = numericParams.filter((k) => new Set(designs.map((r) => r.params[k])).size > 1);
  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length < 8 ? [...s, id] : s));
  const label = (k: string) => (numericParams.includes(k) ? (product.params_schema.properties?.[k]?.title ?? k) : kpiLabel(k));
  const dir = (k: string) => (better[k] === "lower" ? " ↓" : better[k] === "higher" ? " ↑" : "");
  const bestDelta = best ? delta(best, rankKey) : null;
  const bestGood = bestDelta === null ? null : isImprovement(bestDelta, rankBetter);

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Study: {product.title}{prefix && ` · ${prefix}`}</h1>
          <span className="muted">
            {done.length} completed{pending.length ? `, ${pending.length} still running or queued` : ""}
            {base ? ` · baseline: ${base.label}` : " · no baseline run yet"}
          </span>
        </div>
        <div className="row">
          <button className="primary" disabled={selected.length < 2}
                  onClick={() => router.push(`/compare?ids=${selected.join(",")}`)}>
            Compare selected {selected.length ? `(${selected.length})` : ""}
          </button>
        </div>
      </div>

      {best && (
        <div className="tiles">
          <div className="tile"><div className="label">Best design by {kpiLabel(rankKey)} (excluding baseline)</div>
            <div className="value" style={{ fontSize: 18 }}><Link href={`/runs/${best.id}`}>{best.label}</Link></div></div>
          <div className="tile"><div className="label">Its {kpiLabel(rankKey)}{base ? " vs baseline" : ""}</div>
            <div className="value num">{fmt(best.kpis[rankKey])}
              {bestDelta !== null && (
                <span className="unit" style={{ color: bestGood === null ? undefined : bestGood ? "var(--delta-good)" : "var(--delta-bad)" }}>
                  {bestDelta > 0 ? "▲ +" : "▼ "}{Math.abs(bestDelta).toFixed(1)}%
                  {bestGood === null ? "" : bestGood ? " better" : " worse"}
                </span>)}</div></div>
          <div className="tile"><div className="label">Pareto-optimal designs</div>
            <div className="value num">{front.length}<span className="unit">of {designs.length}</span></div></div>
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
                                group: frontIds.has(r.id) ? "Pareto-optimal" : "Design" }];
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
              {varied.map((k) => <th key={k} className="num">{label(k)}</th>)}
              {kpiKeys.map((k) => <th key={k} className="num">{kpiLabel(k)}</th>)}
              <th className="num">{kpiLabel(rankKey)} vs baseline</th>
            </tr>
          </thead>
          <tbody>
            {ranked.map((r, i) => {
              const d = delta(r, rankKey);
              const good = d === null ? null : isImprovement(d, rankBetter);
              return (
                <tr key={r.id}>
                  <td><input type="checkbox" checked={selected.includes(r.id)} onChange={() => toggle(r.id)}
                             aria-label={`Select ${r.label}`} /></td>
                  <td className="num">{i + 1}</td>
                  <td><Link href={`/runs/${r.id}`}>{r.label}</Link>
                    {isBaseline(r) && <span className="muted"> · baseline</span>}
                    {frontIds.has(r.id) && <span className="muted"> · Pareto</span>}</td>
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
          </tbody>
        </table>
      </div>
    </div>
  );
}
