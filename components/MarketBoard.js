'use client';

import { useState } from 'react';
import Sparkline from './Sparkline';
import LineChart, { fmtTime } from './LineChart';
import { formatPct, formatPrice, formatUsd, tone } from '@/lib/format';

const showPrice = (a) => (a.kind === 'index' ? formatPrice(a.price) : formatUsd(a.price));

function Change({ value, label }) {
  const t = tone(value);
  const arrow = t === 'up' ? '▲' : t === 'down' ? '▼' : '•';
  return (
    <span className={`change ${t}`}>
      <span aria-hidden="true">{arrow}</span> {formatPct(value)}
      <span className="change-label"> {label}</span>
    </span>
  );
}

function Card({ asset, selected, onSelect }) {
  if (!asset.ok) {
    return (
      <div className="card card-error">
        <div className="card-head">
          <span className="ticker">{asset.symbol}</span>
          <span className="name">{asset.name}</span>
        </div>
        <p className="muted small">Price not available right now. It will retry on the next refresh.</p>
      </div>
    );
  }
  const t = tone(asset.changeWeek ?? asset.changeDay);
  return (
    <button
      type="button"
      className={`card card-${t} ${selected ? 'card-selected' : ''}`}
      onClick={() => onSelect(asset.key)}
      aria-pressed={selected}
      aria-label={`${asset.name}, ${showPrice(asset)}. Show chart.`}
    >
      <div className="card-head">
        <span className="ticker">{asset.symbol}</span>
        <span className="name">{asset.name}</span>
      </div>
      <div className="price">{showPrice(asset)}</div>
      <div className="card-foot">
        <div className="changes">
          <Change value={asset.changeDay} label={asset.dayLabel} />
          <Change value={asset.changeWeek} label={asset.weekLabel} />
        </div>
        <Sparkline points={asset.series} tone={t} />
      </div>
    </button>
  );
}

function Group({ title, note, assets, selected, onSelect }) {
  return (
    <section className="group" aria-label={title} data-reveal>
      <div className="group-head">
        <h3>{title}</h3>
        {note && <span className="muted small">{note}</span>}
      </div>
      <div className="grid">
        {assets.map((a) => (
          <Card key={a.key} asset={a} selected={selected === a.key} onSelect={onSelect} />
        ))}
      </div>
    </section>
  );
}

export default function MarketBoard({ crypto, indexes, stocks }) {
  const all = [...crypto, ...indexes, ...stocks];
  const firstOk = all.find((a) => a.ok && a.series.length > 1);
  const [selected, setSelected] = useState(firstOk ? firstOk.key : null);
  const [scrub, setScrub] = useState(null);
  const choose = (key) => {
    setScrub(null);
    setSelected(key);
  };
  const current = all.find((a) => a.key === selected && a.ok);

  return (
    <div className="board">
      {current && (
        <div className={`detail detail-${tone(current.changeWeek ?? current.changeDay)}`} key={current.key}>
          <div className="detail-head">
            <div>
              <div className="detail-title">
                <span className="ticker">{current.symbol}</span> {current.name}
              </div>
              <div className={`detail-price ${scrub ? 'is-scrub' : ''}`} aria-live="off">
                {scrub ? (current.kind === 'index' ? formatPrice(scrub.p) : formatUsd(scrub.p)) : showPrice(current)}
              </div>
            </div>
            <div className="detail-changes">
              {scrub ? (
                <Change
                  value={((scrub.p - current.series[0].p) / current.series[0].p) * 100}
                  label={`since ${fmtTime(current.series[0].t, false)} · ${fmtTime(scrub.t, (current.series.at(-1).t - current.series[0].t) / 3600000 <= 240)}`}
                />
              ) : (
                <>
                  <Change value={current.changeDay} label={current.dayLabel} />
                  <Change value={current.changeWeek} label={current.weekLabel} />
                </>
              )}
              <span className="muted small">Chart: last {current.seriesLabel} · {current.source}</span>
            </div>
          </div>
          <LineChart points={current.series} tone={tone(current.changeWeek ?? current.changeDay)} label={`${current.name} price`} money={current.kind !== 'index'} onScrub={setScrub} />
        </div>
      )}
      <Group title="Crypto" note="Trades 24/7" assets={crypto} selected={selected} onSelect={choose} />
      <Group title="Market indexes" note="Index points, not dollars" assets={indexes} selected={selected} onSelect={choose} />
      <Group title="Large US stocks" note="Prices in USD" assets={stocks} selected={selected} onSelect={choose} />
    </div>
  );
}
