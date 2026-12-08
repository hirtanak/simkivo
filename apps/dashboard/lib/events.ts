"use client";

import { toLogin } from "./api";

// One EventSource per tab, shared by every hook (browsers allow ~6 connections per host).
type Listener = (ev: { type: string; [k: string]: unknown }) => void;

const listeners = new Set<Listener>();
let source: EventSource | null = null;
let open = false;
let lostOnce = false;

/** True while the event stream is connected: lists then need no polling. */
export function connected(): boolean {
  return open;
}

export function subscribe(fn: Listener): () => void {
  listeners.add(fn);
  if (!source) {
    source = new EventSource("/api/events");
    source.onopen = () => {
      open = true;
      // events sent while the stream was down are lost: lists reload once
      if (lostOnce) listeners.forEach((l) => l({ type: "_reconnected" }));
    };
    source.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      listeners.forEach((l) => l(ev));
    };
    // EventSource hides the status code: ask the API whether the session expired
    source.onerror = () => {
      open = false;
      lostOnce = true;
      fetch("/api/auth/me").then((r) => { if (r.status === 401) toLogin(); }).catch(() => {});
    };
  }
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0 && source) {
      source.close();
      source = null;
      open = false;
      lostOnce = false;
    }
  };
}

/** Calls `fn` every `ms` while the tab is visible (and, with whenDisconnected, only while the
 * event stream is down); also once when the tab becomes visible again. Returns a stop function. */
export function pollWhileVisible(fn: () => void, ms: number, whenDisconnected = false): () => void {
  const due = () => document.visibilityState === "visible" && (!whenDisconnected || !connected());
  const t = setInterval(() => { if (due()) fn(); }, ms);
  const onVisible = () => { if (due()) fn(); };
  document.addEventListener("visibilitychange", onVisible);
  return () => { clearInterval(t); document.removeEventListener("visibilitychange", onVisible); };
}
