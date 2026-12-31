// Ranking and Pareto fronts over run KPIs, honouring each KPI's direction.
// Same definitions as the API's simkivo_api/analysis.py.
import type { Better, Constraint, LeftOut, Product, Run } from "@/lib/api";

type Kpis = Record<string, unknown>;

export const num = (v: unknown): number | null => (typeof v === "number" && isFinite(v) ? v : null);

export const isObjective = (b: Better | undefined): b is "lower" | "higher" => b === "lower" || b === "higher";

/** KPI keys that can be optimised (not diagnostics), product order. */
export function objectiveKeys(product: Product | undefined): string[] {
  return product?.kpi_columns.filter((c) => isObjective(c.better)).map((c) => c.key) ?? [];
}

export function betterOf(product: Product | undefined): Record<string, Better> {
  return Object.fromEntries(product?.kpi_columns.map((c) => [c.key, c.better]) ?? []);
}

/** The KPI as a quantity to minimise. */
const cost = (k: Kpis, key: string, better: Better) => (better === "higher" ? -1 : 1) * (k[key] as number);

/** Items that have `key`, best first. */
export function rank<T extends { kpis: Kpis }>(items: T[], key: string, better: Better): T[] {
  return items.filter((r) => num(r.kpis[key]) !== null).sort((a, b) => cost(a.kpis, key, better) - cost(b.kpis, key, better));
}

/** Non-dominated items (none other is at least as good on every objective and strictly better on
 *  one), sorted by the first objective. */
export function pareto<T extends { kpis: Kpis }>(items: T[], objectives: [string, Better][]): T[] {
  const pts = items.filter((r) => objectives.every(([k]) => num(r.kpis[k]) !== null));
  const v = (r: T) => objectives.map(([k, b]) => cost(r.kpis, k, b));
  return pts.filter((r) => !pts.some((o) => o !== r
      && v(o).every((x, i) => x <= v(r)[i]) && v(o).some((x, i) => x < v(r)[i])))
    .sort((a, b) => v(a)[0] - v(b)[0]);
}

export interface Violation extends Constraint { actual: number; by: number }

/** The constraints a run breaks ([] = feasible), or null when a constrained KPI is missing. */
export function violations(k: Kpis, constraints: Constraint[]): Violation[] | null {
  const out: Violation[] = [];
  for (const c of constraints) {
    const v = num(k[c.kpi]);
    if (v === null) return null;
    const by = c.op === "<=" ? v - c.value : c.value - v;
    if (by > 0) out.push({ ...c, actual: v, by });
  }
  return out;
}

/** A completed run whose KPIs can be ranked (the product's valid_when), as in the API's studies.py. */
export const comparable = (r: { state: string; kpis: Kpis }, product: Product) =>
  r.state === "COMPLETED" && feasible(r.kpis, product.valid_when);

/** Every constraint holds (a missing constrained KPI counts as not feasible). */
export const feasible = (k: Kpis, constraints: Constraint[]) => violations(k, constraints)?.length === 0;

type Judged = Pick<Run, "kpis" | "uncertain">;

/** Whether designs may be ordered by these KPIs of a run. */
export const reliable = (r: Judged, keys: string[]) => !keys.some((k) => r.uncertain?.[k]);

/** The constraints moved by what another mesh can change (side 1: met for certain; -1: not broken for certain). */
const withMargin = (cons: Constraint[], spread: Record<string, number>, side: 1 | -1): Constraint[] =>
  cons.map((c) => ({ ...c, value: c.value - side * (c.op === "<=" ? 1 : -1) * (spread[c.kpi] ?? 0) * Math.abs(c.value) }));

/** "undecided": no limit is broken for certain, but a value is uncertain or too near its limit. */
export function decide(r: Judged, cons: Constraint[], product: Product): "feasible" | "infeasible" | "undecided" {
  const spread = product.spread ?? {};
  if (violations(r.kpis, cons) === null
      || !feasible(r.kpis, withMargin(cons.filter((c) => reliable(r, [c.kpi])), spread, -1))) return "infeasible";
  return reliable(r, cons.map((c) => c.kpi)) && feasible(r.kpis, withMargin(cons, spread, 1)) ? "feasible" : "undecided";
}

/** Why a run is not ranked by `keys` under the constraints, or where it must not be relied on. */
export function undecidedBy(r: Judged, keys: string[], cons: Constraint[], product: Product): string[] {
  const out = [...new Set([...keys, ...cons.map((c) => c.kpi)])].flatMap((k) => r.uncertain?.[k] ?? []);
  for (const c of cons) {
    if (reliable(r, [c.kpi]) && decide(r, [c], product) === "undecided") {
      out.push(`${c.kpi} ${Number(r.kpis[c.kpi]).toPrecision(4)} is within ${Math.round((product.spread?.[c.kpi] ?? 0) * 100)}% of the limit ${c.value}, which is what the mesh can change: not decided`);
    }
  }
  return out;
}

export const constraintText = (c: Constraint) => `${c.kpi} ${c.op === "<=" ? "≤" : "≥"} ${c.value}`;

/** % change against a baseline value, or null. */
export function changePct(v: unknown, base: unknown): number | null {
  const a = num(v), b = num(base);
  return a !== null && b ? ((a - b) / Math.abs(b)) * 100 : null;
}

/** true = better, false = worse, null = no direction (diagnostic) or no change */
export function isImprovement(pct: number, better: Better): boolean | null {
  if (!isObjective(better) || Math.abs(pct) < 0.05) return null;
  return better === "higher" ? pct > 0 : pct < 0;
}

export const leftOutText = (l: LeftOut): string =>
  `${l.runs} more ${l.runs === 1 ? "run differs" : "runs differ"} in ${l.differ_in.join(", ")}, which the model does not know: not learnt from.`;
