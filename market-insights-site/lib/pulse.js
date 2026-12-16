// Plain-English notes made automatically from price moves.
// They describe what already happened. They are not predictions.
import { formatPct } from './format.js';

function avg(list) {
  const vals = list.filter((n) => Number.isFinite(n));
  return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
}

function nearEdge(asset) {
  const pts = asset.series || [];
  if (pts.length < 5 || !Number.isFinite(asset.price)) return null;
  const prices = pts.map((p) => p.p);
  const hi = Math.max(...prices);
  const lo = Math.min(...prices);
  if (hi === lo) return null;
  if (asset.price >= hi * 0.99) return 'high';
  if (asset.price <= lo * 1.01) return 'low';
  return null;
}

const when = (a) => (a.kind === 'crypto' ? 'in the last 24 hours' : 'today');
const span = (a) => (a.seriesLabel === '7 days' ? '7-day' : a.seriesLabel === '1 month' ? '1-month' : a.seriesLabel);

export function buildPulse({ crypto = [], indexes = [], stocks = [] }) {
  const all = [...crypto, ...indexes, ...stocks].filter((a) => a.ok && Number.isFinite(a.changeDay));
  if (!all.length) return [];
  const notes = [];

  const sorted = [...all].sort((a, b) => b.changeDay - a.changeDay);
  const top = sorted[0];
  const bottom = sorted[sorted.length - 1];
  if (top.changeDay > 0) {
    notes.push({ tone: 'up', text: `${top.name} is the biggest gainer right now, ${formatPct(top.changeDay)} ${when(top)}.` });
  }
  if (bottom.changeDay < 0 && bottom.key !== top.key) {
    notes.push({ tone: 'down', text: `${bottom.name} is the weakest, ${formatPct(bottom.changeDay)} ${when(bottom)}.` });
  }

  const cAvg = avg(crypto.filter((a) => a.ok).map((a) => a.changeDay));
  const sAvg = avg(stocks.filter((a) => a.ok).map((a) => a.changeDay));
  if (cAvg !== null && sAvg !== null) {
    const lead = cAvg > sAvg ? 'Crypto is moving ahead of large stocks' : 'Large stocks are moving ahead of crypto';
    notes.push({
      tone: 'flat',
      text: `${lead}: crypto averages ${formatPct(cAvg)} over 24 hours, the big stocks ${formatPct(sAvg)} on the day.`,
    });
  }

  const spx = indexes.find((a) => a.key === 'SPX' && a.ok);
  if (spx && Number.isFinite(spx.changeWeek)) {
    const word = spx.changeWeek >= 0 ? 'up' : 'down';
    notes.push({ tone: spx.changeWeek >= 0 ? 'up' : 'down', text: `The S&P 500 is ${word} ${formatPct(Math.abs(spx.changeWeek)).replace('+', '')} over the last 5 trading days.` });
  }

  const big = all.filter((a) => Math.abs(a.changeDay) >= 5);
  for (const a of big.slice(0, 3)) {
    if (a.key === top.key || a.key === bottom.key) continue;
    notes.push({ tone: a.changeDay > 0 ? 'up' : 'down', text: `${a.name} has a large move ${when(a)} (${formatPct(a.changeDay)}). Big swings like this often come with news.` });
  }

  for (const a of [...crypto, ...stocks].filter((x) => x.ok)) {
    const edge = nearEdge(a);
    if (edge) {
      notes.push({
        tone: edge === 'high' ? 'up' : 'down',
        text: `${a.name} is trading near its ${span(a)} ${edge}.`,
      });
    }
  }

  return notes.slice(0, 7);
}
