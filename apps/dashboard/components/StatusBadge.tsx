import type { RunState } from "@/lib/api";

// Status colors are reserved for state and always paired with an icon + label.
const MAP: Record<RunState, { label: string; color: string; icon: "spin" | "check" | "x" | "dash" | "clock" }> = {
  building: { label: "Building case", color: "var(--status-neutral)", icon: "spin" },
  submitting: { label: "Submitting", color: "var(--status-neutral)", icon: "spin" },
  PENDING: { label: "Queued", color: "var(--status-neutral)", icon: "clock" },
  CONFIGURING: { label: "Starting nodes", color: "var(--status-warning)", icon: "clock" },
  RUNNING: { label: "Running", color: "var(--accent)", icon: "spin" },
  fetching: { label: "Fetching results", color: "var(--accent)", icon: "spin" },
  COMPLETED: { label: "Completed", color: "var(--status-good)", icon: "check" },
  FAILED: { label: "Failed", color: "var(--status-critical)", icon: "x" },
  ERROR: { label: "Error", color: "var(--status-critical)", icon: "x" },
  CANCELLED: { label: "Cancelled", color: "var(--status-neutral)", icon: "dash" },
};

export default function StatusBadge({ state }: { state: RunState }) {
  const m = MAP[state] ?? { label: state, color: "var(--status-neutral)", icon: "dash" as const };
  return (
    <span className="status">
      <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
        <circle cx="7" cy="7" r="6" fill="none" stroke={m.color} strokeWidth="2"
                strokeDasharray={m.icon === "spin" ? "26 12" : undefined}>
          {m.icon === "spin" && (
            <animateTransform attributeName="transform" type="rotate" from="0 7 7" to="360 7 7"
                              dur="1.2s" repeatCount="indefinite" />
          )}
        </circle>
        {m.icon === "check" && <path d="M4 7.2l2 2 4-4.4" fill="none" stroke={m.color} strokeWidth="2" strokeLinecap="round" />}
        {m.icon === "x" && <path d="M4.8 4.8l4.4 4.4M9.2 4.8l-4.4 4.4" stroke={m.color} strokeWidth="2" strokeLinecap="round" />}
        {m.icon === "dash" && <path d="M4.5 7h5" stroke={m.color} strokeWidth="2" strokeLinecap="round" />}
        {m.icon === "clock" && <path d="M7 4v3.2l2 1.3" fill="none" stroke={m.color} strokeWidth="1.6" strokeLinecap="round" />}
      </svg>
      {m.label}
    </span>
  );
}
