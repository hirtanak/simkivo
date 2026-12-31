"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import StudyAnalysis from "@/components/StudyAnalysis";
import ProgramPanel from "@/components/ProgramPanel";
import SurrogatePanel from "@/components/SurrogatePanel";
import TrialForm from "@/components/TrialForm";
import {
  api, deleteChat, useJson, useRuns, whoAmI, type Budget, type ChatSummary, type Constraint, type Product, type Run, type Study,
  type Trial,
} from "@/lib/api";
import { ago, fmt, kpiLabel } from "@/lib/format";
import { betterOf, constraintText } from "@/lib/study";

const STATUS_LABEL: Record<Study["status"], string> = { active: "Active", done: "Done", archived: "Archived" };

export default function StudiesView() {
  const params = useSearchParams();
  const router = useRouter();
  const studyId = params.get("id");
  const products = useJson<Product[]>("/products");
  // the selected study's runs, whoever ran them (shared studies), else the user's own
  const { runs, reload: reloadRuns } = useRuns(studyId);
  const [studies, setStudies] = useState<Study[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [productFilter, setProductFilter] = useState("all");
  const [showArchived, setShowArchived] = useState(false);
  const [creating, setCreating] = useState(false);

  const reload = useCallback(() => {
    api<Study[]>("/studies").then((s) => { setStudies(s); setError(null); }).catch((e) => setError(String(e)));
  }, []);
  // counts and best values follow the runs: refresh when any run changes state
  const runsKey = useMemo(() => (runs ?? []).map((r) => `${r.id}:${r.state}:${r.study_id}`).join(","), [runs]);
  useEffect(() => { reload(); }, [reload, runsKey]);

  const productOf = (name: string) => products.data?.find((p) => p.name === name);
  const shown = (studies ?? []).filter((s) =>
    (showArchived || s.status !== "archived")
    && (productFilter === "all" || s.product === productFilter)
    && (!query || s.name.toLowerCase().includes(query.toLowerCase())));

  return (
    <div className="studies-layout">
      <aside className="card chat-list">
        <div className="stack" style={{ gap: 8 }}>
          <button className="primary" onClick={() => setCreating(true)}>New study</button>
          <input type="search" placeholder="Search studies" value={query} aria-label="Search studies"
                 onChange={(e) => setQuery(e.target.value)} />
          <select value={productFilter} onChange={(e) => setProductFilter(e.target.value)} aria-label="Product">
            <option value="all">All products</option>
            {(products.data ?? []).map((p) => <option key={p.name} value={p.name}>{p.title}</option>)}
          </select>
          <label className="row muted" style={{ gap: 6, fontSize: 13 }}>
            <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
            Show archived
          </label>
        </div>
        <nav className="stack" style={{ gap: 2, marginTop: 12 }} aria-label="Studies">
          {shown.map((s) => (
            <Link key={s.id} href={`/studies?id=${s.id}`} className={`chat-item${s.id === studyId ? " active" : ""}`}>
              <span className="chat-title">{s.name}</span>
              <span className="muted" style={{ fontSize: 11 }}>
                {productOf(s.product)?.title ?? s.product} · {s.completed}/{s.runs} runs
                {s.active ? ` · ${s.active} running` : ""}{s.status !== "active" ? ` · ${STATUS_LABEL[s.status]}` : ""}
                {s.role && s.role !== "owner" ? ` · shared by ${s.owner_id} (${s.role})` : ""}
              </span>
            </Link>
          ))}
          {studies && shown.length === 0 && <p className="muted" style={{ fontSize: 13 }}>No studies.</p>}
        </nav>
      </aside>

      <section className="stack" style={{ minWidth: 0 }}>
        {error && <p className="error">API unreachable: {error}</p>}
        {creating && products.data && (
          <NewStudy products={products.data} onCancel={() => setCreating(false)}
                    onDone={(s) => { setCreating(false); reload(); router.push(`/studies?id=${s.id}`); }} />
        )}
        {studyId && products.data
          ? <StudyDetail key={studyId} id={studyId} products={products.data} runs={runs ?? []}
                         runsKey={runsKey} onChanged={() => { reload(); reloadRuns(); }} />
          : !creating && (
            <div className="card stack" style={{ maxWidth: 680 }}>
              <h1>Studies</h1>
              <p className="secondary" style={{ margin: 0 }}>
                A study is one design task: a product, the KPIs to optimise and a baseline. Each trial
                adds a batch of runs (a DOE, hand-picked designs, or a refinement around the best
                designs of an earlier trial), so the history of the search stays together. Chats can
                belong to a study, too.
              </p>
              <p className="muted" style={{ margin: 0 }}>Pick a study on the left or create one.</p>
            </div>
          )}
      </section>
    </div>
  );
}

function NewStudy({ products, onDone, onCancel }: {
  products: Product[]; onDone: (s: Study) => void; onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [product, setProduct] = useState(products[0]?.name ?? "");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function create() {
    try {
      onDone(await api<Study>("/studies", { method: "POST",
        body: JSON.stringify({ name, product, description }) }));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <div className="card stack" style={{ gap: 12, maxWidth: 680 }}>
      <h2 style={{ margin: 0 }}>New study</h2>
      <label className="field">Name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus /></label>
      <label className="field">Product
        <select value={product} onChange={(e) => setProduct(e.target.value)}>
          {products.map((p) => <option key={p.name} value={p.name}>{p.title}</option>)}
        </select>
      </label>
      <label className="field">Goal (optional)
        <textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
      {error && <p className="error">{error}</p>}
      <div className="row">
        <button className="primary" disabled={!name.trim()} onClick={create}>Create</button>
        <button className="ghost" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

/** Trials ordered as a tree: each refinement right under its parent. */
function trialTree(trials: Trial[]): { t: Trial; depth: number }[] {
  const ids = new Set(trials.map((t) => t.id));
  const out: { t: Trial; depth: number }[] = [];
  const walk = (parent: string | null, depth: number) => {
    for (const t of trials.filter((x) => (x.parent_trial_id && ids.has(x.parent_trial_id) ? x.parent_trial_id : null) === parent)) {
      out.push({ t, depth });
      walk(t.id, depth + 1);
    }
  };
  walk(null, 0);
  return out;
}

function StudyDetail({ id, products, runs, runsKey, onChanged }: {
  id: string; products: Product[]; runs: Run[]; runsKey: string; onChanged: () => void;
}) {
  const params = useSearchParams();
  const router = useRouter();
  const trialSel = params.get("trial") ?? "all";
  const tab = params.get("tab") === "chats" ? "chats" : params.get("tab") === "surrogate" ? "surrogate" : "trials";
  const [study, setStudy] = useState<Study | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState<{ parent?: string } | null>(null);
  const [sharing, setSharing] = useState(false);
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [me, setMe] = useState<string | null>(null);
  useEffect(() => { whoAmI().then(setMe); }, []);
  async function removeChat(c: ChatSummary) {
    try {
      if (await deleteChat(c)) setChats((prev) => prev.filter((x) => x.id !== c.id));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  const reload = useCallback(() => {
    api<Study>(`/studies/${id}`).then((s) => { setStudy(s); setError(null); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
    api<ChatSummary[]>(`/studies/${id}/chats`).then(setChats).catch(() => {});
  }, [id]);
  useEffect(() => { reload(); }, [reload, runsKey]);

  if (error) return <p className="error">{error}</p>;
  if (!study) return <p className="muted">Loading…</p>;
  const product = products.find((p) => p.name === study.product);
  if (!product) return <p className="error">Unknown product {study.product}</p>;

  const trials = study.trials ?? [];
  const trialById = new Map(trials.map((t) => [t.id, t]));
  const studyRuns = runs.filter((r) => r.study_id === study.id);
  const baseline = runs.find((r) => r.id === study.baseline_run_id) ?? null;
  const scoped = trialSel === "all" ? studyRuns
    : [...studyRuns.filter((r) => r.trial_id === trialSel),
       ...(baseline && baseline.trial_id !== trialSel ? [baseline] : [])];
  const better = betterOf(product);
  const go = (q: Record<string, string | null>) => {
    const u = new URLSearchParams(params.toString());
    for (const [k, v] of Object.entries(q)) { if (v === null) u.delete(k); else u.set(k, v); }
    router.push(`/studies?${u.toString()}`);
  };

  const owner = !study?.role || study.role === "owner";
  const canEdit = owner || study?.role === "editor";

  async function patch(body: Partial<Study>) {
    try {
      setStudy(await api<Study>(`/studies/${id}`, { method: "PATCH", body: JSON.stringify(body) }));
      onChanged();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  async function remove() {
    if (!confirm(`Delete the study "${study!.name}"? Its runs and chats are kept, just no longer grouped.`)) return;
    await api(`/studies/${id}`, { method: "DELETE" });
    onChanged();
    router.push("/studies");
  }

  async function newChat() {
    const c = await api<ChatSummary>(`/studies/${id}/chats`, { method: "POST" });
    router.push(`/chat?id=${c.id}`);
  }

  return (
    <div className="stack">
      <div className="page-head" style={{ marginBottom: 0 }}>
        <div>
          <h1>{study.name}</h1>
          <span className="muted">
            {product.title} · optimise {study.objectives.map((k) =>
              `${kpiLabel(k)} ${better[k] === "higher" ? "↑" : "↓"}`).join(", ") || "–"}
            {!study.objectives_set && " (product defaults when created)"}
            {" · baseline: "}{baseline ? <Link href={`/runs/${baseline.id}`}>{baseline.label}</Link> : "none"}
          </span>
          {study.description && <p className="secondary" style={{ margin: "4px 0 0" }}>{study.description}</p>}
          <ConstraintsLine study={study} product={product} canEdit={canEdit}
                           onSave={(constraints) => patch({ constraints } as Partial<Study>)} />
          <BudgetLine study={study} canEdit={owner} onSave={(budget) => patch({ budget } as Partial<Study>)} />
          {!owner && <p className="muted" style={{ margin: "4px 0 0", fontSize: 13 }}>
            Shared with you by {study.owner_id} as {study.role}{study.role === "viewer" ? ": you can look, not change" : ""}.</p>}
        </div>
        <div className="row">
          <select value={study.status} aria-label="Study status" disabled={!canEdit}
                  onChange={(e) => patch({ status: e.target.value as Study["status"] })}>
            {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          {owner && <button onClick={() => setSharing((v) => !v)}>Share</button>}
          {owner && <button className="ghost" onClick={remove}>Delete</button>}
        </div>
      </div>

      {sharing && owner && <SharePanel studyId={id} onClose={() => setSharing(false)} />}

      <div className="row" role="tablist">
        <button role="tab" aria-selected={tab === "trials"} className={tab === "trials" ? "primary" : ""}
                onClick={() => go({ tab: null })}>Trials and results</button>
        <button role="tab" aria-selected={tab === "surrogate"} className={tab === "surrogate" ? "primary" : ""}
                onClick={() => go({ tab: "surrogate" })}>Surrogate</button>
        <button role="tab" aria-selected={tab === "chats"} className={tab === "chats" ? "primary" : ""}
                onClick={() => go({ tab: "chats" })}>Chats ({chats.length})</button>
      </div>

      {tab === "surrogate" ? (
        <div className="stack">
          <SurrogatePanel study={study} product={product} runs={studyRuns} trials={trials} canEdit={canEdit}
                          onTrial={(t) => { reload(); onChanged(); go({ tab: null, trial: t.id }); }} />
          {product.trajectory && <ProgramPanel study={study} product={product} />}
        </div>
      ) : tab === "chats" ? (
        <div className="card stack" style={{ gap: 8 }}>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <span className="secondary">Conversations about this study. The assistant knows its trials and adds new ones here.</span>
            <button className="primary" onClick={newChat}>New chat in this study</button>
          </div>
          <nav className="stack" style={{ gap: 2 }}>
            {chats.map((c) => (
              <div key={c.id} className="chat-row">
                <Link href={`/chat?id=${c.id}`} className="chat-item">
                  <span className="chat-title">{c.title}</span>
                  <span className="muted" style={{ fontSize: 11 }}>
                    {c.owner_id && c.owner_id !== me ? `shared by ${c.owner_id} · ` : ""}{c.model.split(":")[0]} · {ago(c.updated_at)}</span>
                </Link>
                {(!c.owner_id || c.owner_id === me) && (
                  <button className="ghost chat-del" aria-label={`Delete chat ${c.title}`} title="Delete this chat"
                          onClick={() => removeChat(c)}>×</button>
                )}
              </div>
            ))}
            {chats.length === 0 && <p className="muted" style={{ margin: 0 }}>No chats yet.</p>}
          </nav>
        </div>
      ) : (
        <>
          <div className="card table-wrap">
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
              <h2 style={{ margin: 0 }}>Trials</h2>
              {canEdit && <button className="primary" onClick={() => setForm({})}>New trial</button>}
            </div>
            <table className="data">
              <thead>
                <tr><th>Trial</th><th>Kind</th><th className="num">Runs</th>
                  <th className="num">Best {study.objectives[0] ? kpiLabel(study.objectives[0]) : ""}</th>
                  <th>Note</th><th /></tr>
              </thead>
              <tbody>
                <tr className={trialSel === "all" ? "selected" : undefined}>
                  <td><button className="link" onClick={() => go({ trial: null })}>All trials</button></td>
                  <td /><td className="num">{study.completed}/{study.runs}</td>
                  <td className="num">{study.best ? <Link href={`/runs/${study.best.run_id}`}>{fmt(study.best.value)}</Link> : "–"}</td>
                  <td className="muted">{study.unassigned_runs ? `${study.unassigned_runs} runs outside any trial` : ""}</td><td />
                </tr>
                {trialTree(trials).map(({ t, depth }) => (
                  <tr key={t.id} className={trialSel === t.id ? "selected" : undefined}>
                    <td style={{ paddingLeft: 8 + depth * 18 }}>
                      {depth > 0 && <span className="muted" aria-hidden>↳ </span>}
                      <button className="link" onClick={() => go({ trial: t.id })}>{t.label}</button>
                    </td>
                    <td className="secondary">{t.kind}{t.parent_trial_id && trialById.get(t.parent_trial_id)
                      ? ` of T${trialById.get(t.parent_trial_id)!.seq}` : ""}</td>
                    <td className="num">{t.completed}/{t.runs}{t.active ? ` · ${t.active} running` : ""}
                      {t.failed ? <span className="error"> · {t.failed} failed</span> : null}</td>
                    <td className="num">{t.best ? <Link href={`/runs/${t.best.run_id}`}>{fmt(t.best.value)}</Link> : "–"}</td>
                    <td className="secondary" style={{ whiteSpace: "normal", maxWidth: 320 }}>
                      {t.note}{t.chat_session_id && <> <Link href={`/chat?id=${t.chat_session_id}`}>(chat)</Link></>}
                    </td>
                    <td><button className="ghost" disabled={t.completed === 0 || !canEdit} title="New trial around the best designs of this one"
                                onClick={() => setForm({ parent: t.id })}>Refine →</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {trials.length === 0 && <p className="muted">No trials yet. Add one to start computing.</p>}
          </div>

          {form && (
            <TrialForm key={form.parent ?? "new"} study={study} product={product} trials={trials} runs={studyRuns}
                       parentId={form.parent} onCancel={() => setForm(null)}
                       onDone={(t) => { setForm(null); reload(); onChanged(); go({ trial: t.id }); }} />
          )}

          <StudyAnalysis key={`${trialSel}|${study.objectives.join()}`} product={product} runs={scoped}
                         baselineId={study.baseline_run_id} objectives={study.objectives}
                         constraints={study.constraints ?? []} conditions={study.conditions}
                         trialLabel={trialSel === "all" ? (r) => (r.trial_id ? `T${trialById.get(r.trial_id)?.seq ?? "?"}` : undefined) : undefined} />
        </>
      )}
    </div>
  );
}

/** Spending and run count against the study's limits, with an inline editor. */
/** Who else sees (viewer) or extends (editor) the study: users or groups. */
function SharePanel({ studyId, onClose }: { studyId: string; onClose: () => void }) {
  type Member = { type: "user" | "group"; principal: string; role: "viewer" | "editor" };
  const [members, setMembers] = useState<Member[] | null>(null);
  const [dir, setDir] = useState<{ users: { id: string; name: string }[]; groups: string[] }>({ users: [], groups: [] });
  const [add, setAdd] = useState<Member>({ type: "user", principal: "", role: "viewer" });
  const [error, setError] = useState("");
  useEffect(() => {
    api<Member[]>(`/studies/${studyId}/members`).then(setMembers).catch((e) => setError(String(e)));
    api<typeof dir>("/directory").then(setDir).catch(() => {});
  }, [studyId]);
  async function save(next: Member[]) {
    try {
      setMembers(await api<Member[]>(`/studies/${studyId}/members`, { method: "PUT", body: JSON.stringify({ members: next }) }));
      setError("");
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  const options = add.type === "user" ? dir.users.map((u) => u.id) : dir.groups;
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>Share this study</h2>
        <button className="ghost" onClick={onClose}>Close</button>
      </div>
      <span className="secondary" style={{ fontSize: 13 }}>
        Viewers see the trials, runs and results. Editors also add trials and retry runs (their runs count in this
        study&apos;s budget). Only you change the budget, sharing, or delete the study. Chats stay private unless shared one by one.
      </span>
      {members === null ? <p className="muted">Loading…</p> : members.length === 0 ? <p className="muted" style={{ margin: 0 }}>Not shared.</p> : (
        <table className="data" style={{ width: "auto" }}>
          <tbody>
            {members.map((m) => (
              <tr key={`${m.type}:${m.principal}`}>
                <td className="secondary">{m.type}</td><td>{m.principal}</td>
                <td><select aria-label={`Role of ${m.principal}`} value={m.role}
                            onChange={(e) => save(members.map((x) => (x === m ? { ...x, role: e.target.value as Member["role"] } : x)))}>
                  <option value="viewer">viewer</option><option value="editor">editor</option></select></td>
                <td><button className="link" onClick={() => save(members.filter((x) => x !== m))}>Remove</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="row" style={{ gap: 8 }}>
        <select aria-label="Share with" value={add.type} onChange={(e) => setAdd({ ...add, type: e.target.value as Member["type"], principal: "" })}>
          <option value="user">User</option><option value="group">Group</option></select>
        <input list="share-principals" aria-label="Name" placeholder={add.type === "user" ? "login name" : "group"}
               value={add.principal} onChange={(e) => setAdd({ ...add, principal: e.target.value })} />
        <datalist id="share-principals">{options.map((o) => <option key={o} value={o} />)}</datalist>
        <select aria-label="Role" value={add.role} onChange={(e) => setAdd({ ...add, role: e.target.value as Member["role"] })}>
          <option value="viewer">viewer</option><option value="editor">editor</option></select>
        <button className="primary" disabled={!add.principal.trim()}
                onClick={() => { save([...(members ?? []), { ...add, principal: add.principal.trim() }]); setAdd({ ...add, principal: "" }); }}>Add</button>
      </div>
      {error && <p className="error" style={{ margin: 0 }}>{error}</p>}
    </div>
  );
}

/** The study's limits on result KPIs, e.g. max stress ≤ 200 MPa; editable by owners and editors. */
function ConstraintsLine({ study, product, onSave, canEdit }: {
  study: Study; product: Product; onSave: (c: Constraint[]) => void; canEdit: boolean;
}) {
  const cons = study.constraints ?? [];
  const [rows, setRows] = useState<{ kpi: string; op: Constraint["op"]; value: string }[] | null>(null);
  const keys = product.kpi_columns.map((c) => c.key);
  const unit = (k: string) => product.kpi_columns.find((c) => c.key === k)?.unit ?? "";

  if (rows) {
    const valid = rows.every((r) => keys.includes(r.kpi) && r.value.trim() !== "" && isFinite(Number(r.value)));
    return (
      <div className="stack" style={{ gap: 6, marginTop: 6, fontSize: 13 }}>
        {rows.map((r, i) => (
          <div key={i} className="row" style={{ gap: 6 }}>
            <select value={r.kpi} aria-label="Constrained KPI"
                    onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, kpi: e.target.value } : x)))}>
              {keys.map((k) => <option key={k} value={k}>{kpiLabel(k)}</option>)}
            </select>
            <select value={r.op} aria-label="Operator"
                    onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, op: e.target.value as Constraint["op"] } : x)))}>
              <option value="<=">≤</option><option value=">=">≥</option>
            </select>
            <input type="number" step="any" value={r.value} style={{ width: 100 }} aria-label="Limit"
                   onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)))} />
            <span className="muted">{unit(r.kpi)}</span>
            <button className="ghost" onClick={() => setRows(rows.filter((_, j) => j !== i))}>Remove</button>
          </div>
        ))}
        <div className="row" style={{ gap: 8 }}>
          {rows.length < 8 && <button onClick={() => setRows([...rows, { kpi: keys[0], op: "<=", value: "" }])}>Add constraint</button>}
          <button className="primary" disabled={!valid} onClick={() => {
            onSave(rows.map((r) => ({ kpi: r.kpi, op: r.op, value: Number(r.value) }))); setRows(null);
          }}>Save</button>
          <button className="ghost" onClick={() => setRows(null)}>Cancel</button>
        </div>
      </div>
    );
  }
  return (
    <div className="row" style={{ gap: 10, marginTop: 6, fontSize: 13 }}>
      <span className="secondary">Constraints</span>
      <span className={cons.length ? undefined : "muted"}>
        {cons.length ? cons.map((c) => `${constraintText(c)} ${unit(c.kpi)}`.trim()).join(", ") : "none"}
        {cons.length > 0 && study.feasible != null && ` · ${study.feasible} of ${study.completed} completed runs meet them${study.undecided ? `, ${study.undecided} not decided` : ""}`}
      </span>
      {canEdit && <button className="link" onClick={() => setRows(cons.map((c) => ({ ...c, value: String(c.value) })))}>Edit</button>}
    </div>
  );
}

function BudgetLine({ study, onSave, canEdit }: {
  study: Study; onSave: (b: Partial<Budget> | null) => void; canEdit: boolean;
}) {
  const b = study.budget;
  const [editing, setEditing] = useState(false);
  const [cost, setCost] = useState(String(b.max_cost_usd));
  const [runs, setRuns] = useState(String(b.max_runs));
  const used = b.spent_usd + b.committed_usd;
  const pct = b.max_cost_usd > 0 ? Math.min(100, (used / b.max_cost_usd) * 100) : 0;
  const tight = used > 0.8 * b.max_cost_usd || b.runs > 0.8 * b.max_runs;

  if (editing) {
    return (
      <div className="row" style={{ gap: 8, marginTop: 6, fontSize: 13 }}>
        <label className="row secondary" style={{ gap: 4 }}>Budget $
          <input type="number" min={0} step="any" value={cost} onChange={(e) => setCost(e.target.value)}
                 style={{ width: 100 }} aria-label="Budget in USD" /></label>
        <label className="row secondary" style={{ gap: 4 }}>Max runs
          <input type="number" min={1} value={runs} onChange={(e) => setRuns(e.target.value)}
                 style={{ width: 90 }} aria-label="Maximum runs" /></label>
        <button className="primary" onClick={() => {
          onSave({ max_cost_usd: Number(cost), max_runs: Number(runs) }); setEditing(false);
        }}>Save</button>
        {b.custom && <button onClick={() => { onSave(null); setEditing(false); }}>Use defaults</button>}
        <button className="ghost" onClick={() => setEditing(false)}>Cancel</button>
      </div>
    );
  }
  return (
    <div className="row" style={{ gap: 10, marginTop: 6, fontSize: 13 }}>
      <span className="secondary">Budget</span>
      <span className="progress" style={{ width: 120 }} aria-hidden>
        <span style={{ display: "block", height: "100%", width: `${pct}%`,
                       background: tight ? "var(--delta-bad)" : "var(--accent)" }} />
      </span>
      <span className={tight ? "error" : "secondary"}>
        ${used.toFixed(2)} of ${b.max_cost_usd.toFixed(2)}
        {b.committed_usd > 0 && ` (incl. $${b.committed_usd.toFixed(2)} running)`}
        {" · "}{b.runs} of {b.max_runs} runs · {fmt(b.core_hours)} core-h
      </span>
      {!b.custom && <span className="muted">(defaults)</span>}
      {canEdit && <button className="link" onClick={() => {
        setCost(String(b.max_cost_usd)); setRuns(String(b.max_runs)); setEditing(true);
      }}>Edit</button>}
    </div>
  );
}
