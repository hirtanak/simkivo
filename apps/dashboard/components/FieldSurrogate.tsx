"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import MeshViewer from "@/components/MeshViewer";
import { api, type FieldComparison, type FieldMetrics, type FieldPrediction, type Run, type Surrogate } from "@/lib/api";
import { fmt } from "@/lib/format";

const GROUPS = ["all", "screen", "helmet", "rider", "bike"];

/** A field surrogate: its accuracy, the predicted surface pressure of a design and a comparison
 *  with a computed run. */
export default function FieldSurrogate({ sg, base, runs }: { sg: Surrogate; base: string; runs: Run[] }) {
  const m = sg.metrics as unknown as FieldMetrics;
  return (
    <>
      <div className="card stack" style={{ gap: 8 }}>
        <h2 style={{ margin: 0 }}>How accurate is the field?</h2>
        <span className="secondary" style={{ fontSize: 13 }}>
          Measured on {m.holdout} runs kept out of the {m.holdout + m.train} it could learn from: the surface pressure
          (Cp) error where the solver computed it, and the drag integrated from the predicted field.
        </span>
        <table className="data" style={{ width: "auto" }}>
          <thead><tr>{GROUPS.filter((g) => g in m.field).map((g) => <th key={g} className="num">{g === "all" ? "All surfaces" : g}</th>)}
            <th className="num">Pressure drag</th></tr></thead>
          <tbody><tr>
            {GROUPS.filter((g) => g in m.field).map((g) => <td key={g} className="num">{fmt(m.field[g])} %</td>)}
            <td className="num">{fmt(m.cd.mean_abs_pct)} % <span className="muted">(max {fmt(m.cd.max_abs_pct)} %)</span></td>
          </tr></tbody>
        </table>
        <span className="muted" style={{ fontSize: 12 }}>
          Cp error: median relative L2 over the held-out runs.{m.modes ? ` ${m.modes} POD modes.` : ""}
          {m.train_s ? ` Trained in ${fmt(m.train_s / 60)} min.` : ""}
        </span>
      </div>
      <FieldWhatIf sg={sg} base={base} />
      <FieldCompare sg={sg} base={base} runs={runs} />
    </>
  );
}

function PartsTable({ cols }: { cols: [string, Record<string, number>][] }) {
  const keys = Array.from(new Set(cols.flatMap(([, v]) => Object.keys(v))));
  return (
    <table className="data" style={{ width: "auto", alignSelf: "start" }}>
      <thead><tr><th>Pressure drag</th>{cols.map(([c]) => <th key={c} className="num">{c}</th>)}</tr></thead>
      <tbody>
        {keys.map((k) => <tr key={k}><td>{k}</td>{cols.map(([c, v]) => <td key={c} className="num">{fmt(v[k])}</td>)}</tr>)}
        <tr><td><strong>total</strong></td>{cols.map(([c, v]) => (
          <td key={c} className="num"><strong>{fmt(Object.values(v).reduce((a, b) => a + b, 0))}</strong></td>))}</tr>
      </tbody>
    </table>
  );
}

function FieldWhatIf({ sg, base }: { sg: Surrogate; base: string }) {
  const mid = useMemo(() => Object.fromEntries(sg.inputs.map((k) => [k, +((sg.ranges[k][0] + sg.ranges[k][1]) / 2).toFixed(4)])), [sg]);
  const [design, setDesign] = useState<Record<string, number>>(mid);
  const [pred, setPred] = useState<FieldPrediction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => {
      setBusy(true);
      api<FieldPrediction>(`${base}/field`, { method: "POST", body: JSON.stringify({ design }) })
        .then((p) => { setPred(p); setError(null); })
        .catch((e) => setError(e instanceof Error ? e.message : String(e)))
        .finally(() => setBusy(false));
    }, 400);
    return () => clearTimeout(t);
  }, [design, base]);
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Surface pressure of a new design</h2>
      <span className="secondary" style={{ fontSize: 13 }}>
        Predicted on the body of a computed run with the new screen from CAD: no mesh, no solver. An estimate; check it with a run.
      </span>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 12 }}>
        {sg.inputs.map((k) => {
          const [lo, hi] = sg.ranges[k];
          return (
            <label key={k} className="field">{k} <span className="num">{fmt(design[k])}</span>
              <input type="range" min={lo} max={hi} step={(hi - lo) / 100 || 1} value={design[k]} aria-label={`${k} value`}
                     onChange={(e) => setDesign((d) => ({ ...d, [k]: Number(e.target.value) }))} />
            </label>
          );
        })}
      </div>
      {error && <p className="error">{error}</p>}
      {pred?.extrapolated && <p className="error" style={{ margin: 0 }}>Far from the runs it learned from: this field is not reliable.</p>}
      {pred && (
        <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 3fr) minmax(220px, 1fr)", gap: 12, opacity: busy ? 0.6 : 1 }}>
          <MeshViewer key={JSON.stringify(design)} mesh={pred.mesh} />
          <PartsTable cols={[["predicted", pred.cd_parts]]} />
        </div>
      )}
    </div>
  );
}

function FieldCompare({ sg, base, runs }: { sg: Surrogate; base: string; runs: Run[] }) {
  const held = new Set(Object.keys(sg.cv));
  const options = runs.filter((r) => sg.training_run_ids.includes(r.id))
    .sort((a, b) => Number(held.has(b.id)) - Number(held.has(a.id)));
  const [runId, setRunId] = useState(options[0]?.id ?? "");
  const [cmp, setCmp] = useState<FieldComparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!runId) return;
    setCmp(null);
    api<FieldComparison>(`${base}/field/runs/${runId}`).then((c) => { setCmp(c); setError(null); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [runId, base]);
  if (!options.length) return null;
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Predicted vs computed</h2>
      <label className="field" style={{ maxWidth: 520 }}>Run
        <select value={runId} onChange={(e) => setRunId(e.target.value)} aria-label="Run to compare">
          {options.map((r) => <option key={r.id} value={r.id}>{r.label}{held.has(r.id) ? " (held out: not learned)" : " (learned)"}</option>)}
        </select>
      </label>
      {error && <p className="error">{error}</p>}
      {cmp && (
        <>
          <span className="secondary" style={{ fontSize: 13 }}>
            {cmp.held_out ? "The model never saw this run." : "The model learned from this run: expect it to fit."}{" "}
            Cp error {GROUPS.filter((g) => g in cmp.errors).map((g) => `${g} ${fmt(cmp.errors[g] * 100)} %`).join(" · ")}.{" "}
            <Link href={`/runs/${runId}`}>Open the run</Link>
          </span>
          <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 3fr) minmax(220px, 1fr)", gap: 12 }}>
            {cmp.mesh.frames.length ? <MeshViewer key={runId} mesh={cmp.mesh} /> : <p className="muted">No 3D result kept for this run.</p>}
            <PartsTable cols={[["computed", cmp.cd_parts.computed], ["predicted", cmp.cd_parts.predicted]]} />
          </div>
          <span className="muted" style={{ fontSize: 12 }}>Switch the field in the viewer: computed, predicted, or their difference.</span>
        </>
      )}
    </div>
  );
}
