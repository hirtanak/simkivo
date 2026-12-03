"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import StatusBadge from "@/components/StatusBadge";
import { progressOf, useJson, useRuns, type KpiColumn, type Product } from "@/lib/api";
import { ago, duration, fmt, kpiLabel } from "@/lib/format";
import { isObjective } from "@/lib/study";

/** Up to three KPI columns: the product's objectives first, then its other optimisable KPIs. */
function primaryColumns(p: Product | undefined): KpiColumn[] {
  if (!p) return [];
  const goals = p.kpi_columns.filter((c) => isObjective(c.better));
  const objectives = p.objectives ?? [];
  const first = objectives.flatMap((k) => goals.filter((c) => c.key === k));
  return [...first, ...goals.filter((c) => !objectives.includes(c.key))].slice(0, 3);
}

export default function RunsView() {
  const { runs, error } = useRuns();
  const catalog = useJson<Product[]>("/products");
  const [product, setProduct] = useState<string>("all");
  const [selected, setSelected] = useState<string[]>([]);
  const router = useRouter();

  const products = Array.from(new Set((runs ?? []).map((r) => r.product)));
  const shown = (runs ?? []).filter((r) => product === "all" || r.product === product);
  const kpiCols = product === "all" ? [] : primaryColumns(catalog.data?.find((p) => p.name === product));
  const selProducts = new Set((runs ?? []).filter((r) => selected.includes(r.id)).map((r) => r.product));

  const toggle = (id: string) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length < 8 ? [...s, id] : s));

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Runs</h1>
          <span className="muted">{runs ? `${runs.length} runs` : "Loading…"}</span>
        </div>
        <div className="row">
          <button className="primary" disabled={selected.length < 2 || selProducts.size !== 1}
                  title={selProducts.size > 1 ? "Select runs of one product" : "Select 2–8 runs"}
                  onClick={() => router.push(`/compare?ids=${selected.join(",")}`)}>
            Compare {selected.length > 0 ? `(${selected.length})` : ""}
          </button>
          <Link className="btn" href="/runs/new">New run</Link>
        </div>
      </div>
      {error && <p className="error">API unreachable: {error}</p>}

      <div className="row" style={{ marginBottom: 12 }} role="tablist">
        {["all", ...products].map((p) => (
          <button key={p} role="tab" aria-selected={product === p} className={product === p ? "primary" : ""}
                  onClick={() => setProduct(p)}>{p === "all" ? "All products" : p}</button>
        ))}
      </div>

      <div className="card table-wrap" style={{ padding: 0 }}>
        <table className="data">
          <thead>
            <tr>
              <th style={{ width: 32 }}><span className="sr-only">Select</span></th>
              <th>Run</th><th>Product</th><th>Cluster</th><th>Status</th>
              {kpiCols.map((c) => <th key={c.key} className="num">{kpiLabel(c.key)}{c.unit && ` (${c.unit})`}</th>)}
              <th className="num">Duration</th><th>Created</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id}>
                <td><input type="checkbox" checked={selected.includes(r.id)} onChange={() => toggle(r.id)}
                           aria-label={`Select ${r.label}`} /></td>
                <td><Link href={`/runs/${r.id}`}>{r.label}</Link> <span className="muted">{r.id.slice(0, 6)}</span></td>
                <td className="secondary">{r.product}</td>
                <td className="secondary">{r.cluster} · {r.ntasks}</td>
                <td>
                  <StatusBadge state={r.state} />
                  {r.state === "RUNNING" && progressOf(r)?.fraction !== undefined && (
                    <span className="muted num" style={{ marginLeft: 6, fontSize: 12 }}>
                      {Math.round(progressOf(r)!.fraction! * 100)}%
                    </span>
                  )}
                </td>
                {kpiCols.map((c) => <td key={c.key} className="num">{fmt(r.kpis?.[c.key])}</td>)}
                <td className="num secondary">{duration(r.created_at, r.finished_at)}</td>
                <td className="secondary">{ago(r.created_at)}</td>
              </tr>
            ))}
            {runs && shown.length === 0 && (
              <tr><td colSpan={8} className="muted">No runs yet. <Link href="/runs/new">Start one.</Link></td></tr>
            )}
          </tbody>
        </table>
      </div>
      {product === "all" && runs && runs.length > 0 && (
        <p className="muted" style={{ fontSize: 12 }}>Pick a product tab to see its KPI columns.</p>
      )}
    </>
  );
}
