"use client";

import { useEffect, useState } from "react";
import Status, { type Tone } from "@/components/Status";
import { suggest } from "@/components/TabComplete";
import { api } from "@/lib/api";

interface Queue {
  name: string; default: boolean; up: boolean; nodes: number | null; cores_per_node: number | null;
  cpus_per_node: number | null; memory_mb: number | null; max_walltime_s: number | null;
}
type Scheduler = "slurm" | "pbs" | "kubernetes";
interface Kube {
  context: string; namespace: string; contexts: string[]; claims: string[]; nodes: number | null; cpus_per_node: number | null;
  memory_mb: number | null; arch: string | null; denied: string[]; multi_node: boolean; uid: number | null; gid: number | null;
}
interface Discovery {
  scheduler: Scheduler; schedulers: Scheduler[]; kubernetes: Kube | null; version: string; host: string; arch: string; os: string; queues: Queue[];
  modules: string[]; openfoam: string[]; accounts: string[]; warnings: string[];
}
interface HostKey { host: string; port: number; type: string; fingerprint: string; changed: boolean }
type Probe = { status: "ok"; discovery: Discovery } | { status: "host_key"; host_key: HostKey }
  | { status: "error"; error: string; hint: string; schedulers?: Scheduler[] };
type Config = Record<string, unknown> & { kubernetes?: Record<string, unknown> | null; transport?: Record<string, unknown>; defaults?: Record<string, unknown>; env?: Record<string, string> };

const EMPTY = {
  name: "", description: "", scheduler: "", host: "", user: "", port: "22", key_file: "~/.ssh/id_ed25519", jump_host: "",
  queue: "", tasks: "", nodes: "", walltime: "04:00:00", account: "", options: "",
  workdir_root: "~/simkivo-jobs", solvers_root: "~/simkivo-solvers", openfoam: "", modules: "", mpirun: "", setup: "", env: "",
  parallel: "", price: "",
  kubeconfig: "", context: "", namespace: "", image: "", pull_secret: "", pvc: "", mount_path: "", uid: "", gid: "", cpus_per_rank: "",
  node_selector: "",
};
export const SCHEDULER: Record<string, string> = { slurm: "Slurm", pbs: "PBS", kubernetes: "Kubernetes" };
type Form = typeof EMPTY;
// filled in from one scheduler, wrong for another on the same host
const FROM_SCHEDULER = { queue: "", tasks: "", nodes: "", account: "", options: "", openfoam: "", modules: "" };

// what Tab completes besides the values of the connected clusters; the other placeholders are only examples
const USUAL: Partial<Record<keyof Form, string[]>> = {
  kubeconfig: ["~/.kube/simkivo.yaml"], namespace: ["simkivo"], mount_path: ["/shared/k8s"], mpirun: ["--bind-to core"],
  setup: ["source /etc/profile.d/modules.sh"],
};

const lines = (t: string) => t.split("\n").map((x) => x.trim()).filter(Boolean);
const num = (t: string) => (t.trim() ? Number(t) : null);
const str = (v: unknown) => (v == null ? "" : String(v));
const OWN_ENV = ["OPENFOAM_ROOT", "SIMKIVO_MPIRUN_FLAGS"];

const pairText = (o: Record<string, string>) => Object.entries(o).map(([k, v]) => `${k}=${v}`).join("\n");
const pairs = (text: string, what: string) => Object.fromEntries(lines(text).map((l) => {
  const i = l.indexOf("=");
  if (i < 1) throw new Error(`${what}: one NAME=value per line (got "${l}")`);
  return [l.slice(0, i).trim(), l.slice(i + 1)];
}));

function fromConfig(name: string, c: Config): Form {
  const t = c.transport ?? {}, d = c.defaults ?? {}, env = c.env ?? {}, k = c.kubernetes ?? {};
  return {
    name, description: str(c.description), scheduler: str(c.scheduler), host: str(t.host), user: str(t.user), port: str(t.port ?? 22),
    key_file: str(t.key_file), jump_host: str(t.jump_host), queue: str(d.queue), tasks: str(c.max_tasks_per_node), nodes: str(c.max_nodes),
    walltime: str(d.walltime), account: str(d.account), options: ((d.options as string[]) ?? []).join("\n"),
    workdir_root: str(c.workdir_root), solvers_root: str(c.solvers_root), openfoam: env.OPENFOAM_ROOT ?? "",
    modules: ((c.modules as string[]) ?? []).join(" "), mpirun: env.SIMKIVO_MPIRUN_FLAGS ?? "",
    setup: ((c.setup as string[]) ?? []).join("\n"),
    env: pairText(Object.fromEntries(Object.entries(env).filter(([name]) => !OWN_ENV.includes(name)))),
    parallel: str(c.array_max_parallel), price: str(c.price_per_core_hour),
    kubeconfig: str(k.kubeconfig), context: str(k.context), namespace: str(k.namespace), image: str(k.image),
    pull_secret: str(k.image_pull_secret), pvc: str(k.pvc), mount_path: str(k.mount_path), uid: str(k.run_as_user), gid: str(k.run_as_group),
    cpus_per_rank: str(k.cpus_per_rank), node_selector: pairText((k.node_selector as Record<string, string>) ?? {}),
  };
}

const transport = (f: Form, base: Config) => ({
  ...base.transport, type: "ssh", host: f.host.trim(), user: f.user.trim(), port: Number(f.port) || 22,
  key_file: f.key_file.trim() || null, jump_host: f.jump_host.trim() || null,
});

const access = (f: Form) => ({ kubeconfig: f.kubeconfig.trim() || null, context: f.context.trim() || null, namespace: f.namespace.trim() || null });

/** The form's settings over `base` (an edited cluster keeps what the form does not show). */
function toConfig(f: Form, base: Config): Config {
  const extra = pairs(f.env, "Environment variables");
  const kube = f.scheduler === "kubernetes";
  return {
    ...base, kubernetes: kube ? {
      ...base.kubernetes, ...access(f), image: f.image.trim(), image_pull_secret: f.pull_secret.trim() || null, pvc: f.pvc.trim(),
      mount_path: f.mount_path.trim(), run_as_user: num(f.uid), run_as_group: num(f.gid), cpus_per_rank: num(f.cpus_per_rank) ?? 1,
      node_selector: pairs(f.node_selector, "Node labels"),
    } : null, scheduler: f.scheduler, description: f.description, transport: transport(f, base),
    workdir_root: f.workdir_root, solvers_root: f.solvers_root,
    defaults: { ...base.defaults, queue: (!kube && f.queue) || null, walltime: f.walltime, account: f.account.trim() || null, options: lines(f.options) },
    modules: f.modules.split(/[\s,]+/).filter(Boolean), setup: lines(f.setup),
    env: { ...extra, SIMKIVO_MPIRUN_FLAGS: f.mpirun, ...(f.openfoam.trim() ? { OPENFOAM_ROOT: f.openfoam.trim() } : {}) },
    max_tasks_per_node: num(f.tasks), max_nodes: num(f.nodes) ?? (kube ? 1 : null), array_max_parallel: num(f.parallel), price_per_core_hour: num(f.price),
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

/** A new Kubernetes cluster's settings from what its API reports. */
function withKube(f: Form, k: Kube, arch: string): Form {
  const amd = (k.arch ?? arch).match(/amd64|x86/);  // hardware threads: about two per core
  const per = f.cpus_per_rank || (amd ? "1.9" : "0.95");
  return { ...f, context: k.context, namespace: k.namespace, pvc: f.pvc || (k.claims.length === 1 ? k.claims[0] : ""),
           nodes: f.nodes || (k.multi_node && k.nodes ? String(k.nodes) : "1"), uid: f.uid || str(k.uid), gid: f.gid || str(k.gid), cpus_per_rank: per,
           tasks: f.tasks || (k.cpus_per_node ? String(Math.max(1, Math.floor(k.cpus_per_node / Math.ceil(Number(per))))) : "") };
}

/** Connect an existing Slurm, PBS or Kubernetes cluster over SSH, or edit one connected here: test the login,
    confirm its host key, then fill the settings from what the scheduler reports. */
export default function ClusterForm({ edit, clusters = [], onCancel, onDone }: {
  edit?: string; clusters?: string[]; onCancel: () => void; onDone: () => void;
}) {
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

  // settings of the clusters already here, to complete from
  const [used, setUsed] = useState<Form[]>([]);
  const names = clusters.filter((c) => c !== edit).join(" ");
  useEffect(() => {
    let on = true;
    Promise.all(names.split(" ").filter(Boolean).map((c) => api<{ config: Config }>(`/clusters/${c}/config`)
      .then((r) => [fromConfig(c, r.config)], () => []))).then((r) => { if (on) setUsed(r.flat()); });
    return () => { on = false; };
  }, [names]);
  const completions = (k: keyof Form) => {
    if (k === "name") return suggest([]);  // a new cluster needs a name of its own
    const all = [...(USUAL[k] ?? []), EMPTY[k], ...used.flatMap((u) => u[k].split("\n"))];
    if (k === "options") all.push(...(f.scheduler === "pbs" ? ["-l place=scatter:excl"] : ["--exclusive"]));
    // names only: a value may be meant for that cluster alone
    return suggest(k === "env" ? all.map((l) => l.slice(0, l.indexOf("=") + 1)) : all);
  };

  const set = (k: keyof Form) => (e: { target: { value: string } }) => {
    setF({ ...f, [k]: e.target.value });
    if (["host", "user", "port", "key_file", "jump_host", "kubeconfig", "context", "namespace"].includes(k)) setProbe(null);  // another login: test again
  };
  // the job and solver directories are on the shared volume
  const setMount = (e: { target: { value: string } }) => {
    const at = (root: string) => root.replace(/\/+$/, "");
    const own = (v: string, d: string) => !v || v === EMPTY[d === "jobs" ? "workdir_root" : "solvers_root"] || v === `${at(f.mount_path)}/${d}`;
    const m = e.target.value;
    setF({ ...f, mount_path: m, workdir_root: own(f.workdir_root, "jobs") ? `${at(m)}/jobs` : f.workdir_root,
           solvers_root: own(f.solvers_root, "solvers") ? `${at(m)}/solvers` : f.solvers_root });
  };

  async function attempt(work: () => Promise<void>) {
    setBusy(true); setError("");
    try { await work(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  const connect = (want = edit ? f.scheduler : "") => attempt(async () => {
    setProbe(null); setTesting(true);
    const r = await api<Probe>("/cluster-connect/probe", { method: "POST", body: JSON.stringify({ transport: transport(f, base),
      ...(want && { scheduler: want }), ...(want === "kubernetes" && { kubernetes: access(f) }) }) })
      .catch((e): Probe => ({ status: "error", error: e instanceof Error ? e.message : String(e), hint: "" }))
      .finally(() => setTesting(false));
    setProbe(r);
    // only kubectl there, and it needs its kubeconfig: ask for it
    if (r.status === "error" && r.schedulers?.length === 1) setF((p) => ({ ...p, scheduler: p.scheduler || r.schedulers![0] }));
    if (r.status !== "ok") return;
    const d = r.discovery;
    // fill in a new cluster; an edited one keeps its settings
    if (edit) setF((p) => ({ ...p, scheduler: d.scheduler }));
    else if (d.kubernetes) setF((p) => withKube({ ...p, scheduler: d.scheduler }, d.kubernetes!, d.arch));
    else setF((p) => withQueue({ ...p, scheduler: d.scheduler, openfoam: p.openfoam || (d.openfoam[0] ?? ""),
      modules: p.modules || (d.modules.find((m) => /openmpi/i.test(m)) ?? ""), account: p.account || (d.accounts.length === 1 ? d.accounts[0] : "") },
      d.queues.find((q) => q.default) ?? d.queues[0]));
  });
  const choose = (s: string) => { setF({ ...f, ...FROM_SCHEDULER, scheduler: s }); connect(s); };
  const trust = (fingerprint: string, want?: string) => attempt(async () => {
    await api("/cluster-connect/trust", { method: "POST", body: JSON.stringify({ transport: transport(f, base), fingerprint }) });
    await connect(want);
  });
  const save = () => attempt(async () => {
    await api(edit ? `/clusters/${edit}` : "/clusters", { method: edit ? "PUT" : "POST",
      body: JSON.stringify({ name: f.name, config: toConfig(f, base) }) });
    onDone();
  });

  const kube = f.scheduler === "kubernetes";
  const claims = found?.kubernetes?.claims ?? [];
  const ready = kube ? !!(f.image.trim() && f.pvc.trim() && f.mount_path.trim()) : true;
  const others = found?.schedulers?.filter((s) => s !== found.scheduler) ?? [];
  // the login worked, only Kubernetes could not be read: usually the kubeconfig is still missing
  const unread = kube && probe?.status === "error" && !!probe.schedulers?.length;
  const key = probe?.status === "host_key" ? probe.host_key : null;
  const [tone, word]: [Tone, string] = testing ? ["busy", "Connecting…"] : !probe ? ["neutral", "Not tested"]
    : probe.status === "ok" ? ["good", "Connected"] : unread ? ["warning", "Connected, Kubernetes not read"] : probe.status === "error" ? ["critical", "Connection failed"]
    : probe.host_key.changed ? ["critical", "Host key changed"] : ["warning", "Confirm the host key"];
  const input = (k: keyof Form, label: string, props: React.InputHTMLAttributes<HTMLInputElement> = {}) =>
    <label className="field">{label}<input value={f[k]} onChange={set(k)} {...completions(k)} {...props} /></label>;
  const area = (k: keyof Form, label: string, placeholder: string) =>
    <label className="field">{label}<textarea rows={3} cols={34} value={f[k]} onChange={set(k)} placeholder={placeholder} {...completions(k)} /></label>;

  return (
    <div className="card stack" style={{ gap: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{edit ? `Edit ${edit}` : "Connect a cluster"}</h2>
        <button className="ghost" onClick={onCancel}>Close</button>
      </div>
      <div className="row" style={{ gap: 12, alignItems: "flex-start" }}>
        {input("host", kube ? "Submission host (kubectl)" : "Login node", { placeholder: "hpc.example.com" })}
        {input("user", "User")}
        {input("port", "Port", { style: { width: 70 }, inputMode: "numeric" })}
        {input("key_file", "Key file on the server (empty: ssh-agent)", { size: 26 })}
        {input("jump_host", "Jump host (optional)", { placeholder: "user@bastion:22" })}
        <div className="stack" style={{ gap: 4, paddingTop: 22 }}>{/* level with the inputs, under their labels */}
          <button className={probe ? "" : "primary"} data-tone={probe ? tone : undefined}
                  disabled={busy || !f.host.trim() || !f.user.trim()} onClick={() => connect()}>Test connection</button>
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
          {!key.changed && <div className="row"><button className="primary" disabled={busy} onClick={() => trust(key.fingerprint, edit ? f.scheduler : "")}>
            The fingerprint matches: trust this host</button></div>}
        </div>
      )}
      {probe?.status === "error" && <p className="notice" data-tone={tone} role="alert" style={{ margin: 0 }}><b>{probe.error}</b>{probe.hint && <><br />{probe.hint}</>}
        {unread && <><br />Check the kubeconfig below, then press <b>Read again</b>.</>}</p>}
      {found && (
        <p className="notice" data-tone={found.warnings.length ? "warning" : "good"} style={{ margin: 0 }}><b>Connected.</b> {found.version} on {found.host} ({found.os}, {found.arch}).
          {found.warnings.map((w) => <span key={w}><br />{w}</span>)}</p>
      )}
      {found && others.length > 0 && (
        <div className="row">
          <span>This host also has {others.map((s) => SCHEDULER[s]).join(" and ")}.{edit && " To use it, connect this host again as a new cluster."}</span>
          {!edit && others.map((s) => <button key={s} disabled={busy} onClick={() => choose(s)}>Use {SCHEDULER[s]}</button>)}
        </div>
      )}

      {(found || edit || kube) && (
        <>
          <div className="row" style={{ gap: 12 }}>
            {!edit && input("name", "Name", { placeholder: "lab-hpc" })}
            <label className="field">Scheduler<select value={f.scheduler} disabled={busy || (!!found && (found.schedulers?.length ?? 1) < 2) || !!edit}
              onChange={(e) => choose(e.target.value)}>
              {(found?.schedulers && !edit ? found.schedulers : Object.keys(SCHEDULER)).map((s) => <option key={s} value={s}>{SCHEDULER[s]}</option>)}</select></label>
            {kube ? (
              <>
                {input("kubeconfig", "Kubeconfig on that host (empty: its default)", { size: 28, placeholder: "~/.kube/simkivo.yaml" })}
                {input("context", "Context", { list: "cf-contexts" })}
                <datalist id="cf-contexts">{found?.kubernetes?.contexts.map((m) => <option key={m} value={m} />)}</datalist>
                {input("namespace", "Namespace")}
                <div className="field" style={{ alignSelf: "flex-end" }}><button disabled={busy} onClick={() => connect("kubernetes")}>Read again</button></div>
              </>
            ) : found && found.queues.length > 0
              ? <label className="field">Queue<select value={f.queue} onChange={(e) => {
                  const q = found.queues.find((x) => x.name === e.target.value);
                  setF(q ? withQueue(f, q) : { ...f, queue: e.target.value });
                }}>
                  {!found.queues.some((q) => q.name === f.queue) && <option value={f.queue}>{f.queue || "scheduler default"}</option>}
                  {found.queues.map((q) => <option key={q.name} value={q.name}>{queueText(q)}</option>)}</select></label>
              : input("queue", "Queue")}
            {input("tasks", "MPI ranks per node", { type: "number", min: 1 })}
            {kube ? input("cpus_per_rank", "CPUs reserved per rank", { type: "number", min: 0.1, step: "any",
                title: "Kubernetes counts hardware threads: 1.9 reserves almost a whole core with SMT and leaves room for the node's own pods" }) : null}
            {input("nodes", "Nodes per job, at most", { type: "number", min: 1,
              title: kube ? "More than one needs an account that may patch jobs (infra/k8s/simkivo.yaml)" : undefined })}
            {input("walltime", "Walltime", { style: { width: 100 } })}
          </div>
          {kube && (
            <div className="row" style={{ gap: 12 }}>
              {input("image", "Job image (OpenFOAM and Open MPI)", { size: 38, placeholder: "registry.example.com/simkivo-solver:0.7.3" })}
              {input("pvc", "Shared volume claim", { list: "cf-claims" })}
              <datalist id="cf-claims">{claims.map((m) => <option key={m} value={m} />)}</datalist>
              <label className="field">Its directory on this host<input value={f.mount_path} onChange={setMount} {...completions("mount_path")} placeholder="/shared/k8s"
                title="Jobs see the volume at the same path" /></label>
              {input("uid", "Run as user ID", { style: { width: 90 }, inputMode: "numeric" })}
              {input("gid", "Group ID", { style: { width: 90 }, inputMode: "numeric" })}
            </div>
          )}
          <div className="row" style={{ gap: 12 }}>
            {input("workdir_root", "Job directory (shared with the compute nodes)", { size: 34 })}
            {input("solvers_root", "Solvers directory (shared)", { size: 34 })}
            {input("openfoam", "OpenFOAM (optional)", { size: 34, list: "cf-foam", placeholder: "/apps/OpenFOAM/OpenFOAM-v2606" })}
            {!kube && input("modules", "Modules to load", { size: 26, list: "cf-modules", placeholder: "openmpi/4.1.5" })}
            <datalist id="cf-foam">{found?.openfoam.map((m) => <option key={m} value={m} />)}</datalist>
            <datalist id="cf-modules">{found?.modules.map((m) => <option key={m} value={m} />)}</datalist>
          </div>
          <details open={!!edit}>
            <summary>More settings</summary>
            <div className="row" style={{ gap: 12, marginTop: 8, alignItems: "flex-start" }}>
              {input("description", "Description", { size: 30 })}
              {kube ? input("pull_secret", "Image pull secret") : input("account", "Account / project", { list: "cf-accounts" })}
              <datalist id="cf-accounts">{found?.accounts.map((m) => <option key={m} value={m} />)}</datalist>
              {input("mpirun", "Extra mpirun flags", { placeholder: "--bind-to core" })}
              {input("parallel", "Designs of a study at once", { type: "number", min: 1 })}
              {input("price", "USD per core-hour", { type: "number", min: 0, step: "any" })}
              {kube ? area("node_selector", "Only nodes with these labels", "pool=hpc") : area("options", "Scheduler options, one per line", f.scheduler === "pbs" ? "-l place=scatter:excl" : "--qos=long\n--exclusive")}
              {area("setup", "Shell lines before every job", "source /etc/profile.d/modules.sh")}
              {area("env", "Environment variables", "NAME=value")}
            </div>
          </details>
          <div className="row">
            <button className="primary" disabled={busy || !f.name || !f.scheduler || !ready || !(found || edit)} onClick={save}>{edit ? "Save" : "Add cluster"}</button>
            {!edit && <span className="muted" style={{ fontSize: 13 }}>Then use Deploy solvers and Test job on its card.</span>}
          </div>
        </>
      )}
      {error && <pre className="error" style={{ margin: 0 }}>{error}</pre>}
    </div>
  );
}
