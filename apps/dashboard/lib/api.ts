"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { pollWhileVisible, subscribe } from "./events";

export type RunState =
  | "building" | "submitting" | "QUEUED" | "PENDING" | "CONFIGURING" | "RUNNING" | "fetching"
  | "COMPLETED" | "FAILED" | "CANCELLED" | "ERROR";

export interface Run {
  id: string;
  owner_id?: string;
  label: string;
  product: string;
  params: Record<string, unknown>;
  options: Record<string, unknown>;
  cluster: string;
  ntasks: number;
  state: RunState;
  job_id: string | null;
  workdir: string | null;
  kpis: Record<string, number | boolean | null>;
  /** KPIs of this run that must not order designs or decide a limit, and why */
  uncertain?: Record<string, string>;
  build_info: Record<string, unknown>;
  error: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
  study_id: string | null;
  trial_id: string | null;
  /** scheduler wall-clock limit for this run; null = the product default */
  walltime: string | null;
  /** why it failed, when the scheduler says: walltime | memory | node_fail | preempted */
  failure: string | null;
  restart_of: string | null;
  restart_mode: "retry" | "resume" | null;
  /** while waiting: e.g. cloud nodes that fail to set up */
  notice?: string | null;
  /** cluster "auto": how the cluster was chosen */
  placement?: { requested: string; chosen: string;
                candidates: Record<string, { fits_now: boolean; expected_s: number | null; free_ranks: number[] | null }>;
                excluded: Record<string, string>;
                /** moved once because it waited: from which cluster, after how long */
                moved?: { from: string; at: string; waited_s: number } } | null;
}

/** "none" = diagnostic (e.g. cell count): shown, never ranked or optimised */
export type Better = "higher" | "lower" | "none";
export interface KpiColumn { key: string; unit: string; better: Better }

export interface Product {
  name: string;
  title: string;
  solver: string;
  /** optional meshers it can use: why one cannot be used in this installation, null when it can */
  meshers?: Record<string, string | null>;
  /** set when its results only compare designs: what they are not good for */
  screening?: string | null;
  /** KPI -> share of a limit within which its value does not decide the limit (screening products) */
  spread?: Record<string, number>;
  params_schema: JsonSchema;
  options_schema: JsonSchema;
  defaults: { params: Record<string, unknown>; options: Record<string, unknown> };
  kpi_columns: KpiColumn[];
  /** KPIs that tell how far a run can be trusted; shown with it, without a limit */
  checks?: { key: string; unit: string }[];
  /** what a completed run must satisfy to be ranked at all */
  valid_when: Constraint[];
  /** default objectives for studies and ranking, most important first */
  objectives: string[];
  walltime: string;
  /** the job can continue from its last checkpoint in the same directory */
  resumable: boolean;
  /** keeps its surface field, so field surrogates can learn it */
  surface_field?: boolean;
  /** time histories that trajectory programs (AutoSim) learn */
  trajectory?: boolean;
}

export interface CloudStatus {
  state: string; checked_at: string | null; busy: boolean; idle_minutes: number | null;
  auto_stop_idle_minutes: number | null; stops_in_minutes: number | null;
}
/** what a cluster can take now, as last read by the cluster monitor (every minute) */
export interface ClusterLoad {
  name: string; checked_at: string | null;
  status: "ok" | "partial" | "down" | "unreachable" | "unknown" | "stopped" | "stopping" | "starting";
  error: string | null; nodes_total: number | null; nodes_up: number | null;
  cpus_total: number | null; cpus_free: number | null; free_ranks: number[];
  pending_jobs: number | null; simkivo_active: number; solvers: string[] | null;
  complete: boolean; note: string; since: string | null;
}
export interface Cluster {
  name: string; scheduler: string; provider: string; description: string; host: string;
  defaults: { queue: string | null; walltime: string };
  price_per_core_hour: number | null; max_tasks_per_node: number | null;
  /** solvers installed there; null = not declared (any product) */
  solvers?: string[] | null;
  /** last "Run check" since the server started (by anyone), and when its settings last changed here */
  last_check?: { at: string; fail: number; warn: number } | null;
  changed_at?: string | null;
  /** browser terminals open on it right now */
  terminals?: number;
  /** yaml = clusters.yaml (read-only here); db = added on this page or by a cloud provisioner */
  source: "yaml" | "db";
  auto_stop_idle_minutes: number | null;
  cloud_status: CloudStatus | null;
  load?: ClusterLoad;
  /** the signed-in user's role on it: user runs on it; manager and admin also manage it */
  role: "user" | "manager" | "admin";
  /** only its members (and administrators) see it */
  restricted: boolean;
}

export interface CloudProvisionerInfo {
  kind: string; title: string; server_schema: JsonSchema; cluster_schema: JsonSchema;
}
export interface CloudServer {
  name: string; kind: string; state: "creating" | "ready" | "failed" | "deleting";
  spec: Record<string, unknown>;
  record: { region?: string; public_ip?: string; url?: string; resource_group?: string; allowed_ip?: string;
            subscription_name?: string; admin_user?: string; node_image?: string; node_image_version?: string };
  created_at: string;
}
export interface CloudCheck { name: string; ok: boolean; detail: string; fix: string }
export interface CloudPlan {
  what: "server" | "cluster"; summary: string; steps: string[]; warnings: string[]; hourly_usd: number | null;
  items: { resource: string; sku: string; count: number; unit_price: number | null; unit: string;
           hourly: number | null; note: string }[];
}
export interface OperationStep { step: string; state: string; detail: string; started_at?: string; finished_at?: string }
export interface Operation {
  id: string; action: string; target: string; state: "running" | "succeeded" | "failed" | "interrupted";
  steps: OperationStep[]; error: string | null; created_at: string; updated_at: string;
}
export interface Usage { wall_s: number; core_hours: number; price_per_core_hour?: number; cost_usd?: number }

// Loose JSON-schema shape as produced by pydantic
export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  properties?: Record<string, JsonSchema>;
  items?: JsonSchema;
  prefixItems?: JsonSchema[];
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
  default?: unknown;
  enum?: unknown[];
  pattern?: string;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  anyOf?: JsonSchema[];
}

/** Live progress the API attaches to kpis while a long job runs. */
export function progressOf(run: Run): { fraction?: number; done?: number } | undefined {
  return run.kpis?._progress as unknown as { fraction?: number; done?: number } | undefined;
}

/** Browser terminal (SIMKIVO_TERMINAL): who may open one and on which clusters. */
export interface TerminalConfig {
  enabled: boolean; clusters: string[]; no_compute?: string[]; record_days: number; idle_minutes: number; max_hours: number; open: number;
  accounts?: Record<string, TerminalAccountInfo>;
  /** administrators: may open the shared account where terminals use personal ones */
  admin_shell?: boolean;
  /** administrators: clusters that can be switched to personal accounts */
  can_be_personal?: string[];
}
/** Whether a cluster's terminals open as each person's own account, and yours there. */
export interface TerminalAccountInfo {
  personal: boolean; linux_user: string | null; verified: boolean;
  /** Simkivo makes the account itself (clusters it created in a cloud) */
  automatic?: boolean; setting_up?: boolean; setup_error?: string | null;
}
export interface TerminalTicket { ticket: string; title: string; node: string; host: string; user: string }
export interface TerminalSessionInfo {
  id: string; cluster: string; run_id: string | null; node: string; host: string; client_ip: string | null;
  started_at: string; ended_at: string | null; end_reason: string | null; bytes_in: number; bytes_out: number;
  recorded: boolean; linux_user?: string | null;
}

/** Opens the terminal of a cluster (or of a run's job directory / compute node) in a new tab. */
export function openTerminal(cluster: string, runId?: string, node?: "compute", adminShell?: boolean): void {
  const q = new URLSearchParams({ cluster, ...(runId ? { run: runId } : {}), ...(node ? { node } : {}), ...(adminShell ? { admin: "1" } : {}) });
  window.open(`/terminal?${q}`, "_blank", "noopener");
}

/** The terminal settings for this login (fetched once per page, and when `version` changes). */
export function useTerminalConfig(version = 0): TerminalConfig | null {
  const [cfg, setCfg] = useState<TerminalConfig | null>(null);
  useEffect(() => { api<TerminalConfig>("/terminal/config").then(setCfg).catch(() => setCfg(null)); }, [version]);
  return cfg;
}

export const TERMINAL: RunState[] = ["COMPLETED", "FAILED", "CANCELLED", "ERROR"];

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
}

export function toLogin(): void {
  if (typeof window === "undefined" || window.location.pathname.startsWith("/login")) return;
  const back = window.location.pathname + window.location.search;
  window.location.assign(`/login?next=${encodeURIComponent(back)}`);
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`/api${path}`, {
    ...init,
    // the API refuses state-changing requests without this header (CSRF protection)
    headers: { "content-type": "application/json", "x-simkivo-csrf": "1", ...(init?.headers ?? {}) },
  });
  if (r.status === 401 && path !== "/auth/login") toLogin();
  if (!r.ok) {
    let detail: unknown = r.statusText;
    try { detail = (await r.json()).detail; } catch { /* not JSON */ }
    throw new ApiError(r.status, detail);
  }
  return (r.status === 204 ? undefined : await r.json()) as T;
}

export interface Me { user: string; name: string; email: string | null; role: "admin" | "member"; sso: boolean }
let mePromise: Promise<Me | null> | null = null;
/** The signed-in user (asked once per page load; forget() after logging out). */
export function me(forget = false): Promise<Me | null> {
  if (forget) mePromise = null;
  mePromise ??= api<Me>("/auth/me").catch(() => { mePromise = null; return null; });
  return mePromise;
}
/** The signed-in user's name. */
export function whoAmI(): Promise<string | null> {
  return me().then((m) => m?.user ?? null);
}

/** Deletes a chat after asking; true when it is gone. */
export async function deleteChat(chat: { id: string; title: string }): Promise<boolean> {
  if (!confirm(`Delete the chat "${chat.title}"? Its messages are removed for good; runs and studies it made are kept.`)) return false;
  await api(`/chats/${chat.id}`, { method: "DELETE" });
  return true;
}

/** Live run list: the user's own runs, or with studyId every run of that study (also others'
 * runs when the study is shared). Initial fetch + SSE updates, with polling as a fallback. */
export function useRuns(studyId?: string | null): { runs: Run[] | null; error: string | null; reload: () => void } {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [user, setUser] = useState<string | null>(null);
  useEffect(() => { if (!studyId) whoAmI().then(setUser); }, [studyId]);
  const reload = useCallback(() => {
    api<Run[]>(studyId ? `/runs?study_id=${studyId}` : "/runs")
      .then((r) => { setRuns(r); setError(null); }).catch((e) => setError(String(e)));
  }, [studyId]);

  useEffect(() => {
    reload();
    const unsubscribe = subscribe((ev) => {
      if (ev.type === "_reconnected") { reload(); return; }
      setRuns((prev) => {
        if (!prev) return prev;
        if (ev.type === "deleted") return prev.filter((r) => r.id !== ev.id);
        if (ev.type !== "run") return prev;
        const run = ev.run as Run;
        const i = prev.findIndex((r) => r.id === run.id);
        // updates of shared studies' runs reach every reader: keep to this list's runs
        const belongs = studyId ? run.study_id === studyId : !user || run.owner_id === user;
        if (i < 0) return belongs ? [run, ...prev] : prev;
        const next = prev.slice();
        next[i] = ev.run as Run;
        return next;
      });
    });
    // the event stream keeps the list current; poll only while it is down
    const stop = pollWhileVisible(reload, 30000, true);
    return () => { unsubscribe(); stop(); };
  }, [reload, studyId, user]);

  return { runs, error, reload };
}

/** Single run kept fresh through the same event stream. */
export function useRun(id: string): { run: Run | null; error: string | null } {
  // its own fetch and events: the run may be someone else's in a study shared with the user
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setRun(null);
    const load = () => api<Run>(`/runs/${id}`).then((r) => { setRun(r); setError(null); })
      .catch((e) => setError(String(e)));
    load();
    const unsubscribe = subscribe((ev) => {
      if (ev.type === "run" && (ev.run as Run).id === id) setRun(ev.run as Run);
      else if (ev.type === "_reconnected") load();
    });
    const stop = pollWhileVisible(load, 30000, true);
    return () => { unsubscribe(); stop(); };
  }, [id]);
  return { run, error };
}

export function useJson<T>(path: string | null): { data: T | null; error: string | null } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const last = useRef<string | null>(null);
  useEffect(() => {
    if (!path || last.current === path) return;
    last.current = path;
    setData(null);
    api<T>(path).then(setData).catch((e) => setError(String(e)));
  }, [path]);
  return { data, error };
}

// --- chat --------------------------------------------------------------------------------

export interface ChatToolCall { id: string; name: string; arguments: Record<string, unknown> }
export interface ChatMessage {
  id: string;
  ts: string;
  role: "user" | "assistant" | "tool";
  content: string;
  tool_calls?: ChatToolCall[];
  tool_call_id?: string;
  name?: string;
  model?: string;
  rejected?: boolean;
}
export interface ChatPreview {
  /** what decides which runs a trial's runs compare with (load, mesh) */
  conditions?: Record<string, unknown> | null;
  plan_id?: string;
  /** what to know before the runs are submitted */
  cautions?: string[];
  /** parameters in which the earlier runs differ although the trial does not vary them */
  ignored_params?: string[] | null;
  left_out?: LeftOut | null;
  count?: number;
  study?: string;
  kind?: string;
  ranges?: Record<string, [number, number]> | null;
  estimated_cost_usd?: number | null;
  budget_remaining_usd?: number | null;
  include_baseline?: boolean;
  designs?: Record<string, unknown>[];
  /** suggest trials: per design, per objective [mean, standard deviation] (and "ei") */
  predictions?: Record<string, [number, number] | number>[] | null;
  action: string;
  product?: string;
  label?: string;
  cluster?: string;
  ntasks?: number;
  base_run?: string | null;
  changed_params?: Record<string, unknown>;
  params?: Record<string, unknown>;
  options?: Record<string, unknown>;
  run?: string;
  error?: string;
}
export interface Chat {
  id: string;
  title: string;
  model: string;
  status: "idle" | "thinking" | "waiting_approval" | "error";
  messages: ChatMessage[];
  pending: { calls: ChatToolCall[]; preview: ChatPreview } | null;
  usage: { input_tokens?: number; output_tokens?: number; cost_usd?: number };
  updated_at: string;
  study_id: string | null;
  owner_id?: string;
  /** a study chat its owner opened to the study's readers (read-only for them) */
  shared?: boolean;
  /** LLM provider kind the chat is bound to: ollama (local) | anthropic (Claude API, online) | openai (OpenAI API, online);
   * mcp: requests of an MCP client (token) waiting for approval, no model */
  provider: string;
}
export type ChatSummary = Omit<Chat, "messages">;

export interface LlmProvider {
  name: string;
  /** sends the conversation outside the site */
  online: boolean;
  available: boolean;
  default_model?: string;
  models?: string[];
  pricing_usd_per_mtok?: { input: number; output: number };
  error?: string;
}
export interface ChatConfig {
  mode: "offline" | "online" | "hybrid";
  default_provider: string;
  providers: LlmProvider[];
}

export type TrialKind = "doe" | "manual" | "refine" | "suggest" | "surrogate" | "import";
export interface Best { run_id: string; label: string; kpi: string; value: number }
interface RunCounts {
  runs: number; completed: number; failed: number; active: number; best: Best | null;
  /** completed runs that meet the study's constraints; null when it has none */
  feasible?: number | null;
  /** those that neither meet nor break them for certain */
  undecided?: number | null;
}

/** A limit on a result KPI, e.g. max_stress_mpa <= 200 (in the KPI's unit). */
export interface Constraint { kpi: string; op: "<=" | ">="; value: number }

export interface Trial extends RunCounts {
  id: string;
  study_id: string;
  parent_trial_id: string | null;
  seq: number;
  kind: TrialKind;
  label: string;
  spec: {
    n?: number; ranges?: Record<string, [number, number]>; designs?: Record<string, unknown>[];
    seed?: number; base_run_id?: string | null; top_k?: number; shrink?: number;
    elite_run_ids?: string[]; cluster?: string; ntasks?: number; label_prefix?: string;
    surrogate_id?: string;
  };
  note: string;
  chat_session_id: string | null;
  created_at: string;
}

export interface Budget {
  max_cost_usd: number;
  max_runs: number;
  /** limits set on the study (else the server defaults) */
  custom: boolean;
  runs: number;
  spent_usd: number;
  /** estimate for runs still queued or running */
  committed_usd: number;
  remaining_usd: number;
  core_hours: number;
}

export interface Estimate {
  runs: number; core_hours: number; cost_usd: number | null; basis: string; priced: boolean;
  budget: Budget; ok: boolean; problems: string[];
}

/** Runs a model could not learn from, because they differ in parameters that are not its inputs. */
export interface LeftOut { runs: number; differ_in: string[] }

/** Runs computed under the same conditions (load, mesh, mesher version): only these compare. */
export interface Condition { id: string; label: string; run_ids: string[] }

export interface Study extends RunCounts {
  id: string;
  name: string;
  owner_id: string;
  /** the signed-in user's access: owner, or as shared (editor / viewer) */
  role?: "owner" | "editor" | "viewer" | null;
  product: string;
  /** stored with the study; objectives_set is false when they were the product's defaults then */
  objectives: string[];
  objectives_set: boolean;
  /** limits on result KPIs: only runs that meet all of them count as best or Pareto-optimal */
  constraints: Constraint[];
  baseline_run_id: string | null;
  description: string;
  status: "active" | "done" | "archived";
  trials_count: number;
  budget: Budget;
  /** trial id -> sequence number (T1, T2, ...) */
  trial_seq: Record<string, number>;
  created_at: string;
  updated_at: string;
  /** detail only */
  trials?: Trial[];
  unassigned_runs?: number;
  /** the completed runs (baseline included) by the conditions they were computed under */
  conditions?: Condition[];
}

/** Cross-validated accuracy of one KPI: r2 (1 = perfect), mean absolute error in % of the mean. */
export interface SurrogateMetric { n: number; r2: number | null; rmse: number; err_pct: number | null;
  /** the KPI's own spread (standard deviation, % of the mean); "flat" below 1 % */
  spread_pct?: number | null; grade: "good" | "fair" | "poor" | "flat" | "n/a" }

/** A model of a study's KPIs fitted to its completed runs. */
export interface Surrogate {
  id: string;
  study_id: string;
  owner_id: string;
  /** gp / nn: scalar KPIs; field-pod / field-nn: the surface pressure field */
  kind: "gp" | "nn" | "field-pod" | "field-nn";
  status: "training" | "ready" | "failed";
  inputs: string[];
  ranges: Record<string, [number, number]>;
  outputs: string[];
  objectives: string[];
  training_run_ids: string[];
  /** scalar kinds: per KPI; field kinds: FieldMetrics */
  metrics: Record<string, SurrogateMetric>;
  /** while training a neural field: the worker's last report */
  progress?: { epoch: number; epochs: number; loss: number; elapsed_s: number } | null;
  /** run id -> KPI -> out-of-fold prediction */
  cv: Record<string, Record<string, number | null>>;
  worker: string;
  device: string;
  seconds: number | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  /** what the training runs shared; null for earlier surrogates */
  trained_on?: { fixed: Record<string, unknown>; left_out?: LeftOut | null } | null;
  /** detail only: designs run to check the surrogate */
  verification?: Verification[];
}

/** Accuracy of a field surrogate on its held-out runs. */
export interface FieldMetrics {
  /** median relative L2 error of Cp in %, overall ("all") and per surface group */
  field: Record<string, number>;
  /** error of the pressure drag integrated from the predicted field, in % */
  cd: { mean_abs_pct: number; max_abs_pct: number };
  holdout: number; train: number; reference: string; modes?: number; train_s?: number; peak_mb?: number | null;
}

export interface FieldPrediction {
  mesh: import("@/components/MeshViewer").MeshData;
  cd_pressure: number;
  /** pressure drag per surface group */
  cd_parts: Record<string, number>;
  novelty: number; extrapolated: boolean; reference_run_id: string;
}

export interface FieldComparison {
  mesh: import("@/components/MeshViewer").MeshData;
  errors: Record<string, number>;
  cd_parts: { computed: Record<string, number>; predicted: Record<string, number> };
  trained_on: boolean; held_out: boolean;
}

export interface Verification {
  trial_seq: number; design: number; params: Record<string, number>; run_id: string | null;
  state: RunState | null; pred: Record<string, [number, number]>; actual: Record<string, number>;
  error_pct: Record<string, number | null>;
}

/** Predicted KPIs of one design: [mean, standard deviation]; extrapolated = do not trust. */
export interface Prediction {
  params: Record<string, number>; pred: Record<string, [number, number]>; novelty: number;
  extrapolated: boolean;
  /** predicted probability that the design meets the study's constraints */
  feasible_p?: number;
}

export interface Screen {
  surrogate_id: string; n: number; predict_ms: number; objectives: string[]; inputs: string[];
  outputs: string[]; designs: Prediction[]; front_size: number;
  sample: { params: number[][]; outputs: number[][] };
  sensitivity: Record<string, Record<string, number>>;
  /** the study's objectives, when the model lacks one of them (else null: they were used) */
  study_objectives: string[] | null;
  /** the study's constraints the model can predict, and those it cannot */
  constraints: Constraint[]; unchecked_constraints: Constraint[];
  /** how many screened designs probably meet them; null without constraints */
  feasible_designs: number | null;
  /** the limits were predicted with what another mesh can change to spare (screening products) */
  with_margin?: boolean;
  /** more than one: the training runs mix conditions */
  training_conditions: { label: string; runs: number }[];
  /** closest: none meets the constraints; none_valid / check_limit: nothing found */
  status: "ok" | "closest" | "none_valid" | "check_limit";
  /** false: the shape check stopped at its limit, so a better valid design may exist */
  all_checked: boolean;
  /** false: the training conditions are mixed or unknown, so no trial can check its designs */
  can_check: boolean;
  /** what its predictions must not be taken for */
  cautions?: string[];
}

/** A chat kept live through the shared event stream. */
export function useChat(id: string | null) {
  const [chat, setChat] = useState<Chat | null>(null);
  const [running, setRunning] = useState<ChatToolCall | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!id) { setChat(null); return; }
    setError(null);
    api<Chat>(`/chats/${id}`).then(setChat).catch((e) => setError(String(e)));
    return subscribe((ev) => {
      if (ev.type !== "chat" || ev.chat_id !== id) return;
      const e = ev.event as { kind: string; [k: string]: unknown };
      if (e.kind === "message") {
        const msg = e.message as ChatMessage;
        setRunning(null);
        setChat((c) => (c && !c.messages.some((m) => m.id === msg.id)
          ? { ...c, messages: [...c.messages, msg] } : c));
      } else if (e.kind === "status") {
        setChat((c) => (c ? { ...c, status: e.status as Chat["status"], pending: e.pending as Chat["pending"],
                               usage: (e.usage as Chat["usage"]) ?? c.usage } : c));
        if (e.status !== "thinking") setRunning(null);
      } else if (e.kind === "tool_start") {
        setRunning(e.call as ChatToolCall);
      } else if (e.kind === "error") {
        setError(String(e.error));
      }
    });
  }, [id]);

  return { chat, running, error, setError, setChat };
}

// --- API tokens, audit, LLM usage ---------------------------------------------------------

export type TokenScope = "read" | "write" | "admin";
export interface ApiToken {
  id: string; user_id: string; name: string; scopes: TokenScope[];
  created_at: string; expires_at: string; last_used_at: string | null; revoked_at: string | null;
  /** only in the answer to creating it */
  token?: string;
}

export interface AuditEvent {
  id: number; ts: string; actor: string | null; via: string; action: string;
  target_type: string | null; target_id: string | null; outcome: "ok" | "denied" | "failed";
  status: number | null; detail: Record<string, unknown>; client: string | null; request_id: string | null;
}

export interface LlmUsageRow {
  user: string; provider: string; model: string; calls: number; input_tokens: number;
  output_tokens: number; cost_usd: number; avg_latency_ms: number;
}
export interface LlmUsage {
  month: string; rows: LlmUsageRow[];
  total: { calls: number; input_tokens: number; output_tokens: number; cost_usd: number };
}

/** Scores of a set of designs with the shared scoring (one design group, or all). */
export interface GroupScore {
  n: number; force_rmse_kN: number | null; peak_force_rel: number | null; max_crush_rel: number | null;
  final_energy_rel: number | null; max_crush_worst: number | null;
  verdict: "pass" | "fail" | "insufficient" | "n/a";
}
type Scored = { groups: Record<string, GroupScore>; subgroups: Record<string, GroupScore> };

/** An imported trajectory program (AutoSim simulator). */
export interface TrajectoryProgram {
  id: string; study_id: string; owner_id: string; name: string; source: string; code?: string;
  code_sha256: string;
  status: "imported" | "rejected" | "fitting" | "evaluated" | "enabled" | "failed";
  static_check: { ok: boolean; errors: string[]; imports: string[] };
  input_spec: { scalars: string[]; fields: string[]; export: { studies: string[]; counts: Record<string, number> } };
  runtime: Record<string, string | null>; summary: string | null;
  validation: {
    val?: Scored; test?: Scored;
    acceptance?: { program: Scored; gp: Scored };
    repeat_identical?: boolean;
    initial_check?: { ok: boolean; max_kpi_change?: number; tolerance?: number; reason?: string };
  };
  acceptance_studies: string[];
  scope: { groups?: Record<string, { enabled: boolean; n: number; verdict: string; reason: string }>;
           ranges?: Record<string, [number, number]> };
  approval_sha256: string; fit_approved_by: string | null; enabled_by: string | null; enabled_at: string | null;
  error: string | null; created_at: string;
}

export interface ProgramPrediction {
  time: number[]; time_unit: string; fields: string[]; units: Record<string, string>;
  designs: {
    params: Record<string, unknown>; group: string; subgroup: string; out_of_scope: boolean; reasons: string[];
    program: { kpis: Record<string, number>; trajectory: Record<string, number[]>; validation: GroupScore | null };
    gp: { kpis: Record<string, number>; force: number[]; validation: GroupScore | null };
  }[];
}

