"use client";

import { useEffect, useState } from "react";
import Status, { type Tone } from "@/components/Status";
import { api } from "@/lib/api";

interface Queue {
  name: string; default: boolean; up: boolean; nodes: number | null; cores_per_node: number | null;
  cpus_per_node: number | null; memory_mb: number | null; max_walltime_s: number | null;
}
interface Discovery {
  scheduler: "slurm" | "pbs"; version: string; host: string; arch: string; os: string; queues: Queue[];
  modules: string[]; openfoam: string[]; accounts: string[]; warnings: string[];
}
interface HostKey { host: string; port: number; type: string; fingerprint: string; changed: boolean }
type Probe = { status: "ok"; discovery: Discovery } | { status: "host_key"; host_key: HostKey }
  | { status: "error"; error: string; hint: string };
type Config = Record<string, unknown> & { transport?: Record<string, unknown>; defaults?: Record<string, unknown>; env?: Record<string, string> };

const EMPTY = {
  name: "", description: "", scheduler: "", host: "", user: "", port: "22", key_file: "~/.ssh/id_ed25519", jump_host: "",
  queue: "", tasks: "", nodes: "", walltime: "04:00:00", account: "", options: "",
  workdir_root: "~/simkivo-jobs", solvers_root: "~/simkivo-solvers", openfoam: "", modules: "", mpirun: "", setup: "", env: "",
  parallel: "", price: "",
};
type Form = typeof EMPTY;

const lines = (t: string) => t.split("\n").map((x) => x.trim()).filter(Boolean);
const num = (t: string) => (t.trim() ? Number(t) : null);
const str = (v: unknown) => (v == null ? "" : String(v));
const OWN_ENV = ["OPENFOAM_ROOT", "SIMKIVO_MPIRUN_FLAGS"];

function fromConfig(name: string, c: Config): Form {
  const t = c.transport ?? {}, d = c.defaults ?? {}, env = c.env ?? {};
  return {
    name, description: str(c.description), scheduler: str(c.scheduler), host: str(t.host), user: str(t.user), port: str(t.port ?? 22),
    key_file: str(t.key_file), jump_host: str(t.jump_host), queue: str(d.queue), tasks: str(c.max_tasks_per_node), nodes: str(c.max_nodes),
    walltime: str(d.walltime), account: str(d.account), options: ((d.options as string[]) ?? []).join("\n"),
    workdir_root: str(c.workdir_root), solvers_root: str(c.solvers_root), openfoam: env.OPENFOAM_ROOT ?? "",
    modules: ((c.modules as string[]) ?? []).join(" "), mpirun: env.SIMKIVO_MPIRUN_FLAGS ?? "",
    setup: ((c.setup as string[]) ?? []).join("\n"),
    env: Object.entries(env).filter(([k]) => !OWN_ENV.includes(k)).map(([k, v]) => `${k}=${v}`).join("\n"),
    parallel: str(c.array_max_parallel), price: str(c.price_per_core_hour),
  };
}

const transport = (f: Form, base: Config) => ({
  ...base.transport, type: "ssh", host: f.host.trim(), user: f.user.trim(), port: Number(f.port) || 22,
  key_file: f.key_file.trim() || null, jump_host: f.jump_host.trim() || null,
});

/** The form's settings over `base` (an edited cluster keeps what the form does not show). */
function toConfig(f: Form, base: Config): Config {
  const extra = Object.fromEntries(lines(f.env).map((l) => {
    const i = l.indexOf("=");
    if (i < 1) throw new Error(`Environment variables: one NAME=value per line (got "${l}")`);
    return [l.slice(0, i).trim(), l.slice(i + 1)];
  }));
  return {
    ...base, scheduler: f.scheduler, description: f.description, transport: transport(f, base),
    workdir_root: f.workdir_root, solvers_root: f.solvers_root,
    defaults: { ...base.defaults, queue: f.queue || null, walltime: f.walltime, account: f.account.trim() || null, options: lines(f.options) },
    modules: f.modules.split(/[\s,]+/).filter(Boolean), setup: lines(f.setup),
    env: { ...extra, SIMKIVO_MPIRUN_FLAGS: f.mpirun, ...(f.openfoam.trim() ? { OPENFOAM_ROOT: f.openfoam.trim() } : {}) },
    max_tasks_per_node: num(f.tasks), max_nodes: num(f.nodes), array_max_parallel: num(f.parallel), price_per_core_hour: num(f.price),
  };
}

const limit = (s: number | null) => (s == null ? "no time limit" : `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} h`);
const seconds = (w: string) => {
  const m = w.trim().match(/^(?:(\d+)-)?(\d+):(\d+):(\d+)$/);
  return m ? Number(m[1] ?? 0) * 86400 + Number(m[2]) * 3600 + Number(m[3]) * 60 + Number(m[4]) : null;
};
const queueText = (q: Queue) => [q.name + (q.default ? " (default)" : ""), q.up ? "" : "closed", q.nodes == null ? "" : `${q.nodes} nodes`,
  q.cores_per_node ? `${q.cores_per_node} cores` : "", q.memory_mb ? `${Math.round(q.memory_mb / 1024)} GB` : "", limit(q.max_walltime_s)]
  .filter(Boolean).join(" · ");

function withQueue(f: Form, q: Queue | undefined): Form {
  if (!q) return f;
  const w = seconds(f.walltime);
  const over = q.max_walltime_s != null && w != null && w > q.max_walltime_s;
  const h = Math.floor((q.max_walltime_s ?? 0) / 3600), m = Math.floor(((q.max_walltime_s ?? 0) % 3600) / 60);
  return { ...f, queue: q.name, tasks: str(q.cores_per_node) || f.tasks, nodes: str(q.nodes || "") || f.nodes,
           walltime: over ? `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:00` : f.walltime };
}

/** Connect an existing Slurm or PBS cluster over SSH, or edit one connected here: test the login,
    confirm its host key, then fill the settings from what the scheduler reports. */
export default function ClusterForm({ edit, onCancel, onDone }: { edit?: string; onCancel: () => void; onDone: () => void }) {
  const [f, setF] = useState<Form>(EMPTY);
  const [base, setBase] = useState<Config>({});
  const [probe, setProbe] = useState<Probe | null>(null);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  const found = probe?.status === "ok" ? probe.discovery : null;

  useEffect(() => {
    if (edit) api<{ config: Config }>(`/clusters/${edit}/config`)
      .then((r) => { setBase(r.config); setF(fromConfig(edit, r.config)); }).catch((e) => setError(String(e)));
  }, [edit]);

  const set = (k: keyof Form) => (e: { target: { value: string } }) => {
    setF({ ...f, [k]: e.target.value });
    if (["host", "user", "port", "key_file", "jump_host"].includes(k)) setProbe(null);  // another login: test again
  };

  async function attempt(work: () => Promise<void>) {
    setBusy(true); setError("");
    try { await work(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  const connect = () => attempt(async () => {
    setProbe(null); setTesting(true);
    const r = await api<Probe>("/cluster-connect/probe", { method: "POST", body: JSON.stringify({ transport: transport(f, base) }) })
      .catch((e): Probe => ({ status: "error", error: e instanceof Error ? e.message : String(e), hint: "" }))
      .finally(() => setTesting(false));
    setProbe(r);
    if (r.status !== "ok") return;
    const d = r.discovery;
    // fill in a new cluster; an edited one keeps its settings
    if (edit) setF((p) => ({ ...p, scheduler: d.scheduler }));
    else setF((p) => withQueue({ ...p, scheduler: d.scheduler, openfoam: p.openfoam || (d.openfoam[0] ?? ""),
      modules: p.modules || (d.modules.find((m) => /openmpi/i.test(m)) ?? ""), account: p.account || (d.accounts.length === 1 ? d.accounts[0] : "") },
      d.queues.find((q) => q.default) ?? d.queues[0]));
  });
  const trust = (fingerprint: string) => attempt(async () => {
    await api("/cluster-connect/trust", { method: "POST", body: JSON.stringify({ transport: transport(f, base), fingerprint }) });
    await connect();
  });
  const save = () => attempt(async () => {
    await api(edit ? `/clusters/${edit}` : "/clusters", { method: edit ? "PUT" : "POST",
      body: JSON.stringify({ name: f.name, config: toConfig(f, base) }) });
    onDone();
  });

  const key = probe?.status === "host_key" ? probe.host_key : null;
  const [tone, word]: [Tone, string] = testing ? ["busy", "Connecting…"] : !probe ? ["neutral", "Not tested"]
    : probe.status === "ok" ? ["good", "Connected"] : probe.status === "error" ? ["critical", "Connection failed"]
    : probe.host_key.changed ? ["critical", "Host key changed"] : ["warning", "Confirm the host key"];
  const input = (k: keyof Form, label: string, props: React.InputHTMLAttributes<HTMLInputElement> = {}) =>
    <label className="field">{label}<input value={f[k]} onChange={set(k)} {...props} /></label>;
  const area = (k: keyof Form, label: string, placeholder: string) =>
    <label className="field">{label}<textarea rows={3} cols={34} value={f[k]} onChange={set(k)} placeholder={placeholder} /></label>;

  return (
    <div className="card stack" style={{ gap: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{edit ? `Edit ${edit}` : "Connect a Slurm or PBS cluster"}</h2>
        <button className="ghost" onClick={onCancel}>Close</button>
      </div>
      <div className="row" style={{ gap: 12, alignItems: "flex-start" }}>
        {input("host", "Login node", { placeholder: "hpc.example.com" })}
        {input("user", "User")}
        {input("port", "Port", { style: { width: 70 }, inputMode: "numeric" })}
        {input("key_file", "Key file on the server (empty: ssh-agent)", { size: 26 })}
        {input("jump_host", "Jump host (optional)", { placeholder: "user@bastion:22" })}
        <div className="stack" style={{ gap: 4, paddingTop: 22 }}>{/* level with the inputs, under their labels */}
          <button className={probe ? "" : "primary"} data-tone={probe ? tone : undefined}
                  disabled={busy || !f.host.trim() || !f.user.trim()} onClick={connect}>Test connection</button>
          <span role="status"><Status tone={tone}>{word}</Status></span>
        </div>
      </div>
      {key && (
        <div className="stack notice" data-tone={tone} role="alert" style={{ gap: 8 }}>
          {key.changed
            ? <span className="error">The key of {key.host} is not the one in known_hosts. Find out why (reinstalled, or another machine
                answering) and remove the old entry on the server with <code>ssh-keygen -R</code> before connecting.</span>
            : <span>First connection to <b>{key.host}:{key.port}</b>. Compare this {key.type} fingerprint with the one your
                administrator gives:</span>}
          <code>{key.fingerprint}</code>
          {!key.changed && <div className="row"><button className="primary" disabled={busy} onClick={() => trust(key.fingerprint)}>
            The fingerprint matches: trust this host</button></div>}
        </div>
      )}
      {probe?.status === "error" && <p className="notice" data-tone="critical" role="alert" style={{ margin: 0 }}><b>{probe.error}</b>{probe.hint && <><br />{probe.hint}</>}</p>}
      {found && (
        <p className="notice" data-tone={found.warnings.length ? "warning" : "good"} style={{ margin: 0 }}><b>Connected.</b> {found.version} on {found.host} ({found.os}, {found.arch}).
          {found.warnings.map((w) => <span key={w}><br />{w}</span>)}</p>
      )}

      {(found || edit) && (
        <>
          <div className="row" style={{ gap: 12 }}>
            {!edit && input("name", "Name", { placeholder: "lab-hpc" })}
            <label className="field">Scheduler<select value={f.scheduler} onChange={set("scheduler")} disabled={!!found}>
              <option value="slurm">Slurm</option><option value="pbs">PBS</option></select></label>
            {found && found.queues.length > 0
              ? <label className="field">Queue<select value={f.queue} onChange={(e) => {
                  const q = found.queues.find((x) => x.name === e.target.value);
                  setF(q ? withQueue(f, q) : { ...f, queue: e.target.value });
                }}>
                  {!found.queues.some((q) => q.name === f.queue) && <option value={f.queue}>{f.queue || "scheduler default"}</option>}
                  {found.queues.map((q) => <option key={q.name} value={q.name}>{queueText(q)}</option>)}</select></label>
              : input("queue", "Queue")}
            {input("tasks", "MPI ranks per node", { type: "number", min: 1 })}
            {input("nodes", "Nodes per job, at most", { type: "number", min: 1 })}
            {input("walltime", "Walltime", { style: { width: 100 } })}
          </div>
          <div className="row" style={{ gap: 12 }}>
            {input("workdir_root", "Job directory (shared with the compute nodes)", { size: 34 })}
            {input("solvers_root", "Solvers directory (shared)", { size: 34 })}
            {input("openfoam", "OpenFOAM (optional)", { size: 34, list: "cf-foam", placeholder: "/apps/OpenFOAM/OpenFOAM-v2606" })}
            {input("modules", "Modules to load", { size: 26, list: "cf-modules", placeholder: "openmpi/4.1.5" })}
            <datalist id="cf-foam">{found?.openfoam.map((m) => <option key={m} value={m} />)}</datalist>
            <datalist id="cf-modules">{found?.modules.map((m) => <option key={m} value={m} />)}</datalist>
          </div>
          <details open={!!edit}>
            <summary>More settings</summary>
            <div className="row" style={{ gap: 12, marginTop: 8, alignItems: "flex-start" }}>
              {input("description", "Description", { size: 30 })}
              {input("account", "Account / project", { list: "cf-accounts" })}
              <datalist id="cf-accounts">{found?.accounts.map((m) => <option key={m} value={m} />)}</datalist>
              {input("mpirun", "Extra mpirun flags", { placeholder: "--bind-to core" })}
              {input("parallel", "Designs of a study at once", { type: "number", min: 1 })}
              {input("price", "USD per core-hour", { type: "number", min: 0, step: "any" })}
              {area("options", "Scheduler options, one per line", f.scheduler === "pbs" ? "-l place=scatter:excl" : "--qos=long\n--exclusive")}
              {area("setup", "Shell lines before every job", "source /etc/profile.d/modules.sh")}
              {area("env", "Environment variables", "NAME=value")}
            </div>
          </details>
          <div className="row">
            <button className="primary" disabled={busy || !f.name || !f.scheduler} onClick={save}>{edit ? "Save" : "Add cluster"}</button>
            {!edit && <span className="muted" style={{ fontSize: 13 }}>Then use Deploy solvers and Test job on its card.</span>}
          </div>
        </>
      )}
      {error && <pre className="error" style={{ margin: 0 }}>{error}</pre>}
    </div>
  );
}
