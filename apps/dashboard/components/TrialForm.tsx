"use client";

import { useEffect, useState } from "react";
import { api, useJson, type Cluster, type Estimate, type JsonSchema, type LeftOut, type Product, type Run, type Study, type Trial } from "@/lib/api";
import { leftOutText } from "@/lib/study";
import { fmt } from "@/lib/format";

type Kind = "doe" | "manual" | "refine" | "suggest" | "surrogate";
/** suggest / surrogate: per design and objective [mean, standard deviation], plus "ei" and, with
 *  constraints, "feasible_p" (probability that the design meets them) */
type Predictions = Record<string, [number, number] | number>[];
interface Plan {
  designs: Record<string, unknown>[];
  spec: { ranges?: Record<string, [number, number]>; elite_run_ids?: string[];
          predictions?: Predictions; objectives?: string[]; training_runs?: number; ignored_params?: string[]; left_out?: LeftOut | null };
  estimate?: Estimate;
  options?: Record<string, unknown>;
  /** what decides which runs these compare with (load, mesh) */
  conditions?: Record<string, unknown> | null;
  cautions?: string[];
  plan_id?: string;
}

const bound = (s: JsonSchema, k: "min" | "max"): number | undefined =>
  k === "min" ? s.minimum ?? s.exclusiveMinimum : s.maximum ?? s.exclusiveMaximum;

/** Starting range for a parameter: its schema bounds, else ±20 % around the default. */
function initialRange(s: JsonSchema, dflt: unknown): [number, number] {
  const d = typeof dflt === "number" ? dflt : 1;
  const lo = bound(s, "min") ?? d * 0.8, hi = bound(s, "max") ?? d * 1.2;
  return [Math.min(lo, hi), Math.max(lo, hi)];
}

export default function TrialForm({ study, product, trials, runs, parentId, preset, onDone, onCancel }: {
  study: Study; product: Product; trials: Trial[]; runs: Run[];
  parentId?: string; onDone: (t: Trial) => void; onCancel: () => void;
  /** designs picked with a surrogate, to be checked with the solver */
  preset?: { surrogateId: string; designs: Record<string, number>[] };
}) {
  const clusters = useJson<Cluster[]>("/clusters");
  const props = product.params_schema.properties ?? {};
  const numeric = Object.entries(props).filter(([, s]) => s.type === "number" || s.type === "integer");
  const [kind, setKind] = useState<Kind>(preset ? "surrogate" : parentId ? "refine" : "doe");
  const [cluster, setCluster] = useState("");
  const [ntasks, setNtasks] = useState(4);
  const [asArray, setAsArray] = useState(true);
  const [n, setN] = useState(8);
  const [seed, setSeed] = useState(1);
  const [ranges, setRanges] = useState<Record<string, [number, number]>>({});
  const [designsText, setDesignsText] = useState('[\n  {}\n]');
  const [parent, setParent] = useState(parentId ?? trials.at(-1)?.id ?? "");
  const [topK, setTopK] = useState(3);
  const [shrink, setShrink] = useState(0.5);
  const [baseRun, setBaseRun] = useState("");
  const [includeBaseline, setIncludeBaseline] = useState(!preset && !study.baseline_run_id);
  const [note, setNote] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const clusterName = cluster || clusters.data?.[0]?.name || "";
  // a preview only holds for the inputs it was made from
  useEffect(() => setPlan(null), [kind, n, seed, ranges, designsText, parent, topK, shrink, baseRun, includeBaseline, clusterName, ntasks]);

  function body() {
    let spec: Record<string, unknown>;
    if (kind === "doe") spec = { n, seed, ranges };
    else if (kind === "refine") spec = { n, seed, top_k: topK, shrink };
    else if (kind === "suggest") spec = { q: n, seed };
    else if (kind === "surrogate") spec = { surrogate_id: preset!.surrogateId, designs: preset!.designs };
    else {
      const parsed = JSON.parse(designsText);
      if (!Array.isArray(parsed)) throw new Error("designs must be a JSON array of objects");
      spec = { designs: parsed };
    }
    if (baseRun && kind !== "refine") spec.base_run_id = baseRun;
    return { kind, spec, cluster: clusterName, ntasks, include_baseline: includeBaseline, note, array: asArray,
             parent_trial_id: kind === "refine" ? parent : null };
  }

  async function send(path: "trials/preview" | "trials") {
    setBusy(true);
    setError(null);
    try {
      const r = await api<Plan | { trial: Trial }>(`/studies/${study.id}/${path}`,
        { method: "POST", body: JSON.stringify(path === "trials" ? { ...body(), plan_id: plan?.plan_id } : body()) });
      if ("trial" in r) onDone(r.trial);
      else setPlan(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setPlan(null);
    } finally {
      setBusy(false);
    }
  }

  const toggleRange = (k: string, s: JsonSchema) => setRanges((r) => {
    const next = { ...r };
    if (next[k]) delete next[k];
    else next[k] = initialRange(s, product.defaults.params[k]);
    return next;
  });
  const setBound = (k: string, i: 0 | 1, v: number) =>
    setRanges((r) => ({ ...r, [k]: (i === 0 ? [v, r[k][1]] : [r[k][0], v]) as [number, number] }));
  const designCols = Array.from(new Set((plan?.designs ?? []).flatMap((d) => Object.keys(d))));
  const completed = runs.filter((r) => r.state === "COMPLETED");

  return (
    <div className="card stack" style={{ gap: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{preset ? "Check with the solver" : "New trial"}</h2>
        <button className="ghost" onClick={onCancel}>Close</button>
      </div>
      {preset && (
        <p className="secondary" style={{ margin: 0, fontSize: 13 }}>
          {preset.designs.length} design{preset.designs.length > 1 ? "s" : ""} picked with the surrogate become a trial.
          Its runs show how close the predictions were (Surrogate tab).
        </p>
      )}
      {!preset && <div className="row" role="tablist">
        {(["doe", "manual", "refine", "suggest"] as Kind[]).map((k) => (
          <button key={k} role="tab" aria-selected={kind === k} className={kind === k ? "primary" : ""}
                  disabled={(k === "refine" || k === "suggest") && trials.length === 0}
                  onClick={() => { setKind(k); setPlan(null); }}>
            {k === "doe" ? "DOE (Latin hypercube)" : k === "manual" ? "Hand-picked designs"
              : k === "refine" ? "Refine a trial" : "Suggest next (Bayesian)"}
          </button>
        ))}
      </div>}

      {kind === "doe" && (
        <div className="stack" style={{ gap: 6 }}>
          <span className="secondary" style={{ fontSize: 13 }}>Parameters to vary and their ranges</span>
          <table className="data">
            <tbody>
              {numeric.map(([k, s]) => (
                <tr key={k}>
                  <td><label className="row" style={{ gap: 6 }}>
                    <input type="checkbox" checked={!!ranges[k]} onChange={() => toggleRange(k, s)} />
                    {s.title ?? k}</label></td>
                  <td className="num muted">default {fmt(product.defaults.params[k])}</td>
                  <td>{ranges[k] && (
                    <span className="row" style={{ gap: 4 }}>
                      <input type="number" step="any" value={ranges[k][0]} aria-label={`${k} low`}
                             onChange={(e) => setBound(k, 0, Number(e.target.value))} style={{ width: 100 }} />
                      –
                      <input type="number" step="any" value={ranges[k][1]} aria-label={`${k} high`}
                             onChange={(e) => setBound(k, 1, Number(e.target.value))} style={{ width: 100 }} />
                    </span>)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {kind === "manual" && (
        <label className="field">Designs (JSON array; each object lists the changed parameters)
          <textarea rows={6} value={designsText} onChange={(e) => setDesignsText(e.target.value)}
                    style={{ fontFamily: "var(--font-mono, monospace)" }} />
        </label>
      )}
      {kind === "suggest" && (
        <p className="secondary" style={{ margin: 0, fontSize: 13 }}>
          A Gaussian-process model of the study&apos;s completed runs (those under the most frequent load and mesh, which the
          new runs get too) proposes the designs most likely to
          improve the objectives (expected improvement; with several objectives, each design aims at a different
          part of the Pareto front). Ranges: those of the study&apos;s trials. The preview shows the model&apos;s
          predictions, not results.
        </p>
      )}
      {kind === "refine" && (
        <div className="row" style={{ gap: 16 }}>
          <label className="field">Parent trial
            <select value={parent} onChange={(e) => setParent(e.target.value)}>
              {trials.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
            </select>
          </label>
          <label className="field">Best designs to centre on (top k)
            <input type="number" min={1} max={10} value={topK} onChange={(e) => setTopK(Number(e.target.value))} />
          </label>
          <label className="field">New width vs parent (0–1)
            <input type="number" min={0.05} max={1} step={0.05} value={shrink}
                   onChange={(e) => setShrink(Number(e.target.value))} />
          </label>
        </div>
      )}

      <div className="row" style={{ gap: 16 }}>
        {kind !== "manual" && kind !== "surrogate" && (
          <>
            <label className="field">Designs
              <input type="number" min={1} max={30} value={n} onChange={(e) => setN(Number(e.target.value))} />
            </label>
            <label className="field">Seed
              <input type="number" value={seed} onChange={(e) => setSeed(Number(e.target.value))} />
            </label>
          </>
        )}
        {kind !== "refine" && kind !== "suggest" && (
          <label className="field">Based on
            <select value={baseRun} onChange={(e) => setBaseRun(e.target.value)}>
              <option value="">product defaults</option>
              {completed.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
            </select>
          </label>
        )}
        <label className="field">Cluster
          <select value={clusterName} onChange={(e) => setCluster(e.target.value)}>
            {(clusters.data ?? []).map((c) => {
              const missing = !!c.solvers && !c.solvers.includes(product.solver);
              return <option key={c.name} value={c.name} disabled={missing}>{c.name}{missing ? ` — no ${product.solver}` : ""}</option>;
            })}
          </select>
        </label>
        <label className="field">MPI ranks
          <input type="number" min={1} max={512} value={ntasks} onChange={(e) => setNtasks(Number(e.target.value))} />
        </label>
      </div>
      <label className="row" style={{ gap: 6 }}>
        <input type="checkbox" checked={includeBaseline} onChange={(e) => setIncludeBaseline(e.target.checked)} />
        Also run the unchanged baseline
      </label>
      <label className="row" style={{ gap: 6 }}
             title="One scheduler job for all the designs (Slurm --array, PBS -J, Kubernetes indexed Job): fewer submissions and status queries; the cluster may limit how many run at once">
        <input type="checkbox" checked={asArray} onChange={(e) => setAsArray(e.target.checked)} />
        Submit the designs as one job array
      </label>
      <label className="field">Note (why this trial)
        <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} />
      </label>

      {error && <p className="error">{error}</p>}
      {plan && (
        <div className="stack" style={{ gap: 6 }}>
          {plan.spec.training_runs != null && (
            <span className="secondary" style={{ fontSize: 13 }}>Model of {plan.spec.training_runs} completed runs.</span>
          )}
          {plan.conditions && (
            <span className="secondary" style={{ fontSize: 13 }}>
              Computed with: {Object.entries(plan.conditions).map(([k, v]) => `${k} ${typeof v === "number" ? fmt(v) : String(v)}`).join(", ")}
            </span>
          )}
          {plan.cautions?.map((c) => <span key={c} className="secondary" style={{ fontSize: 13 }}>⚠ {c}</span>)}
          {plan.spec.left_out && (
            <span className="secondary" style={{ fontSize: 13 }}>{leftOutText(plan.spec.left_out)}</span>
          )}
          {!!plan.spec.ignored_params?.length && (
            <span className="error" style={{ fontSize: 13 }}>
              The earlier runs also differ in {plan.spec.ignored_params.join(", ")}: their most frequent combination is used.
            </span>
          )}
          {plan.spec.ranges && (
            <span className="secondary" style={{ fontSize: 13 }}>
              Ranges: {Object.entries(plan.spec.ranges).map(([k, [a, b]]) => `${k} ${fmt(a)}–${fmt(b)}`).join(", ")}
            </span>
          )}
          <div className="table-wrap">
            <table className="data" style={{ width: "auto", minWidth: 240 }}>
              <thead><tr><th className="num">#</th>{designCols.map((k) => <th key={k} className="num">{k}</th>)}
                {(plan.spec.objectives ?? []).filter(() => plan.spec.predictions).map((o) => (
                  <th key={o} className="num" title="model prediction: mean ± standard deviation">{o} (predicted)</th>))}
                {plan.spec.predictions?.some((p) => typeof p.feasible_p === "number") && (
                  <th className="num" title="predicted probability that the design meets the study's constraints">P(meets constraints)</th>)}</tr></thead>
              <tbody>
                {plan.designs.map((d, i) => (
                  <tr key={i}><td className="num">D{String(i + 1).padStart(2, "0")}</td>
                    {designCols.map((k) => <td key={k} className="num">{typeof d[k] === "object" ? JSON.stringify(d[k]) : fmt(d[k])}</td>)}
                    {(plan.spec.objectives ?? []).filter(() => plan.spec.predictions).map((o) => {
                      const p = plan.spec.predictions?.[i]?.[o] as [number, number] | undefined;
                      return <td key={o} className="num">{p ? `${fmt(p[0])} ± ${fmt(p[1])}` : "–"}</td>;
                    })}
                    {plan.spec.predictions?.some((p) => typeof p.feasible_p === "number") && (
                      <td className="num">{typeof plan.spec.predictions[i]?.feasible_p === "number"
                        ? `${Math.round((plan.spec.predictions[i].feasible_p as number) * 100)} %` : "–"}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {plan?.estimate && <EstimateNote e={plan.estimate} />}
      <div className="row">
        <button disabled={busy || !clusterName} onClick={() => send("trials/preview")}>Preview designs</button>
        <button className="primary" disabled={busy || !plan || plan.estimate?.ok === false} onClick={() => send("trials")}
                title={plan ? "" : "Preview first"}>
          Submit {plan ? `${plan.designs.length + (includeBaseline ? 1 : 0)} runs` : ""}
        </button>
      </div>
    </div>
  );
}

function EstimateNote({ e }: { e: Estimate }) {
  const b = e.budget;
  return (
    <div className="stack" style={{ gap: 4, fontSize: 13 }}>
      <span className="secondary">
        Estimate: {e.runs} runs · {fmt(e.core_hours)} core-h
        {e.cost_usd !== null ? ` · ≈ $${e.cost_usd.toFixed(2)}` : " · no price set for this cluster"}
        <span className="muted"> ({e.basis})</span>
      </span>
      <span className="muted">
        Budget: ${b.spent_usd.toFixed(2)} spent{b.committed_usd ? ` + $${b.committed_usd.toFixed(2)} running` : ""} of
        ${b.max_cost_usd.toFixed(2)} · {b.runs} of {b.max_runs} runs
      </span>
      {e.problems.map((p) => <span key={p} className="error">{p}. Raise the study&apos;s budget to continue.</span>)}
    </div>
  );
}
