"use client";

import { useEffect, useState } from "react";
import { api, me, type ApiToken, type TokenScope } from "@/lib/api";
import { ago } from "@/lib/format";

const SCOPE_HELP: Record<TokenScope, string> = {
  read: "read runs, studies and results (GET; MCP read tools)",
  write: "also change things; from MCP, runs are proposed as approval cards in Chat",
  admin: "administrator endpoints (administrators only)",
};

/** Personal API tokens for scripts, CI and MCP clients. */
export default function TokensView() {
  const [tokens, setTokens] = useState<ApiToken[] | null>(null);
  const [admin, setAdmin] = useState(false);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<TokenScope[]>(["read"]);
  const [days, setDays] = useState(90);
  const [created, setCreated] = useState<ApiToken | null>(null);
  const [copied, setCopied] = useState(false);
  const origin = typeof window === "undefined" ? "https://<server>:8443" : window.location.origin;

  const load = () => api<ApiToken[]>("/tokens").then(setTokens).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  useEffect(() => { load(); me().then((m) => setAdmin(m?.role === "admin")); }, []);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    try {
      const t = await api<ApiToken>("/tokens", { method: "POST", body: JSON.stringify({ name, scopes, days }) });
      setCreated(t);
      setCopied(false);
      setName("");
      load();
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); }
  }

  async function revoke(t: ApiToken) {
    if (!confirm(`Revoke the token "${t.name}"? Scripts and MCP clients using it stop working at once.`)) return;
    try { await api(`/tokens/${t.id}`, { method: "DELETE" }); load(); } catch (err) { setError(String(err)); }
  }

  function toggle(s: TokenScope) {
    setScopes((prev) => (prev.includes(s) ? prev.filter((x) => x !== s) : [...prev, s]));
  }

  async function copy(text: string) {
    try { await navigator.clipboard.writeText(text); setCopied(true); } catch { /* not allowed: select by hand */ }
  }

  const value = created?.token ?? "skv_…";
  const claudeCode = `claude mcp add --transport http simkivo ${origin}/api/mcp --header "Authorization: Bearer ${value}"`;
  const stdio = JSON.stringify({ mcpServers: { simkivo: { command: "simkivo-mcp", env: {
    SIMKIVO_URL: origin, SIMKIVO_TOKEN: value, SIMKIVO_CA: "/path/to/ca.crt" } } } }, null, 2);

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>API tokens</h1>
          <p className="secondary" style={{ margin: 0 }}>
            For scripts, CI and AI assistants (MCP). Send <code>Authorization: Bearer &lt;token&gt;</code>; the API is
            described at <a href="/api/docs" target="_blank" rel="noopener">/api/docs</a>. A token acts as you, with
            what you may see and do, limited by its scopes. Its value is shown once.
          </p>
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      {created?.token && (
        <div className="card stack" style={{ gap: 8, borderColor: "var(--accent)" }} role="status">
          <strong>Token &ldquo;{created.name}&rdquo; created. Copy it now: it is not shown again.</strong>
          <div className="row">
            <code className="num" style={{ wordBreak: "break-all", flex: 1 }}>{created.token}</code>
            <button onClick={() => copy(created.token!)}>{copied ? "Copied" : "Copy"}</button>
          </div>
        </div>
      )}

      <form className="card stack" style={{ gap: 10 }} onSubmit={create}>
        <strong>New token</strong>
        <div className="row" style={{ gap: 16, flexWrap: "wrap", alignItems: "flex-end" }}>
          <label className="field">Name
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. claude-desktop" required maxLength={100} />
          </label>
          <label className="field">Expires in (days)
            <input type="number" min={1} max={365} value={days} onChange={(e) => setDays(Number(e.target.value))} style={{ width: 90 }} />
          </label>
          <fieldset className="row" style={{ gap: 12, border: 0, padding: 0, margin: 0 }}>
            <legend className="secondary" style={{ fontSize: 12 }}>Scopes</legend>
            {(["read", "write", ...(admin ? ["admin"] : [])] as TokenScope[]).map((s) => (
              <label key={s} className="row" style={{ gap: 4 }} title={SCOPE_HELP[s]}>
                <input type="checkbox" checked={scopes.includes(s)} onChange={() => toggle(s)} /> {s}
              </label>
            ))}
          </fieldset>
          <button className="primary" type="submit" disabled={!name.trim() || scopes.length === 0}>Create token</button>
        </div>
        <ul className="secondary" style={{ margin: 0, paddingLeft: 18, fontSize: 12 }}>
          {(Object.keys(SCOPE_HELP) as TokenScope[]).filter((s) => s !== "admin" || admin)
            .map((s) => <li key={s}><b>{s}</b>: {SCOPE_HELP[s]}</li>)}
        </ul>
      </form>

      {tokens && (
        <div className="card table-wrap">
          <table className="data">
            <thead><tr><th>Name</th><th>Scopes</th><th>Created</th><th>Expires</th><th>Last used</th><th></th></tr></thead>
            <tbody>
              {tokens.map((t) => {
                const expired = new Date(t.expires_at) < new Date();
                return (
                  <tr key={t.id} className={t.revoked_at || expired ? "muted" : undefined}>
                    <td>{t.name} <span className="muted num" style={{ fontSize: 11 }}>{t.id}</span></td>
                    <td>{t.scopes.join(", ")}</td>
                    <td className="secondary">{ago(t.created_at)}</td>
                    <td className="secondary">{t.revoked_at ? `revoked ${ago(t.revoked_at)}` : expired ? "expired"
                      : new Date(t.expires_at).toLocaleDateString()}</td>
                    <td className="secondary">{t.last_used_at ? ago(t.last_used_at) : "never"}</td>
                    <td>{!t.revoked_at && !expired && <button className="ghost" onClick={() => revoke(t)}>Revoke</button>}</td>
                  </tr>
                );
              })}
              {tokens.length === 0 && <tr><td colSpan={6} className="muted">No tokens yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      <div className="card stack" style={{ gap: 8 }}>
        <strong>Connect an AI assistant (MCP)</strong>
        <p className="secondary" style={{ margin: 0, fontSize: 13 }}>
          The MCP server is at <code>{origin}/api/mcp</code>. With a <b>read</b> token the assistant reads runs and
          studies; with <b>write</b> it can also propose runs, which wait for your approval in <b>Chat</b> (a chat
          named &ldquo;MCP: &lt;token name&gt;&rdquo;). Nothing is submitted without you.
        </p>
        <div className="secondary" style={{ fontSize: 12 }}>Claude Code (HTTP):</div>
        <pre className="log" style={{ whiteSpace: "pre-wrap", wordBreak: "break-all" }}>{claudeCode}</pre>
        <div className="secondary" style={{ fontSize: 12 }}>
          Clients that start local servers (stdio): <code>simkivo-mcp</code> relays to this server
          (<code>uv run simkivo-mcp</code>, or copy <code>simkivo_api/mcp_stdio.py</code>; Python 3 only).
          Point <code>SIMKIVO_CA</code> at the dashboard&apos;s CA certificate (<code>var/tls/ca.crt</code> on the server);
          Node-based clients over HTTP need <code>NODE_EXTRA_CA_CERTS</code> set to it.
        </div>
        <pre className="log">{stdio}</pre>
      </div>
    </div>
  );
}
