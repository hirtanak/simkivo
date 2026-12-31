"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import Markdown from "@/components/Markdown";
import StatusBadge from "@/components/StatusBadge";
import {
  api, deleteChat, useChat, useRuns, whoAmI, type Chat, type ChatConfig, type ChatMessage, type ChatPreview,
  type ChatSummary, type ChatToolCall, type Run,
} from "@/lib/api";
import { leftOutText } from "@/lib/study";
import { subscribe } from "@/lib/events";
import { ago, fmt } from "@/lib/format";

const TOOL_LABEL: Record<string, string> = {
  get_product: "Read product definition",
  list_runs: "List runs",
  get_run: "Read run",
  compare_runs: "Compare runs",
  check_design: "Check design",
  submit_run: "Submit run",
  wait_for_runs: "Wait for runs",
  cancel_run: "Cancel run",
  submit_study: "Submit study",
  rank_runs: "Rank runs",
  list_studies: "List studies",
  get_study: "Read study",
  create_study: "Create study",
  create_trial: "Add trial",
  restart_run: "Retry or resume run",
};

const EXAMPLES = [
  "Beads ×2 をベースに板厚を1.8mmにした案を dev-slurm で計算して、元の案と比較して",
  "これまでのクラッシュボックスで、ピーク荷重が最も低い案はどれ？理由も説明して",
  "Ahmed body のスラント角 25° と 35° の Cd/Cl を比較して",
];

const PROVIDER_LABEL: Record<string, string> = { ollama: "Local LLM (Ollama)", openai_compat: "Local LLM (OpenAI-compatible server)",
  anthropic: "Claude API (online)", openai: "OpenAI API (online)" };

export default function ChatView() {
  const params = useSearchParams();
  const router = useRouter();
  const chatId = params.get("id");
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [config, setConfig] = useState<ChatConfig | null>(null);
  // "<provider>|<model>"
  const [choice, setChoice] = useState("");
  const { chat, running, error, setError, setChat } = useChat(chatId);
  const { runs } = useRuns();
  const [text, setText] = useState(() => {
    const run = params.get("run");
    return run ? `ラン ${run} について説明して` : "";
  });
  const [busy, setBusy] = useState(false);
  const [studyName, setStudyName] = useState<string | null>(null);
  useEffect(() => {
    setStudyName(null);
    if (chat?.study_id) api<{ name: string }>(`/studies/${chat.study_id}`).then((s) => setStudyName(s.name)).catch(() => {});
  }, [chat?.study_id]);
  const [me, setMe] = useState<string | null>(null);
  useEffect(() => { whoAmI().then(setMe); }, []);
  // someone else's chat, shared with this study's readers: read it, do not write in it
  const readOnly = !!chat && !!me && !!chat.owner_id && chat.owner_id !== me;
  // an MCP client's requests: approve or reject them here, there is no one to write to
  const mcp = chat?.provider === "mcp";

  async function setShared(shared: boolean) {
    setChat((prev: Chat | null) => (prev ? { ...prev, shared } : prev));  // at once; undone if refused
    try {
      await api<Chat>(`/chats/${chat!.id}`, { method: "PATCH", body: JSON.stringify({ shared }) });
    } catch (e) {
      setChat((prev: Chat | null) => (prev ? { ...prev, shared: !shared } : prev));
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  const bottom = useRef<HTMLDivElement>(null);

  const reloadChats = () => api<ChatSummary[]>("/chats").then(setChats).catch(() => {});
  // deleted in another tab (or by the API): drop it here too
  useEffect(() => subscribe((ev) => {
    if (ev.type !== "chat_deleted") return;
    setChats((prev) => prev.filter((c) => c.id !== ev.chat_id));
    if (ev.chat_id === chatId) router.replace("/chat");
  }), [chatId, router]);

  async function remove(c: { id: string; title: string }) {
    try {
      if (!(await deleteChat(c))) return;
      setChats((prev) => prev.filter((x) => x.id !== c.id));
      if (c.id === chatId) router.replace("/chat");
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  useEffect(() => {
    reloadChats();
    api<ChatConfig>("/chat/config").then((c) => {
      setConfig(c);
      const p = c.providers.find((x) => x.name === c.default_provider && x.available)
        ?? c.providers.find((x) => x.available);
      if (p?.default_model) setChoice(`${p.name}|${p.default_model}`);
    }).catch((e) => setError(String(e)));
  }, [setError]);
  useEffect(() => { if (chat) reloadChats(); }, [chat?.status, chat?.title]);
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" }); },
    [chat?.messages.length, chat?.status, running]);

  async function newChat(): Promise<string> {
    const [provider, model] = choice.split("|");
    const c = await api<Chat>("/chats", { method: "POST", body: JSON.stringify({ provider, model }) });
    router.push(`/chat?id=${c.id}`);
    reloadChats();
    return c.id;
  }

  async function send(msg = text) {
    if (!msg.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const id = chatId && chat ? chatId : await newChat();
      await api(`/chats/${id}/messages`, { method: "POST", body: JSON.stringify({ text: msg }) });
      setText("");
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function decide(approved: boolean) {
    const note = approved ? "" : (prompt("理由（任意）") ?? "");
    try {
      await api(`/chats/${chatId}/decision`, { method: "POST", body: JSON.stringify({ approved, note }) });
    } catch (e) { setError(String(e)); }
  }

  const toolResults = new Map((chat?.messages ?? []).filter((m) => m.role === "tool")
    .map((m) => [m.tool_call_id!, m]));
  const working = chat?.status === "thinking";
  const allowedProviders = new Set((config?.providers ?? []).map((p) => p.name));
  const blocked = !!chat && !!config && !mcp && !allowedProviders.has(chat.provider);
  const locked = working || chat?.status === "waiting_approval" || busy || blocked;

  return (
    <div className="chat-layout">
      <aside className="card chat-list">
        <div className="stack" style={{ gap: 8 }}>
          <button className="primary" onClick={() => newChat()}>New chat</button>
          <label className="field">Model
            <select value={choice} onChange={(e) => setChoice(e.target.value)}>
              {(config?.providers ?? []).filter((p) => p.available).map((p) => (
                <optgroup key={p.name} label={PROVIDER_LABEL[p.name] ?? p.name}>
                  {(p.models ?? []).map((m) => <option key={m} value={`${p.name}|${m}`}>{m}</option>)}
                </optgroup>
              ))}
            </select>
          </label>
          {config && (
            <span className="muted" style={{ fontSize: 11 }} title="SIMKIVO_LLM_MODE on the server">
              {config.mode === "offline" ? "Offline: local LLM only, nothing leaves the site"
                : config.mode === "online" ? "Online: Claude API (conversations are sent to Anthropic)"
                : "Hybrid: local LLM or Claude API per chat"}
            </span>
          )}
        </div>
        <nav className="stack" style={{ gap: 2, marginTop: 12 }}>
          {chats.map((c) => (
            <div key={c.id} className="chat-row">
              <Link href={`/chat?id=${c.id}`} className={`chat-item${c.id === chatId ? " active" : ""}`}>
                <span className="chat-title">{c.status === "waiting_approval" ? "● " : ""}{c.title}</span>
                <span className="muted" style={{ fontSize: 11 }}>{c.study_id ? "study · " : ""}
                  {c.provider === "mcp" ? "MCP client" : <>
                    {c.provider === "anthropic" || c.provider === "openai" ? "☁ " : ""}{c.model.split(":")[0]}</>}
                  {" · "}{ago(c.updated_at)}</span>
              </Link>
              <button className="ghost chat-del" aria-label={`Delete chat ${c.title}`} title="Delete this chat"
                      onClick={() => remove(c)}>×</button>
            </div>
          ))}
        </nav>
      </aside>

      <section className="card chat-main">
        {chat?.study_id && (
          <div className="row muted" style={{ fontSize: 13, borderBottom: "1px solid var(--grid)", paddingBottom: 8, marginBottom: 8 }}>
            In study: <Link href={`/studies?id=${chat.study_id}&tab=chats`}>
              {studyName ?? "open the study"}</Link>
            {readOnly ? <span> · shared by {chat.owner_id} (read-only)</span> : (
              <label className="row" style={{ gap: 4, marginLeft: "auto" }}
                     title="Everyone the study is shared with can read this chat; only you write in it">
                <input type="checkbox" checked={!!chat.shared} onChange={(e) => setShared(e.target.checked)} />
                Share with the study&apos;s members</label>)}
          </div>
        )}
        {mcp && (
          <p className="secondary" style={{ margin: "0 0 8px", fontSize: 13 }}>
            Requests from an MCP client using your API token <b>{chat!.title.replace(/^MCP: /, "")}</b>.
            Nothing runs until you approve it here; the client reads the result.{" "}
            <Link href="/tokens">API tokens</Link>
          </p>
        )}
        {blocked && (
          <p className="error" style={{ margin: "0 0 8px" }}>
            This chat uses {chat!.provider === "anthropic" ? "the Claude API (online)" : chat!.provider === "openai" ? "the OpenAI API (online)" : PROVIDER_LABEL[chat!.provider] ?? chat!.provider},
            which the server&apos;s LLM mode ({config!.mode}) does not allow. It stays readable; start a new chat to continue.
          </p>
        )}
        <div className="chat-scroll">
          {!chat && (
            <div className="stack" style={{ maxWidth: 640 }}>
              <h1>Chat</h1>
              <p className="secondary" style={{ margin: 0 }}>
                設計の作成・変更、計算の投入、結果の比較を会話で行えます。ジョブの投入とキャンセルは、実行前に承認を求めます。
              </p>
              <div className="stack" style={{ gap: 6 }}>
                {EXAMPLES.map((e) => (
                  <button key={e} className="ghost" style={{ textAlign: "left" }} onClick={() => setText(e)}>{e}</button>
                ))}
              </div>
            </div>
          )}
          {chat && chat.messages.map((m) => (
            <MessageView key={m.id} m={m} results={toolResults} runs={runs ?? []}
                         pendingId={chat.pending?.calls[0]?.id} />
          ))}
          {chat && working && (
            <div className="row muted" style={{ fontSize: 13 }}>
              <StatusBadge state="RUNNING" />
              {running ? <span>{TOOL_LABEL[running.name] ?? running.name}…</span> : <span>考えています…</span>}
            </div>
          )}
          {chat?.status === "waiting_approval" && chat.pending && !readOnly && (
            <ApprovalCard preview={chat.pending.preview} call={chat.pending.calls[0]} onDecide={decide} />
          )}
          {(error || chat?.status === "error") && (
            <p className="error">{error ?? "The assistant stopped with an error. Send a message to continue."}</p>
          )}
          <div ref={bottom} />
        </div>

        {!readOnly && !mcp && <div className="chat-composer">
          <textarea value={text} rows={2} placeholder={locked ? "Waiting for the assistant…" : "メッセージを入力（Enterで送信、Shift+Enterで改行）"}
                    onChange={(e) => setText(e.target.value)} disabled={locked}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
                    }} />
          <button className="primary" disabled={locked || !text.trim()} onClick={() => send()}>Send</button>
        </div>}
        {chat && (
          <div className="row muted num" style={{ fontSize: 11, marginTop: 4 }}>
            {mcp ? <span>MCP client requests (no model)</span> : <span>
              {chat.model} · tokens in {fmt(chat.usage?.input_tokens ?? 0)} / out {fmt(chat.usage?.output_tokens ?? 0)}
              {chat.usage?.cost_usd ? ` · $${chat.usage.cost_usd.toFixed(4)}` : " · local model (no API cost)"}</span>}
            {!readOnly && (
              <button className="ghost" style={{ marginLeft: "auto", fontSize: 11, padding: "1px 8px" }}
                      disabled={working} onClick={() => remove(chat)}>Delete chat</button>
            )}
          </div>
        )}
      </section>
    </div>
  );
}

function MessageView({ m, results, runs, pendingId }: {
  m: ChatMessage; results: Map<string, ChatMessage>; runs: Run[]; pendingId?: string;
}) {
  if (m.role === "tool") return null; // shown inside the call that produced it
  if (m.role === "user") return <div className="bubble user">{m.content}</div>;
  return (
    <div className="stack" style={{ gap: 6 }}>
      {(m.tool_calls ?? []).map((c) => (
        <ToolCard key={c.id} call={c} result={results.get(c.id)} runs={runs} awaiting={c.id === pendingId} />
      ))}
      {m.content && <div className="bubble assistant"><Markdown text={m.content} /></div>}
    </div>
  );
}

function ToolCard({ call, result, runs, awaiting }: {
  call: ChatToolCall; result?: ChatMessage; runs: Run[]; awaiting?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const failed = result?.content.startsWith("error");
  let parsed: Record<string, unknown> | null = null;
  try { parsed = result && !failed ? JSON.parse(result.content) : null; } catch { /* plain text */ }
  const runIds = [
    ...(Array.isArray(call.arguments.run_ids) ? call.arguments.run_ids as string[] : []),
    ...(parsed && typeof parsed.run_id === "string" ? [parsed.run_id] : []),
  ];
  const live = runIds.map((id) => runs.find((r) => r.id === id)).filter(Boolean) as Run[];
  return (
    <div className={`tool-card${failed ? " failed" : ""}`}>
      <button className="ghost tool-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span aria-hidden="true">{open ? "▾" : "▸"}</span>
        <span>{TOOL_LABEL[call.name] ?? call.name}</span>
        <span className="muted" style={{ fontSize: 12 }}>{summarize(call)}</span>
        <span style={{ marginLeft: "auto", fontSize: 12 }} className={failed ? "error" : "muted"}>
          {!result ? (awaiting ? "awaiting approval" : "running…") : failed ? (result.rejected ? "rejected" : "error") : "done"}
        </span>
      </button>
      {live.length > 0 && (
        <div className="row" style={{ gap: 12, padding: "0 10px 8px" }}>
          {live.map((r) => (
            <Link key={r.id} href={`/runs/${r.id}`} className="row" style={{ gap: 6 }}>
              <StatusBadge state={r.state} /> <span>{r.label}</span>
            </Link>
          ))}
        </div>
      )}
      {open && (
        <div className="tool-body">
          <div className="muted" style={{ fontSize: 11 }}>arguments</div>
          <pre className="log">{JSON.stringify(call.arguments, null, 2)}</pre>
          {result && <>
            <div className="muted" style={{ fontSize: 11, marginTop: 6 }}>result</div>
            <pre className="log">{parsed ? JSON.stringify(parsed, null, 2).slice(0, 6000) : result.content}</pre>
          </>}
        </div>
      )}
    </div>
  );
}

function summarize(c: ChatToolCall): string {
  const a = c.arguments;
  if (c.name === "submit_run" || c.name === "check_design") {
    const p = a.params ? JSON.stringify(a.params) : "";
    return [a.product, a.label, p.length > 60 ? `${p.slice(0, 57)}…` : p].filter(Boolean).join(" · ");
  }
  if (c.name === "compare_runs") return `baseline ${a.baseline_run_id} vs ${(a.run_ids as string[]).join(", ")}`;
  if (a.run_id) return String(a.run_id);
  if (a.product) return String(a.product);
  return "";
}

function ApprovalCard({ preview, call, onDecide }: { preview: ChatPreview; call: ChatToolCall; onDecide: (ok: boolean) => void }) {
  const changed = Object.entries(preview.changed_params ?? {});
  return (
    <div className="approval" role="alertdialog" aria-label="Approval required">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <strong>{preview.action}: {preview.label ?? preview.run ?? call.name}</strong>
        <span className="muted" style={{ fontSize: 12 }}>承認が必要です</span>
      </div>
      {preview.error ? <p className="error">{preview.error}</p> : (
        <table className="data" style={{ marginTop: 8 }}>
          <tbody>
            {preview.product && <tr><td className="secondary">Product</td><td>{preview.product}</td></tr>}
            {preview.study && <tr><td className="secondary">Study</td><td>{preview.study}{preview.kind ? ` · ${preview.kind}` : ""}</td></tr>}
            {preview.ranges && <tr><td className="secondary">Ranges</td><td className="num" style={{ whiteSpace: "normal" }}>
              {Object.entries(preview.ranges).map(([k, [a, b]]) => `${k} ${fmt(a)}–${fmt(b)}`).join(", ")}</td></tr>}
            {preview.cluster && <tr><td className="secondary">Cluster</td><td>{preview.cluster} · {preview.ntasks} ranks</td></tr>}
            {preview.base_run !== undefined && <tr><td className="secondary">Based on</td><td>{preview.base_run ?? "product defaults"}</td></tr>}
            {preview.conditions && <tr><td className="secondary">Computed with</td><td className="num" style={{ whiteSpace: "normal" }}>
              {Object.entries(preview.conditions).map(([k, v]) => `${k} = ${String(v)}`).join(", ")}</td></tr>}
            {!!preview.cautions?.length && <tr><td className="secondary">Note</td><td style={{ whiteSpace: "normal" }}>
              {preview.cautions.map((c) => <div key={c}>⚠ {c}</div>)}</td></tr>}
            {preview.left_out && <tr><td className="secondary">Learns from</td><td style={{ whiteSpace: "normal" }}>{leftOutText(preview.left_out)}</td></tr>}
            {!!preview.ignored_params?.length && <tr><td className="secondary">Note</td><td style={{ whiteSpace: "normal" }}>
              The earlier runs also differ in {preview.ignored_params.join(", ")}: their most frequent combination is used.</td></tr>}
            {changed.length > 0 && <tr><td className="secondary">{preview.base_run ? "Changes" : "Changes from defaults"}</td>
              <td className="num" style={{ whiteSpace: "normal" }}>{changed.map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join(", ")}</td></tr>}
            {preview.estimated_cost_usd != null && <tr><td className="secondary">Estimated cost</td>
              <td className="num">≈ ${preview.estimated_cost_usd.toFixed(2)}
                {preview.budget_remaining_usd != null && ` (study budget left: $${preview.budget_remaining_usd.toFixed(2)})`}</td></tr>}
            {preview.count !== undefined && <tr><td className="secondary">Runs</td>
              <td className="num">{preview.count}{preview.include_baseline ? " (incl. baseline)" : ""}</td></tr>}
          </tbody>
        </table>
      )}
      {preview.designs && preview.designs.length > 0 && <StudyDesigns designs={preview.designs} predictions={preview.predictions} />}
      <div className="row" style={{ marginTop: 10 }}>
        <button className="primary" disabled={!!preview.error} onClick={() => onDecide(true)}>Approve</button>
        <button onClick={() => onDecide(false)}>Reject</button>
      </div>
    </div>
  );
}

function StudyDesigns({ designs, predictions }: {
  designs: Record<string, unknown>[]; predictions?: Record<string, [number, number] | number>[] | null;
}) {
  const keys = Array.from(new Set(designs.flatMap((d) => Object.keys(d))));
  const objs = predictions?.length ? Object.keys(predictions[0]).filter((k) => Array.isArray(predictions[0][k])) : [];
  const pf = predictions?.some((p) => typeof p.feasible_p === "number");
  return (
    <div className="table-wrap" style={{ maxHeight: 260, overflowY: "auto", marginTop: 8 }}>
      <table className="data">
        <thead><tr><th>Design</th>{keys.map((k) => <th key={k} className="num">{k}</th>)}
          {objs.map((o) => <th key={o} className="num" title="model prediction: mean ± standard deviation">{o} (predicted)</th>)}
          {pf && <th className="num" title="predicted probability that the design meets the study's constraints">P(meets constraints)</th>}</tr></thead>
        <tbody>
          {designs.map((d, i) => (
            <tr key={i}>
              <td>D{String(i + 1).padStart(2, "0")}</td>
              {keys.map((k) => <td key={k} className="num">{typeof d[k] === "number" ? fmt(d[k]) : JSON.stringify(d[k] ?? "–")}</td>)}
              {objs.map((o) => {
                const p = predictions?.[i]?.[o] as [number, number] | undefined;
                return <td key={o} className="num">{p ? `${fmt(p[0])} ± ${fmt(p[1])}` : "–"}</td>;
              })}
              {pf && <td className="num">{typeof predictions?.[i]?.feasible_p === "number"
                ? `${Math.round((predictions[i].feasible_p as number) * 100)} %` : "–"}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
