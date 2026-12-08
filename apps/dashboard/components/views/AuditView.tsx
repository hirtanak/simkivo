"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type AuditEvent } from "@/lib/api";

const VIA: Record<string, string> = { web: "dashboard", token: "API token", mcp: "MCP", chat: "chat", cli: "CLI", system: "system" };

/** Administrators: the audit trail (who did what, when, through which channel, how it ended). */
export default function AuditView() {
  const [events, setEvents] = useState<AuditEvent[] | null>(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState({ actor: "", action: "", outcome: "", since: "", until: "" });
  const [open, setOpen] = useState<number | null>(null);

  const query = useCallback((extra: Record<string, string> = {}) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...filter, ...extra })) if (v) q.set(k, v);
    return q.toString();
  }, [filter]);

  const load = useCallback(() => {
    api<AuditEvent[]>(`/admin/audit?${query({ limit: "500" })}`).then((e) => { setEvents(e); setError(""); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [query]);
  useEffect(() => { load(); }, [load]);

  const set = (k: keyof typeof filter) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setFilter((f) => ({ ...f, [k]: e.target.value }));

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Audit</h1>
          <p className="secondary" style={{ margin: 0 }}>
            Every change made in the dashboard, with an API token, by an MCP client, by the chat assistant after an
            approval, or with the CLI; sign-ins too. Reads are not recorded. Kept for SIMKIVO_AUDIT_RETENTION_DAYS
            (365 days by default); also written to <code>var/log/audit.jsonl</code>.
          </p>
        </div>
        <a className="btn" href={`/api/admin/audit?${query({ format: "csv", limit: "10000" })}`} download>Download CSV</a>
      </div>
      <div className="card row" style={{ gap: 12, flexWrap: "wrap", alignItems: "flex-end" }}>
        <label className="field">User<input value={filter.actor} onChange={set("actor")} placeholder="any" style={{ width: 120 }} /></label>
        <label className="field">Action<input value={filter.action} onChange={set("action")} placeholder="e.g. run, chat.tool" style={{ width: 150 }} /></label>
        <label className="field">Outcome
          <select value={filter.outcome} onChange={set("outcome")}>
            <option value="">any</option><option value="ok">ok</option><option value="denied">denied</option><option value="failed">failed</option>
          </select>
        </label>
        <label className="field">From<input type="date" value={filter.since} onChange={set("since")} /></label>
        <label className="field">Until<input type="date" value={filter.until} onChange={set("until")} /></label>
      </div>
      {error && <p className="error">{error}</p>}
      {events && (
        <div className="card table-wrap">
          <table className="data">
            <thead><tr><th>Time</th><th>User</th><th>Via</th><th>Action</th><th>Target</th><th>Outcome</th><th>Client</th></tr></thead>
            <tbody>
              {events.map((e) => (
                <FragmentRow key={e.id} e={e} open={open === e.id} onToggle={() => setOpen(open === e.id ? null : e.id)} />
              ))}
              {events.length === 0 && <tr><td colSpan={7} className="muted">Nothing recorded for this filter.</td></tr>}
            </tbody>
          </table>
          {events.length === 500 && <p className="muted" style={{ fontSize: 12 }}>The newest 500 are shown; narrow the filter or download the CSV.</p>}
        </div>
      )}
    </div>
  );
}

function FragmentRow({ e, open, onToggle }: { e: AuditEvent; open: boolean; onToggle: () => void }) {
  const has = Object.keys(e.detail ?? {}).length > 0;
  return (
    <>
      <tr onClick={has ? onToggle : undefined} style={{ cursor: has ? "pointer" : undefined }} aria-expanded={has ? open : undefined}>
        <td className="num secondary">{new Date(e.ts).toLocaleString()}</td>
        <td>{e.actor ?? "–"}</td>
        <td className="secondary">{VIA[e.via] ?? e.via}</td>
        <td>{has && <span aria-hidden="true">{open ? "▾ " : "▸ "}</span>}{e.action}</td>
        <td className="secondary">{e.target_id ? `${e.target_type ?? ""} ${e.target_id}`.trim() : "–"}</td>
        <td className={e.outcome === "ok" ? undefined : "error"}>{e.outcome}{e.status ? ` (${e.status})` : ""}</td>
        <td className="muted">{e.client ?? ""}</td>
      </tr>
      {open && (
        <tr><td colSpan={7}><pre className="log" style={{ margin: 0 }}>{JSON.stringify({ ...e.detail, request_id: e.request_id }, null, 2)}</pre></td></tr>
      )}
    </>
  );
}
