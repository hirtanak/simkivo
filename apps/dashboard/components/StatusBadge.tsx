import { StatusIcon, type Icon } from "@/components/Status";
import type { RunState } from "@/lib/api";

// Status colors are reserved for state and always paired with an icon + label.
const MAP: Record<RunState, { label: string; color: string; icon: Icon }> = {
  building: { label: "Building case", color: "var(--status-neutral)", icon: "spin" },
  submitting: { label: "Submitting", color: "var(--status-neutral)", icon: "spin" },
  // waits in Simkivo for the cluster's core limit (max_simkivo_cores); PENDING waits on the cluster
  QUEUED: { label: "Waiting in Simkivo", color: "var(--status-neutral)", icon: "clock" },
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
      <StatusIcon color={m.color} icon={m.icon} />
      {m.label}
    </span>
  );
}
