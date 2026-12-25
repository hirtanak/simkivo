"use client";

import { useCallback, useEffect, useState } from "react";
import ClusterForm, { SCHEDULER } from "@/components/ClusterForm";
import Status, { type Tone } from "@/components/Status";
import SchemaForm from "@/components/SchemaForm";
import TabComplete, { suggest } from "@/components/TabComplete";
import TerminalAccount from "@/components/TerminalAccount";
import {
  api, me, openTerminal, useTerminalConfig, type CloudCheck, type CloudPlan, type CloudProvisionerInfo,
  type CloudServer, type Cluster, type ClusterLoad, type JsonSchema, type Operation, type TerminalConfig, type TerminalSessionInfo,
} from "@/lib/api";
import { subscribe } from "@/lib/events";
import { ago, fmt } from "@/lib/format";

interface CheckItem { name: string; status: "ok" | "warn" | "fail" | "skip"; detail: string }
interface ProviderState { state: string; error?: string; [k: string]: unknown }

const CHECK: Record<CheckItem["status"], { label: string; tone: Tone }> = {
  ok: { label: "OK", tone: "good" }, warn: { label: "Warning", tone: "warning" },
  fail: { label: "Failed", tone: "critical" }, skip: { label: "Skipped", tone: "neutral" },
};
// operations, their steps, cloud servers, VMs and cloud clusters; what is stopped on purpose is not red
const STATE_TONE: Record<string, Tone> = {
  succeeded: "good", done: "good", ready: "good", READY: "good", running: "busy", creating: "busy", deleting: "busy", STARTING: "busy", STOPPING: "busy",
  failed: "critical", interrupted: "warning", UNKNOWN: "warning", unknown: "warning",
};
const tone = (state: string): Tone => STATE_TONE[state] ?? "neutral";
const PROVIDER: Record<string, string> = {
  onprem: "On-premises", cyclecloud: "Azure CycleCloud", parallelcluster: "AWS ParallelCluster",
};
const ACTION: Record<string, string> = {
  create_server: "Create server", delete_server: "Delete server", create_cluster: "Create cluster",
  delete_cluster: "Delete cluster", start_cluster: "Start cluster", stop_cluster: "Stop cluster",
  start_server: "Start server", stop_server: "Stop server", deploy_solvers: "Deploy solvers",
  build_image: "Build node image", test_cluster: "Test job",
};

/** The CycleCloud VM's power state, read from the cloud (a few seconds). */
function ServerPower({ name, ready }: { name: string; ready: boolean }) {
  const [power, setPower] = useState<string | null>(null);
  useEffect(() => {
    if (ready) api<{ power: string }>(`/cloud/servers/${name}/power`).then((r) => setPower(r.power)).catch(() => setPower("unknown"));
  }, [name, ready]);
  if (!ready) return <span className="muted">–</span>;
  if (power === null) return <span className="muted">…</span>;
  return <Status tone={power === "running" ? "good" : tone(power)}>{power === "deallocated" ? "stopped (deallocated)" : power}</Status>;
}

function defaults(schema: JsonSchema): Record<string, unknown> {
  return Object.fromEntries(Object.entries(schema.properties ?? {})
    .filter(([, s]) => s.default !== undefined && s.default !== null).map(([k, s]) => [k, s.default]));
}
const usd = (v: number | null | undefined) => (v == null ? "–" : `$${v.toFixed(3)}`);

export default function ClustersView() {
  const [clusters, setClusters] = useState<Cluster[] | null>(null);
  const [cloud, setCloud] = useState<{ provisioners: CloudProvisionerInfo[]; servers: CloudServer[] } | null>(null);
  const [ops, setOps] = useState<Operation[]>([]);
  const [error, setError] = useState("");
  const [panel, setPanel] = useState<{ kind: "server"; also?: Sched[] } | { kind: "cluster"; server?: CloudServer; scheduler?: Sched }
    | { kind: "connect"; edit?: string } | null>(null);

  const reload = useCallback(() => {
    api<Cluster[]>("/clusters").then(setClusters).catch((e) => setError(String(e)));
    api<{ provisioners: CloudProvisionerInfo[]; servers: CloudServer[] }>("/cloud").then(setCloud).catch(() => {});
    api<Operation[]>("/operations").then(setOps).catch(() => {});
  }, []);
  useEffect(() => {
    reload();
    // operations report every step; clusters and servers change when one finishes
    return subscribe((ev) => {
      if (ev.type === "operation") {
        const op = ev.operation as Operation;
        setOps((prev) => [op, ...prev.filter((o) => o.id !== op.id)]);
        if (op.state !== "running") reload();
      } else if (ev.type === "cluster" || ev.type === "cloud_server") reload();
    });
  }, [reload]);

  const [termVersion, setTermVersion] = useState(0);
  const term = useTerminalConfig(termVersion);
  // adding clusters and everything about cloud servers is for administrators
  const [admin, setAdmin] = useState(false);
  useEffect(() => { me().then((m) => setAdmin(m?.role === "admin")); }, []);
  const prov = cloud?.provisioners[0];
  const running = ops.filter((o) => o.state === "running");
  const awake = (clusters ?? []).filter((c) => c.cloud_status?.state === "READY");

  async function start(op: Promise<Operation>) {
    try { const o = await op; setOps((p) => [o, ...p]); setPanel(null); } catch (e) { setError(String(e)); }
  }

  return (
    <TabComplete><div className="stack">
      <div className="page-head">
        <div>
          <h1>Clusters</h1>
          <p className="secondary" style={{ margin: 0 }}>
            From <code>clusters.yaml</code>, added here, or created in a cloud. The check runs on the login node in the
            job environment; <b>Test job</b> checks the compute nodes. Cloud clusters get the solvers when they are created; use <b>Deploy solvers</b> on
            other clusters before their first job (or after updating Simkivo).
            {admin && <> In the text boxes, type the first letters and press <kbd>Tab</kbd> to complete.</>}
          </p>
        </div>
        {admin && <div className="row">
          <button onClick={() => setPanel({ kind: "connect" })}>Connect cluster</button>
          {prov && (
            // everything created in the cloud through CycleCloud, apart from clusters reached over SSH
            <div className="cloud-actions" role="group" aria-label={`Create with ${prov.title}`}>
              <span className="cloud-actions-label">{prov.title}</span>
              <button className="primary" aria-label={`New ${prov.title} server`}
                      onClick={() => setPanel({ kind: "server" })}>New server</button>
              <button aria-label={`New ${prov.title} Slurm cluster`}
                      onClick={() => setPanel({ kind: "cluster", scheduler: "slurm" })}>Slurm cluster</button>
              <button aria-label={`New ${prov.title} OpenPBS cluster`}
                      onClick={() => setPanel({ kind: "cluster", scheduler: "pbs" })}>OpenPBS cluster</button>
            </div>
          )}
        </div>}
      </div>
      {error && <p className="error">{error}</p>}
      {awake.length > 0 && (
        <p className="card" style={{ margin: 0, borderColor: "var(--status-warning)" }}>
          Running in the cloud (billed per hour): {awake.map((c) => c.name
            + (c.terminals ? ` (${c.terminals} terminal${c.terminals > 1 ? "s" : ""})` : "")).join(", ")}.
          Idle clusters stop on their own after their idle limit; stop them sooner below.
        </p>
      )}

      {panel?.kind === "server" && prov && (
        <CloudWizard what="server" prov={prov} also={panel.also} onCancel={() => setPanel(null)}
                     onCreate={(name, spec, extra) => start(api<Operation>("/cloud/servers", {
                       method: "POST", body: JSON.stringify({ kind: prov.kind, name, spec, clusters: extra.clusters ?? [] }) }))} />
      )}
      {panel?.kind === "cluster" && prov && (
        <CloudWizard key={panel.scheduler ?? "any"} what="cluster" prov={prov} server={panel.server} scheduler={panel.scheduler}
                     servers={(cloud?.servers ?? []).filter((s) => s.kind === prov.kind)}
                     onNeedServer={(sched) => setPanel({ kind: "server", also: [sched] })}
                     onCancel={() => setPanel(null)}
                     onCreate={(name, spec, extra) => start(api<Operation>(`/cloud/servers/${extra.server}/clusters`, {
                       method: "POST", body: JSON.stringify({ name, spec }) }))} />
      )}
      {panel?.kind === "connect" && (
        <ClusterForm key={panel.edit ?? ""} edit={panel.edit} clusters={clusters?.map((c) => c.name)} onCancel={() => setPanel(null)}
                     onDone={() => { setPanel(null); reload(); }} />
      )}

      {(running.length > 0 || ops.length > 0) && <Operations ops={ops.slice(0, 5)} />}

      {cloud && cloud.servers.length > 0 && (
        <div className="card table-wrap">
          <h2>Cloud servers</h2>
          <table className="data">
            <thead><tr><th>Server</th><th>State</th><th>VM</th><th>Subscription / resource group</th><th>Region</th><th>Address</th><th>Node image</th><th>Created</th><th /></tr></thead>
            <tbody>
              {cloud.servers.map((s) => (
                <tr key={s.name}>
                  <td>{s.name}</td>
                  <td><Status tone={tone(s.state)}>{s.state}</Status></td>
                  <td><ServerPower name={s.name} ready={s.state === "ready"} key={`${s.name}-${ops.length}`} /></td>
                  <td className="secondary">{s.record.subscription_name ?? "–"} / {s.record.resource_group ?? "–"}</td>
                  <td className="secondary">{s.record.region ?? "–"}</td>
                  <td className="num">{s.record.url
                    ? <a href={s.record.url} target="_blank" rel="noreferrer">{s.record.public_ip}</a> : "–"}
                    {s.record.allowed_ip && <span className="muted"> (open to {s.record.allowed_ip})</span>}</td>
                  <td className="secondary">{s.record.node_image_version ?? "–"}</td>
                  <td className="secondary">{ago(s.created_at)}</td>
                  {admin ? <td className="row" style={{ gap: 6, justifyContent: "flex-end" }}>
                    <button disabled={s.state !== "ready"} onClick={() => setPanel({ kind: "cluster", server: s })}>Add cluster</button>
                    <button disabled={s.state !== "ready"} onClick={() => start(api<Operation>(`/cloud/servers/${s.name}/start`, { method: "POST" }))}>Start</button>
                    <button disabled={s.state !== "ready"} title="Ubuntu 22.04 with OpenFOAM and Open MPI preinstalled, for clusters created afterwards: their nodes start minutes sooner"
                            onClick={() => { if (confirm(`Build a node image on ${s.name}? A small VM runs for about 30 minutes (a few cents) and the image is stored in ${s.record.resource_group ?? "its resource group"} (about 1-2 USD per month).`))
                              start(api<Operation>(`/cloud/servers/${s.name}/node-image`, { method: "POST" })); }}>Build node image</button>
                    <button disabled={s.state !== "ready"} title="Stops its clusters, then deallocates the CycleCloud VM (only disks are billed)"
                            onClick={() => { if (confirm(`Stop server ${s.name}? Its clusters are stopped first.`))
                              start(api<Operation>(`/cloud/servers/${s.name}/stop`, { method: "POST" })); }}>Stop</button>
                    <button className="ghost" disabled={s.state === "creating" || s.state === "deleting"} onClick={() => {
                      if (confirm(`Delete server ${s.name} and its resource group ${s.record.resource_group ?? ""}? This removes the CycleCloud VM and everything created with it.`))
                        start(api<Operation>(`/cloud/servers/${s.name}`, { method: "DELETE" }));
                    }}>Delete</button>
                  </td> : <td />}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {term?.enabled && <TerminalSessions recordDays={term.record_days} />}

      {!clusters && !error && <p className="muted">Loading…</p>}
      {clusters?.map((c) => (
        <ClusterCard key={`${c.name} ${c.changed_at ?? ""}`} c={c} ops={ops} onChanged={reload} terminal={!!term?.clusters.includes(c.name)}
                     term={term} onTerminal={() => setTermVersion((v) => v + 1)}
                     onEdit={admin ? () => { setPanel({ kind: "connect", edit: c.name }); window.scrollTo({ top: 0 }); } : undefined}
                     onOperation={(o) => start(o)} />
      ))}
    </div></TabComplete>
  );
}

/** Your browser terminal sessions (newest first) with their recordings. */
function TerminalSessions({ recordDays }: { recordDays: number }) {
  const [list, setList] = useState<TerminalSessionInfo[] | null>(null);
  const load = useCallback(() => { api<TerminalSessionInfo[]>("/terminal/sessions").then(setList).catch(() => setList([])); }, []);
  return (
    <details className="card" onToggle={(e) => { if ((e.target as HTMLDetailsElement).open) load(); }}>
      <summary><b>Terminal sessions</b> <span className="muted">· recorded, kept {recordDays} days</span></summary>
      {list === null ? <p className="muted">Loading…</p> : list.length === 0 ? <p className="muted">No sessions yet.</p> : (
        <table className="data" style={{ marginTop: 8 }}>
          <thead><tr><th>Started</th><th>Cluster</th><th>Account</th><th>Node</th><th>Run</th><th>Ended</th><th>From</th><th>In / out</th><th /></tr></thead>
          <tbody>
            {list.map((t) => (
              <tr key={t.id}>
                <td className="secondary">{ago(t.started_at)}</td>
                <td>{t.cluster}</td>
                <td className="secondary">{t.linux_user ?? "–"}</td>
                <td className="secondary">{t.node}</td>
                <td>{t.run_id ? <a href={`/runs/${t.run_id}`}>{t.run_id}</a> : "–"}</td>
                <td className="secondary">{t.ended_at ? t.end_reason : "open"}</td>
                <td className="secondary num">{t.client_ip ?? "–"}</td>
                <td className="num">{fmt(t.bytes_in / 1024)} / {fmt(t.bytes_out / 1024)} KB</td>
                <td>{t.recorded && t.ended_at && <a href={`/api/terminal/sessions/${t.id}/recording`} download>Recording</a>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </details>
  );
}

function Operations({ ops }: { ops: Operation[] }) {
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Operations</h2>
      {ops.map((o) => (
        <details key={o.id} open={o.state === "running" || o.state === "failed"}>
          <summary>
            <b>{ACTION[o.action] ?? o.action}</b> {o.target} ·{" "}
            <Status tone={tone(o.state)}>{o.state}</Status>
            <span className="muted"> · {ago(o.created_at)}</span>
          </summary>
          <ol style={{ margin: "6px 0", paddingLeft: 22, fontSize: 13 }}>
            {o.steps.map((s) => (
              <li key={s.step}>
                {s.step}: <Status tone={o.action === "test_cluster" && s.state === "skipped" ? "warning" : tone(s.state)}>
                  {s.state === "running" ? "in progress…" : o.action === "test_cluster" && s.state === "skipped" ? "warning" : s.state}</Status>
                {s.detail && <span className="muted"> — {s.detail}</span>}
              </li>
            ))}
          </ol>
          {o.error && <pre className="error" style={{ margin: 0 }}>{o.error}</pre>}
        </details>
      ))}
    </div>
  );
}

/** Inputs -> read-only checks -> priced plan -> explicit approval -> create. */
type ClusterDisk = { name: string; size_gb: number | null; state: string | null; sku: string | null };
/** "sched 64 GB": CycleCloud names a node's disks <node>-<id>-<volume> */
const diskLabel = (d: ClusterDisk) => `${d.name.split("-").pop()} ${d.size_gb ?? "?"} GB`;

type Sched = "slurm" | "pbs";
const SCHED: Record<Sched, string> = { slurm: "Slurm", pbs: "OpenPBS" };
type Extra = { server?: string; clusters?: { name: string; spec: Record<string, unknown> }[] };

function CloudWizard({ what, prov, server, servers = [], scheduler, also, onCancel, onCreate, onNeedServer }: {
  what: "server" | "cluster"; prov: CloudProvisionerInfo; server?: CloudServer; servers?: CloudServer[];
  scheduler?: Sched; also?: Sched[];
  onCancel: () => void; onCreate: (name: string, spec: Record<string, unknown>, extra: Extra) => void;
  onNeedServer?: (scheduler: Sched) => void;
}) {
  // a cluster goes on a ready server: the one given, the only one, or the one picked here
  const ready = servers.filter((s) => s.state === "ready");
  const [serverName, setServerName] = useState(server?.name ?? ready[0]?.name ?? "");
  const host = server ?? ready.find((s) => s.name === serverName);
  // a server can come with clusters, created on it once it is ready
  const [with_, setWith] = useState<Record<Sched, boolean>>({ slurm: !!also?.includes("slurm"), pbs: !!also?.includes("pbs") });
  const [extraPlans, setExtraPlans] = useState<{ sched: Sched; plan: CloudPlan }[]>([]);
  // the subscription has its own picker; the rest of the inputs come from the schema
  const full = what === "server" ? prov.server_schema : prov.cluster_schema;
  const schema: JsonSchema = { ...full, properties: Object.fromEntries(
    Object.entries(full.properties ?? {}).filter(([k]) => k !== "subscription_id")) };
  const [name, setName] = useState(what === "server" ? "lab" : `${host?.name ?? "c"}-${scheduler ?? "slurm"}`);
  const [spec, setSpec] = useState<Record<string, unknown>>(() => ({ ...defaults(schema), ...(scheduler ? { scheduler } : {}) }));
  const [accounts, setAccounts] = useState<{ id: string; name: string; default: boolean; state: string }[] | null>(null);
  const [subscription, setSubscription] = useState("");
  useEffect(() => {
    if (what !== "server") return;
    api<{ id: string; name: string; default: boolean; state: string }[]>(`/cloud/accounts?kind=${prov.kind}`)
      .then((a) => { setAccounts(a); setSubscription(a.find((x) => x.default)?.id ?? a[0]?.id ?? ""); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [what, prov.kind]);
  const fullSpec = what === "server" && subscription ? { ...spec, subscription_id: subscription } : spec;
  const [checks, setChecks] = useState<CloudCheck[] | null>(null);
  const [plan, setPlan] = useState<CloudPlan | null>(null);
  const [approved, setApproved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { setPlan(null); setApproved(false); setChecks(null); setExtraPlans([]); }, [spec, subscription, name, serverName, with_]);
  const extras = (Object.keys(with_) as Sched[]).filter((k) => with_[k]);

  async function review() {
    setBusy(true); setError("");
    try {
      if (what === "server") {
        setChecks(await api<CloudCheck[]>("/cloud/preflight", { method: "POST",
          body: JSON.stringify({ kind: prov.kind, spec: fullSpec, name }) }));
      }
      setPlan(await api<CloudPlan>("/cloud/plan", { method: "POST",
        body: JSON.stringify({ kind: prov.kind, what, spec: fullSpec, server: host?.name, name }) }));
      if (what === "server") {
        // the clusters that come with it, priced before the server exists (its region and subscription)
        setExtraPlans(await Promise.all(extras.map(async (sched) => ({ sched, plan: await api<CloudPlan>("/cloud/plan", {
          method: "POST", body: JSON.stringify({ kind: prov.kind, what: "cluster", spec: { scheduler: sched },
            server_spec: { name, region: spec.region, subscription_id: subscription || null } }) }) }))));
      }
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  const blocked = checks?.some((c) => !c.ok && !c.fix.startsWith("accepted during")) ?? false;
  const total = plan?.hourly_usd == null || extraPlans.some((x) => x.plan.hourly_usd == null) ? null
    : plan.hourly_usd + extraPlans.reduce((a, x) => a + (x.plan.hourly_usd ?? 0), 0);
  if (what === "cluster" && !host) {
    return (
      <div className="card stack" style={{ gap: 10 }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 style={{ margin: 0 }}>New {prov.title} {SCHED[scheduler ?? "slurm"]} cluster</h2>
          <button className="ghost" onClick={onCancel}>Close</button>
        </div>
        <p style={{ margin: 0 }}>A cluster runs on an {prov.title} server, and none is ready
          {servers.length ? ` (${servers.map((s) => `${s.name}: ${s.state}`).join(", ")}; start a stopped one in the table below)` : ""}.</p>
        <div className="row"><button className="primary" onClick={() => onNeedServer?.(scheduler ?? "slurm")}>
          Create a server with {scheduler === "pbs" ? "an" : "a"} {SCHED[scheduler ?? "slurm"]} cluster</button></div>
      </div>
    );
  }
  return (
    <div className="card stack" style={{ gap: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{what === "server" ? `New ${prov.title} server`
          : `New ${prov.title} ${scheduler ? SCHED[scheduler] + " " : ""}cluster on ${host?.name}`}</h2>
        <button className="ghost" onClick={onCancel}>Close</button>
      </div>
      <label className="field">Name<input value={name} onChange={(e) => setName(e.target.value.toLowerCase())} maxLength={21}
        {...suggest([what === "server" ? "lab" : `${host?.name ?? "c"}-${scheduler ?? "slurm"}`])} /></label>
      {what === "cluster" && !server && ready.length > 1 && (
        <label className="field">Server
          <select value={serverName} onChange={(e) => setServerName(e.target.value)} aria-label="Server">
            {ready.map((s) => <option key={s.name} value={s.name}>{s.name} ({s.record.region})</option>)}
          </select>
        </label>
      )}
      {what === "server" && (
        <div className="row" style={{ gap: 16 }}>
          <span>Also create, once the server is ready:</span>
          {(["slurm", "pbs"] as Sched[]).map((k) => (
            <label key={k} className="row" style={{ gap: 6 }}>
              <input type="checkbox" checked={with_[k]} onChange={(e) => setWith({ ...with_, [k]: e.target.checked })} />
              {SCHED[k]} cluster <span className="muted">({name}-{k})</span>
            </label>
          ))}
        </div>
      )}
      {what === "server" && (
        <label className="field">Azure subscription (everything is created and billed here)
          <select value={subscription} onChange={(e) => setSubscription(e.target.value)} aria-label="Azure subscription">
            {(accounts ?? []).map((a) => (
              <option key={a.id} value={a.id} disabled={a.state !== "Enabled"}>
                {a.name} ({a.id}){a.default ? " — Azure CLI default" : ""}{a.state !== "Enabled" ? ` — ${a.state}` : ""}
              </option>))}
          </select>
          <span className="hint">From the Azure CLI login on the Simkivo server. The server keeps this subscription for
            everything it does later, even if the CLI default changes.</span>
        </label>
      )}
      <SchemaForm schema={schema} value={spec} onChange={setSpec} />
      <div className="row"><button disabled={busy || !name} onClick={review}>{busy ? "Checking…" : "Check and show the cost"}</button></div>
      {error && <pre className="error">{error}</pre>}
      {checks && (
        <table className="data" style={{ width: "auto" }}>
          <tbody>
            {checks.map((c) => (
              <tr key={c.name}><td><Status tone={c.ok ? "good" : "critical"}>{c.ok ? "OK" : "Needs action"}</Status></td><td>{c.name}</td>
                <td className="secondary" style={{ whiteSpace: "normal" }}>{c.detail}{c.fix && ` — ${c.fix}`}</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {plan && (
        <div className="stack" style={{ gap: 6 }}>
          <b>{plan.summary}</b>
          <table className="data" style={{ width: "auto" }}>
            <thead><tr><th>Resource</th><th>Size</th><th className="num">Count</th><th className="num">Price</th><th>Note</th></tr></thead>
            <tbody>
              {plan.items.map((i) => (
                <tr key={i.resource}><td>{i.resource}</td><td className="num">{i.sku}</td><td className="num">{fmt(i.count)}</td>
                  <td className="num">{i.unit === "hour" ? `${usd(i.unit_price)} / h` : "per month"}</td>
                  <td className="secondary" style={{ whiteSpace: "normal" }}>{i.note}</td></tr>
              ))}
            </tbody>
          </table>
          {extraPlans.map(({ sched, plan: xp }) => (
            <div key={sched} className="stack" style={{ gap: 4 }}>
              <b>{SCHED[sched]} cluster {name}-{sched}</b>
              <table className="data" style={{ width: "auto" }}>
                <tbody>
                  {xp.items.map((i) => (
                    <tr key={i.resource}><td>{i.resource}</td><td className="num">{i.sku}</td><td className="num">{fmt(i.count)}</td>
                      <td className="num">{i.unit === "hour" ? `${usd(i.unit_price)} / h` : "per month"}</td></tr>
                  ))}
                </tbody>
              </table>
              {xp.warnings.map((w) => <span key={w} className="error" style={{ fontSize: 13 }}>{w}</span>)}
            </div>
          ))}
          <span>At most <b className="num">{usd(extraPlans.length ? total : plan.hourly_usd)} per hour</b> while everything runs
            {extraPlans.length > 0 && " (server and clusters)"} (pay-as-you-go list prices).</span>
          <ol className="secondary" style={{ margin: 0, paddingLeft: 22, fontSize: 13 }}>{plan.steps.map((s) => <li key={s}>{s}</li>)}</ol>
          {plan.warnings.map((w) => <span key={w} className="error" style={{ fontSize: 13 }}>{w}</span>)}
          <label className="row" style={{ gap: 6 }}>
            <input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} />
            I approve creating these resources in Azure and their cost.
          </label>
          <div className="row">
            <button className="primary" disabled={!approved || blocked || (what === "server" && extras.length !== extraPlans.length)}
                    onClick={() => onCreate(name, fullSpec, what === "server"
                      ? { clusters: extras.map((k) => ({ name: `${name}-${k}`, spec: { scheduler: k } })) }
                      : { server: host?.name })}>
              {what === "server" ? (extras.length ? `Create server and ${extras.length} cluster${extras.length > 1 ? "s" : ""}` : "Create server")
                : "Create cluster"}</button>
            {blocked && <span className="error">Fix the checks above first.</span>}
          </div>
        </div>
      )}
    </div>
  );
}

/** Who may use (user) and manage (manager) a cluster: open to everyone, or only its members. */
function AccessPanel({ cluster, onClose, onSaved }: { cluster: string; onClose: () => void; onSaved: () => void }) {
  type Member = { type: "user" | "group"; principal: string; role: "user" | "manager" };
  type Access = { restricted: boolean; members: Member[] };
  const [acc, setAcc] = useState<Access | null>(null);
  const [dir, setDir] = useState<{ users: { id: string; name: string }[]; groups: string[] }>({ users: [], groups: [] });
  const [add, setAdd] = useState<Member>({ type: "user", principal: "", role: "user" });
  const [error, setError] = useState("");
  useEffect(() => {
    api<Access>(`/clusters/${cluster}/access`).then(setAcc).catch((e) => setError(String(e)));
    api<typeof dir>("/directory").then(setDir).catch(() => {});
  }, [cluster]);
  async function save(next: Access) {
    const before = acc;
    setAcc(next);  // shown at once; put back if the server refuses it
    try {
      setAcc(await api<Access>(`/clusters/${cluster}/access`, { method: "PUT", body: JSON.stringify(next) }));
      setError(""); onSaved();
    } catch (e) { setAcc(before); setError(e instanceof Error ? e.message : String(e)); }
  }
  const options = add.type === "user" ? dir.users.map((u) => u.id) : dir.groups;
  const listId = `access-${cluster}`;
  if (!acc) return <div className="card">{error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>}</div>;
  return (
    <div className="stack" style={{ gap: 8, borderTop: "1px solid var(--border)", paddingTop: 10 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <b>Access</b>
        <button className="ghost" onClick={onClose}>Close</button>
      </div>
      <div className="row" style={{ gap: 16 }}>
        <label className="row" style={{ gap: 6 }}>
          <input type="radio" name={`${listId}-mode`} checked={!acc.restricted} onChange={() => save({ ...acc, restricted: false })} />
          Everyone signed in may run on it</label>
        <label className="row" style={{ gap: 6 }}>
          <input type="radio" name={`${listId}-mode`} checked={acc.restricted} onChange={() => save({ ...acc, restricted: true })} />
          Only the members below</label>
      </div>
      <span className="secondary" style={{ fontSize: 13 }}>
        Users run on the cluster and open its terminal. Managers also start and stop it, deploy solvers, change its
        settings and this list. Administrators may do everything on every cluster. Runs already queued keep running
        when someone is removed.
      </span>
      {acc.members.length > 0 && (
        <table className="data" style={{ width: "auto" }}>
          <tbody>
            {acc.members.map((m) => (
              <tr key={`${m.type}:${m.principal}`}>
                <td className="secondary">{m.type}</td><td>{m.principal}</td>
                <td><select aria-label={`Role of ${m.principal} on ${cluster}`} value={m.role}
                            onChange={(e) => save({ ...acc, members: acc.members.map((x) => (x === m ? { ...x, role: e.target.value as Member["role"] } : x)) })}>
                  <option value="user">user</option><option value="manager">manager</option></select></td>
                <td><button className="link" onClick={() => save({ ...acc, members: acc.members.filter((x) => x !== m) })}>Remove</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="row" style={{ gap: 8 }}>
        <select aria-label="Member type" value={add.type} onChange={(e) => setAdd({ ...add, type: e.target.value as Member["type"], principal: "" })}>
          <option value="user">User</option><option value="group">Group</option></select>
        <input list={listId} aria-label="Member name" placeholder={add.type === "user" ? "login name" : "group"}
               value={add.principal} onChange={(e) => setAdd({ ...add, principal: e.target.value })} />
        <datalist id={listId}>{options.map((o) => <option key={o} value={o} />)}</datalist>
        <select aria-label="Member role" value={add.role} onChange={(e) => setAdd({ ...add, role: e.target.value as Member["role"] })}>
          <option value="user">user</option><option value="manager">manager</option></select>
        <button className="primary" disabled={!add.principal.trim()}
                onClick={() => { save({ ...acc, members: [...acc.members, { ...add, principal: add.principal.trim() }] }); setAdd({ ...add, principal: "" }); }}>Add</button>
      </div>
      {error && <p className="error" style={{ margin: 0 }}>{error}</p>}
    </div>
  );
}

function ClusterCard({ c, ops, onChanged, onOperation, onEdit, terminal, term, onTerminal }: {
  c: Cluster; ops: Operation[]; onEdit?: () => void; onChanged: () => void; onOperation: (o: Promise<Operation>) => void; terminal: boolean;
  term: TerminalConfig | null; onTerminal: () => void;
}) {
  const [state, setState] = useState<ProviderState | null>(null);
  const [disks, setDisks] = useState<ClusterDisk[] | null>(null);
  useEffect(() => {
    if (c.provider === "onprem" || c.source !== "db") return;
    api<ClusterDisk[]>(`/clusters/${c.name}/disks`).then(setDisks).catch(() => setDisks(null));
  }, [c.name, c.provider, c.source, c.cloud_status?.state]);
  const [items, setItems] = useState<CheckItem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const cloud = c.provider !== "onprem";
  const cs = c.cloud_status;
  const manage = c.role === "manager" || c.role === "admin";
  const [access, setAccess] = useState(false);
  const [account, setAccount] = useState(false);
  const mine = term?.accounts?.[c.name];
  const canSwitch = !!term?.can_be_personal?.includes(c.name);
  const [broken, setBroken] = useState(false);  // the check itself could not run

  useEffect(() => {
    if (cloud) api<ProviderState>(`/clusters/${c.name}/state`).then(setState).catch(() => {});
  }, [c.name, cloud]);

  async function check() {
    setBusy(true); setError(""); setItems(null); setBroken(false);
    try { setItems(await api<CheckItem[]>(`/clusters/${c.name}/check`)); }
    catch (e) { setError(String(e)); setBroken(true); }
    finally { setBusy(false); }
  }
  async function remove() {
    if (!confirm(cloud && c.source === "db"
      ? `Delete cluster ${c.name}? CycleCloud deletes its nodes and its disks${disks?.length ? ` (${disks.map(diskLabel).join(", ")})` : ""}: `
        + "the files on them (/shared: home and job directories) are lost. To keep them, Stop the cluster instead: "
        + "the disks are attached again when it starts."
                                            : `Remove cluster ${c.name} from Simkivo?`)) return;
    if (cloud && c.source === "db") onOperation(api<Operation>(`/cloud/clusters/${c.name}`, { method: "DELETE" }));
    else {
      try { await api(`/clusters/${c.name}`, { method: "DELETE" }); onChanged(); }
      catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    }
  }

  const count = (st: CheckItem["status"]) => items?.filter((i) => i.status === st).length ?? 0;
  const fails = count("fail");
  const last = items ? { at: null, fail: fails, warn: count("warn") } : c.last_check;
  // your newest test job, unless the settings changed since
  const test = ops.find((o) => o.action === "test_cluster" && o.target === c.name
    && !(c.changed_at && Date.parse(o.created_at) < Date.parse(c.changed_at)));
  const down = cloud && state !== null && state.state !== "READY";  // stopped: earlier results say nothing now
  const checkTone: Tone = busy ? "busy" : broken ? "critical" : !last ? "neutral" : last.fail ? "critical" : last.warn ? "warning" : "good";
  const checkText = busy ? "Checking…" : broken ? "Check failed" : !last ? "Not checked" : last.fail ? `Check: ${last.fail} failed`
    : last.warn ? `Check: ${last.warn} warning${last.warn > 1 ? "s" : ""}` : "Check passed";
  const testTone = test && tone(test.state);
  const whole: Tone = down ? "neutral" : checkTone === "critical" || testTone === "critical" ? "critical"
    : testTone === "good" ? "good" : checkTone === "busy" ? "neutral" : checkTone;  // the test job outweighs login-node warnings
  return (
    <div className="card stack" data-tone={whole} style={{ gap: 10 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <div className="row" style={{ gap: 14 }}>
            <h2 style={{ margin: 0 }}>{c.name}</h2>
            <Status tone={checkTone} title={last?.at ? `checked ${ago(last.at)}` : undefined}>{checkText}</Status>
            {test && testTone && <Status tone={testTone} title={`${ago(test.created_at)}${test.error ? `: ${test.error}` : ""}`}>
              {test.state === "succeeded" ? "Test job passed" : test.state === "running" ? "Test job running" : `Test job ${test.state}`}</Status>}
          </div>
          <div className="row secondary" style={{ gap: 14, fontSize: 13 }}>
            <span>{PROVIDER[c.provider] ?? c.provider}</span>
            <span>{SCHEDULER[c.scheduler] ?? c.scheduler}</span>
            <span className="num">{c.host}</span>
            {c.defaults.queue && <span>queue {c.defaults.queue}</span>}
            <span className="num">walltime {c.defaults.walltime}</span>
            {c.price_per_core_hour != null && <span className="num">${c.price_per_core_hour} / core-hour</span>}
            <span className="muted">{c.source === "yaml" ? "clusters.yaml" : "added in Simkivo"}</span>
            <span title={c.restricted ? "Only its members and administrators see this cluster" : "Every signed-in user may run on it"}>
              {c.restricted ? "members only" : "open to everyone"}{c.role !== "user" && ` · you: ${c.role}`}</span>
          </div>
          {c.description && <div className="muted" style={{ fontSize: 13 }}>{c.description}</div>}
          {disks && disks.length > 0 && (
            <div className="secondary" style={{ fontSize: 13 }}
                 title="Persistent disks: kept while the cluster is stopped and attached again when it starts; deleted by CycleCloud with the cluster">
              Disks: {disks.map(diskLabel).join(", ")} · kept while stopped, reused when started</div>)}
        </div>
        <div className="row">
          {cloud && manage && <button onClick={() => onOperation(api<Operation>(`/clusters/${c.name}/start`, { method: "POST" }))}>Start</button>}
          {cloud && manage && <button onClick={() => onOperation(api<Operation>(`/clusters/${c.name}/stop`, { method: "POST" }))}>Stop</button>}
          {terminal && <button title={mine?.personal && !mine.verified ? "Set up your account under Terminal account first"
                                 : "Open a shell on the scheduler node in a new tab (SSH; the session is recorded)"}
                               disabled={mine?.personal && !mine.verified}
                               onClick={() => openTerminal(c.name)}>Terminal</button>}
          {terminal && mine?.personal && term?.admin_shell && <button title="Open a shell of the cluster's shared account (administrators only; recorded and in the audit trail)"
                               onClick={() => openTerminal(c.name, undefined, undefined, true)}>Administrator shell</button>}
          {(mine?.personal || canSwitch) && <button aria-expanded={account} onClick={() => setAccount(!account)}>Terminal account</button>}
          <button onClick={check} disabled={busy}>{busy ? "Checking…" : "Run check"}</button>
          {manage && <button title="Copy the solver wrappers to the cluster and install OpenCourant there"
            onClick={() => onOperation(api<Operation>(`/clusters/${c.name}/deploy-solvers`,
              { method: "POST", body: JSON.stringify({ opencourant: true }) }))}>Deploy solvers</button>}
          {manage && <button title="Run a job of at most 5 minutes: MPI across nodes, OpenFOAM and OpenCourant on the compute nodes"
            onClick={() => onOperation(api<Operation>(`/clusters/${c.name}/test-job`, { method: "POST" }))}>Test job</button>}
          {onEdit && c.source === "db" && !cloud && <button onClick={onEdit}>Edit</button>}
          {manage && <button aria-expanded={access} onClick={() => setAccess(!access)}>Access</button>}
          {c.source === "db" && c.role === "admin" && <button className="ghost" onClick={remove}>Delete</button>}
        </div>
      </div>
      {cloud && (
        <div className="secondary" style={{ fontSize: 13 }}>
          Cloud state: {state || cs ? <Status tone={tone((state ?? cs)!.state)}><b>{(state ?? cs)!.state}</b></Status> : "…"}
          {state?.error && <span className="error"> — {state.error}</span>}
          {cs && (cs.busy ? <span> · runs in progress</span>
            : cs.idle_minutes != null && <span> · idle {cs.idle_minutes} min</span>)}
          {cs?.auto_stop_idle_minutes ? (cs.stops_in_minutes != null && !cs.busy && state?.state === "READY"
            ? <span> · stops in {cs.stops_in_minutes} min if still idle</span>
            : <span> · stops after {cs.auto_stop_idle_minutes} idle min</span>)
            : <span className="error"> · no idle stop</span>}
        </div>
      )}
      {c.load && <LoadLine load={c.load} name={c.name} />}
      {account && <TerminalAccount cluster={c.name} info={mine} canSwitch={canSwitch} onChanged={onTerminal} />}
      {access && <AccessPanel cluster={c.name} onClose={() => setAccess(false)} onSaved={onChanged} />}
      {error && <pre className="error">{error}</pre>}
      {items && (
        <>
          <p className="notice" data-tone={fails ? "critical" : "good"} style={{ margin: 0 }}>
            {fails ? `${fails} check${fails > 1 ? "s" : ""} failed: jobs will not run until fixed.` : "Ready for jobs."}
          </p>
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>Check</th><th>Result</th><th>Detail</th></tr></thead>
              <tbody>
                {items.map((i) => (
                  <tr key={i.name}>
                    <td>{i.name}</td>
                    <td><Status tone={CHECK[i.status].tone}>{CHECK[i.status].label}</Status></td>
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

const LOAD_TONE: Record<ClusterLoad["status"], Tone> = {
  ok: "good", partial: "warning", down: "critical", unreachable: "critical", unknown: "neutral",
  stopped: "neutral", stopping: "neutral", starting: "neutral",
};

/** Nodes, free CPUs, waiting jobs and installed solvers, as the cluster monitor last read them. */
function LoadLine({ load, name }: { load: ClusterLoad; name: string }) {
  const [l, setL] = useState(load);
  const [busy, setBusy] = useState(false);
  useEffect(() => setL(load), [load]);
  async function refresh() {
    setBusy(true);
    try { setL(await api<ClusterLoad>(`/clusters/${name}/load`, { method: "POST" })); } catch { /* keep the last reading */ }
    finally { setBusy(false); }
  }
  if (!l.checked_at) return <div className="muted" style={{ fontSize: 13 }}>Load: not read yet</div>;
  const reading = l.nodes_total != null;
  return (
    <div className="row secondary" style={{ gap: 14, fontSize: 13 }} title={l.note || undefined}>
      <Status tone={LOAD_TONE[l.status]} title={l.since ? `since ${ago(l.since)}` : undefined}>{l.status}</Status>
      {reading && <span className="num">nodes {l.nodes_up}/{l.nodes_total}</span>}
      {reading && <span className="num">free CPUs {Math.round((l.cpus_free ?? 0) * 10) / 10} of {Math.round((l.cpus_total ?? 0) * 10) / 10}</span>}
      {l.free_ranks.length > 0 && <span className="num" title="MPI ranks each node can start now">free ranks {l.free_ranks.join(" + ")}</span>}
      {l.pending_jobs != null && <span className="num">{l.pending_jobs} waiting in its queue</span>}
      <span className="num">{l.simkivo_active} Simkivo run{l.simkivo_active === 1 ? "" : "s"} active</span>
      {l.solvers && <span>solvers {l.solvers.length ? l.solvers.join(", ") : "none"}</span>}
      {l.error && <span className="error">{l.error}</span>}
      {!l.complete && <span className="muted">partly from its settings</span>}
      <span className="muted">read {ago(l.checked_at)}</span>
      <button className="ghost" onClick={refresh} disabled={busy}>{busy ? "Reading…" : "Read now"}</button>
    </div>
  );
}
