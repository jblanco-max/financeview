'use client';

import { useId, useMemo, useRef, useState } from 'react';

const W = 720;
const H = 260;
const PAD = { top: 16, right: 16, bottom: 28, left: 64 };

function niceTicks(min, max, count = 4) {
  if (min === max) return [min];
  const step = (max - min) / count;
  return Array.from({ length: count + 1 }, (_, i) => min + step * i);
}

function fmtAxis(v, money) {
  const abs = Math.abs(v);
  const digits = abs >= 1000 ? 0 : abs >= 10 ? 1 : 2;
  const s = v.toLocaleString('en-US', { maximumFractionDigits: digits, minimumFractionDigits: digits });
  return money ? `$${s}` : s;
}

export function fmtTime(t, withTime) {
  const d = new Date(t);
  return withTime
    ? d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

// A line chart with a hover readout. points: [{ t: ms, p: number }]
export default function LineChart({ points = [], tone = 'flat', label = 'Price', money = true, baseline = null, onScrub = null }) {
  const svgRef = useRef(null);
  const [hover, setHover] = useState(null);
  const gid = `g${useId().replace(/:/g, '')}`;

  const geo = useMemo(() => {
    if (points.length < 2) return null;
    const xs = points.map((p) => p.t);
    const ys = points.map((p) => p.p);
    if (baseline !== null) ys.push(baseline);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    let minY = Math.min(...ys);
    let maxY = Math.max(...ys);
    const padY = (maxY - minY) * 0.08 || maxY * 0.01 || 1;
    minY -= padY;
    maxY += padY;
    const iw = W - PAD.left - PAD.right;
    const ih = H - PAD.top - PAD.bottom;
    const sx = (x) => PAD.left + ((x - minX) / (maxX - minX || 1)) * iw;
    const sy = (y) => PAD.top + ih - ((y - minY) / (maxY - minY || 1)) * ih;
    const d = points.map((p, i) => `${i ? 'L' : 'M'}${sx(p.t).toFixed(1)},${sy(p.p).toFixed(1)}`).join(' ');
    const area = `${d} L${sx(maxX).toFixed(1)},${PAD.top + ih} L${sx(minX).toFixed(1)},${PAD.top + ih} Z`;
    const spanHours = (maxX - minX) / 3600000;
    return { sx, sy, d, area, minX, maxX, minY, maxY, ih, withTime: spanHours <= 24 * 10 };
  }, [points, baseline]);

  if (!geo) return <div className="chart-empty">No chart data yet.</div>;

  function onMove(e) {
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const x = ((e.clientX - rect.left) / rect.width) * W;
    let best = 0;
    let bestDist = Infinity;
    points.forEach((p, i) => {
      const dist = Math.abs(geo.sx(p.t) - x);
      if (dist < bestDist) {
        bestDist = dist;
        best = i;
      }
    });
    setHover(best);
    onScrub?.(points[best]);
  }

  function onLeave() {
    setHover(null);
    onScrub?.(null);
  }

  const yTicks = niceTicks(geo.minY, geo.maxY);
  const xTicks = niceTicks(geo.minX, geo.maxX, 3);
  const hp = hover !== null ? points[hover] : null;

  return (
    <div className="chart">
      {!onScrub && (
      <div className="chart-readout" aria-live="polite">
        {hp ? (
          <>
            <strong>{money ? '$' : ''}{hp.p.toLocaleString('en-US', { maximumFractionDigits: hp.p < 1 ? 4 : 2 })}</strong>
            <span>{fmtTime(hp.t, geo.withTime)}</span>
          </>
        ) : (
          <span className="muted">Move over the chart to see {label.toLowerCase()} at each point.</span>
        )}
      </div>
      )}
      <svg
        ref={svgRef}
        className={`linechart chart-${tone}`}
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`${label} chart`}
        onMouseMove={onMove}
        onTouchStart={(e) => e.touches[0] && onMove(e.touches[0])}
        onTouchMove={(e) => e.touches[0] && onMove(e.touches[0])}
        onTouchEnd={onLeave}
        onMouseLeave={onLeave}
      >
        {yTicks.map((v) => (
          <g key={`y${v}`}>
            <line x1={PAD.left} x2={W - PAD.right} y1={geo.sy(v)} y2={geo.sy(v)} className="grid" />
            <text x={PAD.left - 8} y={geo.sy(v) + 4} className="axis" textAnchor="end">{fmtAxis(v, money)}</text>
          </g>
        ))}
        {xTicks.map((v, i) => (
          <text key={`x${v}`} x={geo.sx(v)} y={H - 8} className="axis" textAnchor={i === 0 ? 'start' : i === xTicks.length - 1 ? 'end' : 'middle'}>
            {fmtTime(v, false)}
          </text>
        ))}
        {baseline !== null && (
          <line x1={PAD.left} x2={W - PAD.right} y1={geo.sy(baseline)} y2={geo.sy(baseline)} className="baseline" />
        )}
        <defs>
          <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="currentColor" stopOpacity="0.32" />
            <stop offset="1" stopColor="currentColor" stopOpacity="0" />
          </linearGradient>
        </defs>
        <path key={`a${geo.d.length}${points[0].t}`} d={geo.area} className="chart-area" fill={`url(#${gid})`} />
        <path key={`l${geo.d.length}${points[0].t}`} d={geo.d} className="chart-line" pathLength="1" />
        {hp && (
          <g>
            <rect x={geo.sx(hp.t)} y={0} width={W - geo.sx(hp.t)} height={H - PAD.bottom + 4} className="scrub-dim" />
            <line x1={geo.sx(hp.t)} x2={geo.sx(hp.t)} y1={PAD.top} y2={PAD.top + geo.ih} className="crosshair" />
            <circle cx={geo.sx(hp.t)} cy={geo.sy(hp.p)} r="5" className="dot" />
          </g>
        )}
      </svg>
    </div>
  );
}
