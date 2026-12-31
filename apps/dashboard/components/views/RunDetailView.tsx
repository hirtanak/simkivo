"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import LineChart from "@/components/LineChart";
import MeshViewer, { type MeshData } from "@/components/MeshViewer";
import StatusBadge from "@/components/StatusBadge";
import { api, openTerminal, TERMINAL, useJson, useRun, useRuns, useTerminalConfig, type Product, type Run, type Usage } from "@/lib/api";
import { chartsFor, type SeriesData } from "@/lib/charts";
import { pollWhileVisible } from "@/lib/events";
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
  const { runs: allRuns } = useRuns();
  const [log, setLog] = useState("");
  const [fetchError, setFetchError] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [restarting, setRestarting] = useState<"retry" | "resume" | null>(null);
  const termCfg = useTerminalConfig();

  const terminal = run ? TERMINAL.includes(run.state) : false;
  useEffect(() => {
    if (!run?.job_id) return;
    // abort in-flight requests on change: hung requests would eat the browser's per-host connections
    const ctl = new AbortController();
    const load = () => api<{ text: string }>(`/runs/${id}/log?lines=60`, { signal: ctl.signal })
      .then((r) => setLog(r.text)).catch(() => { /* aborted or not available yet */ });
    load();
    // the job log lives on the cluster: read it while the run is going and the tab is visible
    const stop = terminal ? undefined : pollWhileVisible(load, 8000);
    return () => { ctl.abort(); stop?.(); };
    // re-read on every state change: the final log only exists locally once results are fetched
  }, [id, run?.job_id, run?.state, terminal]);

  if (error && !run) return <p className="error">{error}</p>;
  if (!run) return <p className="muted">Loading…</p>;

  const product = products.data?.find((p) => p.name === run.product);
  const charts = chartsFor(run.product, [{ id: run.id, name: run.label, color: "var(--series-1)", data: series.data }], true);

  async function cancel() { await api(`/runs/${id}/cancel`, { method: "POST" }); }
  async function refetch() {
    try { await api(`/runs/${id}/refetch`, { method: "POST" }); setFetchError(""); }
    catch (e) { setFetchError(e instanceof Error ? e.message : String(e)); }
  }
  const previous = run.restart_of ? allRuns?.find((r) => r.id === run.restart_of) : undefined;
  const followUps = (allRuns ?? []).filter((r) => r.restart_of === run.id);
  // a resume needs a product that can continue, a job directory, and no continuation yet
  // (a chain always continues from its newest run)
  // browser terminal: enabled for this login, on this run's (cloud) cluster, once it has a job directory
  const shell = !!termCfg?.clusters.includes(run.cluster) && !!run.workdir;
  // terminals as personal accounts: this login must have registered one on the Clusters page
  const account = termCfg?.accounts?.[run.cluster];
  const noAccount = !!account?.personal && !account.verified;
  const canResume = !!product?.resumable && run.state !== "COMPLETED" && !!run.job_id && terminal
    && !followUps.some((r) => r.restart_mode === "resume");

  const warnings = (run.kpis?._warnings ?? []) as unknown as string[];
  const checks = (product?.checks ?? []).filter((c) => run.kpis?.[c.key] != null);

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
          {terminal && run.state !== "COMPLETED" && canResume && (
            <button className="primary" onClick={() => setRestarting("resume")}
                    title="Submit the same job again in its directory; it continues from the last checkpoint">
              Resume…</button>)}
          {terminal && (
            <button className={run.state !== "COMPLETED" && !canResume ? "primary" : undefined}
                    onClick={() => setRestarting("retry")} title="Build a fresh case and run it again">Retry…</button>)}
          {(run.state === "ERROR" || run.state === "FAILED") && run.job_id && !followUps.some((r) => r.restart_mode === "resume") && (
            <button className={run.failure === "fetch" || run.failure === "lost" ? "primary" : undefined} onClick={refetch}
                    title="Copy this job's results from the cluster and evaluate them again; no new job">Fetch results again</button>)}
          {terminal && <button onClick={() => setDeleting(true)}>Delete…</button>}
          {shell && (
            <button disabled={noAccount}
                    title={noAccount ? "Set up your account on this cluster on the Clusters page first"
                      : "Open a shell in this run's job directory on the scheduler node (new tab, recorded)"}
                    onClick={() => openTerminal(run.cluster, run.id)}>Terminal</button>)}
          {shell && run.state === "RUNNING" && !termCfg?.no_compute?.includes(run.cluster) && (
            <button disabled={noAccount} title="Open a shell on the first compute node of the running job (new tab, recorded)"
                    onClick={() => openTerminal(run.cluster, run.id, "compute")}>Terminal on compute node</button>)}
          <Link className="btn" href={`/chat?run=${run.id}`}>Ask in chat</Link>
          <Link className="btn" href={`/runs/new`}>New run</Link>
        </div>
      </div>

      {fetchError && <p className="error" role="alert">{fetchError}</p>}
      {(previous || followUps.length > 0) && (
        <div className="row secondary" style={{ fontSize: 13, gap: 14 }}>
          {previous && <span>{run.restart_mode === "resume" ? "Continues" : "Retry of"}{" "}
            <Link href={`/runs/${previous.id}`}>{previous.label}</Link></span>}
          {followUps.map((r) => (
            <span key={r.id}>{r.restart_mode === "resume" ? "Continued in" : "Retried as"}{" "}
              <Link href={`/runs/${r.id}`}>{r.label}</Link> <StatusBadge state={r.state} /></span>))}
        </div>
      )}
      {deleting && <DeleteCard run={run} onCancel={() => setDeleting(false)} onDone={() => router.push("/")} />}
      {restarting && (
        <RestartCard run={run} mode={restarting} defaultWalltime={run.walltime ?? product?.walltime ?? ""}
                     onCancel={() => setRestarting(null)}
                     onDone={(r) => { setRestarting(null); router.push(`/runs/${r.id}`); }} />
      )}
      {run.notice && <p className="card" style={{ margin: 0, borderColor: "var(--status-warning)" }}>{run.notice}</p>}
      {run.placement && (
        <p className="secondary" style={{ margin: 0, fontSize: 13 }}>
          Cluster chosen by <code>{run.placement.requested}</code>: <b>{run.placement.chosen}</b>
          {" "}({Object.entries(run.placement.candidates).map(([n, c]) =>
            `${n}: ${c.fits_now ? "could start" : "would wait"}${c.expected_s != null ? `, ~${Math.round(c.expected_s / 60)} min` : ""}`).join("; ")}
          {Object.keys(run.placement.excluded).length > 0 && `; not possible: ${Object.entries(run.placement.excluded).map(([n, w]) => `${n} (${w})`).join(", ")}`})
          {run.placement.moved && <> · moved from <b>{run.placement.moved.from}</b> after waiting {Math.round(run.placement.moved.waited_s / 60)} min</>}
        </p>)}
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

      {done && warnings.length > 0 && (
        <p className="card" role="status" style={{ margin: 0, borderColor: "var(--status-warning)" }}>{warnings.join("; ")}</p>)}
      {checks.length > 0 && (
        <div className="card">
          <h2>Checks</h2>
          <table className="data">
            <tbody>{checks.map((c) => (
              <tr key={c.key}><td className="secondary">{kpiLabel(c.key)}</td><td className="num">{fmt(run.kpis[c.key])}{c.unit && ` ${c.unit}`}</td></tr>
            ))}</tbody>
          </table>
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

function DeleteCard({ run, onCancel, onDone }: { run: Run; onCancel: () => void; onDone: () => void }) {
  const remote = !!run.workdir && !!run.job_id;
  const [files, setFiles] = useState(remote);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function go() {
    setBusy(true);
    setError(null);
    try {
      await api(`/runs/${run.id}${files ? "?cluster_files=true" : ""}`, { method: "DELETE" });
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <div className="card stack" style={{ gap: 10, maxWidth: 720 }}>
      <strong>Delete this run</strong>
      <span className="secondary" style={{ fontSize: 13 }}>The run and its results on this server are deleted. This cannot be undone.</span>
      {remote && (
        <label className="row" style={{ gap: 8, alignItems: "flex-start", flexWrap: "nowrap" }}>
          <input type="checkbox" checked={files} onChange={(e) => setFiles(e.target.checked)} />
          <span>Also delete the job directory on {run.cluster}
            <br /><span className="muted" style={{ fontSize: 13, wordBreak: "break-all" }}>{run.workdir} (kept while another run uses it)</span></span>
        </label>)}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="row">
        <button className="primary" disabled={busy} onClick={go}>{busy ? "Deleting…" : "Delete run"}</button>
        <button className="ghost" onClick={onCancel}>Keep</button>
      </div>
    </div>
  );
}

function RestartCard({ run, mode, defaultWalltime, onCancel, onDone }: {
  run: Run; mode: "retry" | "resume"; defaultWalltime: string;
  onCancel: () => void; onDone: (r: Run) => void;
}) {
  // after a wall-clock stop, offer twice the limit by default
  const [walltime, setWalltime] = useState(() => run.failure === "walltime" ? doubled(defaultWalltime) : defaultWalltime);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function go() {
    setBusy(true);
    setError(null);
    try {
      onDone(await api<Run>(`/runs/${run.id}/restart`, { method: "POST",
        body: JSON.stringify({ mode, walltime: walltime.trim() || null }) }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card stack" style={{ gap: 10, maxWidth: 720 }}>
      <strong>{mode === "resume" ? "Resume this run" : "Retry this run"}</strong>
      <span className="secondary" style={{ fontSize: 13 }}>
        {mode === "resume"
          ? `The same job is submitted again in ${run.workdir}; it continues from its last checkpoint. `
            + "Results are collected into a new run that links back here."
          : "A fresh case is built from the same parameters and submitted as a new run (same cluster, ranks, study and trial)."}
      </span>
      <label className="field">Wall-clock limit (HH:MM:SS)
        <input value={walltime} onChange={(e) => setWalltime(e.target.value)} style={{ width: 140 }} />
      </label>
      {error && <p className="error">{error}</p>}
      <div className="row">
        <button className="primary" disabled={busy} onClick={go}>{mode === "resume" ? "Resume" : "Retry"}</button>
        <button className="ghost" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

/** "02:00:00" -> "04:00:00" (D-HH:MM:SS kept as hours) */
function doubled(w: string): string {
  const m = w.match(/^(?:(\d+)-)?(\d+):(\d\d):(\d\d)$/);
  if (!m) return w;
  const s = 2 * ((Number(m[1] ?? 0) * 24 + Number(m[2])) * 3600 + Number(m[3]) * 60 + Number(m[4]));
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}
