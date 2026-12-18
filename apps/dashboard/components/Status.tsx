import type { ReactNode } from "react";

/** good = works; critical = failed, needs a fix; warning = look at it; busy = under way;
    neutral = not known yet, or stopped on purpose. */
export type Tone = "good" | "critical" | "warning" | "busy" | "neutral";
export type Icon = "spin" | "check" | "x" | "dash" | "clock" | "alert";

export const TONE_COLOR: Record<Tone, string> = {
  good: "var(--status-good)", critical: "var(--status-critical)", warning: "var(--status-warning)",
  busy: "var(--accent)", neutral: "var(--status-neutral)",
};
const TONE_ICON: Record<Tone, Icon> = { good: "check", critical: "x", warning: "alert", busy: "spin", neutral: "dash" };

export function StatusIcon({ color, icon }: { color: string; icon: Icon }) {
  return (
    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
      <circle cx="7" cy="7" r="6" fill="none" stroke={color} strokeWidth="2"
              strokeDasharray={icon === "spin" ? "26 12" : undefined}>
        {icon === "spin" && (
          <animateTransform attributeName="transform" type="rotate" from="0 7 7" to="360 7 7"
                            dur="1.2s" repeatCount="indefinite" />
        )}
      </circle>
      {icon === "check" && <path d="M4 7.2l2 2 4-4.4" fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" />}
      {icon === "x" && <path d="M4.8 4.8l4.4 4.4M9.2 4.8l-4.4 4.4" stroke={color} strokeWidth="2" strokeLinecap="round" />}
      {icon === "dash" && <path d="M4.5 7h5" stroke={color} strokeWidth="2" strokeLinecap="round" />}
      {icon === "clock" && <path d="M7 4v3.2l2 1.3" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" />}
      {icon === "alert" && <path d="M7 3.8v3.6M7 10v.1" stroke={color} strokeWidth="2" strokeLinecap="round" />}
    </svg>
  );
}

/** A state as icon, color and words: the color never stands alone. */
export default function Status({ tone, children, title }: { tone: Tone; children: ReactNode; title?: string }) {
  return <span className="status" data-tone={tone} title={title}><StatusIcon color={TONE_COLOR[tone]} icon={TONE_ICON[tone]} />{children}</span>;
}
