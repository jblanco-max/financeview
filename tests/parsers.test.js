import test from 'node:test';
import assert from 'node:assert/strict';
import { parseCoinGeckoMarkets, parseCoinbase, parseYahooChart, parseFinnhubQuote } from '../lib/parsers.js';
import { analyzeTrades } from '../lib/trades.js';
import { buildPulse } from '../lib/pulse.js';
import { demoSnapshot } from '../lib/demo.js';
import { readFileSync } from 'node:fs';

const BTC = { key: 'BTC', id: 'bitcoin', symbol: 'BTC', name: 'Bitcoin' };
const AAPL = { key: 'AAPL', symbol: 'AAPL', name: 'Apple' };

test('CoinGecko markets reply', () => {
  const rows = parseCoinGeckoMarkets([{
    id: 'bitcoin', current_price: 100000, last_updated: '2026-12-15T12:00:00Z',
    price_change_percentage_24h_in_currency: 2.5, price_change_percentage_7d_in_currency: -1.2,
    sparkline_in_7d: { price: Array.from({ length: 168 }, (_, i) => 95000 + i * 10) },
  }], [BTC]);
  assert.equal(rows[0].ok, true);
  assert.equal(rows[0].price, 100000);
  assert.equal(rows[0].changeDay, 2.5);
  assert.equal(rows[0].series.length, 168);
  assert.equal(rows[0].series.at(-1).p, 100000);
});

test('CoinGecko missing coin is marked not ok', () => {
  const rows = parseCoinGeckoMarkets([], [BTC]);
  assert.equal(rows[0].ok, false);
});

test('Coinbase stats and candles', () => {
  const now = Math.floor(Date.now() / 1000);
  const candles = Array.from({ length: 200 }, (_, i) => [now - i * 3600, 1, 2, 1, 100 - i * 0.1, 5]);
  const a = parseCoinbase({ open: '98', last: '102' }, candles, BTC);
  assert.ok(Math.abs(a.changeDay - 4.0816) < 0.01);
  assert.ok(a.changeWeek !== null);
  assert.ok(a.series.length >= 169);
});

test('Yahoo daily chart: last bar is today', () => {
  const day = 86400;
  const t0 = 1765800000; // a weekday afternoon, UTC
  const timestamps = [0, 1, 2, 3, 4, 5, 6].map((i) => t0 - (6 - i) * day);
  const close = [100, 101, 102, 103, 104, 105, 106];
  const json = { chart: { result: [{ meta: { regularMarketPrice: 110, regularMarketTime: t0 + 60, gmtoffset: -18000 }, timestamp: timestamps, indicators: { quote: [{ close }] } }] } };
  const a = parseYahooChart(json, AAPL, 'stock');
  assert.ok(Math.abs(a.changeDay - (110 / 105 - 1) * 100) < 1e-9);
  assert.ok(Math.abs(a.changeWeek - (110 / 101 - 1) * 100) < 1e-9);
  assert.equal(a.series.at(-1).p, 110);
});

test('Yahoo error reply throws', () => {
  assert.throws(() => parseYahooChart({ chart: { result: null, error: { description: 'No data found' } } }, AAPL, 'stock'), /No data/);
});

test('Finnhub quote', () => {
  const a = parseFinnhubQuote({ c: 200, dp: -1.5 }, AAPL, 'stock');
  assert.equal(a.price, 200);
  assert.equal(a.changeDay, -1.5);
});

test('Sample trade log has wins and losses and a drawdown', () => {
  const data = JSON.parse(readFileSync(new URL('./fixtures/sample-trades.json', import.meta.url)));
  const log = analyzeTrades(data, { ETH: 3600 });
  assert.ok(log.stats.wins > 0 && log.stats.losses > 0);
  assert.ok(log.stats.maxDrawdown > 0);
  assert.equal(log.curve.length, log.stats.closedCount + 1);
  const open = log.rows.find((r) => r.status === 'open');
  assert.ok(Math.abs(open.pnl - ((3600 - 3500) * 0.5 - 1.7)) < 1e-9);
});

test('Empty trade log gives empty stats', () => {
  // An inline empty log: data/trades.json now holds the bots' real trades.
  const data = { mode: 'paper', sample: false, startingBalance: 10000, trades: [] };
  const log = analyzeTrades(data, {});
  assert.equal(log.rows.length, 0);
  assert.equal(log.stats.winRate, null);
  assert.equal(log.isSample, false);
});

test('Short trade profit is computed the right way round', () => {
  const log = analyzeTrades({ startingBalance: 1000, trades: [{ id: 'x', symbol: 'BTC', side: 'short', size: 1, entry: 100, exit: 90, fees: 0, openedAt: '2026-01-01', closedAt: '2026-01-02', status: 'closed' }] });
  assert.equal(log.stats.netPnl, 10);
});

test('Pulse notes come out of demo data', () => {
  const notes = buildPulse(demoSnapshot());
  assert.ok(notes.length >= 2);
  for (const n of notes) assert.equal(typeof n.text, 'string');
});

test('trade hold time reads plainly', async () => {
  const { formatHeld } = await import('../lib/format.js');
  assert.equal(formatHeld(45 * 60000), '45m');
  assert.equal(formatHeld((2 * 60 + 51) * 60000), '2h 51m');
  assert.equal(formatHeld((28) * 3600000), '1d 4h');
  assert.equal(formatHeld(NaN), '—');
});

test('Partly sold open trade counts its sold part, and fees and exposure are separate', () => {
  // As bot/journal.py writes it: bought 10 SOL at $50 ($1.25 fee), sold 4 at $55 ($0.55 fee).
  const data = { startingBalance: 1000, trades: [
    { id: 'p', symbol: 'SOL', side: 'long', status: 'open', entry: 50, size: 6, originalSize: 10, fees: 1.25,
      realizedPnl: 19.45, openedAt: '2026-12-20T00:00:00Z',
      exits: [{ qty: 4, price: 55, fees: 0.55, at: '2026-12-20T05:00:00Z' }] },
    { id: 'c', symbol: 'BTC', side: 'long', status: 'closed', entry: 100, exit: 110, size: 1, fees: 0.5,
      openedAt: '2026-12-19T00:00:00Z', closedAt: '2026-12-19T06:00:00Z' },
  ] };
  const log = analyzeTrades(data, { SOL: 52 });
  const s = log.stats;
  assert.ok(Math.abs(s.netPnl - (9.5 + 19.45)) < 1e-9);          // closed + sold part
  assert.ok(Math.abs(s.realizedFees - (0.5 + 0.55)) < 1e-9);
  assert.ok(Math.abs(s.grossPnl - (s.netPnl + 1.05)) < 1e-9);
  assert.ok(Math.abs(s.feesPaid - (0.5 + 0.55 + 1.25)) < 1e-9);   // includes the open buy fee
  assert.ok(Math.abs(s.exposure - 6 * 52) < 1e-9);
  assert.ok(Math.abs(s.unrealizedPnl - 6 * 2) < 1e-9);
  assert.ok(s.exposurePct > 0 && s.exposurePct < 100);
  const open = log.rows.find((r) => r.id === 'p');
  assert.ok(Math.abs(open.pnl - (6 * 2 - 1.25 + 19.45)) < 1e-9);
  assert.equal(s.closedCount, 1);                                  // win rate stays closed-only
  assert.equal(log.curve.length, 3);                               // start, closed trade, partial sale
});

test('Fully closed trade from partial sales uses average exit and total size', () => {
  const t = { id: 'x', symbol: 'SOL', side: 'long', status: 'closed', entry: 50, size: 10, exit: 53, fees: 2.5,
    openedAt: '2026-12-20T00:00:00Z', closedAt: '2026-12-21T00:00:00Z' };
  const log = analyzeTrades({ startingBalance: 1000, trades: [t] });
  assert.ok(Math.abs(log.stats.netPnl - (30 - 2.5)) < 1e-9);
});
