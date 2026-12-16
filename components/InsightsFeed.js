'use client';

import { useState } from 'react';
import { formatDate } from '@/lib/format';

const FILTERS = [
  { id: 'all', label: 'All' },
  { id: 'crypto', label: 'Crypto' },
  { id: 'stocks', label: 'Stocks' },
];

const STANCE = {
  bullish: 'Leaning up',
  bearish: 'Leaning down',
  watch: 'Watching',
  neutral: 'Note',
};

export default function InsightsFeed({ items = [] }) {
  if (items.length === 0) {
    return (
      <div className="empty" data-reveal>
        <div className="empty-ring empty-ring-blue" aria-hidden="true" />
        <h3>No notes yet</h3>
        <p className="muted">
          Write down what you see in the market and why. Add a note to <code>data/insights.json</code>, push it to GitHub, and it appears here about a minute later.
        </p>
      </div>
    );
  }

  const [filter, setFilter] = useState('all');
  const sorted = [...items].sort((a, b) => Date.parse(b.date) - Date.parse(a.date));
  const shown = filter === 'all' ? sorted : sorted.filter((i) => (i.tags || []).includes(filter));

  return (
    <div>
      <div className="tabs" role="tablist" aria-label="Filter insights">
        <span
          className="tab-indicator"
          aria-hidden="true"
          style={{ transform: `translateX(${FILTERS.findIndex((f) => f.id === filter) * 100}%)` }}
        />
        {FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            role="tab"
            aria-selected={filter === f.id}
            className={`tab ${filter === f.id ? 'tab-on' : ''}`}
            onClick={() => setFilter(f.id)}
          >
            {f.label}
          </button>
        ))}
      </div>
      {shown.length === 0 && <p className="muted">No insights here yet.</p>}
      <div className="insights">
        {shown.map((i) => (
          <article key={i.id} className={`insight insight-${i.stance || 'neutral'}`}>
            <div className="insight-meta">
              <span className={`stance stance-${i.stance || 'neutral'}`}>{STANCE[i.stance] || STANCE.neutral}</span>
              <span className="muted small">{formatDate(i.date)}</span>
              {i.sample && <span className="tag tag-sample">Sample</span>}
            </div>
            <h3>{i.title}</h3>
            <p>{i.body}</p>
            {(i.symbols?.length > 0 || i.author) && (
              <div className="insight-foot">
                {(i.symbols || []).map((s) => (
                  <span key={s} className="tag">{s}</span>
                ))}
                {i.author && <span className="muted small">by {i.author}</span>}
              </div>
            )}
          </article>
        ))}
      </div>
    </div>
  );
}
