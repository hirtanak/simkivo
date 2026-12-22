"use client";

import "@xterm/xterm/css/xterm.css";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type Operation, type TerminalTicket } from "@/lib/api";

type State = "starting" | "connecting" | "connected" | "closed" | "error";

/** Browser terminal: an SSH shell on a cloud cluster, opened in its own tab. */
export default function TerminalView() {
  const q = useSearchParams();
  const cluster = q.get("cluster") ?? "";
  const runId = q.get("run");
  const node = q.get("node") === "compute" ? "compute" : "scheduler";
  const adminShell = q.get("admin") === "1";
  const box = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<State>("starting");
  const [detail, setDetail] = useState("");
  const [title, setTitle] = useState(cluster);
  const [account, setAccount] = useState("");
  const [warning, setWarning] = useState("");
  const [stopped, setStopped] = useState(false);
  const [since, setSince] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [attempt, setAttempt] = useState(0);
  const ws = useRef<WebSocket | null>(null);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => { document.title = `Terminal · ${title}`; }, [title]);

  useEffect(() => {
    if (!cluster || !box.current) return;
    let disposed = false;
    const cleanup: (() => void)[] = [];
    (async () => {
      setState("starting"); setDetail(""); setWarning(""); setStopped(false); setSince(null);
      const [{ Terminal }, { FitAddon }] = await Promise.all([import("@xterm/xterm"), import("@xterm/addon-fit")]);
      if (disposed || !box.current) return;
      const dark = matchMedia("(prefers-color-scheme: dark)").matches
        && document.documentElement.dataset.theme !== "light" || document.documentElement.dataset.theme === "dark";
      const term = new Terminal({
        cursorBlink: true, scrollback: 5000, fontSize: 13,
        fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, 'Noto Sans Mono CJK JP', monospace",
        theme: dark ? { background: "#111317", foreground: "#e6e6e6" } : { background: "#fbfbfa", foreground: "#1d1d1f", cursor: "#1d1d1f", selectionBackground: "#c8d7f0" },
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(box.current);
      fit.fit();
      cleanup.push(() => term.dispose());

      let ticket: TerminalTicket;
      try {
        ticket = await api<TerminalTicket>("/terminal/tickets", {
          method: "POST", body: JSON.stringify({ cluster, run_id: runId, node, ...(adminShell ? { admin_shell: true } : {}) }),
        });
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        setState("error"); setDetail(msg);
        setStopped(e instanceof ApiError && e.status === 409 && /not running|start it/i.test(msg));
        return;
      }
      if (disposed) return;
      setTitle(ticket.title);
      setAccount(ticket.user);
      setState("connecting");
      const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/terminal/ws?ticket=${encodeURIComponent(ticket.ticket)}`);
      sock.binaryType = "arraybuffer";
      ws.current = sock;
      const enc = new TextEncoder();
      const sendSize = () => {
        if (sock.readyState === WebSocket.OPEN) sock.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
      };
      sock.onopen = () => { sendSize(); term.focus(); };
      sock.onmessage = (ev) => {
        if (typeof ev.data === "string") {
          const m = JSON.parse(ev.data) as { type: string; state?: string; detail?: string };
          if (m.type !== "status") return;
          if (m.state === "connected") { setState("connected"); setSince(Date.now()); setDetail(m.detail ?? ""); }
          else if (m.state === "connecting") setDetail(m.detail ?? "");
          else if (m.state === "idle_warning") setWarning(m.detail ?? "");
          else if (m.state === "closed") { setState("closed"); setDetail(m.detail ?? ""); }
        } else {
          setWarning("");
          term.write(new Uint8Array(ev.data as ArrayBuffer));
        }
      };
      sock.onclose = (ev) => {
        setState((s) => (s === "closed" || s === "error" ? s : "closed"));
        setDetail((d) => d || ev.reason || "the connection was closed");
      };
      const input = term.onData((d) => {
        if (sock.readyState === WebSocket.OPEN) { sock.send(enc.encode(d)); setWarning(""); }
      });
      const observer = new ResizeObserver(() => { fit.fit(); sendSize(); });
      observer.observe(box.current);
      cleanup.push(() => { input.dispose(); observer.disconnect(); sock.close(); });
    })();
    return () => { disposed = true; cleanup.forEach((f) => f()); ws.current = null; };
  }, [cluster, runId, node, adminShell, attempt]);

  const disconnect = useCallback(() => {
    ws.current?.send(JSON.stringify({ type: "close" }));
  }, []);

  async function startCluster() {
    try {
      await api<Operation>(`/clusters/${cluster}/start`, { method: "POST" });
      setDetail(`Starting ${cluster} (this takes several minutes; see the Clusters page). Reconnect when it is up.`);
      setStopped(false);
    } catch (e) { setDetail(String(e instanceof Error ? e.message : e)); }
  }

  const elapsed = since ? Math.floor((now - since) / 1000) : 0;
  const hms = `${Math.floor(elapsed / 3600)}:${String(Math.floor(elapsed / 60) % 60).padStart(2, "0")}:${String(elapsed % 60).padStart(2, "0")}`;
  return (
    <div className="terminal-page">
      <div className="terminal-bar">
        <b>{title || "Terminal"}</b>
        <span className="muted">{node === "compute" ? "compute node" : "scheduler"}{account && ` · as ${account}`}</span>
        <span className={state === "error" ? "error" : state === "connected" ? undefined : "secondary"}>
          {state === "starting" ? "checking…" : state === "connecting" ? `connecting to ${detail || "the cluster"}…`
            : state === "connected" ? `connected · ${detail} · ${hms}` : detail}
        </span>
        {warning && <span className="error">{warning}</span>}
        <span style={{ flex: 1 }} />
        {stopped && <button onClick={startCluster}>Start {cluster}</button>}
        {state === "connected" && <button onClick={disconnect}>Disconnect</button>}
        {(state === "closed" || state === "error") && <button className="primary" onClick={() => setAttempt((a) => a + 1)}>Reconnect</button>}
      </div>
      <div ref={box} className="terminal-box" aria-label="Terminal" />
    </div>
  );
}
