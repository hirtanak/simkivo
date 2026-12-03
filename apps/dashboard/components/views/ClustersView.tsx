"use client";

import { useEffect, useState } from "react";
import { api, type Cluster } from "@/lib/api";

interface CheckItem { name: string; status: "ok" | "warn" | "fail" | "skip"; detail: string }
interface ProviderState { state: string; error?: string; [k: string]: unknown }

// status colors are paired with a text label (never color alone)
const CHECK: Record<CheckItem["status"], { label: string; color: string }> = {
  ok: { label: "OK", color: "var(--status-good)" },
  warn: { label: "Warning", color: "var(--status-warning)" },
  fail: { label: "Failed", color: "var(--status-critical)" },
  skip: { label: "Skipped", color: "var(--status-neutral)" },
};
const PROVIDER: Record<string, string> = {
  onprem: "On-premises", cyclecloud: "Azure CycleCloud", parallelcluster: "AWS ParallelCluster",
};

export default function ClustersView() {
  const [clusters, setClusters] = useState<Cluster[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { api<Cluster[]>("/clusters").then(setClusters).catch((e) => setError(String(e))); }, []);

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Clusters</h1>
          <p className="secondary" style={{ margin: 0 }}>
            Configured in <code>clusters.yaml</code>. The check runs on the login node in the job environment
            (modules, setup lines, solver path); add a cluster, run <code>simkivo deploy-solvers</code>, then check it here.
          </p>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {!clusters && !error && <p className="muted">Loading…</p>}
      {clusters?.map((c) => <ClusterCard key={c.name} c={c} />)}
    </div>
  );
}

function ClusterCard({ c }: { c: Cluster }) {
  const [state, setState] = useState<ProviderState | null>(null);
  const [items, setItems] = useState<CheckItem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const cloud = c.provider !== "onprem";

  useEffect(() => {
    if (cloud) api<ProviderState>(`/clusters/${c.name}/state`).then(setState).catch(() => {});
  }, [c.name, cloud]);

  async function check() {
    setBusy(true); setError(""); setItems(null);
    try { setItems(await api<CheckItem[]>(`/clusters/${c.name}/check`)); }
    catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }

  const fails = items?.filter((i) => i.status === "fail").length ?? 0;
  return (
    <div className="card stack" style={{ gap: 10 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <h2 style={{ margin: 0 }}>{c.name}</h2>
          <div className="row secondary" style={{ gap: 14, fontSize: 13 }}>
            <span>{PROVIDER[c.provider] ?? c.provider}</span>
            <span>{c.scheduler === "pbs" ? "PBS" : "Slurm"}</span>
            <span className="num">{c.host}</span>
            {c.defaults.queue && <span>queue {c.defaults.queue}</span>}
            <span className="num">walltime {c.defaults.walltime}</span>
            {c.price_per_core_hour != null && <span className="num">${c.price_per_core_hour} / core-hour</span>}
          </div>
          {c.description && <div className="muted" style={{ fontSize: 13 }}>{c.description}</div>}
        </div>
        <button onClick={check} disabled={busy}>{busy ? "Checking…" : "Run check"}</button>
      </div>
      {cloud && (
        <div className="secondary" style={{ fontSize: 13 }}>
          Cloud state: {state ? <b>{state.state}</b> : "…"}
          {state?.error && <span className="error"> — {state.error}</span>}
          {state && Object.entries(state).filter(([k, v]) => !["state", "error"].includes(k) && v != null && typeof v !== "object")
            .map(([k, v]) => <span key={k} className="num" style={{ marginLeft: 12 }}>{k.replaceAll("_", " ")}: {String(v)}</span>)}
        </div>
      )}
      {error && <pre className="error">{error}</pre>}
      {items && (
        <>
          <p className="secondary" style={{ margin: 0 }}>
            {fails ? `${fails} check${fails > 1 ? "s" : ""} failed: jobs will not run until fixed.` : "Ready for jobs."}
          </p>
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>Check</th><th>Result</th><th>Detail</th></tr></thead>
              <tbody>
                {items.map((i) => (
                  <tr key={i.name}>
                    <td>{i.name}</td>
                    <td><span className="status">
                      <svg width="10" height="10" aria-hidden="true"><circle cx="5" cy="5" r="4" fill={CHECK[i.status].color} /></svg>
                      {CHECK[i.status].label}</span></td>
                    <td style={{ whiteSpace: "normal" }}>{i.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
