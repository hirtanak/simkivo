"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { fmt } from "@/lib/format";

export interface ScatterPoint {
  id: string;
  label: string;   // full name for the tooltip
  short?: string;  // direct label drawn next to the point (only when given)
  x: number;
  y: number;
  group: string;
  href?: string;
}

export interface ScatterGroup { name: string; color: string; r?: number }

interface Props {
  title: string;
  xLabel: string;
  yLabel: string;
  points: ScatterPoint[];
  groups: ScatterGroup[];  // legend order = draw order (later on top)
  height?: number;
  frontier?: string[];     // ids joined by a line (e.g. the Pareto front), in x order
  compact?: boolean;       // small multiples: no legend, smaller margins
}

function ticks(lo: number, hi: number, n = 5): number[] {
  if (!isFinite(lo) || !isFinite(hi)) return [];
  if (lo === hi) { lo -= Math.abs(lo) * 0.1 || 1; hi += Math.abs(hi) * 0.1 || 1; }
  const raw = (hi - lo) / n;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? 10 * mag;
  const out = [];
  for (let v = Math.floor(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(+v.toPrecision(12));
  if (out[out.length - 1] < hi) out.push(+(out[out.length - 1] + step).toPrecision(12));
  return out;
}

export default function ScatterChart({ title, xLabel, yLabel, points, groups, height = 300, frontier, compact }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const router = useRouter();
  const [width, setWidth] = useState(560);
  const [hover, setHover] = useState<ScatterPoint | null>(null);
  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(220, e.contentRect.width)));
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  const M = compact ? { top: 8, right: 12, bottom: 34, left: 62 } : { top: 10, right: 20, bottom: 40, left: 64 };
  const { xt, yt, sx, sy } = useMemo(() => {
    const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
    const pad = (a: number, b: number) => (b - a) * 0.08 || Math.abs(a) * 0.05 || 1;
    const xlo = Math.min(...xs), xhi = Math.max(...xs), ylo = Math.min(...ys), yhi = Math.max(...ys);
    const xt = ticks(xlo - pad(xlo, xhi), xhi + pad(xlo, xhi), compact ? 4 : 5);
    const yt = ticks(ylo - pad(ylo, yhi), yhi + pad(ylo, yhi), compact ? 4 : 5);
    const iw = width - M.left - M.right, ih = height - M.top - M.bottom;
    const [x0, x1] = [xt[0], xt[xt.length - 1]], [y0, y1] = [yt[0], yt[yt.length - 1]];
    return {
      xt, yt,
      sx: (v: number) => M.left + ((v - x0) / (x1 - x0 || 1)) * iw,
      sy: (v: number) => M.top + ih - ((v - y0) / (y1 - y0 || 1)) * ih,
    };
  }, [points, width, height, compact, M.left, M.right, M.top, M.bottom]);

  if (points.length === 0) {
    // keep the ref'd wrapper mounted so the width observer is attached when points arrive
    return <div className="chart" ref={wrap}><h2>{title}</h2><p className="muted">No completed runs yet.</p></div>;
  }
  const color = Object.fromEntries(groups.map((g) => [g.name, g.color]));
  const radius = Object.fromEntries(groups.map((g) => [g.name, g.r ?? 5]));
  const order = groups.map((g) => g.name);
  const sorted = [...points].sort((a, b) => order.indexOf(a.group) - order.indexOf(b.group));
  const byId = new Map(points.map((p) => [p.id, p]));
  const front = (frontier ?? []).map((id) => byId.get(id)).filter(Boolean) as ScatterPoint[];
  const present = groups.filter((g) => points.some((p) => p.group === g.name));
  const labelDy = new Map<string, number>();
  const placed: { x: number; y: number }[] = [];
  for (const p of [...points].filter((q) => q.short).sort((a, b) => sy(a.y) - sy(b.y))) {
    let y = sy(p.y);
    while (placed.some((o) => Math.abs(o.x - sx(p.x)) < 44 && Math.abs(o.y - y) < 12)) y += 12;
    placed.push({ x: sx(p.x), y });
    labelDy.set(p.id, y - sy(p.y));
  }

  return (
    <div className="chart" ref={wrap}>
      <h2 style={{ margin: compact ? "0 0 4px" : undefined, fontSize: compact ? 13 : undefined }}>{title}</h2>
      {!compact && present.length >= 2 && (
        <div className="legend" role="list">
          {present.map((g) => (
            <span key={g.name} className="key" role="listitem">
              <span style={{ width: 10, height: 10, borderRadius: 5, background: g.color, display: "inline-block" }} />
              {g.name}
            </span>
          ))}
        </div>
      )}
      <svg width={width} height={height} role="img" aria-label={`${title}: ${yLabel} vs ${xLabel}`}>
        {yt.map((t) => (
          <g key={`y${t}`}>
            <line x1={M.left} x2={width - M.right} y1={sy(t)} y2={sy(t)} stroke="var(--grid)" />
            <text x={M.left - 8} y={sy(t)} dy="0.32em" textAnchor="end" fontSize={11} fill="var(--text-muted)" className="num">{fmt(t)}</text>
          </g>
        ))}
        <line x1={M.left} x2={width - M.right} y1={height - M.bottom} y2={height - M.bottom} stroke="var(--axis)" />
        {xt.map((t) => (
          <text key={`x${t}`} x={sx(t)} y={height - M.bottom + 15} textAnchor="middle" fontSize={11}
                fill="var(--text-muted)" className="num">{fmt(t)}</text>
        ))}
        <text x={(M.left + width - M.right) / 2} y={height - 4} textAnchor="middle" fontSize={12} fill="var(--text-secondary)">{xLabel}</text>
        <text transform={`translate(12 ${(M.top + height - M.bottom) / 2}) rotate(-90)`} textAnchor="middle"
              fontSize={12} fill="var(--text-secondary)">{yLabel}</text>

        {front.length > 1 && (
          <polyline points={front.map((p) => `${sx(p.x)},${sy(p.y)}`).join(" ")} fill="none"
                    stroke={color[front[0].group]} strokeWidth={1.5} strokeDasharray="4 3" />
        )}
        {sorted.map((p) => (
          <g key={p.id} style={{ cursor: p.href ? "pointer" : "default" }}
             onPointerEnter={() => setHover(p)} onPointerLeave={() => setHover(null)}
             onClick={() => p.href && router.push(p.href)}>
            <circle cx={sx(p.x)} cy={sy(p.y)} r={12} fill="transparent" />
            <circle cx={sx(p.x)} cy={sy(p.y)} r={hover?.id === p.id ? radius[p.group] + 2 : radius[p.group]} fill={color[p.group]}
                    stroke="var(--surface-1)" strokeWidth={2} />
            {p.short && (
              <text x={sx(p.x) + 9} y={sy(p.y) + (labelDy.get(p.id) ?? 0)} dy="0.32em" fontSize={11}
                    fill="var(--text-secondary)">{p.short}</text>
            )}
          </g>
        ))}
      </svg>
      {hover && (
        <div className="tooltip" style={{ left: Math.min(sx(hover.x) + 14, width - 220), top: Math.max(sy(hover.y) - 10, 0) }}>
          <div className="row" style={{ gap: 6 }}>
            <span style={{ width: 8, height: 8, borderRadius: 4, background: color[hover.group], display: "inline-block" }} />
            <strong>{hover.label}</strong>
          </div>
          <div className="num secondary">{xLabel}: {fmt(hover.x)}</div>
          <div className="num secondary">{yLabel}: {fmt(hover.y)}</div>
          <div className="muted" style={{ fontSize: 11 }}>{hover.group}{hover.href ? " · click to open" : ""}</div>
        </div>
      )}
    </div>
  );
}
