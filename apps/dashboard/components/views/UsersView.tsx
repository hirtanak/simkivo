"use client";

import { useEffect, useState } from "react";
import { api, type LlmUsage } from "@/lib/api";
import { fmt } from "@/lib/format";

type AdminUser = { id: string; name: string; email: string | null; role: "admin" | "member";
                   sso: boolean; password: boolean; groups: string[]; disabled: boolean;
                   role_source: "manual" | "sso"; last_login_at: string | null };

/** Administrators: who can sign in, how, their groups, and who is an administrator. */
export default function UsersView() {
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [error, setError] = useState("");
  const load = () => api<AdminUser[]>("/admin/users").then(setUsers).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  useEffect(() => { load(); }, []);
  const [month, setMonth] = useState(() => new Date().toISOString().slice(0, 7));
  const [usage, setUsage] = useState<LlmUsage | null>(null);
  useEffect(() => {
    api<LlmUsage>(`/admin/llm-usage?month=${month}`).then(setUsage).catch(() => setUsage(null));
  }, [month]);

  async function setRole(u: AdminUser, role: AdminUser["role"]) {
    try {
      await api(`/admin/users/${u.id}`, { method: "PATCH", body: JSON.stringify({ role }) });
      load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  async function setDisabled(u: AdminUser, disabled: boolean) {
    if (disabled && !window.confirm(`Disable ${u.id}?\n\nTheir sessions, API tokens, terminals and accounts on clusters stop working, and jobs they submitted from a terminal may be cancelled. Their Simkivo runs go on and their data stays.`)) return;
    try {
      await api(`/admin/users/${u.id}/${disabled ? "disable" : "enable"}`, { method: "POST" });
      load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Users</h1>
          <p className="secondary" style={{ margin: 0 }}>
            Single sign-on users appear after their first sign-in; local users are added with <code>simkivo-api user add</code>.
            Groups come from the identity provider (or <code>simkivo-api user groups</code>) and are used to share studies.
          </p>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {users && (
        <div className="card table-wrap">
          <table className="data">
            <thead><tr><th>User</th><th>Name</th><th>Email</th><th>Sign-in</th><th>Last sign-in</th><th>Groups</th><th>Role</th><th></th></tr></thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}>
                  <td>{u.id}{u.disabled && <span className="muted"> (disabled)</span>}</td>
                  <td>{u.name}</td>
                  <td className="secondary">{u.email ?? "–"}</td>
                  <td className="secondary">{[u.sso && "single sign-on", u.password && "password"].filter(Boolean).join(", ") || "–"}</td>
                  <td className="secondary">{u.last_login_at ? new Date(u.last_login_at).toLocaleString() : "–"}</td>
                  <td className="secondary">{u.groups.join(", ") || "–"}</td>
                  <td><select aria-label={`Role of ${u.id}`} value={u.role} onChange={(e) => setRole(u, e.target.value as AdminUser["role"])}>
                    <option value="member">member</option><option value="admin">admin</option></select>
                    {u.role_source === "sso" && <span className="muted" style={{ fontSize: 12 }}> from single sign-on</span>}</td>
                  <td><button aria-label={`${u.disabled ? "Enable" : "Disable"} ${u.id}`} onClick={() => setDisabled(u, !u.disabled)}>
                    {u.disabled ? "Enable" : "Disable"}</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="card stack" style={{ gap: 8 }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <strong>LLM usage</strong>
          <label className="row secondary" style={{ gap: 6, fontSize: 13 }}>Month
            <input type="month" value={month} onChange={(e) => e.target.value && setMonth(e.target.value)} /></label>
        </div>
        <p className="secondary" style={{ margin: 0, fontSize: 12 }}>
          Every chat-assistant call, also of chats deleted since. Costs are estimates from the providers&apos; list prices;
          local models cost nothing.
        </p>
        {usage && (
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>User</th><th>Provider</th><th>Model</th><th className="num">Calls</th>
                <th className="num">Tokens in</th><th className="num">Tokens out</th><th className="num">Avg latency</th>
                <th className="num">Cost (USD)</th></tr></thead>
              <tbody>
                {usage.rows.map((r) => (
                  <tr key={`${r.user}|${r.provider}|${r.model}`}>
                    <td>{r.user}</td><td className="secondary">{r.provider}</td><td>{r.model}</td>
                    <td className="num">{fmt(r.calls)}</td><td className="num">{fmt(r.input_tokens)}</td>
                    <td className="num">{fmt(r.output_tokens)}</td><td className="num">{(r.avg_latency_ms / 1000).toFixed(1)} s</td>
                    <td className="num">{r.cost_usd ? `$${r.cost_usd.toFixed(2)}` : "–"}</td>
                  </tr>
                ))}
                {usage.rows.length === 0 && <tr><td colSpan={8} className="muted">No LLM calls in {usage.month}.</td></tr>}
              </tbody>
              {usage.rows.length > 0 && (
                <tfoot><tr><th colSpan={3}>Total</th><th className="num">{fmt(usage.total.calls)}</th>
                  <th className="num">{fmt(usage.total.input_tokens)}</th><th className="num">{fmt(usage.total.output_tokens)}</th>
                  <th></th><th className="num">${usage.total.cost_usd.toFixed(2)}</th></tr></tfoot>
              )}
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
