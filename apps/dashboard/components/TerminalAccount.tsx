"use client";

import { useEffect, useState } from "react";
import { api, type TerminalAccountInfo } from "@/lib/api";

type Account = TerminalAccountInfo & { authorized_keys: string | null };

/** A cluster's terminal accounts: your own login on it, and (administrators) which kind it uses. */
export default function TerminalAccount({ cluster, info, canSwitch, onChanged }: {
  cluster: string; info?: TerminalAccountInfo; canSwitch: boolean; onChanged: () => void;
}) {
  const personal = !!info?.personal;
  const [acc, setAcc] = useState<Account | null>(null);
  const [name, setName] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (personal) api<Account>(`/terminal/accounts/${cluster}`).then(setAcc).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [cluster, personal]);

  const settingUp = !!acc?.setting_up;
  useEffect(() => {  // a new account reaches the nodes in a minute or two
    if (!settingUp) return;
    const t = setInterval(() => api<Account>(`/terminal/accounts/${cluster}`)
      .then((a) => { setAcc(a); if (!a.setting_up) onChanged(); }).catch(() => {}), 3000);
    return () => clearInterval(t);
  }, [cluster, settingUp, onChanged]);

  async function act(work: () => Promise<void>) {
    setBusy(true); setError("");
    try { await work(); onChanged(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  const register = () => act(async () => {
    setAcc(await api<Account>(`/terminal/accounts/${cluster}`, { method: "PUT", body: JSON.stringify({ linux_user: entered }) }));
    setName(null);
  });
  const setUp = () => act(async () => setAcc(await api<Account>(`/terminal/accounts/${cluster}`, { method: "PUT", body: "{}" })));
  const test = () => act(async () => setAcc(await api<Account>(`/terminal/accounts/${cluster}/test`, { method: "POST" })));
  const remove = () => act(async () => {
    await api(`/terminal/accounts/${cluster}`, { method: "DELETE" });
    setAcc((a) => a && { ...a, linux_user: null, verified: false });
    setName(null);
  });
  const choose = (p: boolean) => act(async () => {
    await api(`/clusters/${cluster}/terminal-accounts`, { method: "PUT", body: JSON.stringify({ personal: p }) });
  });
  const entered = (name ?? acc?.linux_user ?? "").trim();

  return (
    <div className="stack" style={{ gap: 8, borderTop: "1px solid var(--border)", paddingTop: 10 }}>
      <b>Terminal account</b>
      {canSwitch && (
        <div className="row" style={{ gap: 16 }}>
          <label className="row" style={{ gap: 6 }}>
            <input type="radio" name={`term-${cluster}`} checked={!personal} disabled={busy} onChange={() => choose(false)} />
            Terminals open as the shared account</label>
          <label className="row" style={{ gap: 6 }}>
            <input type="radio" name={`term-${cluster}`} checked={personal} disabled={busy} onChange={() => choose(true)} />
            Terminals open as each person&apos;s own account</label>
        </div>
      )}
      {personal && acc?.automatic && (
        <>
          <span className="secondary" style={{ fontSize: 13 }}>
            Simkivo makes an account for you on this cluster, without <code>sudo</code>. Your runs are still submitted by
            the shared account; you can read their directories, not change them.
          </span>
          <div className="row" style={{ gap: 8 }}>
            {!acc.verified && <button className="primary" disabled={busy || settingUp} onClick={setUp}>
              {settingUp ? "Setting up…" : "Set up my account"}</button>}
            {acc.linux_user && !settingUp && <button className="ghost" disabled={busy} onClick={remove}>Remove</button>}
            <span className="secondary">
              {settingUp ? "This takes a minute or two." : acc.verified ? <>Ready: terminals open as <code>{acc.linux_user}</code></> : "Not set up yet"}
            </span>
          </div>
          {!settingUp && acc.setup_error && <p className="error" style={{ margin: 0 }}>{acc.setup_error}</p>}
        </>
      )}
      {personal && acc && !acc.automatic && (
        <>
          <span className="secondary" style={{ fontSize: 13 }}>
            Enter your own login on this cluster, add the line below to <code>~/.ssh/authorized_keys</code> there, then
            test it. Your runs are still submitted by the shared account; you can read their directories, not change them.
          </span>
          <div className="row" style={{ gap: 8 }}>
            <input aria-label={`Your login on ${cluster}`} placeholder="your login on the cluster" value={name ?? acc?.linux_user ?? ""}
                   onChange={(e) => setName(e.target.value)} />
            <button disabled={busy || !entered || entered === acc?.linux_user} onClick={register}>Save</button>
            {acc?.linux_user && <button className={acc.verified ? undefined : "primary"} disabled={busy || entered !== acc.linux_user}
                                        onClick={test}>{busy ? "Working…" : "Test connection"}</button>}
            {acc?.linux_user && <button className="ghost" disabled={busy} onClick={remove}>Remove</button>}
            {acc?.linux_user && <span className="secondary">{acc.verified ? "Tested: terminals open with it" : "Not tested yet"}</span>}
          </div>
          {acc.linux_user && acc.authorized_keys && (
            <div className="row" style={{ gap: 8, flexWrap: "nowrap" }}>
              <code style={{ fontSize: 12, overflowWrap: "anywhere" }}>{acc.authorized_keys}</code>
              <button onClick={() => navigator.clipboard.writeText(acc.authorized_keys ?? "").then(() => setCopied(true), () => {})}>
                {copied ? "Copied" : "Copy"}</button>
            </div>
          )}
        </>
      )}
      {error && <p className="error" style={{ margin: 0 }}>{error}</p>}
    </div>
  );
}
