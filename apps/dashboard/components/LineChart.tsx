"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { fmt } from "@/lib/format";

export interface Series {
  id: string;
  name: string;
  color: string; // CSS color / var(--series-n)
  x: number[];
  y: number[];
}

interface Props {
  title: string;
  series: Series[];
  xLabel: string;
  yLabel: string;
  height?: number;
  yZero?: boolean; // include 0 in the y range
  directLabels?: boolean; // off when line ends coincide (e.g. all return to 0)
}

const BASE_M = { top: 8, right: 16, bottom: 38, left: 56 };
const LABEL_GUTTER = 120; // room for direct end labels outside the plot

function niceTicks(lo: number, hi: number, count = 5, extend = false): number[] {
  if (!isFinite(lo) || !isFinite(hi)) return [];
  if (lo === hi) { lo -= 1; hi += 1; }
  const raw = (hi - lo) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? 10 * mag;
  const ticks = [];
  // extend to the enclosing ticks so the data never runs past the last gridline
  const first = (extend ? Math.floor(lo / step + 1e-9) : Math.ceil(lo / step - 1e-9)) * step;
  const last = (extend ? Math.ceil(hi / step - 1e-9) : Math.floor(hi / step + 1e-9)) * step;
  for (let v = first; v <= last + step * 1e-9; v += step) {
    ticks.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  }
  return ticks;
}

function bisect(xs: number[], x: number): number {
  let lo = 0, hi = xs.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (xs[mid] < x) lo = mid; else hi = mid;
  }
  return Math.abs(xs[lo] - x) <= Math.abs(xs[hi] - x) ? lo : hi;
}

export default function LineChart({
  title, series, xLabel, yLabel, height = 260, yZero = true, directLabels = true,
}: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [hoverX, setHoverX] = useState<number | null>(null);
  const [asTable, setAsTable] = useState(false);

  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(240, e.contentRect.width)));
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  const live = series.filter((s) => s.x.length > 0);
  const direct = directLabels && live.length >= 2 && live.length <= 4 && width >= 480;
  const M = direct ? { ...BASE_M, right: LABEL_GUTTER } : BASE_M;
  const { xTicks, yTicks, sx, sy, x0, x1 } = useMemo(() => {
    const xs = live.flatMap((s) => s.x);
    const ys = live.flatMap((s) => s.y);
    let ylo = Math.min(...ys), yhi = Math.max(...ys);
    if (yZero) { ylo = Math.min(0, ylo); yhi = Math.max(0, yhi); }
    const xt = niceTicks(Math.min(...xs), Math.max(...xs));
    const yt = niceTicks(ylo, yhi, 5, true);
    const x0 = Math.min(xt[0] ?? 0, Math.min(...xs)), x1 = Math.max(xt.at(-1) ?? 1, Math.max(...xs));
    const y0 = Math.min(yt[0] ?? 0, ylo), y1 = Math.max(yt.at(-1) ?? 1, yhi);
    const iw = width - M.left - M.right, ih = height - M.top - M.bottom;
    return {
      xTicks: xt, yTicks: yt, x0, x1,
      sx: (v: number) => M.left + ((v - x0) / (x1 - x0 || 1)) * iw,
      sy: (v: number) => M.top + ih - ((v - y0) / (y1 - y0 || 1)) * ih,
    };
  }, [live, width, height, yZero, M]);

  if (live.length === 0) {
    // keep the ref'd wrapper mounted so the width observer is attached when data arrives
    return <div className="chart" ref={wrap}><h2>{title}</h2><p className="muted">No data yet.</p></div>;
  }

  const paths = live.map((s) => ({
    s,
    d: s.x.map((x, i) => `${i ? "L" : "M"}${sx(x).toFixed(1)},${sy(s.y[i]).toFixed(1)}`).join(""),
  }));

  // direct end labels (<= 4 series), nudged apart vertically
  const endLabels = direct
    ? live.map((s) => ({ s, y: sy(s.y.at(-1)!), x: sx(s.x.at(-1)!) })).sort((a, b) => a.y - b.y)
    : [];
  for (let i = 1; i < endLabels.length; i++) {
    endLabels[i].y = Math.max(endLabels[i].y, endLabels[i - 1].y + 13);
  }

  const hover = hoverX === null ? null : live.map((s) => {
    const i = bisect(s.x, hoverX);
    return { s, i, x: s.x[i], y: s.y[i] };
  });

  function onMove(e: React.PointerEvent<SVGRectElement>) {
    const r = (e.currentTarget as SVGRectElement).getBoundingClientRect();
    const px = e.clientX - r.left + M.left;
    const v = x0 + ((px - M.left) / (width - M.left - M.right)) * (x1 - x0);
    setHoverX(Math.min(x1, Math.max(x0, v)));
  }

  const tipLeft = hover ? Math.min(sx(hover[0].x) + 12, width - 170) : 0;

  return (
    <div className="chart" ref={wrap}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{title}</h2>
        <button className="ghost" style={{ fontSize: 12, padding: "2px 8px" }}
                onClick={() => setAsTable((t) => !t)}>{asTable ? "Chart" : "Table"}</button>
      </div>
      {live.length >= 2 && (
        <div className="legend" role="list">
          {live.map((s) => (
            <span key={s.id} className="key" role="listitem">
              <span className="swatch" style={{ background: s.color }} />{s.name}
            </span>
          ))}
        </div>
      )}
      {asTable ? <DataTable series={live} xLabel={xLabel} yLabel={yLabel} /> : (
        <svg width={width} height={height} role="img" aria-label={`${title}: ${yLabel} vs ${xLabel}`}>
          {yTicks.map((t) => (
            <g key={`y${t}`}>
              <line x1={M.left} x2={width - M.right} y1={sy(t)} y2={sy(t)} stroke="var(--grid)" strokeWidth={1} />
              <text x={M.left - 8} y={sy(t)} dy="0.32em" textAnchor="end" fontSize={11}
                    fill="var(--text-muted)" className="num">{fmt(t)}</text>
            </g>
          ))}
          <line x1={M.left} x2={width - M.right} y1={height - M.bottom} y2={height - M.bottom}
                stroke="var(--axis)" />
          {xTicks.map((t) => (
            <text key={`x${t}`} x={sx(t)} y={height - M.bottom + 16} textAnchor="middle" fontSize={11}
                  fill="var(--text-muted)" className="num">{fmt(t)}</text>
          ))}
          <text x={(M.left + width - M.right) / 2} y={height - 4} textAnchor="middle" fontSize={12}
                fill="var(--text-secondary)">{xLabel}</text>
          <text transform={`translate(12 ${(M.top + height - M.bottom) / 2}) rotate(-90)`}
                textAnchor="middle" fontSize={12} fill="var(--text-secondary)">{yLabel}</text>

          {paths.map(({ s, d }) => (
            <path key={s.id} d={d} fill="none" stroke={s.color} strokeWidth={2}
                  strokeLinejoin="round" strokeLinecap="round" />
          ))}
          {endLabels.map(({ s, x, y }) => (
            <g key={`l${s.id}`}>
              <line x1={width - M.right + 6} x2={width - M.right + 16} y1={y} y2={y} stroke={s.color} strokeWidth={2} />
              <text x={width - M.right + 20} y={y} dy="0.32em" fontSize={11} fill="var(--text-secondary)">
                {s.name.length > 16 ? `${s.name.slice(0, 15)}…` : s.name}
              </text>
            </g>
          ))}

          {hover && (
            <g pointerEvents="none">
              <line x1={sx(hover[0].x)} x2={sx(hover[0].x)} y1={M.top} y2={height - M.bottom}
                    stroke="var(--axis)" strokeDasharray="3 3" />
              {hover.map(({ s, x, y }) => (
                <circle key={s.id} cx={sx(x)} cy={sy(y)} r={4} fill={s.color}
                        stroke="var(--surface-1)" strokeWidth={2} />
              ))}
            </g>
          )}
          <rect x={M.left} y={M.top} width={width - M.left - M.right} height={height - M.top - M.bottom}
                fill="transparent" onPointerMove={onMove} onPointerLeave={() => setHoverX(null)} />
        </svg>
      )}
      {hover && !asTable && (
        <div className="tooltip" style={{ left: tipLeft, top: 40 }}>
          <div className="muted num">{xLabel}: {fmt(hover[0].x)}</div>
          {hover.map(({ s, y }) => (
            <div key={s.id} className="row" style={{ gap: 6 }}>
              <span className="swatch" style={{ width: 8, height: 8, borderRadius: 4, background: s.color, display: "inline-block" }} />
              <span className="secondary">{s.name}</span>
              <span className="num" style={{ marginLeft: "auto", paddingLeft: 12 }}>{fmt(y)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function DataTable({ series, xLabel, yLabel }: { series: Series[]; xLabel: string; yLabel: string }) {
  return (
    <div className="table-wrap" style={{ maxHeight: 260, overflowY: "auto" }}>
      <table className="data">
        <thead><tr><th>Series</th><th className="num">{xLabel}</th><th className="num">{yLabel}</th></tr></thead>
        <tbody>
          {series.flatMap((s) => {
            const step = Math.max(1, Math.floor(s.x.length / 25));
            return s.x.filter((_, i) => i % step === 0).map((x, k) => (
              <tr key={`${s.id}-${k}`}><td>{s.name}</td><td className="num">{fmt(x)}</td>
                <td className="num">{fmt(s.y[k * step])}</td></tr>
            ));
          })}
        </tbody>
      </table>
    </div>
  );
}
