"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";

type AuthConfig = { password: boolean; oidc: { name: string } | null };

/** only same-site paths: never bounce to another origin after login */
// browsers read "\" as "/" and drop tabs and line breaks: "/\host" would leave this site too
const safeNext = (next: string | null) => (next && /^\/(?!\/)[^\\\x00-\x1f\x7f]*$/.test(next) ? next : "/");

export default function LoginView() {
  const params = useSearchParams();
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  // a failed single sign-on comes back here with ?error=
  const [error, setError] = useState<string | null>(params.get("error"));
  const [busy, setBusy] = useState(false);
  const next = safeNext(params.get("next"));

  useEffect(() => {
    api<AuthConfig>("/auth/config").then(setCfg).catch(() => setCfg({ password: true, oidc: null }));
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
      window.location.assign(next);
    } catch (err) {
      setError(err instanceof ApiError ? String(err.detail) : String(err));
      setBusy(false);
    }
  }

  return (
    <div className="card stack" style={{ maxWidth: 360, margin: "60px auto" }}>
      <h1>Sign in</h1>
      {cfg?.oidc && (
        <a className="btn primary" href={`/api/auth/oidc/start?next=${encodeURIComponent(next)}`}
           style={{ textAlign: "center" }}>Sign in with {cfg.oidc.name}</a>
      )}
      {cfg?.oidc && cfg.password && <span className="muted" style={{ textAlign: "center", fontSize: 13 }}>or with a local account</span>}
      {cfg?.password && (
        <form onSubmit={submit} className="stack">
          <label className="field">User
            <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus={!cfg.oidc} />
          </label>
          <label className="field">Password
            <input type="password" autoComplete="current-password" value={password}
                   onChange={(e) => setPassword(e.target.value)} />
          </label>
          <button className={cfg.oidc ? undefined : "primary"} type="submit" disabled={busy || !username || !password}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      )}
      {error && <p className="error" style={{ margin: 0 }}>{error}</p>}
    </div>
  );
}
