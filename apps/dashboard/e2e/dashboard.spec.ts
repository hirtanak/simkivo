import { expect, test, type Page } from "@playwright/test";
import qualification from "../../../docs/validation/0.9.0-qualification.json" with { type: "json" };
import { MockApi, run } from "./mock-api";

const NOW_ISO = "2026-12-01T10:00:00+00:00";

async function open(page: Page, api: MockApi, path: string) {
  // no console errors on any page
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  await api.install(page);
  await page.goto(path);
  return errors;
}

test("runs: product tabs, study column and study filter", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Thickness", product: "crashbox", budget: null,
                     trials: [{ id: "t1", study_id: "s1", seq: 2, kind: "doe", label: "T2 doe", spec: {}, note: "" }] });
  api.runs.push(run("r1", "Box D01", { study_id: "s1", trial_id: "t1" }), run("r2", "Hand made"),
                run("r3", "Ahmed 25", { product: "ahmed", kpis: { Cd: 0.28, Cl: 0.1 } }));
  const errors = await open(page, api, "/");
  await expect(page.getByRole("heading", { name: "Runs" })).toBeVisible();
  await expect(page.getByText("3 runs")).toBeVisible();
  await expect(page.getByRole("link", { name: "Thickness · T2" })).toHaveAttribute("href", "/studies?id=s1&trial=t1");

  await page.getByRole("tab", { name: "crashbox" }).click();
  await expect(page.getByRole("columnheader", { name: /Absorbed energy/ })).toBeVisible();
  await expect(page.getByRole("link", { name: "Ahmed 25" })).toHaveCount(0);
  await page.getByLabel("Filter by study").selectOption("s1");
  await expect(page.getByRole("link", { name: "Box D01" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Hand made" })).toHaveCount(0);
  await page.getByLabel("Filter by study").selectOption("none");
  await expect(page.getByRole("link", { name: "Hand made" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: create two, switch, add a DOE trial after previewing it", async ({ page }) => {
  const api = new MockApi();
  const errors = await open(page, api, "/studies");
  for (const name of ["Box A", "Box B"]) {
    await page.getByRole("button", { name: "New study" }).click();
    await page.getByLabel("Name").fill(name);
    await page.getByRole("button", { name: "Create" }).click();
    await expect(page.getByRole("heading", { name })).toBeVisible();
  }
  const list = page.getByRole("navigation", { name: "Studies" });
  await list.getByRole("link", { name: /Box A/ }).click();
  await expect(page.getByRole("heading", { name: "Box A" })).toBeVisible();
  await expect(page.getByText("(product defaults when created)")).toBeVisible();
  await expect(page.getByText(/\$0\.00 of \$100\.00 · 0 of 1000 runs/)).toBeVisible();

  await page.getByRole("button", { name: "New trial" }).click();
  await page.getByRole("checkbox", { name: /Wall thickness|thickness/i }).check();
  await page.getByLabel("Designs", { exact: true }).fill("4");
  await page.getByRole("button", { name: "Preview designs" }).click();
  await expect(page.getByRole("cell", { name: "D04" })).toBeVisible();
  // a study without a baseline also runs the unchanged design by default: 4 + 1
  await expect(page.getByLabel("Also run the unchanged baseline")).toBeChecked();
  await expect(page.getByText(/Estimate: 5 runs/)).toBeVisible();
  await page.getByRole("button", { name: "Submit 5 runs" }).click();

  await expect(page.getByRole("button", { name: "T1 doe (4 designs)" })).toBeVisible();
  await expect(page).toHaveURL(/trial=t/);
  const submitted = api.calls.find((c) => c.method === "POST" && /\/trials$/.test(c.path))!;
  expect(submitted.body).toMatchObject({ kind: "doe", include_baseline: true, cluster: "dev-slurm",
                                         spec: { n: 4, ranges: { thickness: [expect.any(Number), expect.any(Number)] } } });
  // the ranking shows the trial's designs, best absorbed energy first
  await expect(page.getByRole("link", { name: "Box A T1 D04" }).first()).toBeVisible();
  // the other study has no trials: switching shows it empty
  await list.getByRole("link", { name: /Box B/ }).click();
  await expect(page.getByText("No trials yet.")).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: a trial over the run limit cannot be submitted", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Tight", product: "crashbox", budget: { max_runs: 3 }, trials: [] });
  await open(page, api, "/studies?id=s1");
  await expect(page.getByText(/0 of 3 runs/)).toBeVisible();
  await page.getByRole("button", { name: "New trial" }).click();
  await page.getByRole("tab", { name: "Hand-picked designs" }).click();
  await page.locator("textarea").fill(JSON.stringify([1.5, 1.6, 1.7, 1.8].map((t) => ({ thickness: t }))));
  await page.getByRole("button", { name: "Preview designs" }).click();
  await expect(page.getByText(/would exceed the study's limit of 3 runs/)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Submit/ })).toBeDisabled();
});

test("run detail: checks that the run has, and the crush from the first contact", async ({ page }) => {
  const api = new MockApi();
  const r = run("r1", "Box");
  api.runs.push({ ...r, kpis: { ...r.kpis, max_crush_mm: 53.33, crush_stroke_mm: 52.83, energy_error_pct: -0.4, contact_energy_ratio: 0.0026,
    _warnings: ["the time history is incomplete (it starts at 4 ms): the run is not compared with others"] as never } },
                run("r2", "Older box"));
  const errors = await open(page, api, "/runs/r1");
  await expect(page.locator(".tile", { hasText: "Crush from contact" })).toContainText("52.8mm");
  await expect(page.getByRole("heading", { name: "Checks" })).toBeVisible();
  await expect(page.getByText(/time history is incomplete/)).toBeVisible();
  await expect(page.getByRole("row", { name: /Energy error in the solver log/ })).toContainText("-0.4 %");
  await expect(page.getByRole("row", { name: /Impactor stops/ })).toHaveCount(0);  // this run lacks it
  await page.goto("/runs/r2");  // from a version without checks
  await expect(page.getByRole("heading", { name: "Older box" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Checks" })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("run detail: a walltime failure offers a retry with twice the limit", async ({ page }) => {
  const api = new MockApi();
  api.runs.push(run("r1", "Long box", { state: "FAILED", failure: "walltime", walltime: "00:30:00",
    error: "scheduler state TIMEOUT: the job stopped at the wall-clock limit (00:30:00). Retry it with a longer walltime.",
    kpis: {} }));
  const errors = await open(page, api, "/runs/r1");
  await expect(page.getByText(/stopped at the wall-clock limit/)).toBeVisible();
  // the crash box cannot continue a job: only Retry is offered
  await expect(page.getByRole("button", { name: "Resume…" })).toHaveCount(0);
  await page.getByRole("button", { name: "Retry…" }).click();
  await expect(page.getByLabel("Wall-clock limit (HH:MM:SS)")).toHaveValue("01:00:00");
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page).toHaveURL(/\/runs\/r\d+/);
  const call = api.calls.find((c) => c.path === "/runs/r1/restart")!;
  expect(call.body).toEqual({ mode: "retry", walltime: "01:00:00" });
  expect(errors).toEqual([]);
});

test("run detail: results that could not be copied are fetched again, without a new job", async ({ page }) => {
  const api = new MockApi();
  api.runs.push(run("r1", "Box", { state: "ERROR", failure: "fetch", job_id: "42", error: "the job has ended, but its results could not be copied", kpis: {} }),
    run("r2", "Never submitted", { state: "ERROR", job_id: null, error: "case build failed", kpis: {} }));
  const errors = await open(page, api, "/runs/r2");
  await expect(page.getByRole("button", { name: "Retry…" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Fetch results again" })).toHaveCount(0);
  await page.goto("/runs/r1");
  await page.getByRole("button", { name: "Fetch results again" }).click();
  await expect.poll(() => api.calls.some((c) => c.path === "/runs/r1/refetch" && c.method === "POST")).toBe(true);
  expect(api.calls.some((c) => c.path.endsWith("/restart"))).toBe(false);
  expect(errors).toEqual([]);
});

test("run detail: deleting a run asks about its job directory; if that fails the run stays", async ({ page }) => {
  const api = new MockApi();
  api.jobDirError = "the job directory could not be deleted, and the run was kept: no route";
  api.runs.push(run("r1", "Box", { job_id: "42", workdir: "/w/crashbox-r1", kpis: {} }));
  const errors = await open(page, api, "/runs/r1");
  await page.getByRole("button", { name: "Delete…" }).click();
  const files = page.getByLabel(/Also delete the job directory/);
  await expect(files).toBeChecked();
  await expect(page.getByText("/w/crashbox-r1 (kept while")).toBeVisible();
  await page.getByRole("button", { name: "Delete run" }).click();
  await expect(page.getByText(/the run was kept: no route/)).toBeVisible();
  await files.uncheck();
  await page.getByRole("button", { name: "Delete run" }).click();
  await expect(page).toHaveURL(/3100\/$/);
  expect(api.runs).toEqual([]);
  expect(errors.filter((e) => !e.includes("502"))).toEqual([]);
});

test("chat: offline mode lists local models and locks a Claude chat", async ({ page }) => {
  const api = new MockApi();
  api.chats.push({ id: "c1", title: "Old Claude chat", model: "claude-opus-5-5", provider: "anthropic",
    status: "idle", messages: [{ id: "m1", role: "user", content: "hello", ts: "2026-12-01T10:00:00Z" }],
    pending: null, usage: {}, updated_at: "2026-12-01T10:00:00Z", study_id: null });
  const errors = await open(page, api, "/chat?id=c1");
  await expect(page.getByText("Offline: local LLM only, nothing leaves the site")).toBeVisible();
  await expect(page.locator("optgroup[label='Local LLM (Ollama)'] option")).toHaveText(["qwen3.5:35b"]);
  await expect(page.locator("optgroup[label='Claude API (online)']")).toHaveCount(0);
  await expect(page.getByText(/which the server's LLM mode \(offline\) does not allow/)).toBeVisible();
  await expect(page.locator("textarea")).toBeDisabled();
  expect(errors).toEqual([]);
});

test("login: an expired session goes to the login page", async ({ page }) => {
  await page.route("**/api/**", (route) => route.fulfill({ status: 401, contentType: "application/json",
                                                            body: JSON.stringify({ detail: "login required" }) }));
  await page.goto("/");
  await expect(page).toHaveURL(/\/login\?next=%2F/);
  await expect(page.getByRole("button", { name: /log in|sign in/i })).toBeVisible();
});

test("clusters: a cloud server and cluster, deploying solvers starts an operation", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.servers.push({ name: "lab", kind: "azure-cyclecloud", state: "ready", created_at: NOW_ISO, spec: {},
    record: { region: "japaneast", resource_group: "simkivo-lab-rg", subscription_name: "Test subscription",
              public_ip: "198.51.100.7", url: "https://198.51.100.7/" } });
  api.cloudClusters.push({ name: "lab-slurm", scheduler: "slurm", provider: "cyclecloud", source: "db",
    description: "Azure CycleCloud slurm on lab (japaneast)", host: "10.40.1.5", defaults: { queue: "htc" },
    price_per_core_hour: 0.01, max_tasks_per_node: 4, auto_stop_idle_minutes: 60,
    cloud_status: { state: "READY", busy: false, stops_in_minutes: 42, auto_stop_idle_minutes: 60 } });
  const errors = await open(page, api, "/clusters");
  await expect(page.getByRole("cell", { name: "Test subscription / simkivo-lab-rg" })).toBeVisible();
  await expect(page.getByText("Running in the cloud (billed per hour): lab-slurm.")).toBeVisible();

  const card = page.locator(".card").filter({ hasText: "Azure CycleCloud slurm on lab" });
  await card.getByRole("button", { name: "Deploy solvers" }).click();
  await expect(page.getByText("Deploy solvers lab-slurm")).toBeVisible();
  await expect(page.getByText(/solvers: in progress/)).toBeVisible();
  expect(api.calls.find((c) => c.path === "/clusters/lab-slurm/deploy-solvers")?.body).toEqual({ opencourant: true });
  expect(errors).toEqual([]);
});

test("run detail: a waiting cloud run says which nodes fail to set up", async ({ page }) => {
  const api = new MockApi();
  api.runs.push(run("r1", "Cloud box", { state: "CONFIGURING", cluster: "lab-u22", kpis: {}, finished_at: null,
    notice: "Cluster nodes are not coming up: lab-u22-htc-1: cluster-init stage 'configure' for project 'simkivo' failed" }));
  const errors = await open(page, api, "/runs/r1");
  await expect(page.getByText(/not coming up: lab-u22-htc-1/)).toBeVisible();
  expect(errors).toEqual([]);
});

test("new run: clusters without the product's solver cannot be chosen", async ({ page }) => {
  const api = new MockApi();
  api.cloudClusters.push({ name: "lab-pbs", scheduler: "pbs", provider: "cyclecloud", source: "db",
    description: "Azure", host: "10.40.1.5", defaults: {}, price_per_core_hour: 0.01, max_tasks_per_node: 4,
    solvers: ["opencourant"], cloud_status: null });
  const errors = await open(page, api, "/runs/new");
  await page.getByRole("button", { name: /Ahmed/ }).click();
  await expect(page.locator("option", { hasText: "lab-pbs (pbs) — no openfoam" })).toBeDisabled();
  await page.getByLabel("MPI ranks").fill("8");
  await page.getByLabel("Cluster").selectOption("dev-slurm");
  expect(errors).toEqual([]);
});

test("new run: a case whose mesher is not installed cannot be submitted", async ({ page }) => {
  const api = new MockApi();
  api.meshers = { crashbox: { meshnavo: null, gmsh: "Gmsh is not installed" } };
  const errors = await open(page, api, "/runs/new");
  const submit = page.getByRole("button", { name: "Build and submit" });
  await expect(submit).toBeEnabled();
  await page.getByLabel(/^Mesher/).selectOption("gmsh");
  await expect(page.getByText("Gmsh is not installed")).toBeVisible();
  await expect(submit).toBeDisabled();
  expect(errors).toEqual([]);
});

test("terminal: buttons open a new tab with a live shell; a stopped cluster offers to start it", async ({ page, context }) => {
  const api = new MockApi();
  api.terminal = { ...api.terminal, enabled: true, clusters: ["lab-u22"] };
  api.cloudClusters.push({ name: "lab-u22", scheduler: "slurm", provider: "cyclecloud", source: "db",
    description: "Azure CycleCloud slurm on lab", host: "10.40.1.4", defaults: {}, price_per_core_hour: 0.01,
    max_tasks_per_node: 4, cloud_status: { state: "READY", busy: false }, terminals: 0 });
  api.runs.push(run("r1", "Box", { cluster: "lab-u22", state: "RUNNING", workdir: "/shared/home/x/job", finished_at: null }));
  const sent: string[] = [];
  await context.routeWebSocket(/\/api\/terminal\/ws/, (ws) => {
    ws.onMessage((m) => {
      if (typeof m === "string") {
        sent.push(m);
        if (JSON.parse(m).type === "resize" && sent.length === 1) {
          ws.send(JSON.stringify({ type: "status", state: "connected", detail: "lab-u22 · Box", session: "s1" }));
          ws.send(Buffer.from("cycleadmin@scheduler:~/job$ "));
        }
      } else {
        ws.send(Buffer.from(`echo:${Buffer.from(m).toString()}`));
      }
    });
  });
  const errors = await open(page, api, "/runs/r1");
  await expect(page.getByRole("button", { name: "Terminal on compute node" })).toBeVisible();
  const [tab] = await Promise.all([context.waitForEvent("page"), page.getByRole("button", { name: "Terminal", exact: true }).click()]);
  await api.install(tab);
  await expect(tab.getByText(/connected · lab-u22 · Box/)).toBeVisible();
  await expect(tab.locator(".xterm-rows")).toContainText("cycleadmin@scheduler:~/job$");
  await tab.locator(".terminal-box").click();
  await tab.keyboard.type("ls");
  await expect(tab.locator(".xterm-rows")).toContainText("echo:l");
  expect(JSON.parse(sent[0])).toMatchObject({ type: "resize" });
  const ticket = api.calls.find((c) => c.path === "/terminal/tickets");
  expect(ticket?.body).toEqual({ cluster: "lab-u22", run_id: "r1", node: "scheduler" });

  // a stopped cluster: no connection, a start button instead
  const stopped = await context.newPage();
  await api.install(stopped);
  await stopped.goto("/terminal?cluster=stopped-cc");
  await expect(stopped.getByText(/is not running/)).toBeVisible();
  await expect(stopped.getByRole("button", { name: "Start stopped-cc" })).toBeVisible();
  await expect(stopped.getByRole("button", { name: "Reconnect" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("terminal: a cluster is switched to personal accounts; the terminal opens once yours is tested", async ({ page, context }) => {
  const api = new MockApi();
  api.role = "admin";
  api.terminal = { ...api.terminal, enabled: true, clusters: ["site"], admin_shell: true, can_be_personal: ["site"],
    accounts: { site: { personal: false, linux_user: null, verified: false } } };
  api.cloudClusters.push({ name: "site", scheduler: "slurm", provider: "onprem", source: "db", role: "admin",
    description: "Site cluster", host: "login.example", defaults: {}, price_per_core_hour: null, max_tasks_per_node: 4, cloud_status: null });
  const errors = await open(page, api, "/clusters");
  const shell = page.getByRole("button", { name: "Terminal", exact: true });
  await expect(shell).toBeEnabled();
  await expect(page.getByRole("button", { name: "Administrator shell" })).toHaveCount(0);
  await page.getByRole("button", { name: "Terminal account" }).click();
  await page.getByLabel("Terminals open as each person's own account").click();
  await expect(page.getByLabel("Terminals open as each person's own account")).toBeChecked();
  await expect(shell).toBeDisabled();
  await page.getByLabel("Your login on site").fill("alice");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("restrict,pty ssh-ed25519 AAAAtest simkivo-terminal")).toBeVisible();
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText(/Permission denied/)).toBeVisible();
  await expect(shell).toBeDisabled();
  api.keyInstalled = true;
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText("Tested: terminals open with it")).toBeVisible();
  await expect(shell).toBeEnabled();
  const [tab] = await Promise.all([context.waitForEvent("page"), page.getByRole("button", { name: "Administrator shell" }).click()]);
  await expect(tab).toHaveURL(/admin=1/);
  expect(errors.filter((e) => !/409/.test(e))).toEqual([]);
});

test("terminal: on a cluster made in a cloud, one click sets up your account", async ({ page }) => {
  const api = new MockApi();
  api.terminal = { ...api.terminal, enabled: true, clusters: ["lab"],
    accounts: { lab: { personal: true, linux_user: null, verified: false, automatic: true } } };
  api.cloudClusters.push({ name: "lab", scheduler: "slurm", provider: "cyclecloud", source: "db", role: "user",
    description: "Azure", host: "10.40.1.4", defaults: {}, price_per_core_hour: null, max_tasks_per_node: 4, cloud_status: null });
  const errors = await open(page, api, "/clusters");
  const shell = page.getByRole("button", { name: "Terminal", exact: true });
  await expect(shell).toBeDisabled();
  await page.getByRole("button", { name: "Terminal account" }).click();
  await expect(page.getByLabel("Your login on lab")).toHaveCount(0);
  await page.getByRole("button", { name: "Set up my account" }).click();
  await expect(page.getByRole("button", { name: "Setting up…" })).toBeDisabled();
  await expect(page.getByText("Ready: terminals open as alice")).toBeVisible();
  await expect(shell).toBeEnabled();
  expect(errors).toEqual([]);
});

test("terminal: no buttons unless the terminal is enabled for the login", async ({ page }) => {
  const api = new MockApi();
  api.cloudClusters.push({ name: "lab-u22", scheduler: "slurm", provider: "cyclecloud", source: "db",
    description: "Azure", host: "10.40.1.4", defaults: {}, price_per_core_hour: 0.01, max_tasks_per_node: 4,
    cloud_status: null });
  const errors = await open(page, api, "/clusters");
  await expect(page.getByText("Azure", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Terminal" })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("clusters: New OpenPBS cluster without a server creates one with the cluster, priced together", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  const errors = await open(page, api, "/clusters");
  await page.getByRole("button", { name: "New Azure CycleCloud OpenPBS cluster" }).click();
  await page.getByRole("button", { name: "Create a server with an OpenPBS cluster" }).click();
  await expect(page.getByRole("checkbox", { name: /OpenPBS cluster/ })).toBeChecked();
  await page.getByRole("button", { name: "Check and show the cost" }).click();
  await expect(page.getByText("$0.350 per hour")).toBeVisible();  // server 0.10 + cluster 0.25
  await page.getByRole("checkbox", { name: /I approve/ }).check();
  await page.getByRole("button", { name: "Create server and 1 cluster" }).click();
  const call = api.calls.find((c) => c.path === "/cloud/servers" && c.method === "POST")!;
  expect((call.body as { clusters: unknown }).clusters).toEqual([{ name: "lab-pbs", spec: { scheduler: "pbs" } }]);
  const plan = api.calls.find((c) => c.path === "/cloud/plan" && (c.body as { what: string }).what === "cluster")!;
  expect((plan.body as { server_spec: { region: string } }).server_spec.region).toBe("japaneast");
  expect(errors).toEqual([]);
});

test("clusters: New Slurm cluster on a ready server; a cloud cluster shows the disks it keeps", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.servers.push({ name: "lab", kind: "azure-cyclecloud", state: "ready", created_at: NOW_ISO, spec: {},
    record: { region: "japaneast", resource_group: "simkivo-lab-rg" } });
  api.cloudClusters.push({ name: "lab-pbs", scheduler: "pbs", provider: "cyclecloud", source: "db",
    description: "Azure CycleCloud pbs on lab", host: "10.40.1.5", defaults: {}, price_per_core_hour: 0.01,
    max_tasks_per_node: 4, cloud_status: { state: "STOPPED", busy: false } });
  api.disks = [{ name: "server-ABC-sched", size_gb: 64, state: "Unattached", sku: "StandardSSD_LRS" },
               { name: "server-ABC-shared", size_gb: 128, state: "Unattached", sku: "StandardSSD_LRS" }];
  const errors = await open(page, api, "/clusters");
  await expect(page.getByText("Disks: sched 64 GB, shared 128 GB · kept while stopped, reused when started")).toBeVisible();
  const group = page.getByRole("group", { name: "Create with Azure CycleCloud" });
  await expect(group).toContainText("Azure CycleCloud");
  await expect(group.getByRole("button")).toHaveText(["New server", "Slurm cluster", "OpenPBS cluster"]);
  await page.getByRole("button", { name: "New Azure CycleCloud Slurm cluster" }).click();
  await expect(page.getByRole("heading", { name: "New Azure CycleCloud Slurm cluster on lab" })).toBeVisible();
  await expect(page.getByLabel("Name", { exact: true })).toHaveValue("lab-slurm");
  await page.getByRole("button", { name: "Check and show the cost" }).click();
  await page.getByRole("checkbox", { name: /I approve/ }).check();
  await page.getByRole("button", { name: "Create cluster" }).click();
  const call = api.calls.find((c) => c.path === "/cloud/servers/lab/clusters")!;
  expect(call.body).toEqual({ name: "lab-slurm", spec: { scheduler: "slurm" } });
  page.once("dialog", (d) => { expect(d.message()).toContain("CycleCloud deletes its nodes and its disks (sched 64 GB, shared 128 GB)"); d.dismiss(); });
  await page.locator(".card").filter({ hasText: "Azure CycleCloud pbs on lab" }).getByRole("button", { name: "Delete" }).click();
  expect(errors).toEqual([]);
});

test("studies: a suggested trial previews the model's predictions", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null,
                     trials: [{ id: "t1", study_id: "s1", seq: 1, kind: "doe", label: "T1 doe", spec: {}, note: "" }] });
  const errors = await open(page, api, "/studies?id=s1");
  await page.getByRole("button", { name: "New trial" }).click();
  await page.getByRole("tab", { name: "Suggest next (Bayesian)" }).click();
  await page.getByLabel("Designs", { exact: true }).fill("3");
  await page.getByRole("button", { name: "Preview designs" }).click();
  await expect(page.getByText("Model of 6 completed runs.")).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "max_crush_mm (predicted)" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "31 ± 3.5" })).toBeVisible();
  const prev = api.calls.find((c) => c.path.endsWith("/trials/preview"))!;
  expect(prev.body).toMatchObject({ kind: "suggest", spec: { q: 3 }, array: true });
  expect(errors).toEqual([]);
});

test("studies: constraints on results grey out the designs that break them and can be edited", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [],
                     constraints: [{ kpi: "peak_force_kN", op: "<=", value: 200 }] });
  const kpis = (crush: number, f: number) => ({ ...run("x", "x").kpis, max_crush_mm: crush, peak_force_kN: f });
  api.runs.push(run("r1", "Box D01", { study_id: "s1", kpis: kpis(40, 160) }),
                run("r2", "Box D02", { study_id: "s1", kpis: kpis(30, 240) }));
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.getByText("peak_force_kN ≤ 200 kN")).toBeVisible();
  await expect(page.getByText("1 of 2 designs meet peak_force_kN ≤ 200")).toBeVisible();
  // the design with less crush breaks the limit: not the best, marked in the ranking
  await expect(page.locator(".tile").first()).toContainText("Box D01");
  await expect(page.getByText("breaks peak_force_kN ≤ 200 (240)")).toBeVisible();
  await page.getByRole("button", { name: "Edit" }).first().click();
  await page.getByLabel("Limit").fill("300");
  await page.getByRole("button", { name: "Save" }).click();
  const patch = api.calls.find((c) => c.method === "PATCH" && c.path.endsWith("/studies/s1"))!;
  expect(patch.body).toEqual({ constraints: [{ kpi: "peak_force_kN", op: "<=", value: 300 }] });
  await expect(page.getByText("2 of 2 designs meet peak_force_kN ≤ 300")).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: a failed run and one that ended before the impactor stopped are not ranked", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [] });
  const kpis = (crush: number, v: number) => ({ ...run("x", "x").kpis, max_crush_mm: crush, crush_complete: v <= 0 ? 1 : 0 });
  api.runs.push(run("r1", "Box D01", { study_id: "s1", kpis: kpis(40, -1.1) }),
                run("r2", "Box D02", { study_id: "s1", kpis: kpis(0.2, 10) }),
                run("r3", "Box D03", { study_id: "s1", state: "FAILED", kpis: kpis(0.1, -1) }));
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.locator(".tile").first()).toContainText("Box D01");
  await expect(page.getByText("2 completed, 1 failed · 1 not ranked (needs crush_complete ≥ 1)")).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: runs under different conditions are ranked apart", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [],
                     conditions: [{ id: "a", label: "element_size_mm=5", run_ids: ["r1", "r2"] }, { id: "b", label: "element_size_mm=2", run_ids: ["r3"] }] });
  const kpis = (crush: number) => ({ ...run("x", "x").kpis, max_crush_mm: crush });
  api.runs.push(run("r1", "Box D01", { study_id: "s1", kpis: kpis(32) }), run("r2", "Box D02", { study_id: "s1", kpis: kpis(38) }),
                run("r3", "Box fine", { study_id: "s1", kpis: kpis(30) }));
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.locator(".tile").first()).toContainText("Box D01");  // not the fine run, though its crush is less
  await page.getByLabel("Conditions").selectOption({ label: "element_size_mm=2 (1)" });
  await expect(page.locator(".tile").first()).toContainText("Box fine");
  expect(errors).toEqual([]);
});

test("the crash box says what its results are good for, and which peak force is not decided", async ({ page }) => {
  const api = new MockApi();
  const why = "peak_force_kN is not reliable for this design: it depends on the mesh";
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [] });
  api.runs.push(run("r1", "Box D01", { study_id: "s1", uncertain: { peak_force_kN: why }, kpis: { ...run("x", "x").kpis, max_crush_mm: 32, _warnings: [why] } }),
                run("r2", "Box D02", { study_id: "s1", kpis: { ...run("x", "x").kpis, max_crush_mm: 38, peak_force_kN: 180 } }));
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.getByText("For comparing designs, not for absolute values")).toBeVisible();
  await expect(page.locator(".tile").first()).toContainText(why);
  await expect(page.locator("tr", { hasText: "Box D01" }).last()).toContainText("not decided");
  await expect(page.locator("tr", { hasText: "Box D02" }).last()).not.toContainText("not decided");
  await page.goto("/compare?ids=r1,r2");
  await expect(page.getByText(`Box D01: ${why}`)).toBeVisible();
  await expect(page.locator("tr", { hasText: "Peak force" }).first()).toContainText("not decided");
  await page.goto("/runs/new");
  await expect(page.getByText("For comparing designs, not for absolute values")).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: a peak force that depends on the mesh is in no ranking, front or limit, whatever is looked at", async ({ page }) => {
  // the solves of the release with the default mesher; the study asks for the crush alone
  const api = new MockApi();
  const solves = qualification.solves.filter((s) => s.mesher === "meshnavo" && s.size === 5);
  const marked = solves.filter((s) => s.late_force_ratio >= 0.8).map((s) => s.name);
  const front = qualification.decisions["5"].pareto.meshnavo;
  expect(marked.length).toBe(5);
  const study = { id: "s1", name: "Box", product: "crashbox", budget: null, trials: [], objectives: ["max_crush_mm"], constraints: [] as object[] };
  api.studies.push(study as never);
  for (const s of solves) {
    const { problems: _p, ...kpis } = s;
    api.runs.push(run(s.name, s.name, { study_id: "s1", kpis: kpis as never,
      uncertain: marked.includes(s.name) ? { peak_force_kN: "it depends on the mesh" } : {} }));
  }
  const errors = await open(page, api, "/studies?id=s1");
  const table = page.locator("table").last();
  const row = (name: string) => table.locator("tbody tr").filter({ has: page.getByRole("link", { name, exact: true }) });
  // by the crush every design has a rank
  await expect(table.locator("tbody tr")).toHaveCount(18);
  await expect(row("bead-xy").locator("td").nth(1)).not.toHaveText("–");
  await page.locator("label", { hasText: /^Y/ }).locator("select").first().selectOption("peak_force_kN");
  await expect(row("bead-xy")).toContainText("not decided: Peak force");
  // the front of crush and peak force is the one that was qualified
  for (const s of solves) await expect(row(s.name).getByText("· Pareto")).toHaveCount(front.includes(s.name) ? 1 : 0);
  // by the peak force, which is no objective of the study, the marked designs have none
  await page.getByLabel("Rank by").selectOption("peak_force_kN");
  for (const name of marked) await expect(row(name).locator("td").nth(1)).toHaveText("–");
  await expect(page.locator(".tile").first()).toContainText(qualification.decisions["5"].peak_force_kN.best.meshnavo);
  await expect(page.locator(".tile").first()).toContainText("5 not decided: not ranked");
  // 119 kN with one mesher, 166 kN with the other: a limit of 140 kN is not met
  study.constraints = [{ kpi: "peak_force_kN", op: "<=", value: 140 }];
  await page.reload();
  await expect(row("bead-xy").locator("td").nth(1)).toHaveText("–");
  await expect(page.locator(".tile").first()).toContainText("Best design by");
  for (const name of marked) await expect(page.locator(".tile").first()).not.toContainText(name);
  expect(errors).toEqual([]);
});

test("studies: a baseline under other conditions is neither ranked nor compared with", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [], baseline_run_id: "r0",
                     conditions: [{ id: "b", label: "element_size_mm=2", run_ids: ["r1", "r2"] }, { id: "a", label: "element_size_mm=5", run_ids: ["r0"] }] });
  const kpis = (crush: number) => ({ ...run("x", "x").kpis, max_crush_mm: crush });
  api.runs.push(run("r0", "Stock", { study_id: "s1", kpis: kpis(20) }), run("r1", "Box D01", { study_id: "s1", kpis: kpis(32) }),
                run("r2", "Box D02", { study_id: "s1", kpis: kpis(38) }));
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.locator(".tile").first()).toContainText("Box D01");
  await expect(page.getByText("the baseline Stock was computed under other conditions (element_size_mm=5): not compared")).toBeVisible();
  await expect(page.getByLabel("Conditions")).toHaveCount(0);  // the designs share theirs
  expect(errors).toEqual([]);
});

test("studies: a baseline that ended before the impactor stopped is no reference", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [], baseline_run_id: "r0",
                     conditions: [{ id: "b", label: "", run_ids: ["r0", "r1", "r2"] }] });
  const kpis = (crush: number, v = -1.1) => ({ ...run("x", "x").kpis, max_crush_mm: crush, crush_complete: v <= 0 ? 1 : 0 });
  api.runs.push(run("r0", "Stock", { study_id: "s1", kpis: kpis(20, 3) }), run("r1", "Box D01", { study_id: "s1", kpis: kpis(32) }),
                run("r2", "Box D02", { study_id: "s1", kpis: kpis(38) }));
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.locator(".tile").first()).toContainText("Box D01");
  await expect(page.getByText("the baseline Stock cannot be compared with (needs crush_complete ≥ 1)")).toBeVisible();
  await expect(page.locator(".tile").first()).not.toContainText("%");
  expect(errors).toEqual([]);
});

test("login: single sign-on button keeps where to go back, and shows why a sign-on failed", async ({ page }) => {
  const api = new MockApi();
  api.authConfig = { password: true, oidc: { name: "Lab login" } };
  const errors = await open(page, api, "/login?next=%2Fstudies&error=this%20account%27s%20email%20domain%20may%20not%20use%20Simkivo");
  const sso = page.getByRole("link", { name: "Sign in with Lab login" });
  await expect(sso).toHaveAttribute("href", "/api/auth/oidc/start?next=%2Fstudies");
  await expect(page.getByText("this account's email domain may not use Simkivo")).toBeVisible();
  await expect(page.getByLabel("Password")).toBeVisible();  // local accounts still work
  api.authConfig = { password: false, oidc: { name: "Lab login" } };
  await page.goto("/login");
  await expect(page.getByRole("link", { name: "Sign in with Lab login" })).toBeVisible();
  await expect(page.getByLabel("Password")).toHaveCount(0);
  for (const elsewhere of ["//evil.example", "/\\evil.example", "/\t/evil.example"]) {  // never to another site
    await page.goto(`/login?next=${encodeURIComponent(elsewhere)}`);
    await expect(page.getByRole("link", { name: "Sign in with Lab login" })).toHaveAttribute("href", "/api/auth/oidc/start?next=%2F");
  }
  expect(errors).toEqual([]);
});

test("studies: a viewer of a shared study sees it but cannot change it; the owner shares", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Shared box", product: "crashbox", budget: null, owner_id: "alice", role: "viewer",
                     trials: [{ id: "t1", study_id: "s1", seq: 1, kind: "doe", label: "T1 doe", spec: {}, note: "" }] },
                   { id: "s2", name: "My box", product: "crashbox", budget: null, trials: [] });
  const errors = await open(page, api, "/studies?id=s1");
  await expect(page.getByText("Shared with you by alice as viewer: you can look, not change.")).toBeVisible();
  await expect(page.getByRole("link", { name: /Shared box.*shared by alice \(viewer\)/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "New trial" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Share" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Delete" })).toHaveCount(0);

  await page.goto("/studies?id=s2");
  await page.getByRole("button", { name: "Share" }).click();
  await expect(page.getByText("Not shared.")).toBeVisible();
  await page.getByLabel("Share with").selectOption("group");
  await page.getByLabel("Name").fill("cfd-team");
  await page.getByLabel("Role", { exact: true }).selectOption("editor");
  await page.getByRole("button", { name: "Add" }).click();
  await expect(page.getByRole("cell", { name: "cfd-team" })).toBeVisible();
  const put = api.calls.find((c) => c.method === "PUT" && c.path === "/studies/s2/members")!;
  expect(put.body).toEqual({ members: [{ type: "group", principal: "cfd-team", role: "editor" }] });
  expect(errors).toEqual([]);
});

test("chat: the owner shares a study chat; someone else reads it without writing", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [] });
  const base = { title: "Thickness ideas", model: "qwen3.5:35b", provider: "ollama", status: "idle", pending: null,
                 usage: {}, updated_at: "2026-12-01T10:00:00+00:00", study_id: "s1",
                 messages: [{ id: "m1", role: "user", content: "thinner walls?" }] };
  api.chats.push({ ...base, id: "c1", owner_id: "tester", shared: false },
                 { ...base, id: "c2", owner_id: "alice", shared: true, title: "Alice's chat" });
  const errors = await open(page, api, "/chat?id=c1");
  await page.getByLabel("Share with the study's members").check();
  const patch = api.calls.find((c) => c.method === "PATCH" && c.path === "/chats/c1")!;
  expect(patch.body).toEqual({ shared: true });
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();

  await page.goto("/chat?id=c2");
  await expect(page.getByText("shared by alice (read-only)")).toBeVisible();
  await expect(page.getByText("thinner walls?")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("users: an administrator sees the users and changes a role", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.users = [{ id: "tester", name: "Tester", email: null, role: "admin", sso: false, password: true, groups: [] },
               { id: "alice", name: "Alice Example", email: "alice@lab.example.com", role: "member", sso: true,
                 password: false, groups: ["cfd-team"] }];
  const errors = await open(page, api, "/");
  await page.getByRole("link", { name: "Users" }).click();
  await expect(page.getByRole("cell", { name: "alice@lab.example.com" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "cfd-team" })).toBeVisible();
  await page.getByLabel("Role of alice").selectOption("admin");
  await expect(page.getByLabel("Role of alice")).toHaveValue("admin");
  expect(api.calls.find((c) => c.method === "PATCH")!.body).toEqual({ role: "admin" });
  page.on("dialog", (d) => d.accept());
  await page.getByRole("button", { name: "Disable alice" }).click();
  await expect(page.getByRole("cell", { name: "alice (disabled)" })).toBeVisible();
  await page.getByRole("button", { name: "Enable alice" }).click();
  await expect(page.getByRole("button", { name: "Disable alice" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("chat: delete a conversation from the list", async ({ page }) => {
  const api = new MockApi();
  const base = { model: "qwen3.5:35b", provider: "ollama", status: "idle", pending: null, usage: {},
                 updated_at: "2026-12-01T10:00:00+00:00", study_id: null, owner_id: "tester",
                 messages: [{ id: "m1", role: "user", content: "hello" }] };
  api.chats.push({ ...base, id: "c1", title: "Keep me" }, { ...base, id: "c2", title: "Old idea" });
  const errors = await open(page, api, "/chat?id=c2");
  page.on("dialog", (d) => d.accept());
  await page.getByRole("button", { name: "Delete chat Old idea" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByRole("link", { name: /Old idea/ })).toHaveCount(0);
  await expect(page.getByRole("link", { name: /Keep me/ })).toBeVisible();
  expect(api.calls.some((c) => c.method === "DELETE" && c.path === "/chats/c2")).toBe(true);
  expect(errors).toEqual([]);
});

test("chat: an MCP client's request waits for approval, with no composer", async ({ page }) => {
  const api = new MockApi();
  api.runs.push(run("r1", "Base"));
  const call = { id: "mcp-1", name: "submit_run", arguments: { product: "crashbox", cluster: "dev-slurm", label: "t2" } };
  api.chats.push({ id: "c9", title: "MCP: claude-desktop", model: "t0001", provider: "mcp", status: "waiting_approval",
    owner_id: "tester", study_id: null, usage: {}, updated_at: "2026-12-01T10:00:00+00:00",
    messages: [{ id: "m1", role: "assistant", content: "Request from the MCP client claude-code.", tool_calls: [call] }],
    pending: { calls: [call], preview: { action: "Submit run", label: "t2", product: "crashbox", cluster: "dev-slurm",
      ntasks: 4, base_run: "Base", changed_params: { thickness: 2 } } } });
  const errors = await open(page, api, "/chat?id=c9");
  await expect(page.getByText(/Requests from an MCP client using your API token/)).toBeVisible();
  await expect(page.locator("textarea")).toHaveCount(0);
  await expect(page.getByText(/which the server's LLM mode/)).toHaveCount(0);
  await page.getByRole("button", { name: "Approve" }).click();
  expect(api.calls.find((c) => c.path === "/chats/c9/decision")!.body).toEqual({ approved: true, note: "" });
  expect(errors).toEqual([]);
});

test("chat: the approval of a trial says the conditions it runs under", async ({ page }) => {
  const api = new MockApi();
  const call = { id: "x1", name: "create_trial", arguments: { kind: "suggest", cluster: "dev-slurm", spec: { q: 1 } } };
  api.chats.push({ id: "c8", title: "Next", model: "qwen3.5:35b", provider: "ollama", status: "waiting_approval",
    owner_id: "tester", study_id: null, usage: {}, updated_at: "2026-12-01T10:00:00+00:00",
    messages: [{ id: "m1", role: "assistant", content: "", tool_calls: [call] }],
    pending: { calls: [call], preview: { action: "Add trial", label: "Box", study: "Box", product: "crashbox", cluster: "dev-slurm",
      ntasks: 4, count: 1, designs: [{ thickness: 1.8 }], plan_id: "p1", ignored_params: ["beads"],
      cautions: ["in 2 of the 6 runs it is based on, peak_force_kN is not reliable"],
      conditions: { element_size_mm: 2, mesher: "gmsh" } } } });
  const errors = await open(page, api, "/chat?id=c8");
  await expect(page.getByText("element_size_mm = 2, mesher = gmsh")).toBeVisible();
  await expect(page.getByText("in 2 of the 6 runs it is based on")).toBeVisible();
  await expect(page.getByText("The earlier runs also differ in beads: their most frequent combination is used.")).toBeVisible();
  expect(errors).toEqual([]);
});

test("tokens: a new token is shown once, with the MCP settings; revoking asks first", async ({ page }) => {
  const api = new MockApi();
  const errors = await open(page, api, "/");
  await page.getByRole("link", { name: "API tokens" }).click();
  await page.getByLabel("Name").fill("claude-desktop");
  await page.getByLabel("write").check();
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByText("skv_t0001_secretvalue").first()).toBeVisible();
  expect(api.calls.find((c) => c.method === "POST" && c.path === "/tokens")!.body)
    .toEqual({ name: "claude-desktop", scopes: ["read", "write"], days: 90 });
  await expect(page.getByText(/claude mcp add --transport http simkivo .*\/api\/mcp/)).toBeVisible();
  await expect(page.getByLabel("admin")).toHaveCount(0);  // members cannot make admin tokens
  page.on("dialog", (d) => d.accept());
  await page.getByRole("button", { name: "Revoke" }).click();
  await expect(page.getByRole("cell", { name: /revoked/ })).toBeVisible();
  expect(errors).toEqual([]);
});

test("audit: administrators filter the trail and open an entry's details", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.audit = [
    { id: 2, ts: "2026-12-01T10:05:00+00:00", actor: "tester", via: "mcp", action: "mcp.tool", target_type: "tool",
      target_id: "submit_run", outcome: "ok", status: null, detail: { arguments: { label: "t2" } }, client: "192.0.2.5", request_id: "r2" },
    { id: 1, ts: "2026-12-01T10:00:00+00:00", actor: "alice", via: "web", action: "auth.login", target_type: null,
      target_id: null, outcome: "denied", status: 401, detail: { method: "password" }, client: "192.0.2.7", request_id: "r1" },
  ];
  const errors = await open(page, api, "/");
  await page.getByRole("link", { name: "Audit" }).click();
  await expect(page.getByRole("cell", { name: "denied (401)" })).toBeVisible();
  await page.getByLabel("User").fill("tester");
  await expect(page.getByRole("cell", { name: "auth.login" })).toHaveCount(0);
  await page.getByRole("cell", { name: /mcp\.tool/ }).click();
  await expect(page.getByText(/"label": "t2"/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Download CSV" })).toHaveAttribute("href", /format=csv/);
  expect(errors).toEqual([]);
});

test("studies: train a surrogate, read its accuracy, screen designs and check two with the solver", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null,
                     trials: [{ id: "t1", study_id: "s1", seq: 1, kind: "doe", label: "T1 doe", spec: {}, note: "" }] });
  api.runs = [1.5, 1.7, 1.9, 2.1, 2.2].map((t, i) => run(`r${i}`, `Box T1 D0${i + 1}`,
    { study_id: "s1", trial_id: "t1", params: { ...run("x", "x").params, thickness: t },
      kpis: { max_crush_mm: 80 - 20 * (t - 1.4), crush_complete: 1, peak_force_kN: 150 + 300 * (t - 1.4) ** 2 } }));
  const errors = await open(page, api, "/studies?id=s1");
  await page.getByRole("tab", { name: "Surrogate" }).click();
  await expect(page.getByText("No surrogate yet.")).toBeVisible();
  await page.getByLabel("Surrogate kind").selectOption("nn");
  await page.getByRole("button", { name: "Train on completed runs" }).click();
  await expect(page.getByRole("cell", { name: "cuda (NVIDIA GeForce GTX 1070), torch 2.14" })).toBeVisible();
  // cross-validated accuracy per KPI, with a grade
  await expect(page.getByRole("cell", { name: "0.981" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "poor" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "constant" })).toBeVisible();
  // what-if: the slider's value is predicted
  await expect(page.getByRole("cell", { name: "72", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Screen" }).click();
  await expect(page.getByText("20,000 random designs inside the trained ranges predicted in 12.5 ms")).toBeVisible();
  await expect(page.getByRole("img", { name: /Predicted designs/ })).toBeVisible();
  await page.getByLabel("Pick S3").uncheck();
  await page.getByLabel("Pick S4").uncheck();
  await page.getByRole("button", { name: "Check 2 designs with the solver…" }).click();
  await expect(page.getByRole("heading", { name: "Check with the solver" })).toBeVisible();
  await page.getByRole("button", { name: "Preview designs" }).click();
  await expect(page.getByRole("columnheader", { name: "max_crush_mm (predicted)" })).toBeVisible();
  await page.getByRole("button", { name: "Submit 2 runs" }).click();
  const sub = api.calls.find((c) => c.method === "POST" && c.path === "/studies/s1/trials")!;
  expect(sub.body).toMatchObject({ kind: "surrogate", plan_id: "plan-1", spec: { designs: [{ thickness: 1.5 }, { thickness: 1.7 }] } });
  // back on the surrogate: predicted next to computed
  await page.getByRole("tab", { name: "Surrogate" }).click();
  await expect(page.getByRole("heading", { name: "Checked with the solver" })).toBeVisible();
  await expect(page.getByText("2 of 2 designs computed.")).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: screening says how the study's constraints are predicted", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Box", product: "crashbox", budget: null, trials: [],
    constraints: [{ kpi: "peak_force_kN", op: "<=", value: 200 }, { kpi: "absorbed_energy_J", op: ">=", value: 2400 }] });
  api.runs = [1.5, 1.7, 1.9].map((t, i) => run(`r${i}`, `Box D0${i + 1}`, { study_id: "s1", params: { ...run("x", "x").params, thickness: t } }));
  const errors = await open(page, api, "/studies?id=s1");
  await page.getByRole("tab", { name: "Surrogate" }).click();
  await page.getByRole("button", { name: "Train on completed runs" }).click();
  await page.getByRole("button", { name: "Screen" }).click();
  await expect(page.getByText("1,234 probably meet peak_force_kN ≤ 200; the best are picked among them.")).toBeVisible();
  await expect(page.getByText("The model does not predict absorbed_energy_J")).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "P(meets the checked constraints)" })).toBeVisible();
  api.screening = { status: "closest", all_checked: false };  // stopped before every shape was looked at
  await page.getByRole("button", { name: "Screen" }).click();
  await expect(page.getByText("no valid new design was found among those checked (the check stopped at its limit), so the closest are shown")).toBeVisible();
  expect(errors).toEqual([]);
});

test("studies: a surface-field surrogate shows its accuracy, a new design's field and a computed run", async ({ page }) => {
  const api = new MockApi();
  api.studies.push({ id: "s1", name: "Screen", product: "motorbike_screen", budget: null,
                     trials: [{ id: "t1", study_id: "s1", seq: 1, kind: "doe", label: "T1 doe", spec: {}, note: "" }] });
  api.runs = [0.1, 0.2, 0.3].map((l, i) => run(`r${i}`, `Screen T1 D0${i + 1}`,
    { product: "motorbike_screen", study_id: "s1", trial_id: "t1", params: { length: l, rake_deg: 40 }, kpis: { Cd: 0.45 } }));
  const errors = await open(page, api, "/studies?id=s1&tab=surrogate");
  await page.getByLabel("Surrogate kind").selectOption("field-nn");
  await page.getByRole("button", { name: "Train on completed runs" }).click();
  await expect(page.getByRole("heading", { name: "How accurate is the field?" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "14.1 %" })).toBeVisible();
  await expect(page.getByText("0.89 %")).toBeVisible();
  // a new design: predicted pressure drag per surface group
  await expect(page.getByRole("heading", { name: "Surface pressure of a new design" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "0.266" })).toBeVisible();
  // a computed run next to the prediction
  await expect(page.getByLabel("Run to compare")).toBeVisible();
  await expect(page.getByText("The model never saw this run.")).toBeVisible();
  const calls = api.calls.filter((c) => c.path.includes("/field"));
  expect(calls.some((c) => c.method === "POST")).toBe(true);
  expect(errors.filter((e) => !e.includes("WebGL"))).toEqual([]);
});

test("clusters: a member only runs; a cluster manager restricts it to a group", async ({ page }) => {
  const api = new MockApi();
  api.servers.push({ name: "lab", kind: "azure-cyclecloud", state: "ready", created_at: NOW_ISO, spec: {},
    record: { region: "japaneast", resource_group: "simkivo-lab-rg" } });
  api.cloudClusters.push({ name: "lab-slurm", scheduler: "slurm", provider: "cyclecloud", source: "db", role: "manager",
    description: "Azure CycleCloud slurm on lab", host: "10.40.1.5", defaults: {}, price_per_core_hour: 0.01,
    max_tasks_per_node: 4, cloud_status: { state: "STOPPED", busy: false } });
  const errors = await open(page, api, "/clusters");
  // adding clusters and cloud servers is for administrators
  await expect(page.getByRole("heading", { name: "lab-slurm" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Connect cluster" })).toHaveCount(0);
  await expect(page.getByRole("group", { name: "Create with Azure CycleCloud" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Add cluster" })).toHaveCount(0);
  // on an open cluster a member only runs and checks
  const dev = page.locator(".card").filter({ has: page.getByRole("heading", { name: "dev-slurm" }) });
  await expect(dev.getByText("open to everyone")).toBeVisible();
  await expect(dev.getByRole("button")).toHaveText(["Run check"]);
  // the manager of lab-slurm starts it and sets who may use it
  const lab = page.locator(".card").filter({ has: page.getByRole("heading", { name: "lab-slurm" }) });
  await expect(lab.getByText("you: manager")).toBeVisible();
  await expect(lab.getByRole("button", { name: "Delete" })).toHaveCount(0);
  await lab.getByRole("button", { name: "Access" }).click();
  await lab.getByRole("radio", { name: "Only the members below" }).check();
  await lab.getByLabel("Member type").selectOption("group");
  await lab.getByLabel("Member name").fill("cfd-team");
  await lab.getByRole("button", { name: "Add", exact: true }).click();
  await expect(lab.getByLabel("Role of cfd-team on lab-slurm")).toHaveValue("user");
  const puts = api.calls.filter((c) => c.path === "/clusters/lab-slurm/access" && c.method === "PUT");
  expect(puts.at(-1)?.body).toEqual({ restricted: true, members: [{ type: "group", principal: "cfd-team", role: "user" }] });
  await expect(lab.getByText("members only")).toBeVisible();
  expect(errors).toEqual([]);
});

test("clusters: connect a Slurm cluster: confirm the host key, settings from the scheduler", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.probes = [
    { status: "host_key", host_key: { host: "hpc.example.com", port: 22, type: "ssh-ed25519", fingerprint: "SHA256:abc", changed: false } },
    { status: "ok", discovery: { scheduler: "slurm", version: "slurm 24.05", host: "login1", arch: "x86_64", os: "Rocky Linux 9",
      modules: ["openmpi/4.1.5"], openfoam: ["/apps/OpenFOAM/OpenFOAM-v2606"], accounts: ["proj1"], warnings: [], queues: [
        { name: "compute", default: true, up: true, nodes: 2, cores_per_node: 8, cpus_per_node: 16, memory_mb: 58990, max_walltime_s: null },
        { name: "short", default: false, up: true, nodes: 4, cores_per_node: 32, cpus_per_node: 32, memory_mb: 128000, max_walltime_s: 5400 }] } }];
  const errors = await open(page, api, "/clusters");
  await page.getByRole("button", { name: "Connect cluster" }).click();
  await page.getByLabel("Login node").fill("hpc.example.com");
  await page.getByLabel("User", { exact: true }).fill("alice");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText("SHA256:abc")).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Confirm the host key");
  await expect(page.getByRole("button", { name: "Add cluster", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: /trust this host/ }).click();
  await expect(page.getByText("slurm 24.05 on login1")).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Connected");
  await expect(page.getByRole("button", { name: "Test connection" })).toHaveAttribute("data-tone", "good");
  expect(api.calls.find((c) => c.path === "/cluster-connect/trust")!.body).toMatchObject({ fingerprint: "SHA256:abc" });
  await expect(page.getByLabel("MPI ranks per node")).toHaveValue("8");
  // a queue with a time limit brings its node size and shortens the walltime
  await page.getByLabel("Queue").selectOption("short");
  await expect(page.getByLabel("MPI ranks per node")).toHaveValue("32");
  await expect(page.getByLabel("Walltime")).toHaveValue("01:30:00");
  await page.getByLabel("Name", { exact: true }).fill("lab-hpc");
  await page.getByText("More settings").click();
  await page.getByLabel("Scheduler options, one per line").fill("--qos=long\n\n--exclusive");
  await page.getByRole("button", { name: "Add cluster", exact: true }).click();
  await expect(page.getByLabel("Login node")).toHaveCount(0);
  expect(api.calls.find((c) => c.path === "/clusters" && c.method === "POST")!.body).toEqual({ name: "lab-hpc", config: {
    scheduler: "slurm", description: "", workdir_root: "~/simkivo-jobs", solvers_root: "~/simkivo-solvers",
    transport: { type: "ssh", host: "hpc.example.com", user: "alice", port: 22, key_file: "~/.ssh/id_ed25519", jump_host: null },
    defaults: { queue: "short", walltime: "01:30:00", account: "proj1", options: ["--qos=long", "--exclusive"] },
    modules: ["openmpi/4.1.5"], setup: [], env: { SIMKIVO_MPIRUN_FLAGS: "", OPENFOAM_ROOT: "/apps/OpenFOAM/OpenFOAM-v2606" },
    kubernetes: null, max_tasks_per_node: 32, max_nodes: 4, array_max_parallel: null, price_per_core_hour: null } });
  expect(errors).toEqual([]);
});

test("clusters: connect Kubernetes through a host that has Slurm too", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  const host = { host: "login1", arch: "x86_64", os: "Rocky Linux 9", modules: ["openmpi/4.1.5"], openfoam: ["/apps/of"], accounts: [],
    schedulers: ["slurm", "kubernetes"], warnings: [] };
  api.probes = [
    { status: "ok", discovery: { ...host, scheduler: "slurm", version: "slurm 24.05", kubernetes: null, queues: [
      { name: "compute", default: true, up: true, nodes: 2, cores_per_node: 4, cpus_per_node: 4, memory_mb: 8000, max_walltime_s: null }] } },
    { status: "error", error: "kubectl has no current context on this host: give the kubeconfig file", hint: "", schedulers: ["slurm", "kubernetes"] },
    { status: "ok", discovery: { ...host, scheduler: "kubernetes", version: "Kubernetes v1.37.4", modules: [], openfoam: [], queues: [],
      kubernetes: { context: "sim", namespace: "simkivo", contexts: ["sim"], claims: ["shared"], nodes: 2, cpus_per_node: 16, memory_mb: 61440,
        arch: "amd64", denied: [], multi_node: true, uid: 1001, gid: 1001 } } }];
  const errors = await open(page, api, "/clusters");
  await page.getByRole("button", { name: "Connect cluster" }).click();
  await page.getByLabel("Login node").fill("hpc.example.com");
  await page.getByLabel("User", { exact: true }).fill("alice");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText("slurm 24.05 on login1")).toBeVisible();
  await expect(page.getByText("This host also has Kubernetes.")).toBeVisible();
  await page.getByRole("button", { name: "Use Kubernetes" }).click();
  await expect(page.getByText(/give the kubeconfig file/)).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Connected, Kubernetes not read" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: /^Scheduler/ })).toHaveValue("kubernetes");
  await page.getByLabel(/^Kubeconfig/).fill("~/.kube/sim.yaml");
  await page.getByLabel("Name", { exact: true }).fill("lab-k8s");
  await expect(page.getByRole("button", { name: "Add cluster", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Read again" }).click();
  await expect(page.getByText("Kubernetes v1.37.4 on login1")).toBeVisible();
  await expect(page.getByRole("button", { name: "Use Slurm" })).toBeVisible();
  expect(api.calls.filter((c) => c.path === "/cluster-connect/probe").at(-1)!.body).toMatchObject({
    scheduler: "kubernetes", kubernetes: { kubeconfig: "~/.kube/sim.yaml", context: null, namespace: null } });
  await page.getByLabel(/^Job image/).fill("registry.example.com/solver:1");
  await page.getByLabel(/^Its directory/).fill("/shared/k8s");
  await page.getByRole("button", { name: "Add cluster", exact: true }).click();
  await expect(page.getByLabel(/^Submission host/)).toHaveCount(0);
  expect(api.calls.find((c) => c.path === "/clusters" && c.method === "POST")!.body).toEqual({ name: "lab-k8s", config: {
    scheduler: "kubernetes", description: "", workdir_root: "/shared/k8s/jobs", solvers_root: "/shared/k8s/solvers",
    kubernetes: { kubeconfig: "~/.kube/sim.yaml", context: "sim", namespace: "simkivo", image: "registry.example.com/solver:1",
      image_pull_secret: null, pvc: "shared", mount_path: "/shared/k8s", run_as_user: 1001, run_as_group: 1001, cpus_per_rank: 1.9, node_selector: {} },
    transport: { type: "ssh", host: "hpc.example.com", user: "alice", port: 22, key_file: "~/.ssh/id_ed25519", jump_host: null },
    defaults: { queue: null, walltime: "04:00:00", account: null, options: [] },
    modules: [], setup: [], env: { SIMKIVO_MPIRUN_FLAGS: "" },
    max_tasks_per_node: 8, max_nodes: 2, array_max_parallel: null, price_per_core_hour: null } });
  expect(errors).toEqual([]);
});

test("clusters: a changed host key cannot be trusted here; editing keeps settings the form does not show", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.cloudClusters.push({ name: "lab-pbs", scheduler: "pbs", provider: "onprem", source: "db", description: "", host: "h",
    defaults: {}, price_per_core_hour: null, max_tasks_per_node: 4, cloud_status: null });
  api.clusterConfig = { scheduler: "pbs", provider: "onprem", description: "old", solvers: ["openfoam"], job_arrays: false,
    transport: { type: "ssh", host: "h", user: "u", port: 22, key_file: null, jump_host: null, known_hosts: "~/.ssh/kh", strict_host_key: true },
    workdir_root: "/w", solvers_root: "/s", defaults: { queue: "workq", walltime: "01:00:00", memory: "8gb", options: [] },
    modules: [], setup: [], env: { SIMKIVO_MPIRUN_FLAGS: "--x", A: "b=c" }, max_tasks_per_node: 4, max_nodes: 1 };
  api.probes = [{ status: "host_key", host_key: { host: "h", port: 22, type: "ssh-ed25519", fingerprint: "SHA256:new", changed: true } }];
  const errors = await open(page, api, "/clusters");
  await page.getByRole("button", { name: "Edit" }).click();
  await expect(page.getByLabel("Login node")).toHaveValue("h");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText(/is not the one in known_hosts/)).toBeVisible();
  await expect(page.getByRole("button", { name: /trust this host/ })).toHaveCount(0);
  await page.getByLabel("Description").fill("new");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByLabel("Login node")).toHaveCount(0);
  const put = api.calls.find((c) => c.path === "/clusters/lab-pbs" && c.method === "PUT")!.body as { config: Record<string, unknown> };
  expect(put.config).toMatchObject({ ...api.clusterConfig, description: "new" });
  await page.getByRole("button", { name: "Test job" }).last().click();
  await expect(page.getByText("Test job").first()).toBeVisible();
  expect(api.calls.some((c) => c.path === "/clusters/lab-pbs/test-job")).toBe(true);
  expect(errors).toEqual([]);
});

test("clusters: Tab completes what is typed, and only that", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  api.clusterConfig = { scheduler: "kubernetes", transport: { type: "ssh", host: "submit.example.com", user: "alice", port: 2222 }, workdir_root: "/shared/k8s/jobs",
    solvers_root: "/shared/k8s/solvers", defaults: { walltime: "04:00:00" }, env: { API_TOKEN: "private" },
    kubernetes: { kubeconfig: "~/.kube/other.yaml", image: "localhost/simkivo-solver:1", pvc: "shared", mount_path: "/shared/k8s" } };
  const host = { host: "login1", arch: "x86_64", os: "Rocky Linux 9", modules: [], openfoam: [], accounts: [], schedulers: ["kubernetes"], warnings: [] };
  api.probes = [{ status: "ok", discovery: { ...host, scheduler: "kubernetes", version: "Kubernetes v1.37.4", queues: [],
    kubernetes: { context: "sim", namespace: "simkivo", contexts: ["sim"], claims: ["data-a", "data-b"], nodes: 2, cpus_per_node: 16, memory_mb: 61440,
      arch: "amd64", denied: [], multi_node: true, uid: 1001, gid: 1001 } } }];
  const errors = await open(page, api, "/clusters");
  await page.getByRole("button", { name: "Connect cluster" }).click();
  const tab = async (label: string | RegExp, typed: string) => {
    const box = page.getByLabel(label, { exact: typeof label === "string" });
    await box.fill("");
    await box.pressSequentially(typed);
    await box.press("Tab");
    return box;
  };
  await expect(page.getByLabel("Login node")).toHaveAttribute("data-complete", /submit/);  // the clusters' settings are in
  // a value of a connected cluster; the cursor stays, and the next Tab moves on
  const login = await tab("Login node", "sub");
  await expect(login).toHaveValue("submit.example.com");
  await expect(login).toBeFocused();
  await login.press("Tab");
  await expect(page.getByLabel("User", { exact: true })).toBeFocused();
  // nothing typed: Tab passes by, also where a longer value is known
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("User", { exact: true })).toHaveValue("");
  await expect(page.getByLabel("Port", { exact: true })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Port", { exact: true })).toHaveValue("22");
  await (await tab("User", "a")).press("Tab");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText("Kubernetes v1.37.4 on login1")).toBeVisible();

  const dir = page.getByLabel(/^Its directory/);
  await dir.pressSequentially("/");
  await expect(page.locator(".tab-hint")).toHaveText("Tab /shared/k8s");
  await dir.press("Tab");
  await expect(dir).toHaveValue("/shared/k8s");
  await expect(page.getByLabel(/^Job directory/)).toHaveValue("/shared/k8s/jobs");  // as if it had been typed
  await expect(await tab(/^Job image/, "lo")).toHaveValue("localhost/simkivo-solver:1");
  // several candidates: what they share, then Tab moves on
  const claim = await tab(/^Shared volume claim/, "d");
  await expect(claim).toHaveValue("data-");
  await claim.press("Tab");
  await expect(claim).not.toBeFocused();
  await expect(await tab(/^Kubeconfig/, "~/.kube/s")).toHaveValue("~/.kube/simkivo.yaml");
  // no candidate
  await expect(await tab(/^OpenFOAM/, "/x")).toHaveValue("/x");
  // a textarea completes its line; environment variables by name, never another cluster's value
  await page.getByText("More settings").click();
  await expect(await tab(/^Environment variables/, "A=1\nAPI")).toHaveValue("A=1\nAPI_TOKEN=");
  expect(await page.content()).not.toContain("private");

  // the other forms of the page
  await page.getByRole("button", { name: "New Azure CycleCloud server" }).click();
  await expect(await tab("Name", "l")).toHaveValue("lab");
  await page.getByRole("button", { name: "Access" }).first().click();
  await page.getByRole("radio", { name: "Only the members below" }).first().check();
  const member = page.getByLabel("Member name").first();
  const login1 = await page.locator(`datalist[id="${await member.getAttribute("list")}"] option`).first().getAttribute("value");
  await member.pressSequentially(login1!.slice(0, -1));
  await member.press("Tab");
  await expect(member).toHaveValue(login1!);
  expect(errors).toEqual([]);
});

test("clusters: states are shown in color and words: connection, check, test job", async ({ page }) => {
  const api = new MockApi();
  api.role = "admin";
  const cluster = (name: string, more = {}) => ({ name, scheduler: "slurm", provider: "onprem", source: "db", description: "", host: "h",
    defaults: {}, price_per_core_hour: null, max_tasks_per_node: 4, cloud_status: null, changed_at: "2026-12-01T09:00:00+00:00", ...more });
  api.cloudClusters.push(cluster("c-good", { last_check: { at: NOW_ISO, fail: 0, warn: 1 } }), cluster("c-bad", { last_check: { at: NOW_ISO, fail: 2, warn: 0 } }),
    cluster("c-edited", { changed_at: "2026-12-01T11:00:00+00:00" }));
  const op = (target: string) => ({ id: target, action: "test_cluster", target, state: "succeeded", error: null, created_at: NOW_ISO,
    steps: [{ step: "openfoam", state: "skipped", detail: "not found" }] });
  api.operations.push(op("c-good"), op("c-edited"));
  api.probes = [{ status: "error", error: "Permission denied", hint: "Add its public key" }];
  const errors = await open(page, api, "/clusters");
  const card = (name: string) => page.locator(".card", { has: page.getByRole("heading", { name, exact: true }) });
  // a passed test job outweighs a warning of the login-node check
  await expect(card("c-good")).toHaveAttribute("data-tone", "good");
  await expect(card("c-good")).toContainText("Check: 1 warning");
  await expect(card("c-good")).toContainText("Test job passed");
  await expect(card("c-bad")).toHaveAttribute("data-tone", "critical");
  await expect(card("c-bad")).toContainText("Check: 2 failed");
  // the test job ran before the settings changed: it says nothing now
  await expect(card("c-edited")).toHaveAttribute("data-tone", "neutral");
  await expect(card("c-edited")).toContainText("Not checked");
  await expect(card("c-edited")).not.toContainText("Test job passed");
  api.checkItems = [{ name: "ssh", status: "ok", detail: "" }];
  await card("c-bad").getByRole("button", { name: "Run check" }).click();
  await expect(card("c-bad")).toHaveAttribute("data-tone", "good");
  await expect(card("c-bad")).toContainText("Check passed");

  await page.getByRole("button", { name: "Connect cluster" }).click();
  const status = page.getByRole("status");
  await expect(status).toHaveText("Not tested");
  await page.getByLabel("Login node").fill("h");
  await page.getByLabel("User", { exact: true }).fill("u");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(status).toHaveText("Connection failed");
  await expect(page.getByRole("button", { name: "Test connection" })).toHaveAttribute("data-tone", "critical");
  if (process.env.SHOTS) for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await page.screenshot({ path: `${process.env.SHOTS}/${scheme}.png`, fullPage: true });
  }
  // another login: the old result no longer applies
  await page.getByLabel("User", { exact: true }).fill("v");
  await expect(status).toHaveText("Not tested");
  expect(errors).toEqual([]);
});
