"use client";

import { useRef, useState } from "react";

type Box = HTMLInputElement | HTMLTextAreaElement;

/** What Tab completes in an input or textarea inside <TabComplete>, besides its datalist. */
export const suggest = (values: (string | null | undefined)[]) => ({
  "data-complete": JSON.stringify([...new Set(values.filter((v): v is string => !!v?.trim()))]),
});

function candidates(el: Box): string[] {
  const own = JSON.parse(el.dataset.complete ?? "[]") as string[];
  const listed = el instanceof HTMLInputElement ? [...(el.list?.options ?? [])].map((o) => o.value) : [];
  return [...new Set([...listed, ...own])];
}

/** The text that Tab would add at the cursor, as in a shell: the rest of the only candidate that starts with
    what is typed, or what all of them share. A textarea completes the line. */
function completion(el: Box): { rest: string; whole: string } | null {
  if (el.readOnly || el.disabled || el.selectionStart === null || el.selectionStart !== el.selectionEnd) return null;
  const before = el.value.slice(0, el.selectionStart), after = el.value.slice(el.selectionStart);
  if (after && !after.startsWith("\n")) return null;  // in the middle of the text
  const typed = before.slice(before.lastIndexOf("\n") + 1);
  if (!typed) return null;
  const all = candidates(el);
  const fits = all.filter((c) => c.startsWith(typed));
  if (!fits.length || all.includes(typed)) return null;
  let whole = fits[0];
  for (const c of fits) while (!c.startsWith(whole)) whole = whole.slice(0, -1);
  return whole === typed ? null : { rest: whole.slice(typed.length), whole };
}

/** Tab completes what was typed in the text boxes inside; with nothing typed or nothing to add it moves on as usual. */
export default function TabComplete({ children }: { children: React.ReactNode }) {
  const root = useRef<HTMLDivElement>(null);
  const typedIn = useRef<EventTarget | null>(null);  // since it got the focus: Tab through a filled form changes nothing
  const [hint, setHint] = useState<{ text: string; left: number; top: number } | null>(null);
  const box = (t: EventTarget): t is Box => t instanceof HTMLTextAreaElement || t instanceof HTMLInputElement;

  const show = (el: Box) => {
    const c = completion(el);
    if (!c || !root.current) return setHint(null);
    const a = el.getBoundingClientRect(), b = root.current.getBoundingClientRect();
    setHint({ text: c.whole, left: a.left - b.left, top: a.top - b.top });
  };
  return (
    <div ref={root} className="tab-complete"
      onFocus={() => { typedIn.current = null; setHint(null); }}
      onBlur={() => setHint(null)}
      onInput={(e) => { if (box(e.target)) { typedIn.current = e.target; show(e.target); } }}
      onKeyDown={(e) => {
        const el = e.target;
        if (e.key !== "Tab" || e.shiftKey || e.ctrlKey || e.altKey || e.metaKey || e.nativeEvent.isComposing) return;
        if (!box(el) || typedIn.current !== el) return;
        const c = completion(el);
        if (!c) return;
        e.preventDefault();
        const at = el.selectionStart! + c.rest.length;
        const value = el.value.slice(0, el.selectionStart!) + c.rest + el.value.slice(el.selectionStart!);
        // through the native setter, so that the field's own onChange runs as if it had been typed
        Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value")!.set!.call(el, value);
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.setSelectionRange(at, at);
        show(el);
      }}>
      {children}
      {hint && <span className="tab-hint" aria-hidden="true" style={{ left: hint.left, top: hint.top }}><kbd>Tab</kbd> {hint.text}</span>}
    </div>
  );
}
