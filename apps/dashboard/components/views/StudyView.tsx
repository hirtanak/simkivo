"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import ScatterChart, { type ScatterGroup, type ScatterPoint } from "@/components/ScatterChart";
import { useJson, useRuns, type Product, type Run } from "@/lib/api";
import { fmt, kpiLabel } from "@/lib/format";

// Reference palette: the first three categorical slots validate for scatter (all pairs).
const GROUPS: ScatterGroup[] = [
  { name: "Design", color: "var(--series-1)" },
  { name: "Pareto-optimal", color: "var(--series-2)" },
  { name: "Baseline", color: "var(--series-3)" },
];

const isBaseline = (r: Run) => r.params?.stock === true || /baseline/i.test(r.label);
const num = (v: unknown) => (typeof v === "number" && isFinite(v) ? v : null);

/** Non-dominated runs when both objectives are minimised, sorted by the first objective. */
function pareto(runs: Run[], a: string, b: string): Run[] {
  const pts = runs.filter((r) => num(r.kpis[a]) !== null && num(r.kpis[b]) !== null);
  return pts.filter((r) => !pts.some((o) => o !== r
      && (o.kpis[a] as number) <= (r.kpis[a] as number) && (o.kpis[b] as number) <= (r.kpis[b] as number)
      && ((o.kpis[a] as number) < (r.kpis[a] as number) || (o.kpis[b] as number) < (r.kpis[b] as number))))
    .sort((x, y) => (x.kpis[a] as number) - (y.kpis[a] as number));
}

export default function StudyView() {
  const params = useSearchParams();
  const router = useRouter();
  const productName = params.get("product") ?? "motorbike_screen";
  const prefix = params.get("prefix") ?? "";  // one submitted batch (submit_study label prefix)
  const { runs } = useRuns();
  const products = useJson<Product[]>("/products");
  const product = products.data?.find((p) => p.name === productName);
  const kpiKeys = product?.kpi_columns.map((c) => c.key).filter((k) => k !== "cells") ?? [];
  const [xKey, setXKey] = useState("Cd");
  const [yKey, setYKey] = useState("Cd_helmet");
  const [selected, setSelected] = useState<string[]>([]);

  const inStudy = (r: Run) => r.product === productName && (!prefix || r.label.startsWith(prefix));
  const done = useMemo(() => (runs ?? []).filter((r) => inStudy(r) && r.state === "COMPLETED"),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runs, productName, prefix]);
  const pending = (runs ?? []).filter((r) => inStudy(r) && !["COMPLETED", "FAILED", "CANCELLED", "ERROR"].includes(r.state));
  const numericParams = Object.entries(product?.params_schema.properties ?? {})
    .filter(([, s]) => s.type === "number").map(([k]) => k);
  const base = done.find(isBaseline);
  const designs = done.filter((r) => !isBaseline(r));
  const front = pareto(designs, xKey, yKey);
  const frontIds = new Set(front.map((r) => r.id));
  const short = (r: Run) => (isBaseline(r) ? "stock" : r.label.match(/D\d+/)?.[0] ?? r.label.slice(0, 8));

  const points: ScatterPoint[] = done.flatMap((r) => {
    const x = num(r.kpis[xKey]), y = num(r.kpis[yKey]);
    if (x === null || y === null) return [];
    const group = isBaseline(r) ? "Baseline" : frontIds.has(r.id) ? "Pareto-optimal" : "Design";
    return [{ id: r.id, label: r.label, x, y, group, href: `/runs/${r.id}`,
              short: group === "Design" ? undefined : short(r) }];
  });

  const ranked = [...done].filter((r) => num(r.kpis.Cd) !== null)
    .sort((a, b) => (a.kpis.Cd as number) - (b.kpis.Cd as number));
  const best = ranked.find((r) => !isBaseline(r));
  const delta = (r: Run, k: string) => {
    const v = num(r.kpis[k]), b = base ? num(base.kpis[k]) : null;
    return v !== null && b ? ((v - b) / Math.abs(b)) * 100 : null;
  };
  // parameters that actually vary between designs (constant ones only widen the table)
  const varied = numericParams.filter((k) => new Set(designs.map((r) => r.params[k])).size > 1);
  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length < 8 ? [...s, id] : s));
  const label = (k: string) => (numericParams.includes(k) ? (product?.params_schema.properties?.[k]?.title ?? k) : kpiLabel(k));

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Study: {product?.title ?? productName}{prefix && ` · ${prefix}`}</h1>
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

      {best && base && (
        <div className="tiles">
          <div className="tile"><div className="label">Lowest drag design (excluding baseline)</div>
            <div className="value" style={{ fontSize: 18 }}><Link href={`/runs/${best.id}`}>{best.label}</Link></div></div>
          <div className="tile"><div className="label">Its Cd vs baseline</div>
            <div className="value num">{fmt(best.kpis.Cd)}
              {delta(best, "Cd") !== null && (
                <span className="unit" style={{ color: delta(best, "Cd")! < 0 ? "var(--delta-good)" : "var(--delta-bad)" }}>
                  {delta(best, "Cd")! > 0 ? "▲ +" : "▼ "}{Math.abs(delta(best, "Cd")!).toFixed(1)}%
                  {delta(best, "Cd")! > 0 ? " worse" : " better"}
                </span>)}</div></div>
          <div className="tile"><div className="label">Pareto-optimal designs</div>
            <div className="value num">{front.length}<span className="unit">of {designs.length}</span></div></div>
        </div>
      )}

      <div className="card">
        <div className="row" style={{ gap: 16, marginBottom: 8 }}>
          <label className="row secondary" style={{ gap: 6 }}>X
            <select value={xKey} onChange={(e) => setXKey(e.target.value)}>
              {[...kpiKeys, ...numericParams].map((k) => <option key={k} value={k}>{label(k)}</option>)}
            </select>
          </label>
          <label className="row secondary" style={{ gap: 6 }}>Y
            <select value={yKey} onChange={(e) => setYKey(e.target.value)}>
              {kpiKeys.map((k) => <option key={k} value={k}>{label(k)}</option>)}
            </select>
          </label>
          <span className="muted" style={{ fontSize: 12 }}>
            Pareto front: designs no other design beats on both axes (lower is better).
          </span>
        </div>
        <ScatterChart title={`${label(yKey)} vs ${label(xKey)}`} xLabel={label(xKey)} yLabel={label(yKey)}
                      points={points} groups={GROUPS}
                      frontier={kpiKeys.includes(xKey) ? front.map((r) => r.id) : undefined} />
      </div>

      {numericParams.length > 0 && (
        <div className="grid-3">
          {varied.map((k) => (
            <div key={k} className="card">
              <ScatterChart compact height={200} title={`Cd vs ${label(k)}`} xLabel={label(k)} yLabel="Cd"
                            groups={GROUPS} points={designs.flatMap((r) => {
                              const x = num(r.params[k]), y = num(r.kpis.Cd);
                              return x === null || y === null ? [] : [{
                                id: r.id, label: r.label, x, y, href: `/runs/${r.id}`,
                                group: frontIds.has(r.id) ? "Pareto-optimal" : "Design" }];
                            })} />
            </div>
          ))}
        </div>
      )}

      <div className="card table-wrap">
        <h2>Ranking by drag</h2>
        <table className="data">
          <thead>
            <tr>
              <th />
              <th className="num">#</th><th>Run</th>
              {varied.map((k) => <th key={k} className="num">{label(k)}</th>)}
              {kpiKeys.map((k) => <th key={k} className="num">{kpiLabel(k)}</th>)}
              <th className="num">Cd vs baseline</th>
            </tr>
          </thead>
          <tbody>
            {ranked.map((r, i) => {
              const d = delta(r, "Cd");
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
                  <td className="num" style={{ color: d === null || isBaseline(r) ? undefined
                    : d < 0 ? "var(--delta-good)" : "var(--delta-bad)" }}>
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
