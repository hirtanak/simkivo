"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import LineChart from "@/components/LineChart";
import MeshViewer, { type MeshData } from "@/components/MeshViewer";
import StatusBadge from "@/components/StatusBadge";
import { api, TERMINAL, useJson, useRun, type Product, type Usage } from "@/lib/api";
import { chartsFor, type SeriesData } from "@/lib/charts";
import { duration, fmt, kpiLabel } from "@/lib/format";

export default function RunDetailView() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { run, error } = useRun(id);
  const done = run?.state === "COMPLETED" || run?.state === "FAILED";
  const progress = run?.kpis?._progress as unknown as Progress | undefined;
  const usage = run?.kpis?._usage as unknown as Usage | undefined;
  // while running, the API refreshes series.json with every progress sample: refetch on change
  const liveKey = !done && progress?.series_points ? `?v=${progress.done}` : null;
  const series = useJson<SeriesData>(done ? `/runs/${id}/series` : liveKey ? `/runs/${id}/series${liveKey}` : null);
  const views = useJson<{ index: number | null; name: string }[]>(done ? `/runs/${id}/views` : null);
  const [view, setView] = useState(0);
  const current = views.data?.[view];
  const mesh = useJson<MeshData>(done && views.data && current
    ? `/runs/${id}/mesh${current.index === null ? "" : `?view=${current.index}`}` : null);
  const products = useJson<Product[]>("/products");
  const [log, setLog] = useState("");

  const terminal = run ? TERMINAL.includes(run.state) : false;
  useEffect(() => {
    if (!run?.job_id) return;
    // abort in-flight requests on change: hung requests would eat the browser's per-host connections
    const ctl = new AbortController();
    const load = () => api<{ text: string }>(`/runs/${id}/log?lines=60`, { signal: ctl.signal })
      .then((r) => setLog(r.text)).catch(() => { /* aborted or not available yet */ });
    load();
    const t = terminal ? undefined : setInterval(load, 8000);
    return () => { ctl.abort(); clearInterval(t); };
    // re-read on every state change: the final log only exists locally once results are fetched
  }, [id, run?.job_id, run?.state, terminal]);

  if (error && !run) return <p className="error">{error}</p>;
  if (!run) return <p className="muted">Loading…</p>;

  const product = products.data?.find((p) => p.name === run.product);
  const charts = chartsFor(run.product, [{ id: run.id, name: run.label, color: "var(--series-1)", data: series.data }], true);

  async function cancel() { await api(`/runs/${id}/cancel`, { method: "POST" }); }
  async function remove() {
    if (!confirm(`Delete run "${run!.label}" and its local results?`)) return;
    await api(`/runs/${id}`, { method: "DELETE" });
    router.push("/");
  }

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <div className="muted" style={{ fontSize: 12 }}><Link href="/">Runs</Link> / {run.id}</div>
          <h1>{run.label}</h1>
          <div className="row secondary" style={{ gap: 14 }}>
            <StatusBadge state={run.state} />
            <span>{product?.title ?? run.product}</span>
            <span>{run.cluster} · {run.ntasks} ranks</span>
            {run.job_id && <span className="num">job {run.job_id}</span>}
            <span className="num">{duration(run.created_at, run.finished_at)}</span>
            {usage && <span className="num" title="job wall time × ranks (head node and node boot not included)">
              {fmt(usage.core_hours)} core-h{usage.cost_usd != null && ` · ≈ $${usage.cost_usd.toFixed(2)}`}</span>}
          </div>
        </div>
        <div className="row">
          {!terminal && <button onClick={cancel}>Cancel</button>}
          {terminal && <button onClick={remove}>Delete</button>}
          <Link className="btn" href={`/chat?run=${run.id}`}>Ask in chat</Link>
          <Link className="btn" href={`/runs/new`}>New run</Link>
        </div>
      </div>

      {run.error && run.state !== "COMPLETED" && <pre className="card error">{run.error}</pre>}

      {!done && progress && <ProgressCard p={progress} />}

      {product && product.kpi_columns.some((c) => run.kpis?.[c.key] !== undefined) && (
        <div className="tiles">
          {product.kpi_columns.map((c) => (
            <div key={c.key} className="tile">
              <div className="label">{kpiLabel(c.key)}</div>
              <div className="value num">{fmt(run.kpis[c.key])}{c.unit && <span className="unit">{c.unit}</span>}</div>
            </div>
          ))}
        </div>
      )}

      {(done || series.data) && (
        <div className="grid-2">
          {charts.map((c) => (
            <div key={c.title} className="card">
              <LineChart title={c.title} series={c.series} xLabel={c.xLabel} yLabel={c.yLabel} yZero={c.yZero}
                       directLabels={c.directLabels} />
            </div>
          ))}
        </div>
      )}

      {done && (
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
            <h2 style={{ margin: 0 }}>3D result</h2>
            {(views.data?.length ?? 0) > 1 && (
              <div className="row" role="tablist" style={{ gap: 4 }}>
                {views.data!.map((v, i) => (
                  <button key={v.name} role="tab" aria-selected={i === view}
                          className={i === view ? "primary" : ""} onClick={() => setView(i)}>{v.name}</button>
                ))}
              </div>
            )}
          </div>
          {views.data && views.data.length === 0 ? <p className="muted">No 3D result for this run.</p>
            : mesh.data ? <MeshViewer key={view} mesh={mesh.data} />
            : mesh.error ? <p className="muted">No 3D result for this run.</p> : <p className="muted">Loading 3D data…</p>}
        </div>
      )}

      <div className="grid-2">
        <div className="card">
          <h2>Parameters</h2>
          <ParamTable obj={{ ...run.params, ...run.options }} />
        </div>
        <div className="card">
          <h2>Job output</h2>
          {run.workdir && <p className="muted num" style={{ marginTop: -6, fontSize: 12 }}>{run.workdir}</p>}
          <pre className="log">{log || (run.job_id ? "…" : "Not submitted yet.")}</pre>
        </div>
      </div>
    </div>
  );
}

interface Progress {
  stage: "mesh" | "steady" | "les";
  done?: number;
  total?: number;
  unit?: string;
  fraction?: number;
  steps?: number;
  cells?: number;
  eta_s?: number;
  series_points?: number;
}

const STAGE_LABEL: Record<Progress["stage"], string> = {
  mesh: "Meshing (snappyHexMesh)",
  steady: "Steady solution",
  les: "Transient simulation",
};

function eta(s: number): string {
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}

function ProgressCard({ p }: { p: Progress }) {
  const pct = p.fraction !== undefined ? Math.round(p.fraction * 1000) / 10 : null;
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <strong>{STAGE_LABEL[p.stage] ?? p.stage}</strong>
        <span className="muted num" style={{ fontSize: 13 }}>
          {p.done !== undefined && p.total !== undefined && `${fmt(p.done)} / ${fmt(p.total)} ${p.unit ?? "iterations"}`}
          {p.steps !== undefined && ` · ${fmt(p.steps)} steps`}
          {p.cells !== undefined && ` · ${fmt(p.cells)} cells`}
          {p.eta_s !== undefined && ` · about ${eta(p.eta_s)} left`}
        </span>
      </div>
      {pct !== null && (
        <div className="progress" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}
             aria-label={`${pct}% complete`}>
          <div style={{ width: `${pct}%` }} />
        </div>
      )}
    </div>
  );
}

function ParamTable({ obj }: { obj: Record<string, unknown> }) {
  const rows: [string, unknown][] = [];
  const walk = (o: Record<string, unknown>, prefix: string) => {
    for (const [k, v] of Object.entries(o)) {
      if (v && typeof v === "object" && !Array.isArray(v)) walk(v as Record<string, unknown>, `${prefix}${k}.`);
      else rows.push([`${prefix}${k}`, Array.isArray(v) ? JSON.stringify(v) : v]);
    }
  };
  walk(obj, "");
  return (
    <table className="data">
      <tbody>
        {rows.map(([k, v]) => (
          <tr key={k}><td className="secondary">{k}</td>
            <td className="num" style={{ whiteSpace: "normal", wordBreak: "break-all" }}>{typeof v === "number" ? fmt(v) : String(v)}</td></tr>
        ))}
      </tbody>
    </table>
  );
}
