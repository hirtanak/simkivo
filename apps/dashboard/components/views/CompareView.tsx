"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import LineChart from "@/components/LineChart";
import { api, useJson, type Better, type Product, type Run } from "@/lib/api";
import { chartsFor, type SeriesData } from "@/lib/charts";
import { fmt, kpiLabel, SERIES } from "@/lib/format";
import { comparable, constraintText, isImprovement, reliable } from "@/lib/study";

export default function CompareView() {
  const ids = (useSearchParams().get("ids") ?? "").split(",").filter(Boolean).slice(0, 8);
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [missing, setMissing] = useState(0);
  const [series, setSeries] = useState<Record<string, SeriesData | null>>({});
  const products = useJson<Product[]>("/products");
  const key = ids.join(",");

  useEffect(() => {
    if (!key) return;
    const list = key.split(",");
    // runs that no longer exist (or belong to someone else) are skipped, not fatal
    Promise.allSettled(list.map((id) => api<Run>(`/runs/${id}`))).then((res) => {
      setRuns(res.flatMap((r) => (r.status === "fulfilled" ? [r.value] : [])));
      setMissing(res.filter((r) => r.status === "rejected").length);
    });
    list.forEach((id) => api<SeriesData>(`/runs/${id}/series`)
      .then((s) => setSeries((p) => ({ ...p, [id]: s })))
      .catch(() => setSeries((p) => ({ ...p, [id]: null }))));
  }, [key]);

  if (ids.length === 0) {
    return (
      <>
        <div className="page-head"><h1>Compare</h1></div>
        <p className="muted">Select 2–8 runs of the same product on the <Link href="/">Runs</Link> page.</p>
      </>
    );
  }
  if (!runs) return <p className="muted">Loading…</p>;
  if (runs.length < 2) {
    return (
      <>
        <div className="page-head"><h1>Compare</h1></div>
        <p className="error">
          {missing} of {ids.length} runs were not found. Pick runs on the <Link href="/">Runs</Link> page.
        </p>
      </>
    );
  }

  const productName = runs[0]?.product;
  const product = products.data?.find((p) => p.name === productName);
  if (new Set(runs.map((r) => r.product)).size > 1) {
    return <p className="error">These runs belong to different products and cannot be compared.</p>;
  }
  // Color follows the run (its position in the URL selection), never a rank.
  const entries = runs.map((r, i) => ({ id: r.id, name: r.label, color: SERIES[i], data: series[r.id] ?? null }));
  const charts = chartsFor(productName, entries);
  const base = runs[0];
  // a run that was cut short (or failed) is no reference
  const baseValid = base.state === "COMPLETED" && (!product || comparable(base, product));

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Compare {product?.title ?? productName}</h1>
          <span className="muted">Baseline: {base.label}. {baseValid ? "Deltas are relative to the baseline."
            : `No deltas: the baseline did not complete${product?.valid_when.length ? ` or does not meet ${product.valid_when.map(constraintText).join(", ")}` : ""}.`}
            {missing > 0 && ` ${missing} run(s) not found were skipped.`}</span>
          {product?.screening && <div className="secondary" style={{ fontSize: 13 }}>⚠ {product.screening}</div>}
          {runs.flatMap((r) => ((r.kpis?._warnings ?? []) as unknown as string[]).map((w) => (
            <div key={r.id + w} className="error" style={{ fontSize: 13 }}>⚠ {r.label}: {w}</div>)))}
        </div>
      </div>

      <div className="card table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>KPI</th>
              {runs.map((r, i) => (
                <th key={r.id} className="num">
                  <span className="row" style={{ justifyContent: "flex-end", gap: 6 }}>
                    <span style={{ width: 10, height: 10, borderRadius: 5, background: SERIES[i], display: "inline-block" }} />
                    <Link href={`/runs/${r.id}`}>{r.label}</Link>
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(product?.kpi_columns ?? []).map((c) => {
              const b = baseValid ? base.kpis?.[c.key] : undefined;
              return (
                <tr key={c.key}>
                  <td className="secondary">{kpiLabel(c.key)}{c.unit && ` (${c.unit})`}</td>
                  {runs.map((r, i) => {
                    const v = r.kpis?.[c.key];
                    return (
                      <td key={r.id} className="num">
                        {fmt(v)}
                        {i > 0 && typeof v === "number" && typeof b === "number" && b !== 0 && (
                          <Delta pct={((v - b) / Math.abs(b)) * 100} better={reliable(r, [c.key]) && reliable(base, [c.key]) ? c.better : null} />
                        )}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            <tr>
              <td className="secondary">Parameters</td>
              {runs.map((r) => (
                <td key={r.id} className="num secondary"
                    style={{ fontSize: 12, whiteSpace: "normal", maxWidth: 220 }}>{diffParams(base.params, r.params)}</td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>

      <div className="grid-2">
        {charts.map((c) => (
          <div key={c.title} className="card">
            <LineChart title={c.title} series={c.series} xLabel={c.xLabel} yLabel={c.yLabel} yZero={c.yZero}
                       directLabels={c.directLabels} />
          </div>
        ))}
      </div>
    </div>
  );
}

function Delta({ pct, better }: { pct: number; better: Better | null }) {
  if (Math.abs(pct) < 0.05) return <span className="muted" style={{ marginLeft: 6 }}>±0%</span>;
  const good = better && isImprovement(pct, better);  // null for a diagnostic KPI: no colour, no verdict
  return (
    <span className={good === null ? "muted" : undefined}
          style={{ marginLeft: 6, color: good === null ? undefined : good ? "var(--delta-good)" : "var(--delta-bad)", fontSize: 12 }}>
      {pct > 0 ? "▲" : "▼"} {Math.abs(pct).toFixed(1)}%
      {good !== null && <span className="sr-only">{good ? " better" : " worse"}</span>}
      {better === null ? " not decided" : ""}
    </span>
  );
}

function diffParams(base: Record<string, unknown>, p: Record<string, unknown>): string {
  const diffs = Object.keys(p).filter((k) => JSON.stringify(p[k]) !== JSON.stringify(base[k]))
    .map((k) => `${k}=${Array.isArray(p[k]) ? `${(p[k] as unknown[]).length} items` : String(p[k])}`);
  return diffs.length ? diffs.join(", ") : "baseline";
}
