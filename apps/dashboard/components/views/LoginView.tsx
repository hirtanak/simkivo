"use client";

import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";

export default function LoginView() {
  const params = useSearchParams();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
      const next = params.get("next") ?? "/";
      // only same-site paths: never bounce to another origin after login
      window.location.assign(next.startsWith("/") && !next.startsWith("//") ? next : "/");
    } catch (err) {
      setError(err instanceof ApiError ? String(err.detail) : String(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="card stack" style={{ maxWidth: 360, margin: "60px auto" }}>
      <h1>Sign in</h1>
      <label className="field">User
        <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
      </label>
      <label className="field">Password
        <input type="password" autoComplete="current-password" value={password}
               onChange={(e) => setPassword(e.target.value)} />
      </label>
      {error && <p className="error" style={{ margin: 0 }}>{error}</p>}
      <button className="primary" type="submit" disabled={busy || !username || !password}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
