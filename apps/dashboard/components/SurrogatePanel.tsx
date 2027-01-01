"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import FieldSurrogate from "@/components/FieldSurrogate";
import ScatterChart, { type ScatterGroup, type ScatterPoint } from "@/components/ScatterChart";
import TrialForm from "@/components/TrialForm";
import { api, type Prediction, type Product, type Run, type Screen, type Study, type Surrogate, type Trial } from "@/lib/api";
import { pollWhileVisible } from "@/lib/events";
import { ago, fmt, kpiLabel } from "@/lib/format";
import { constraintText, leftOutText } from "@/lib/study";

const KIND_LABEL = { gp: "Gaussian process", nn: "Neural-network ensemble",
  "field-pod": "Surface field: POD + GP", "field-nn": "Surface field: neural (GPU)" } as const;
type Kind = keyof typeof KIND_LABEL;
const GRADE_COLOR = { good: "var(--delta-good)", fair: undefined, poor: "var(--delta-bad)", flat: undefined, "n/a": undefined };

/** Surrogate models of a study: train, judge their accuracy, predict, screen many designs and
 *  check the best with the solver. */
export default function SurrogatePanel({ study, product, runs, trials, canEdit, onTrial }: {
  study: Study; product: Product; runs: Run[]; trials: Trial[]; canEdit: boolean;
  onTrial: (t: Trial) => void;
}) {
  const [list, setList] = useState<Surrogate[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [detail, setDetail] = useState<Surrogate | null>(null);
  const [kind, setKind] = useState<Kind>("gp");
  const [error, setError] = useState<string | null>(null);
  const base = `/studies/${study.id}/surrogates`;

  const reload = useCallback(() => {
    api<Surrogate[]>(base).then((l) => {
      setList(l);
      setSel((s) => (s && l.some((x) => x.id === s) ? s : l.find((x) => x.status === "ready")?.id ?? l[0]?.id ?? null));
    }).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [base]);
  useEffect(() => { reload(); }, [reload, runs.length]);
  const training = list?.some((s) => s.status === "training") ?? false;
  useEffect(() => (training ? pollWhileVisible(reload, 2000) : undefined), [training, reload]);
  useEffect(() => {
    if (!sel) { setDetail(null); return; }
    api<Surrogate>(`${base}/${sel}`).then(setDetail).catch(() => setDetail(null));
  }, [sel, base, list, runs]);

  async function train() {
    setError(null);
    try {
      const sg = await api<Surrogate>(base, { method: "POST", body: JSON.stringify({ kind }) });
      setSel(sg.id);
      reload();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  async function remove(sg: Surrogate) {
    if (!confirm(`Delete this ${KIND_LABEL[sg.kind]} surrogate? Trials made with it are kept.`)) return;
    await api(`${base}/${sg.id}`, { method: "DELETE" });
    reload();
  }

  return (
    <div className="stack">
      <div className="card stack" style={{ gap: 8 }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 style={{ margin: 0 }}>Surrogate models</h2>
          {canEdit && (
            <div className="row">
              <select value={kind} aria-label="Surrogate kind" onChange={(e) => setKind(e.target.value as Kind)}>
                {(product.surface_field ? Object.keys(KIND_LABEL) : ["gp", "nn"]).map((k) => (
                  <option key={k} value={k}>{KIND_LABEL[k as Kind]}</option>))}
              </select>
              <button className="primary" onClick={train} disabled={training}>Train on completed runs</button>
            </div>
          )}
        </div>
        <span className="secondary" style={{ fontSize: 13 }}>
          A surrogate learns the KPIs from this study&apos;s completed runs and predicts new designs in
          milliseconds instead of hours; a surface-field surrogate predicts the pressure on every face of the body.
          Its predictions are estimates: check the promising designs with the solver.
        </span>
        {error && <p className="error">{error}</p>}
        {list && list.length > 0 && (
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>Model</th><th className="num">Runs</th><th>Status</th><th>Trained on</th>
                <th className="num">Time</th><th>When</th><th /></tr></thead>
              <tbody>
                {list.map((s) => (
                  <tr key={s.id} className={s.id === sel ? "selected" : undefined}>
                    <td><button className="link" onClick={() => setSel(s.id)}>{KIND_LABEL[s.kind]}</button></td>
                    <td className="num">{s.training_run_ids.length}</td>
                    <td className={s.status === "failed" ? "error" : s.status === "training" ? "secondary" : undefined}>
                      {s.status === "training" ? `training…${s.progress ? ` epoch ${s.progress.epoch}/${s.progress.epochs}` : ""}` : s.status}</td>
                    <td className="secondary">{s.device || s.worker}</td>
                    <td className="num">{s.seconds != null ? `${fmt(s.seconds)} s` : "–"}</td>
                    <td className="muted">{ago(s.created_at)}</td>
                    <td>{canEdit && <button className="ghost" aria-label="Delete surrogate" onClick={() => remove(s)}>×</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {list && list.length === 0 && <p className="muted" style={{ margin: 0 }}>No surrogate yet. Run a DOE trial first, then train one.</p>}
      </div>

      {detail?.status === "failed" && <p className="error">Training failed: {detail.error}</p>}
      {detail?.status === "ready" && detail.kind.startsWith("field-") && (
        <FieldSurrogate sg={detail} base={`${base}/${detail.id}`} runs={runs} />
      )}
      {detail?.status === "ready" && !detail.kind.startsWith("field-") && (
        <>
          <Accuracy sg={detail} runs={runs} />
          <WhatIf sg={detail} base={`${base}/${detail.id}`} />
          <ScreenCard sg={detail} base={`${base}/${detail.id}`} study={study} product={product} runs={runs}
                      trials={trials} canEdit={canEdit} onTrial={onTrial} />
          {(detail.verification?.length ?? 0) > 0 && <VerificationCard sg={detail} />}
        </>
      )}
    </div>
  );
}

function Accuracy({ sg, runs }: { sg: Surrogate; runs: Run[] }) {
  const byId = new Map(runs.map((r) => [r.id, r]));
  const shown = (sg.objectives.length ? sg.objectives : sg.outputs).slice(0, 2);
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>How accurate is it?</h2>
      <span className="secondary" style={{ fontSize: 13 }}>
        Cross-validation: each of the {sg.training_run_ids.length} runs is predicted by a model that did not see it.
        R² near 1 and a small error mean the surrogate reproduces unseen runs; &quot;poor&quot; means do not rely on it;
        &quot;flat&quot; means the KPI hardly varies in this study.
        {sg.trained_on?.left_out && ` ${leftOutText(sg.trained_on.left_out)}`}
      </span>
      <div className="table-wrap">
        <table className="data" style={{ width: "auto" }}>
          <thead><tr><th>KPI</th><th className="num">R²</th><th className="num">Mean error</th><th>Grade</th></tr></thead>
          <tbody>
            {sg.outputs.map((k) => {
              const m = sg.metrics[k];
              return (
                <tr key={k}>
                  <td>{kpiLabel(k)}{sg.objectives.includes(k) && <span className="muted"> (objective)</span>}</td>
                  <td className="num">{m?.r2 != null ? m.r2.toFixed(3) : "–"}</td>
                  <td className="num">{m?.err_pct != null ? `${m.err_pct.toFixed(1)} %` : "–"}</td>
                  <td style={{ color: m ? GRADE_COLOR[m.grade] : undefined }}
                      title={m?.grade === "flat" ? "This KPI barely changes across the runs: there is little to learn, and little to gain by optimising it" : undefined}>
                    {m?.grade === "n/a" ? "constant" : m?.grade === "flat" ? `flat (varies ${fmt(m.spread_pct ?? 0, 2)} %)` : m?.grade ?? "–"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12 }}>
        {shown.map((k) => {
          const pts: ScatterPoint[] = Object.entries(sg.cv).flatMap(([id, p]) => {
            const r = byId.get(id);
            const a = r?.kpis?.[k], v = p[k];
            return typeof a === "number" && typeof v === "number"
              ? [{ id, label: r!.label, x: a, y: v, group: "Run", href: `/runs/${id}` }] : [];
          });
          return <ScatterChart key={k} compact title={`${kpiLabel(k)}: predicted vs computed`} xLabel="computed"
                               yLabel="predicted (unseen)" points={pts} groups={[{ name: "Run", color: "var(--series-1)" }]} height={220} />;
        })}
      </div>
    </div>
  );
}

function WhatIf({ sg, base }: { sg: Surrogate; base: string }) {
  const mid = useMemo(() => Object.fromEntries(sg.inputs.map((k) => [k, (sg.ranges[k][0] + sg.ranges[k][1]) / 2])), [sg]);
  const [design, setDesign] = useState<Record<string, number>>(mid);
  const [pred, setPred] = useState<Prediction | null>(null);
  useEffect(() => {
    const t = setTimeout(() => {
      api<Prediction[]>(`${base}/predict`, { method: "POST", body: JSON.stringify({ designs: [design] }) })
        .then((p) => setPred(p[0])).catch(() => setPred(null));
    }, 150);
    return () => clearTimeout(t);
  }, [design, base]);
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>What if…</h2>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 16 }}>
        <div className="stack" style={{ gap: 6 }}>
          {sg.inputs.map((k) => {
            const [lo, hi] = sg.ranges[k];
            return (
              <label key={k} className="field">{k} <span className="num">{fmt(design[k])}</span>
                <input type="range" min={lo} max={hi} step={(hi - lo) / 200 || 1} value={design[k]} aria-label={`${k} value`}
                       onChange={(e) => setDesign((d) => ({ ...d, [k]: Number(e.target.value) }))} />
                <span className="muted" style={{ fontSize: 11 }}>trained {fmt(lo)} – {fmt(hi)}</span>
              </label>
            );
          })}
        </div>
        <div className="stack" style={{ gap: 4 }}>
          {pred?.extrapolated && <p className="error" style={{ margin: 0 }}>Far from the training runs: this prediction is not reliable.</p>}
          <table className="data" style={{ width: "auto" }}>
            <thead><tr><th>KPI</th><th className="num">Predicted</th><th className="num">±</th></tr></thead>
            <tbody>
              {sg.outputs.map((k) => (
                <tr key={k}><td>{kpiLabel(k)}</td>
                  <td className="num">{pred ? fmt(pred.pred[k][0]) : "…"}</td>
                  <td className="num muted">{pred ? fmt(pred.pred[k][1]) : ""}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function ScreenCard({ sg, base, study, product, runs, trials, canEdit, onTrial }: {
  sg: Surrogate; base: string; study: Study; product: Product; runs: Run[]; trials: Trial[]; canEdit: boolean;
  onTrial: (t: Trial) => void;
}) {
  const [n, setN] = useState(20000);
  const [top, setTop] = useState(10);
  const [res, setRes] = useState<Screen | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);

  async function screen() {
    setBusy(true);
    setError(null);
    setChecking(false);
    try {
      const r = await api<Screen>(`${base}/screen`, { method: "POST", body: JSON.stringify({ n, top }) });
      setRes(r);
      setPicked(new Set(r.designs.map((_, i) => i).slice(0, 4)));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  const objs = res?.objectives ?? [];
  const sens = res ? Object.entries(res.sensitivity) : [];
  const top1 = sens[0] ? Object.entries(sens[0][1]).sort((a, b) => b[1] - a[1])[0]?.[0] : undefined;
  // two objectives: their predicted trade-off; one: the objective against its most influential parameter
  const axes: [string, (p: number[], o: number[]) => number, string, (p: number[], o: number[]) => number] | null = !res ? null
    : objs.length === 2
      ? [kpiLabel(objs[0]), (_p, o) => o[res.outputs.indexOf(objs[0])], kpiLabel(objs[1]), (_p, o) => o[res.outputs.indexOf(objs[1])]]
      : top1 && objs.length === 1
        ? [top1, (p) => p[res.inputs.indexOf(top1)], kpiLabel(objs[0]), (_p, o) => o[res.outputs.indexOf(objs[0])]]
        : null;
  const groups: ScatterGroup[] = [
    { name: "Screened (predicted)", color: "var(--text-muted)", r: 1.5 },
    { name: "Computed runs", color: "var(--series-1)" },
    { name: "Picked (predicted)", color: "var(--series-2)" },
  ];
  const points: ScatterPoint[] = !res || !axes ? [] : [
    ...res.sample.params.map((p, i) => ({ id: `s${i}`, label: "screened design", x: axes[1](p, res.sample.outputs[i]),
                                          y: axes[3](p, res.sample.outputs[i]), group: groups[0].name })),
    ...runs.filter((r) => sg.training_run_ids.includes(r.id)).flatMap((r) => {
      const p = res.inputs.map((k) => Number(r.params[k])), o = res.outputs.map((k) => Number(r.kpis?.[k]));
      const x = axes[1](p, o), y = axes[3](p, o);
      return Number.isFinite(x) && Number.isFinite(y) ? [{ id: r.id, label: r.label, x, y, group: groups[1].name, href: `/runs/${r.id}` }] : [];
    }),
    ...res.designs.map((d, i) => {
      const p = res.inputs.map((k) => d.params[k]), o = res.outputs.map((k) => d.pred[k][0]);
      return { id: `d${i}`, label: `S${i + 1}`, short: `S${i + 1}`, x: axes[1](p, o), y: axes[3](p, o), group: groups[2].name };
    }),
  ];
  const chosen = res ? res.designs.filter((_, i) => picked.has(i)) : [];

  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Screen many designs</h2>
      <div className="row" style={{ gap: 16, alignItems: "flex-end" }}>
        <label className="field">Designs to predict
          <input type="number" min={100} max={100000} step={1000} value={n} onChange={(e) => setN(Number(e.target.value))} />
        </label>
        <label className="field">Best to keep
          <input type="number" min={1} max={30} value={top} onChange={(e) => setTop(Number(e.target.value))} />
        </label>
        <button className="primary" disabled={busy} onClick={screen}>{busy ? "Predicting…" : "Screen"}</button>
      </div>
      {error && <p className="error">{error}</p>}
      {res && (
        <>
          <span className="secondary" style={{ fontSize: 13 }}>
            {res.n.toLocaleString()} random designs inside the trained ranges predicted in {fmt(res.predict_ms)} ms
            {objs.length === 2 ? ` · ${res.front_size.toLocaleString()} on the predicted Pareto front` : ""}.
            Designs far from the training runs are left out.
            {res.feasible_designs != null && ` ${res.feasible_designs.toLocaleString()} probably meet ${res.constraints.map(constraintText).join(", ")}${res.with_margin ? ", with what another mesh can change to spare" : ""}${res.status === "ok" ? "; the best are picked among them" : res.status === "closest" ? (res.all_checked ? "; none is a valid new design, so the closest are shown"
                    : "; no valid new design was found among those checked (the check stopped at its limit), so the closest are shown") : ""}.`}
          </span>
          {res.cautions?.map((c) => <span key={c} className="secondary" style={{ fontSize: 13 }}>⚠ {c}</span>)}
          {res.unchecked_constraints.length > 0 && (
            <p className="error" style={{ margin: 0 }}>The model does not predict {res.unchecked_constraints.map((c) => c.kpi).join(", ")}: {res.unchecked_constraints.map(constraintText).join(", ")} is not checked. Train a new surrogate.</p>)}
          {res.study_objectives && (
            <p className="error" style={{ margin: 0 }}>Picked by the objectives the model was trained for ({objs.map((o) => kpiLabel(o)).join(", ")}), not the study&apos;s ({res.study_objectives.map((o) => kpiLabel(o)).join(", ")}). Train a new surrogate.</p>)}
          {res.training_conditions.length > 1 && (
            <p className="error" style={{ margin: 0 }}>Trained on runs under different conditions ({res.training_conditions.map((c) => `${c.runs} with ${c.label}`).join("; ")}). Train a new surrogate.</p>)}
          {axes && <ScatterChart title="Predicted designs" xLabel={axes[0]} yLabel={axes[2]} points={points} groups={groups} height={320} />}
          <div className="stack" style={{ gap: 4 }}>
            <span className="secondary" style={{ fontSize: 13 }}>Sensitivity (share of the predicted variation each parameter explains)</span>
            <table className="data" style={{ width: "auto" }}>
              <thead><tr><th>Parameter</th>{sens.map(([o]) => <th key={o}>{kpiLabel(o)}</th>)}</tr></thead>
              <tbody>
                {res.inputs.map((k) => (
                  <tr key={k}><td>{k}</td>
                    {sens.map(([o, s]) => (
                      <td key={o}><span className="row" style={{ gap: 6 }}>
                        <span aria-hidden style={{ display: "inline-block", height: 8, width: Math.round(80 * (s[k] ?? 0)), background: "var(--series-1)", borderRadius: 2 }} />
                        <span className="num">{fmt((s[k] ?? 0) * 100, 2)} %</span></span></td>
                    ))}</tr>
                ))}
              </tbody>
            </table>
          </div>
          {res.designs.length > 0 ? (
            <div className="table-wrap">
              <table className="data">
                <thead><tr><th /><th>#</th>{res.inputs.map((k) => <th key={k} className="num">{k}</th>)}
                  {(objs.length ? objs : res.outputs.slice(0, 2)).map((o) => <th key={o} className="num" title="mean ± standard deviation">{kpiLabel(o)} (predicted)</th>)}
                  {res.feasible_designs != null && <th className="num" title="predicted probability that the design meets the study's constraints">{res.unchecked_constraints.length ? "P(meets the checked constraints)" : "P(meets constraints)"}</th>}</tr></thead>
                <tbody>
                  {res.designs.map((d, i) => (
                    <tr key={i}>
                      <td><input type="checkbox" aria-label={`Pick S${i + 1}`} checked={picked.has(i)}
                                 onChange={() => setPicked((s) => { const x = new Set(s); if (x.has(i)) x.delete(i); else x.add(i); return x; })} /></td>
                      <td>S{i + 1}</td>
                      {res.inputs.map((k) => <td key={k} className="num">{fmt(d.params[k])}</td>)}
                      {(objs.length ? objs : res.outputs.slice(0, 2)).map((o) => <td key={o} className="num">{fmt(d.pred[o][0])} ± {fmt(d.pred[o][1])}</td>)}
                      {res.feasible_designs != null && <td className="num">{Math.round((d.feasible_p ?? 0) * 100)} %</td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <p className="muted">{objs.length ? (res.status === "check_limit" ? "No valid design among those checked: screen fewer or other designs." : "No valid design found inside the trained data.") : "Set the study's objectives to pick the best designs."}</p>}
          {!res.can_check && (
            <p className="error" style={{ margin: 0 }}>These designs cannot be checked with the solver: the surrogate was trained under different or unknown conditions. Train a new surrogate.</p>)}
          {canEdit && res.can_check && chosen.length > 0 && !checking && (
            <div className="row"><button className="primary" onClick={() => setChecking(true)}>
              Check {chosen.length} design{chosen.length > 1 ? "s" : ""} with the solver…</button></div>
          )}
          {checking && (
            <TrialForm study={study} product={product} trials={trials} runs={runs}
                       preset={{ surrogateId: sg.id, designs: chosen.map((d) => d.params) }}
                       onCancel={() => setChecking(false)} onDone={(t) => { setChecking(false); onTrial(t); }} />
          )}
        </>
      )}
    </div>
  );
}

function VerificationCard({ sg }: { sg: Surrogate }) {
  const rows = sg.verification ?? [];
  const keys = (sg.objectives.length ? sg.objectives : sg.outputs.slice(0, 2));
  const done = rows.filter((r) => Object.keys(r.actual).length > 0);
  const meanErr = (k: string) => {
    const e = done.map((r) => r.error_pct[k]).filter((v): v is number => typeof v === "number");
    return e.length ? e.reduce((a, b) => a + Math.abs(b), 0) / e.length : null;
  };
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Checked with the solver</h2>
      <span className="secondary" style={{ fontSize: 13 }}>
        {done.length} of {rows.length} designs computed.
        {keys.map((k) => { const m = meanErr(k); return m == null ? "" : ` ${kpiLabel(k)}: mean |error| ${m.toFixed(1)} %.`; }).join("")}
      </span>
      <div className="table-wrap">
        <table className="data">
          <thead><tr><th>Design</th>{keys.map((k) => <th key={k} className="num">{kpiLabel(k)} predicted → computed</th>)}</tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.trial_seq}-${r.design}`}>
                <td>{r.run_id ? <a href={`/runs/${r.run_id}`}>T{r.trial_seq} D{String(r.design).padStart(2, "0")}</a>
                  : `T${r.trial_seq} D${String(r.design).padStart(2, "0")}`}
                  {r.state && r.state !== "COMPLETED" && <span className="muted"> ({r.state.toLowerCase()})</span>}</td>
                {keys.map((k) => (
                  <td key={k} className="num">{r.pred[k] ? fmt(r.pred[k][0]) : "–"}
                    {r.actual[k] != null && <> → {fmt(r.actual[k])}
                      {r.error_pct[k] != null && <span className="muted"> ({r.error_pct[k]! > 0 ? "+" : ""}{r.error_pct[k]!.toFixed(1)} %)</span>}</>}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
