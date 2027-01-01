// In-browser mock of the Simkivo API for end-to-end tests: every /api request of the page is
// answered here, so the dashboard runs without the Python backend or a cluster. State lives in
// memory per test; `calls` records the requests a test may assert on.
import type { Page, Route } from "@playwright/test";
import products from "./fixtures/products.json" with { type: "json" };

type Json = Record<string, unknown>;
type Run = Json & { id: string; product: string; state: string; kpis: Json; params: Json };
type Study = Json & { id: string; name: string; product: string; budget: Json | null; trials: Json[] };

const NOW = "2026-12-01T10:00:00+00:00";
const crashKpis = (e: number, f: number, crush = 20) => ({ absorbed_energy_J: e, peak_force_kN: f, max_crush_mm: crush,
  final_impactor_velocity_ms: -1.1, crush_complete: 1, mean_force_kN: 120, crush_force_efficiency: 0.5 });

export function run(id: string, label: string, over: Partial<Run> = {}): Run {
  return { id, label, product: "crashbox", params: { width: 60, depth: 60, length: 200, thickness: 1.6, beads: [] },
    options: {}, cluster: "dev-slurm", ntasks: 4, state: "COMPLETED", job_id: "42", workdir: "/w/" + id,
    kpis: crashKpis(2465, 212), build_info: {}, error: null, created_at: NOW, updated_at: NOW, finished_at: NOW,
    owner_id: "tester", study_id: null, trial_id: null, walltime: null, failure: null, restart_of: null,
    restart_mode: null, ...over } as Run;
}

export class MockApi {
  runs: Run[] = [];
  studies: Study[] = [];
  chats: Json[] = [];
  chatConfig: Json = { mode: "offline", default_provider: "ollama", providers: [
    { name: "ollama", online: false, available: true, default_model: "qwen3.5:35b", models: ["qwen3.5:35b"],
      pricing_usd_per_mtok: { input: 0, output: 0 } }] };
  /** product -> its optional meshers: why one cannot be used, null when it can */
  meshers: Record<string, Record<string, string | null>> = {};
  maxRuns = 1000;
  servers: Json[] = [];
  /** what deleting a job directory on the cluster answers instead of 204 */
  jobDirError = "";
  role = "member";
  users: Json[] = [];
  members: Record<string, Json[]> = {};
  authConfig: Json = { password: true, oidc: null };
  disks: Json[] = [];
  provisioners: Json[] = [{ kind: "azure-cyclecloud", title: "Azure CycleCloud",
    server_schema: { type: "object", properties: { region: { type: "string", title: "Region", default: "japaneast" } } },
    cluster_schema: { type: "object", properties: { scheduler: { type: "string", title: "Scheduler", enum: ["slurm", "pbs"], default: "slurm" } } } }];
  cloudClusters: Json[] = [];
  /** answers of POST /cluster-connect/probe, in order (the last one repeats) */
  probes: Json[] = [];
  clusterConfig: Json = {};
  checkItems: Json[] = [];
  /** cluster name -> its access rules (PUT /clusters/{name}/access) */
  access: Record<string, Json> = {};
  operations: Json[] = [];
  keyInstalled = false;
  terminal: Json = { enabled: false, clusters: [], record_days: 30, idle_minutes: 30, max_hours: 8, open: 0 };
  tokens: Json[] = [];
  audit: Json[] = [];
  llmUsage: Json = { month: "2026-12", rows: [], total: { calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: 0 } };
  surrogates: Json[] = [];
  /** overrides of the screening answer */
  screening: Json = {};
  calls: { method: string; path: string; body: unknown }[] = [];
  private seq = 0;

  async install(page: Page): Promise<void> {
    await page.route("**/api/**", (route) => this.handle(route));
  }

  private id(prefix: string) { return `${prefix}${String(++this.seq).padStart(4, "0")}`; }

  private studyView(s: Study, detail = true): Json {
    const runs = this.runs.filter((r) => r.study_id === s.id);
    const done = runs.filter((r) => r.state === "COMPLETED");
    const counts = (rs: Run[]) => ({ runs: rs.length, completed: rs.filter((r) => r.state === "COMPLETED").length,
      failed: rs.filter((r) => r.state === "FAILED").length, active: 0, best: null });
    const max = (s.budget as { max_runs?: number } | null)?.max_runs ?? this.maxRuns;
    return { ...s, ...counts(runs), objectives: s.objectives ?? products.find((p) => p.name === s.product)!.objectives,
      objectives_set: !!s.objectives,
      constraints: s.constraints ?? [],
      baseline_run_id: s.baseline_run_id ?? null, description: s.description ?? "", status: s.status ?? "active",
      trials_count: s.trials.length, trial_seq: Object.fromEntries(s.trials.map((t) => [t.id, t.seq])),
      budget: { max_cost_usd: 100, max_runs: max, custom: !!s.budget, runs: runs.length, spent_usd: 0,
                committed_usd: 0, remaining_usd: 100, core_hours: done.length * 0.02 },
      conditions: detail ? s.conditions ?? [] : undefined, cautions: detail ? s.cautions ?? {} : undefined, unassigned_runs: 0, created_at: NOW, updated_at: NOW, owner_id: s.owner_id ?? "tester", role: s.role ?? "owner",
      trials: detail ? s.trials.map((t) => ({ ...t, ...counts(runs.filter((r) => r.trial_id === t.id)) })) : undefined };
  }

  private async handle(route: Route): Promise<void> {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api/, "");
    const method = req.method();
    let body: Json = {};
    try { body = req.postDataJSON() ?? {}; } catch { /* no body */ }
    this.calls.push({ method, path, body });
    const ok = (data: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(data) });
    const m = (re: RegExp) => path.match(re);
    let g: RegExpMatchArray | null;

    if (path === "/events") return route.fulfill({ status: 200, contentType: "text/event-stream", body: ": ok\n\n" });
    if (path === "/auth/me") return ok({ user: "tester", role: this.role });
    if (path === "/admin/users" && method === "GET") return ok(this.users);
    if ((g = m(/^\/admin\/users\/(\w+)$/)) && method === "PATCH") {
      const u = this.users.find((x) => x.id === g![1])!;
      u.role = body.role;
      return ok({ id: u.id, role: u.role });
    }
    if ((g = m(/^\/admin\/users\/(\w+)\/(disable|enable)$/)) && method === "POST") {
      const u = this.users.find((x) => x.id === g![1])!;
      u.disabled = g[2] === "disable";
      return ok({ id: u.id, disabled: u.disabled });
    }
    if (path === "/auth/config") return ok(this.authConfig);
    if (path === "/admin/llm-usage") return ok(this.llmUsage);
    if (path === "/admin/audit") {
      const f = Object.fromEntries(url.searchParams);
      return ok(this.audit.filter((e) => (!f.actor || e.actor === f.actor)
        && (!f.action || String(e.action).startsWith(f.action)) && (!f.outcome || e.outcome === f.outcome)));
    }
    if (path === "/tokens" && method === "GET") return ok(this.tokens);
    if (path === "/tokens" && method === "POST") {
      const t = { id: this.id("t"), user_id: "tester", name: body.name, scopes: body.scopes, created_at: NOW,
                  expires_at: "2027-03-01T10:00:00+00:00", last_used_at: null, revoked_at: null };
      this.tokens.unshift(t);
      return ok({ ...t, token: `skv_${t.id}_secretvalue` }, 201);
    }
    if ((g = m(/^\/tokens\/(\w+)$/)) && method === "DELETE") {
      this.tokens.find((t) => t.id === g![1])!.revoked_at = NOW;
      return route.fulfill({ status: 204 });
    }
    if (path === "/products") return ok(products.map((p) => ({ ...p, surface_field: p.name === "motorbike_screen",
      meshers: this.meshers[p.name] ?? {} })));
    if (path === "/clusters" && method === "GET") return ok([
      { name: "dev-slurm", scheduler: "slurm", provider: "onprem", description: "test", host: "127.0.0.1",
        defaults: { queue: null, walltime: "00:30:00" }, price_per_core_hour: null, max_tasks_per_node: 8 },
      ...this.cloudClusters].map((c) => ({ role: this.role === "admin" ? "admin" : "user",
                                           restricted: !!(this.access[c.name as string]?.restricted), ...c })));
    if ((g = m(/^\/clusters\/([\w-]+)\/access$/))) {
      if (method === "PUT") this.access[g[1]] = body;
      return ok(this.access[g[1]] ?? { restricted: false, members: [] });
    }
    if (path === "/cloud") return ok({ provisioners: this.provisioners, servers: this.servers });
    if (path === "/cloud/accounts") return ok([{ id: "00000000-0000-0000-0000-000000000000", name: "Test subscription", default: true, state: "Enabled" }]);
    if (path === "/cloud/preflight") return ok([{ name: "Login", ok: true, detail: "ok", fix: "" }]);
    if (path === "/cloud/plan") {
      const cluster = body.what === "cluster";
      return ok({ what: body.what, summary: cluster ? `${(body.spec as Json).scheduler} cluster` : "server",
        hourly_usd: cluster ? 0.25 : 0.1, steps: [], warnings: [],
        items: [{ resource: cluster ? "Scheduler" : "CycleCloud VM", sku: "D2", count: 1, unit_price: cluster ? 0.25 : 0.1,
                  unit: "hour", hourly: cluster ? 0.25 : 0.1, note: "" }] });
    }
    if (path === "/cloud/servers" && method === "POST") {
      const op = { id: this.id("op"), action: "create_server", target: body.name, state: "running", steps: [], error: null, created_at: NOW };
      this.operations.unshift(op);
      return ok(op, 202);
    }
    if ((g = m(/^\/cloud\/servers\/([\w-]+)\/clusters$/)) && method === "POST") {
      const op = { id: this.id("op"), action: "create_cluster", target: body.name, state: "running", steps: [], error: null, created_at: NOW };
      this.operations.unshift(op);
      return ok(op, 202);
    }
    if (m(/^\/clusters\/[\w-]+\/disks$/)) return ok(this.disks);
    if ((g = m(/^\/cloud\/servers\/([\w-]+)\/power$/))) return ok({ power: "running" });
    if (path === "/operations") return ok(this.operations);
    if (path === "/terminal/config") return ok(this.terminal);
    if (path === "/terminal/sessions") return ok([]);
    if ((g = m(/^\/clusters\/([\w-]+)\/terminal-accounts$/)) && method === "PUT") {
      (this.terminal.accounts as Json)[g[1]] = { personal: body.personal, linux_user: null, verified: false };
      return ok({ personal: body.personal });
    }
    if ((g = m(/^\/terminal\/accounts\/([\w-]+)(\/test)?$/))) {
      const acc = (this.terminal.accounts as Record<string, Json>)[g[1]];
      if (acc.automatic) {  // Simkivo makes it: ready at the second look
        if (method === "PUT") acc.setting_up = true;
        else if (method === "DELETE") Object.assign(acc, { linux_user: null, verified: false });
        else if (acc.setting_up) Object.assign(acc, { setting_up: false, linux_user: "alice", verified: true });
        return ok({ ...acc, authorized_keys: null });
      }
      if (method === "PUT") Object.assign(acc, { linux_user: body.linux_user, verified: false });
      if (method === "POST") {
        if (!this.keyInstalled) return ok({ detail: "ssh alice@login.example:22 failed: Permission denied. Add the line shown" }, 409);
        acc.verified = true;
      }
      return ok({ ...acc, authorized_keys: "restrict,pty ssh-ed25519 AAAAtest simkivo-terminal" });
    }
    if (path === "/terminal/tickets" && method === "POST") {
      if (body.cluster === "stopped-cc") return ok({ detail: "stopped-cc is not running (STOPPED): start it on the Clusters page first" }, 409);
      return ok({ ticket: "t-1", title: body.run_id ? `${body.cluster} · Box` : body.cluster as string,
        node: body.node, host: "10.40.1.4", user: "cycleadmin" }, 201);
    }
    if ((g = m(/^\/clusters\/([\w-]+)\/deploy-solvers$/)) && method === "POST") {
      const op = { id: this.id("op"), action: "deploy_solvers", target: g[1], state: "running",
        steps: [{ step: "solvers", state: "running", detail: "copy the solver wrappers and install OpenCourant" }],
        error: null, created_at: NOW, updated_at: NOW };
      this.operations.unshift(op);
      return ok(op, 202);
    }
    if (path === "/cluster-connect/probe") return ok(this.probes.length > 1 ? this.probes.shift() : this.probes[0]);
    if (path === "/cluster-connect/trust") return ok({});
    if (path === "/clusters" && method === "POST") return ok({ name: body.name, source: "db" }, 201);
    if ((g = m(/^\/clusters\/([\w-]+)\/config$/))) return ok({ name: g[1], source: "db", config: this.clusterConfig, cloud: null });
    if (m(/^\/clusters\/[\w-]+$/) && method === "PUT") return ok({ source: "db" });
    if ((g = m(/^\/clusters\/([\w-]+)\/test-job$/)) && method === "POST") {
      const op = { id: this.id("op"), action: "test_cluster", target: g[1], state: "running", steps: [], error: null, created_at: NOW };
      this.operations.unshift(op);
      return ok(op, 202);
    }
    if (m(/^\/clusters\/[\w-]+\/(state|check)$/)) return ok(path.endsWith("check") ? this.checkItems : { state: "READY" });
    if (path === "/runs" && method === "GET") {
      const sid = url.searchParams.get("study_id");
      return ok(this.runs.filter((r) => !sid || r.study_id === sid));
    }
    if ((g = m(/^\/runs\/(\w+)$/)) && method === "DELETE") {
      if (this.jobDirError && url.searchParams.get("cluster_files")) return ok({ detail: this.jobDirError }, 502);
      this.runs = this.runs.filter((x) => x.id !== g![1]);
      return ok(null, 204);
    }
    if ((g = m(/^\/runs\/(\w+)$/)) && method === "GET") {
      const r = this.runs.find((x) => x.id === g![1]);
      return r ? ok(r) : ok({ detail: "run not found" }, 404);
    }
    if ((g = m(/^\/runs\/(\w+)\/restart$/))) {
      const old = this.runs.find((x) => x.id === g![1])!;
      const r = run(this.id("r"), `${old.label} · ${body.mode} 1`, { state: "PENDING", restart_of: old.id,
        restart_mode: body.mode as string, walltime: (body.walltime as string) ?? null, kpis: {} });
      this.runs.unshift(r);
      return ok(r, 201);
    }
    if ((g = m(/^\/runs\/(\w+)\/refetch$/))) {
      const r = this.runs.find((x) => x.id === g![1])!;
      Object.assign(r, { state: "fetching", error: null, failure: null });
      return ok(r);
    }
    if (m(/^\/runs\/\w+\/(log|series|views)/)) return ok(path.endsWith("views") ? [] : path.includes("log") ? { text: "" } : {});
    if (path === "/studies" && method === "GET") return ok(this.studies.map((s) => this.studyView(s, false)));
    if (path === "/studies" && method === "POST") {
      const s: Study = { id: this.id("s"), name: body.name as string, product: body.product as string,
        description: (body.description as string) ?? "", budget: null, trials: [] };
      this.studies.unshift(s);
      return ok(this.studyView(s), 201);
    }
    if ((g = m(/^\/studies\/(\w+)\/members$/))) {
      if (method === "PUT") this.members[g[1]] = (body as { members: Json[] }).members;
      return ok(this.members[g[1]] ?? []);
    }
    if ((g = m(/^\/studies\/(\w+)\/surrogates$/))) {
      if (method === "POST" && String(body.kind).startsWith("field-")) {
        const done = this.runs.filter((r) => r.study_id === g![1] && r.state === "COMPLETED");
        const sg = { id: this.id("g"), study_id: g[1], owner_id: "tester", kind: body.kind, status: "ready",
          inputs: ["length", "rake_deg"], ranges: { length: [0.08, 0.4], rake_deg: [15, 65] }, outputs: ["Cp"], objectives: [],
          training_run_ids: done.map((r) => r.id), cv: { [done[0].id]: { all: 0.14 } }, progress: null,
          metrics: { field: { all: 14.1, screen: 19.0, helmet: 9.2, rider: 10.3, bike: 15.6 }, cd: { mean_abs_pct: 0.89, max_abs_pct: 2.42 },
                     holdout: 16, train: 64, reference: done[0].id, train_s: 1800 },
          worker: "ssh:gpu-host", device: "cuda (NVIDIA GeForce GTX 1070), torch 2.14", seconds: 1820, error: null,
          created_at: NOW, finished_at: NOW };
        this.surrogates.unshift(sg);
        return ok(sg, 202);
      }
      if (method === "POST") {  // trains at once in the mock
        const done = this.runs.filter((r) => r.study_id === g![1] && r.state === "COMPLETED");
        const sg = { id: this.id("g"), study_id: g[1], owner_id: "tester", kind: body.kind, status: "ready",
          inputs: ["thickness"], ranges: { thickness: [1.4, 2.2] },
          outputs: ["max_crush_mm", "peak_force_kN", "mean_force_kN"], objectives: ["max_crush_mm", "peak_force_kN"],
          training_run_ids: done.map((r) => r.id),
          metrics: { max_crush_mm: { n: done.length, r2: 0.981, rmse: 4, err_pct: 0.4, grade: "good" },
                     peak_force_kN: { n: done.length, r2: 0.62, rmse: 9, err_pct: 3.8, grade: "poor" },
                     mean_force_kN: { n: done.length, r2: null, rmse: 0, err_pct: 0, grade: "n/a" } },
          cv: Object.fromEntries(done.map((r) => [r.id, { max_crush_mm: (r.kpis.max_crush_mm as number) + 2,
                                                         peak_force_kN: (r.kpis.peak_force_kN as number) - 3 }])),
          worker: body.kind === "nn" ? "ssh:gpu-host" : "api", device: body.kind === "nn" ? "cuda (NVIDIA GeForce GTX 1070), torch 2.14" : "cpu (API)",
          seconds: 1.2, error: null, created_at: NOW, finished_at: NOW };
        this.surrogates.unshift(sg);
        return ok(sg, 202);
      }
      return ok(this.surrogates.filter((x) => x.study_id === g![1]));
    }
    if ((g = m(/^\/studies\/(\w+)\/surrogates\/(\w+)\/field(?:\/runs\/(\w+))?$/))) {
      const b64 = (a: Float32Array | Uint32Array) => Buffer.from(a.buffer).toString("base64");
      const mesh = (names: string[]) => ({ units: "m", indices: b64(new Uint32Array([0, 1, 2])),
        frames: [{ label: "final", positions: b64(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0])) }],
        fields: Object.fromEntries(names.map((n) => [n, { kind: "diverging", unit: "", range: [-1, 1],
          frames: [b64(new Float32Array([-0.5, 0.2, 0.9]))] }])) });
      if (g[3]) return ok({ mesh: mesh(["Cp (computed)", "Cp (predicted)", "Cp error (predicted - computed)"]),
        errors: { all: 0.141, screen: 0.19, cd_pred: 0.49, cd_true: 0.48 }, held_out: true, trained_on: false,
        cd_parts: { computed: { screen: 0.1, bike: 0.38 }, predicted: { screen: 0.105, bike: 0.385 } } });
      const d = (body.design ?? {}) as { length: number };
      return ok({ mesh: mesh(["Cp (predicted)"]), cd_pressure: 0.3 + d.length, novelty: 0.4, extrapolated: false,
        reference_run_id: "r0", cd_parts: { screen: d.length, helmet: -0.006, rider: 0.04, bike: 0.266 } });
    }
    if ((g = m(/^\/studies\/(\w+)\/surrogates\/(\w+)(\/predict|\/screen)?$/))) {
      const sg = this.surrogates.find((x) => x.id === g![2]);
      if (!sg) return ok({ detail: "surrogate not found" }, 404);
      const predict = (t: number) => ({ params: { thickness: t },
        pred: { max_crush_mm: [80 - 20 * (t - 1.4), 3], peak_force_kN: [150 + 300 * (t - 1.4) ** 2, 5], mean_force_kN: [40, 0] },
        novelty: 0.2, extrapolated: t > 2.25 });
      if (g[3] === "/predict") return ok((body.designs as { thickness: number }[]).map((d) => predict(d.thickness)));
      if (g[3] === "/screen") {
        const ts = [1.5, 1.7, 1.9, 2.1];
        const sample = Array.from({ length: 50 }, (_, i) => 1.4 + 0.8 * i / 49);
        const cons = (this.studies.find((x) => x.id === sg.study_id)?.constraints ?? []) as { kpi: string }[];
        const known = cons.filter((c) => (sg.outputs as string[]).includes(c.kpi));
        return ok({ status: "ok", all_checked: true, can_check: true, ...this.screening, study_objectives: null, constraints: known, unchecked_constraints: cons.filter((c) => !known.includes(c)),
          feasible_designs: known.length ? 1234 : null, training_conditions: [], surrogate_id: sg.id, n: body.n, predict_ms: 12.5, objectives: sg.objectives, inputs: sg.inputs,
          outputs: sg.outputs, designs: ts.map((t) => ({ ...predict(t), ...(known.length ? { feasible_p: 0.9 } : {}) })), front_size: 20000,
          sample: { params: sample.map((t) => [t]), outputs: sample.map((t) => Object.values(predict(t).pred).map((v) => v[0])) },
          sensitivity: { max_crush_mm: { thickness: 1 }, peak_force_kN: { thickness: 0.98 } } });
      }
      if (method === "DELETE") { this.surrogates = this.surrogates.filter((x) => x !== sg); return ok(null, 204); }
      const trials = this.studies.find((x) => x.id === sg.study_id)?.trials ?? [];
      const verification = trials.filter((t) => (t.spec as Json).surrogate_id === sg.id).flatMap((t) =>
        ((t.spec as { designs: { thickness: number }[] }).designs).map((d, i) => {
          const r = this.runs.find((x) => x.trial_id === t.id && x.params.thickness === d.thickness);
          const p = predict(d.thickness).pred;
          const actual = r ? { max_crush_mm: r.kpis.max_crush_mm as number, peak_force_kN: r.kpis.peak_force_kN as number } : {};
          return { trial_seq: t.seq, design: i + 1, params: d, run_id: r?.id ?? null, state: r?.state ?? null,
            pred: { max_crush_mm: p.max_crush_mm, peak_force_kN: p.peak_force_kN }, actual,
            error_pct: Object.fromEntries(Object.entries(actual).map(([k, a]) =>
              [k, +((((p as Record<string, number[]>)[k][0]) - a) / a * 100).toFixed(2)])) };
        }));
      return ok({ ...sg, verification });
    }
    if (path === "/directory") return ok({ users: [{ id: "tester", name: "tester" }, { id: "bob", name: "Bob" }], groups: ["cfd-team"] });
    if ((g = m(/^\/studies\/(\w+)$/))) {
      const s = this.studies.find((x) => x.id === g![1]);
      if (!s) return ok({ detail: "study not found" }, 404);
      if (method === "PATCH") Object.assign(s, body);
      return ok(this.studyView(s));
    }
    if ((g = m(/^\/studies\/(\w+)\/chats$/))) {
      if (method === "POST") {
        const c = { id: this.id("c"), title: "New chat", model: "qwen3.5:35b", provider: "ollama", status: "idle",
          messages: [], pending: null, usage: {}, updated_at: NOW, study_id: g[1] };
        this.chats.unshift(c);
        return ok(c, 201);
      }
      return ok(this.chats.filter((c) => c.study_id === g![1]));
    }
    if ((g = m(/^\/studies\/(\w+)\/trials(\/preview)?$/))) {
      const s = this.studies.find((x) => x.id === g![1])!;
      const spec = body.spec as { n?: number; ranges?: Record<string, [number, number]>; designs?: Json[] };
      const designs = spec.designs ?? Array.from({ length: spec.n ?? 2 }, (_, i) =>
        Object.fromEntries(Object.entries(spec.ranges ?? {}).map(([k, [lo, hi]]) =>
          [k, +(lo + ((i + 0.5) / (spec.n ?? 2)) * (hi - lo)).toFixed(3)])));
      const n = designs.length + (body.include_baseline ? 1 : 0);
      const runsNow = this.runs.filter((r) => r.study_id === s.id).length;
      const max = (s.budget as { max_runs?: number } | null)?.max_runs ?? this.maxRuns;
      const problems = runsNow + n > max ? [`${runsNow} runs + ${n} new would exceed the study's limit of ${max} runs`] : [];
      if (g[2] && body.kind === "surrogate") {
        return ok({ designs, plan_id: "plan-1", conditions: { element_size_mm: 5, mesher: "gmsh" }, spec: { ...spec, surrogate_kind: "gp", training_runs: 6,
          objectives: ["max_crush_mm", "peak_force_kN"],
          predictions: designs.map(() => ({ max_crush_mm: [70, 3], peak_force_kN: [170, 5], extrapolated: false })) },
          estimate: { runs: n, core_hours: n * 0.02, cost_usd: null, basis: "median", priced: false, ok: true, problems: [],
                      budget: this.studyView(s).budget } });
      }
      if (g[2] && body.kind === "suggest") {  // a model's proposals with their predictions
        const q = (spec as { q?: number }).q ?? 4;
        const sug = Array.from({ length: q }, (_, i) => ({ thickness: +(1.8 + 0.05 * i).toFixed(4) }));
        return ok({ designs: sug, spec: { ...spec, ranges: { thickness: [1.4, 2.2] }, training_runs: 6,
          objectives: ["max_crush_mm", "peak_force_kN"],
          predictions: sug.map((_, i) => ({ max_crush_mm: [30 + i, 3.5], peak_force_kN: [240 + i, 6.1], ei: 0.1 })) },
          estimate: { runs: q, core_hours: q * 0.02, cost_usd: null, basis: "median", priced: false, ok: true, problems: [],
                      budget: this.studyView(s).budget } });
      }
      if (g[2]) {
        return ok({ designs, spec: { ...spec, ranges: spec.ranges }, estimate: { runs: n, core_hours: n * 0.02,
          cost_usd: null, basis: "median of 3 completed runs", priced: false, ok: !problems.length, problems,
          budget: this.studyView(s).budget } });
      }
      if (problems.length) return ok({ detail: problems[0] }, 422);
      const seq = s.trials.length + 1;
      const trial = { id: this.id("t"), study_id: s.id, parent_trial_id: body.parent_trial_id ?? null, seq,
        kind: body.kind, label: `T${seq} ${body.kind} (${designs.length} designs)`, spec, note: body.note ?? "",
        chat_session_id: null, created_at: NOW };
      s.trials.push(trial);
      const made = designs.map((d, i) => run(this.id("r"), `${s.name} T${seq} D${String(i + 1).padStart(2, "0")}`,
        { study_id: s.id, trial_id: trial.id, params: { ...run("x", "x").params, ...d },
          kpis: crashKpis(2460 + i, 200 + 10 * i, 30 - i) }));
      this.runs.unshift(...made);
      return ok({ trial, runs: made }, 201);
    }
    if (path === "/chat/config") return ok(this.chatConfig);
    if (path === "/chats" && method === "GET") return ok(this.chats);
    if ((g = m(/^\/chats\/(\w+)$/)) && method === "PATCH") {
      const c = this.chats.find((x) => x.id === g![1])!;
      Object.assign(c, body);
      return ok(c);
    }
    if ((g = m(/^\/chats\/(\w+)$/)) && method === "DELETE") {
      this.chats = this.chats.filter((c) => c.id !== g![1]);
      return route.fulfill({ status: 204 });
    }
    if ((g = m(/^\/chats\/(\w+)\/decision$/)) && method === "POST") {
      const c = this.chats.find((x) => x.id === g![1])!;
      Object.assign(c, { status: "idle", pending: null });
      return ok({ accepted: true }, 202);
    }
    if ((g = m(/^\/chats\/(\w+)$/))) return ok({ ...this.chats.find((c) => c.id === g![1]) });
    return ok({ detail: `mock: no handler for ${method} ${path}` }, 404);
  }
}
