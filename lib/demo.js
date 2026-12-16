// Made-up prices for trying the layout offline (run "npm run demo").
// These are NOT real prices. The site shows a banner whenever they are used.
import { CRYPTO, INDEXES, STOCKS } from './symbols.js';
import { base } from './parsers.js';

const START = {
  BTC: 98000, ETH: 3600, SOL: 210,
  SPX: 6100, NDX: 20000,
  AAPL: 240, MSFT: 450, NVDA: 140, AMZN: 225, GOOGL: 190, META: 610, TSLA: 400,
};

function seeded(seed) {
  let s = seed;
  return () => {
    s = (s * 16807) % 2147483647;
    return (s - 1) / 2147483646;
  };
}

function walk(key, points, stepMs, vol) {
  const rand = seeded([...key].reduce((a, c) => a + c.charCodeAt(0) * 97, 7));
  let p = START[key];
  const now = Date.now();
  const out = [];
  for (let i = 0; i < points; i++) {
    p *= 1 + (rand() - 0.49) * vol;
    out.push({ t: now - (points - 1 - i) * stepMs, p: Math.round(p * 100) / 100 });
  }
  return out;
}

function asset(item, kind, points, stepMs, vol, dayBack, weekBack, labels) {
  const series = walk(item.key, points, stepMs, vol);
  const price = series[series.length - 1].p;
  const at = (back) => series[Math.max(0, series.length - 1 - back)].p;
  return {
    ...base(item, kind),
    price,
    changeDay: (price / at(dayBack) - 1) * 100,
    changeWeek: (price / at(weekBack) - 1) * 100,
    series,
    seriesLabel: labels.series,
    dayLabel: labels.day,
    weekLabel: labels.week,
    source: 'Demo data',
    ok: true,
  };
}

export function demoSnapshot() {
  const HOUR = 3600 * 1000;
  const DAY = 24 * HOUR;
  const crypto = CRYPTO.map((c) => asset(c, 'crypto', 169, HOUR, 0.012, 24, 168, { series: '7 days', day: '24h', week: '7d' }));
  const indexes = INDEXES.map((s) => asset(s, 'index', 22, DAY, 0.012, 1, 5, { series: '1 month', day: '1 day', week: '5 days' }));
  const stocks = STOCKS.map((s) => asset(s, 'stock', 22, DAY, 0.025, 1, 5, { series: '1 month', day: '1 day', week: '5 days' }));
  return { crypto, indexes, stocks };
}
