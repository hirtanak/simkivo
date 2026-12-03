"use client";

import { toLogin } from "./api";

// One EventSource per tab, shared by every hook (browsers allow ~6 connections per host).
type Listener = (ev: { type: string; [k: string]: unknown }) => void;

const listeners = new Set<Listener>();
let source: EventSource | null = null;

export function subscribe(fn: Listener): () => void {
  listeners.add(fn);
  if (!source) {
    source = new EventSource("/api/events");
    source.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      listeners.forEach((l) => l(ev));
    };
    // EventSource hides the status code: ask the API whether the session expired
    source.onerror = () => {
      fetch("/api/auth/me").then((r) => { if (r.status === 401) toLogin(); }).catch(() => {});
    };
  }
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0 && source) {
      source.close();
      source = null;
    }
  };
}
