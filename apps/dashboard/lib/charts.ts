import type { Series } from "@/components/LineChart";

export type SeriesData = Record<string, number[]>;

export interface ChartSpec {
  title: string;
  xLabel: string;
  yLabel: string;
  yZero: boolean;
  directLabels?: boolean;
  series: Series[];
}

interface Entry { id: string; name: string; color: string; data: SeriesData | null }

/** Charts per product. One measure per chart (never a second y-axis). */
export function chartsFor(product: string, entries: Entry[], single = false): ChartSpec[] {
  const ok = entries.filter((e) => e.data && Object.keys(e.data).length > 0);
  const mk = (xKey: string, yKey: string, e: Entry, name = e.name, color = e.color): Series => ({
    id: `${e.id}-${yKey}`, name, color, x: e.data![xKey] ?? [], y: e.data![yKey] ?? [],
  });

  if (product === "crashbox") {
    const energy: Series[] = single && ok[0]
      ? [mk("time_ms", "internal_energy_J", ok[0], "Absorbed by tube", "var(--series-1)"),
         mk("time_ms", "impactor_energy_J", ok[0], "Impactor kinetic", "var(--series-2)")]
      : ok.map((e) => mk("time_ms", "internal_energy_J", e));
    return [
      { title: "Crush force vs displacement", xLabel: "Impactor displacement (mm)", yLabel: "Force (kN)",
        yZero: true, directLabels: false, series: ok.map((e) => mk("displacement_mm", "force_kN", e)) },
      { title: single ? "Energy balance" : "Absorbed energy", xLabel: "Time (ms)", yLabel: "Energy (J)",
        yZero: true, series: energy },
    ];
  }
  if (product === "motorbike_splash") {
    // both series are forces in N: one axis; downward load is positive
    const series: Series[] = single && ok[0]
      ? [mk("time_s", "Fz_total", ok[0], "Bike + rider", "var(--series-1)"),
         mk("time_s", "Fz_rider", ok[0], "Rider", "var(--series-2)")]
      : ok.map((e) => mk("time_s", "Fz_total", e));
    return [
      { title: "Downward load from the water", xLabel: "Time (s)", yLabel: "Force (N)", yZero: true,
        directLabels: false, series },
    ];
  }
  if (product === "motorbike_les") {
    return [
      { title: "Drag coefficient history", xLabel: "Time (s)", yLabel: "Cd", yZero: false,
        directLabels: false, series: ok.map((e) => mk("time_s", "Cd", e)) },
      { title: "Lift coefficient history", xLabel: "Time (s)", yLabel: "Cl", yZero: false,
        directLabels: false, series: ok.map((e) => mk("time_s", "Cl", e)) },
    ];
  }
  if (product === "ahmed" || product === "motorbike_screen") {
    // the first iterations of a steady run overshoot and would flatten the converged part
    const skip = (e: Entry): Entry => {
      const it = e.data?.iteration ?? [];
      const keep = it.map((x, i) => (x >= 20 ? i : -1)).filter((i) => i >= 0);
      return { ...e, data: e.data && Object.fromEntries(Object.entries(e.data).map(([k, v]) => [k, keep.map((i) => v[i])])) };
    };
    ok.splice(0, ok.length, ...ok.map(skip));
    return [
      { title: "Drag coefficient convergence", xLabel: "Iteration", yLabel: "Cd", yZero: false,
        series: ok.map((e) => mk("iteration", "Cd", e)) },
      { title: "Lift coefficient convergence", xLabel: "Iteration", yLabel: "Cl", yZero: false,
        series: ok.map((e) => mk("iteration", "Cl", e)) },
    ];
  }
  return [];
}
