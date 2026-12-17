"use client";

import { useCallback, useEffect, useState } from "react";
import { api, me, type GroupScore, type Product, type ProgramPrediction, type Study, type TrajectoryProgram } from "@/lib/api";
import { pollWhileVisible } from "@/lib/events";
import { ago, fmt } from "@/lib/format";

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "–" : `${(100 * v).toFixed(1)}%`);
const STATUS_NOTE: Record<TrajectoryProgram["status"], string> = {
  imported: "stored, not run: an administrator reads the code and approves it",
  rejected: "failed the static check: cannot be approved",
  fitting: "fitting once and scoring on the acceptance studies",
  evaluated: "scored by design group: an administrator enables the groups that passed",
  enabled: "predicts the enabled design groups",
  failed: "failed",
};

function ScoreCells({ s }: { s: GroupScore | null | undefined }) {
  if (!s) return <><td>–</td><td>–</td><td>–</td><td>–</td><td>–</td></>;
  return (
    <>
      <td>{fmt(s.force_rmse_kN)}</td><td>{pct(s.peak_force_rel)}</td>
      <td>{pct(s.max_crush_rel)}</td><td>{pct(s.max_crush_worst)}</td><td>{s.verdict}</td>
    </>
  );
}

/** Trajectory programs (AutoSim simulators) of a study: their scores by design group next to the
 *  GP / POD+GP baseline, approval and enabling (administrators), and predictions of new designs. */
export default function ProgramPanel({ study, product }: { study: Study; product: Product }) {
  const [list, setList] = useState<TrajectoryProgram[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [detail, setDetail] = useState<TrajectoryProgram | null>(null);
  const [admin, setAdmin] = useState(false);
  const [acceptance, setAcceptance] = useState("");
  const [design, setDesign] = useState(JSON.stringify(product.defaults.params));
  const [pred, setPred] = useState<ProgramPrediction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const base = `/studies/${study.id}/programs`;

  const reload = useCallback(() => {
    api<TrajectoryProgram[]>(base).then((l) => {
      setList(l);
      setSel((s) => (s && l.some((x) => x.id === s) ? s : l[0]?.id ?? null));
    }).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [base]);
  useEffect(() => { reload(); me().then((m) => setAdmin(m?.role === "admin")); }, [reload]);
  const fitting = list?.some((p) => p.status === "fitting") ?? false;
  useEffect(() => (fitting ? pollWhileVisible(reload, 2000) : undefined), [fitting, reload]);
  useEffect(() => {
    setPred(null);
    if (!sel) { setDetail(null); return; }
    api<TrajectoryProgram>(`${base}/${sel}`).then(setDetail).catch(() => setDetail(null));
  }, [sel, base, list]);

  async function act(path: string, body: unknown) {
    setError(null);
    try {
      await api(`${base}/${sel}/${path}`, { method: "POST", body: JSON.stringify(body) });
      reload();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  async function predict() {
    setError(null);
    try {
      const d = JSON.parse(design);
      setPred(await api<ProgramPrediction>(`${base}/${sel}/predict`, {
        method: "POST", body: JSON.stringify({ designs: Array.isArray(d) ? d : [d] }) }));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  if (list && list.length === 0) {
    return (
      <div className="card secondary">
        No trajectory programs. Import one with <code>POST /api/studies/{study.id}/programs</code> (an AutoSim
        simulator and the studies it was trained on).
      </div>
    );
  }
  const acc = detail?.validation.acceptance;
  const groups = acc ? Object.keys(acc.program.groups) : [];
  return (
    <div className="card stack" style={{ gap: 8 }}>
      <strong>Trajectory programs</strong>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        {list?.map((p) => (
          <button key={p.id} className={p.id === sel ? "primary" : ""} onClick={() => setSel(p.id)}>
            {p.name} · {p.status}
          </button>
        ))}
      </div>
      {error && <p className="error">{error}</p>}
      {detail && (
        <div className="stack" style={{ gap: 8 }}>
          <span className="secondary">
            {STATUS_NOTE[detail.status]}{detail.error ? `: ${detail.error}` : ""} · imported {ago(detail.created_at)} by{" "}
            {detail.owner_id}{detail.source ? ` from ${detail.source}` : ""} · trained on{" "}
            {Object.entries(detail.input_spec.export.counts).map(([k, v]) => `${v} ${k}`).join(", ")}
          </span>
          {!detail.static_check.ok && <ul>{detail.static_check.errors.map((e) => <li key={e}>{e}</li>)}</ul>}
          {detail.summary && <span className="secondary">fit: {detail.summary}</span>}
          {admin && (detail.status === "imported" || detail.status === "failed") && (
            <div className="row" style={{ gap: 6 }}>
              <input placeholder="acceptance study ids, comma separated" value={acceptance}
                     onChange={(e) => setAcceptance(e.target.value)} style={{ minWidth: 280 }} />
              <button className="primary" disabled={!acceptance.trim()}
                      onClick={() => act("approve", { acceptance_studies: acceptance.split(",").map((s) => s.trim()).filter(Boolean) })}>
                I read the code: fit and score
              </button>
            </div>
          )}
          {acc && (
            <table>
              <thead>
                <tr><th>Group (acceptance)</th><th>n</th><th colSpan={5}>Program: RMSE kN, peak, crush mean, crush worst, verdict</th>
                  <th colSpan={5}>GP / POD+GP</th><th>Scope</th></tr>
              </thead>
              <tbody>
                {groups.map((g) => {
                  const sc = detail.scope.groups?.[g];
                  return (
                    <tr key={g} style={sc && !sc.enabled ? { color: "var(--text-secondary)" } : undefined}>
                      <td>{g}</td><td>{acc.program.groups[g].n}</td>
                      <ScoreCells s={acc.program.groups[g]} /><ScoreCells s={acc.gp.groups[g]} />
                      <td>{g === "all" ? "" : sc ? (sc.enabled ? "enabled" : sc.reason) : ""}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {detail.validation.initial_check && (
            <span className="secondary">
              Same result twice: {fmt(detail.validation.repeat_identical)} · with the product&apos;s own first frame the KPIs
              change by {pct(detail.validation.initial_check.max_kpi_change)} (allowed {pct(detail.validation.initial_check.tolerance)})
            </span>
          )}
          {admin && detail.status === "evaluated" && (
            <button className="primary" onClick={() => act("enable", {})}>Enable the groups that passed</button>
          )}
          {detail.status === "enabled" && (
            <div className="stack" style={{ gap: 6 }}>
              <span className="secondary">Design(s) to predict (JSON parameters, one object or a list)</span>
              <textarea rows={3} value={design} onChange={(e) => setDesign(e.target.value)} />
              <button className="primary" onClick={predict} style={{ alignSelf: "flex-start" }}>Predict</button>
            </div>
          )}
          {pred && (
            <table>
              <thead>
                <tr><th>#</th><th>Group</th><th>Model</th><th>Peak force</th><th>Max crush</th><th>Final energy</th>
                  <th>Group error (crush mean / worst)</th><th>Note</th></tr>
              </thead>
              <tbody>
                {pred.designs.flatMap((d, i) => ([["program", d.program], ["GP / POD+GP", d.gp]] as const).map(([name, m]) => (
                  <tr key={`${i}-${name}`} style={d.out_of_scope && name === "program" ? { color: "var(--text-secondary)" } : undefined}>
                    <td>{i + 1}</td><td>{d.subgroup}</td><td>{name}</td>
                    <td>{fmt(m.kpis.peak_force)}</td><td>{fmt(m.kpis.max_crush)}</td><td>{fmt(m.kpis.final_energy)}</td>
                    <td>{m.validation ? `${pct(m.validation.max_crush_rel)} / ${pct(m.validation.max_crush_worst)} (${m.validation.n})` : "–"}</td>
                    <td>{name === "program" && d.out_of_scope ? `out of scope: ${d.reasons.join("; ")}` : ""}</td>
                  </tr>
                )))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
