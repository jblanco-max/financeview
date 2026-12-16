'use client';

import { useEffect, useState } from 'react';
import Term from './Term';

function prefersReducedMotion() {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

// Counts a number up from 0 once, on first load.
function CountUp({ to, decimals = 0, delay = 0, duration = 1400 }) {
  const [v, setV] = useState(to);
  useEffect(() => {
    if (!Number.isFinite(to) || prefersReducedMotion()) {
      setV(to);
      return;
    }
    let raf;
    let start;
    setV(0);
    const step = (ts) => {
      if (start === undefined) start = ts + delay;
      const t = Math.min(Math.max((ts - start) / duration, 0), 1);
      const eased = 1 - Math.pow(1 - t, 3);
      setV(to * eased);
      if (t < 1) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [to, delay, duration]);
  return <>{Number.isFinite(v) ? v.toFixed(decimals) : '—'}</>;
}

// A score ring: value is 0..1, tone picks the color.
export default function RingStat({ value, number, decimals = 0, suffix = '', tone = 'strain', label, term, caption, size = 'md', delay = 0 }) {
  const R = 52;
  const C = 2 * Math.PI * R;
  const fill = Number.isFinite(value) ? Math.min(Math.max(value, 0), 1) : 0;
  const offset = C * (1 - fill);
  const empty = !Number.isFinite(number);

  return (
    <figure className={`ring ring-${size} ring-${tone}`}>
      <div className="ring-dial">
        <svg viewBox="0 0 120 120" aria-hidden="true">
          <circle cx="60" cy="60" r={R} className="ring-track" />
          <circle
            cx="60"
            cy="60"
            r={R}
            className="ring-fill"
            strokeDasharray={C}
            strokeDashoffset={offset}
            style={{ '--c': C, animationDelay: `${delay}ms` }}
          />
        </svg>
        <div className="ring-center">
          <span className="ring-number">
            {empty ? '—' : <CountUp to={number} decimals={decimals} delay={delay} />}
            {!empty && <span className="ring-suffix">{suffix}</span>}
          </span>
        </div>
      </div>
      <figcaption>
        <span className="ring-label">{term ? <Term id={term}>{label}</Term> : label}</span>
        <span className="ring-caption">{caption}</span>
      </figcaption>
    </figure>
  );
}
