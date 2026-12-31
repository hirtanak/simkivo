const LABELS: Record<string, string> = {
  absorbed_energy_J: "Absorbed energy",
  max_crush_mm: "Max crush incl. gap",
  crush_stroke_mm: "Crush from contact",
  contact_time_ms: "First contact (output after it)",
  stop_time_ms: "Impactor stops (interpolated)",
  peak_force_raw_kN: "Peak force, unfiltered",
  energy_error_pct: "Energy error in the solver log (largest)",
  energy_balance_error_pct: "Energy balance error incl. contact (largest)",
  hourglass_energy_ratio: "Hourglass (largest) / internal energy",
  contact_energy_ratio: "Contact / internal energy, at the end",
  contact_energy_max_ratio: "Contact (largest) / internal energy",
  added_mass_pct: "Added mass / tube mass",
  base_force_work_ratio: "Work of the charted force curve / energy lost by the impactor",
  crush_stroke_tol_mm: "Crush from contact: too long by up to",
  crush_complete: "Crush recorded to its end",
  history_complete: "Time history complete (1 = yes)",
  history_max_gap_ms: "Time history: largest interval",
  history_dropped_rows: "Time history: rows left out",
  peak_force_kN: "Peak force",
  mean_force_kN: "Mean force",
  crush_force_efficiency: "Crush force efficiency",
  initial_kinetic_energy_J: "Impact energy",
  energy_absorption_ratio: "Absorbed / impact energy",
  residual_energy_ratio: "Impactor energy left / impact energy",
  final_impactor_velocity_ms: "Rebound velocity",
  cycles: "Cycles",
  Cd: "Drag coefficient Cd",
  Cl: "Lift coefficient Cl",
  cells: "Mesh cells",
  iterations: "Iterations",
  Cd_screen: "Screen Cd",
  Cd_helmet: "Helmet Cd",
  Cd_rider: "Rider Cd",
  Cd_mean: "Mean Cd",
  Cd_rms: "Cd fluctuation (RMS)",
  Cl_mean: "Mean Cl",
  strouhal: "Strouhal number (lift, wheelbase)",
  dominant_cl_hz: "Dominant lift frequency",
  sim_time_s: "Simulated time",
  peak_down_N_total: "Peak water load (bike + rider)",
  peak_down_N_rider: "Peak water load (rider)",
  impulse_Ns_total: "Water impulse (bike + rider)",
  peak_time_s_total: "Time of peak load",
  final_cells: "Final cells (adaptive)",
};

export function kpiLabel(key: string): string {
  return LABELS[key] ?? key.replace(/_/g, " ");
}

export function fmt(v: unknown, digits = 3): string {
  if (v === null || v === undefined || v === "") return "–";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v !== "number") return String(v);
  if (Number.isInteger(v) && Math.abs(v) >= 1000) return v.toLocaleString("en-US");
  const a = Math.abs(v);
  if (a !== 0 && (a < 0.001 || a >= 1e6)) return v.toExponential(2);
  return Number(v.toPrecision(digits + (a >= 100 ? 1 : 0))).toLocaleString("en-US", {
    maximumFractionDigits: 4,
  });
}

export function ago(iso: string | null): string {
  if (!iso) return "–";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

export function duration(from: string, to: string | null): string {
  const s = ((to ? new Date(to) : new Date()).getTime() - new Date(from).getTime()) / 1000;
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}

/** Fixed categorical order; entity -> slot is assigned by the caller and never re-ranked. */
export const SERIES = Array.from({ length: 8 }, (_, i) => `var(--series-${i + 1})`);
