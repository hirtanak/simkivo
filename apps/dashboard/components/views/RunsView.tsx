"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import StatusBadge from "@/components/StatusBadge";
import { api, progressOf, useJson, useRuns, type KpiColumn, type Product, type Run, type Study } from "@/lib/api";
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
  // "all" | "none" (runs outside any study) | a study id
  const [studyFilter, setStudyFilter] = useState<string>("all");
  const [selected, setSelected] = useState<string[]>([]);
  const [studies, setStudies] = useState<Study[]>([]);
  const router = useRouter();

  // the study list follows the runs (a new trial can create runs of a new study)
  const studyKey = useMemo(() => Array.from(new Set((runs ?? []).map((r) => `${r.study_id}:${r.trial_id}`))).join(","), [runs]);
  useEffect(() => { api<Study[]>("/studies").then(setStudies).catch(() => {}); }, [studyKey]);
  const studyById = new Map(studies.map((s) => [s.id, s]));

  const products = Array.from(new Set((runs ?? []).map((r) => r.product)));
  const shown = (runs ?? []).filter((r) => (product === "all" || r.product === product)
    && (studyFilter === "all" || (studyFilter === "none" ? !r.study_id : r.study_id === studyFilter)));
  const studyChoices = studies.filter((s) => product === "all" || s.product === product);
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

      <div className="row" style={{ marginBottom: 12, justifyContent: "space-between" }}>
        <div className="row" role="tablist">
          {["all", ...products].map((p) => (
            <button key={p} role="tab" aria-selected={product === p} className={product === p ? "primary" : ""}
                    onClick={() => setProduct(p)}>{p === "all" ? "All products" : p}</button>
          ))}
        </div>
        <label className="row secondary" style={{ gap: 6 }}>Study
          <select value={studyFilter} onChange={(e) => setStudyFilter(e.target.value)} aria-label="Filter by study">
            <option value="all">All runs</option>
            <option value="none">Not in a study</option>
            {studyChoices.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            {studyFilter !== "all" && studyFilter !== "none" && !studyChoices.some((s) => s.id === studyFilter) && (
              <option value={studyFilter}>{studyById.get(studyFilter)?.name ?? "(study)"}</option>)}
          </select>
        </label>
      </div>

      <div className="card table-wrap" style={{ padding: 0 }}>
        <table className="data">
          <thead>
            <tr>
              <th style={{ width: 32 }}><span className="sr-only">Select</span></th>
              <th>Run</th><th>Product</th><th>Study</th><th>Cluster</th><th>Status</th>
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
                <td className="secondary"><StudyCell run={r} study={r.study_id ? studyById.get(r.study_id) : undefined} /></td>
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
              <tr><td colSpan={99} className="muted">{runs.length === 0
                ? <>No runs yet. <Link href="/runs/new">Start one.</Link></>
                : "No runs match these filters."}</td></tr>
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

/** "Study name · T2", linking to the study (and that trial). */
function StudyCell({ run, study }: { run: Run; study: Study | undefined }) {
  if (!run.study_id) return <span className="muted">–</span>;
  if (!study) return <span className="muted">…</span>;
  const seq = run.trial_id ? study.trial_seq?.[run.trial_id] : undefined;
  const href = `/studies?id=${study.id}${run.trial_id ? `&trial=${run.trial_id}` : ""}`;
  return <Link href={href}>{study.name}{seq ? ` · T${seq}` : ""}</Link>;
}
