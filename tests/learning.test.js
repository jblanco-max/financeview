import { test } from 'node:test';
import assert from 'node:assert/strict';
import { analyzeForward, analyzeResearch, analyzeStatus } from '../lib/learning.js';

test('Placeholders show as not ready, with their note', () => {
  const r = analyzeResearch({ empty: true, note: 'No research results yet.' });
  assert.equal(r.ready, false);
  assert.equal(r.note, 'No research results yet.');
  assert.equal(analyzeForward({ empty: true }).ready, false);
  assert.equal(analyzeResearch(null).ready, false);
});

test('Research: picks the best non-rules model and compares it with the rules', () => {
  const r = analyzeResearch({
    generated: '2026-12-21', cash: 1000, min_edge_pct: 0.1, cost_model: {}, coverage: {}, references: {},
    models: {
      rules: { trading: { total_return_pct: -40, trades: 900 }, prediction: {}, vs_rules: {} },
      'cost-aware': { trading: { total_return_pct: -5, trades: 60 }, prediction: { auc: 0.55 }, vs_rules: { fees_saved_usd: 300 } },
      lightgbm: { trading: { total_return_pct: 2, trades: 40 }, prediction: { auc: 0.58, brier_skill: 0.01 },
                  vs_rules: { fees_saved_usd: 320, net_difference_usd: 420 }, curve: [[1700000000, 1000]] },
    },
    versions: [{ id: 'a' }, { id: 'b' }],
  });
  assert.equal(r.ready, true);
  assert.equal(r.best.name, 'lightgbm');
  assert.equal(r.best.label, 'LightGBM');
  assert.equal(r.anyBeatsRules, true);
  assert.equal(r.models.find((m) => m.name === 'lightgbm').curve[0].t, 1700000000 * 1000);
  assert.deepEqual(r.versions.map((v) => v.id), ['b', 'a']);       // newest first
});

test('Forward test: progress toward 60 days and the current leader', () => {
  const f = analyzeForward({
    started_at: '2026-12-21', days_running: 15, target_days: [60, 90], cash_each: 1000,
    portfolios: [
      { name: 'Original swing', return_pct: -3, trades: 10, wins: 4, curve: [[1, 990]] },
      { name: 'ML swing', return_pct: 1, trades: 2, wins: 2, model: { experimental: true } },
      { name: 'Cost-aware swing', return_pct: 9, disabled: 'no promoted model' },
    ],
  });
  assert.equal(f.progressPct, 25);
  assert.equal(f.enoughData, false);
  assert.equal(f.leader.name, 'ML swing');                          // disabled ones never lead
  assert.equal(f.ports[1].experimental, true);
  assert.equal(f.ports[0].winRate, 40);
});

test('A model that barely trades never counts as "best"', () => {
  const r = analyzeResearch({
    generated: 'x', cash: 1000, coverage: {}, references: { 'trend (original)': { total_return_pct: 3 } },
    models: {
      rules: { trading: { total_return_pct: -90, trades: 1500 }, prediction: { auc: 0.5 } },
      'cost-aware': { trading: { total_return_pct: 0, trades: 0 }, prediction: {} },
      lightgbm: { trading: { total_return_pct: -2, trades: 13 }, prediction: {} },
    },
  });
  assert.equal(r.best, null);
  assert.equal(r.anyBeatsRules, false);
  assert.deepEqual(r.stayedOut, ['Cost-aware (statistics)', 'LightGBM']);
  assert.equal(r.rules.auc, null);                                  // rules make no predictions
  assert.equal(r.references[0].name, 'Original trend bot');
});

test('Research with both balances and training periods', () => {
  const m = (ret, trades) => ({ trading: { total_return_pct: ret, trades }, prediction: { auc: 0.52 } });
  const r = analyzeResearch({
    generated: 'x', cash: 1000, coverage: {}, candles: { 'BTC/USD': { candles: 52306 } },
    models: { rules: m(-40, 900) },
    balances: { 100: { models: { rules: m(-50, 300), lightgbm: m(-10, 40) } }, 1000: { models: { rules: m(-40, 900), lightgbm: m(5, 60) } } },
    windows: { all: { rules: m(-40, 900), lightgbm: m(5, 60) }, '6m': { rules: m(-40, 900), lightgbm: m(-2, 50) } },
  });
  assert.deepEqual(r.balances.map((b) => b.cash), [1000, 100]);
  assert.equal(r.balances[0].best.name, 'lightgbm');
  assert.equal(r.balances[1].anyBeatsRules, true);
  assert.deepEqual(r.windows.map((w) => w.window), ['Last 6 months', 'All earlier history']);
  assert.equal(r.windows[0].models.lightgbm.returnPct, -2);
  assert.equal(r.windows[0].models.rules.auc, null);
  assert.equal(r.candles['BTC/USD'].candles, 52306);
});

test('Status: states and the approved model stay separate', () => {
  assert.equal(analyzeStatus({ empty: true }).ready, false);
  const st = analyzeStatus({
    state: 'evaluating', last_training: '2027-01-03', observations: { total: 80, new_since_training: 4, needed_to_train: 30 },
    approved: { 'cost-aware': null, ml: { id: 'v1', promoted_at: '2027-01-05' } },
    versions: [{ id: 'v0' }, { id: 'v1' }],
  });
  assert.equal(st.stateLabel, 'Evaluating');
  assert.deepEqual(st.approved, [{ kind: 'ml', id: 'v1', promoted_at: '2027-01-05' }]);
  assert.deepEqual(st.versions.map((v) => v.id), ['v1', 'v0']);
});

test('Forward test: waiting clock and balance groups', () => {
  const f = analyzeForward({
    clock_running: false, waiting_for: ['ML swing: no promoted ml model'], days_running: 0, target_days: [60, 90],
    portfolios: [{ name: 'Original swing', balance: 1000, return_pct: 0 }, { name: 'Original swing', balance: 100, return_pct: 0 }],
  });
  assert.equal(f.clockRunning, false);
  assert.deepEqual(f.waitingFor, ['ML swing: no promoted ml model']);
  assert.deepEqual(f.groups.map((g) => g.balance), [1000, 100]);
});


test('Pace and profitability after costs', () => {
  const r = analyzeResearch({
    generated: 'x', cash: 1000,
    models: { xgboost: { trading: { total_return_pct: 4.2, cagr_pct: 0.98, trades: 50, trades_per_month: 0.98,
      gross_expectancy_pct: 0.9, cost_per_trade_pct: 0.7, expectancy_pct: 0.2 }, prediction: {} } },
  });
  assert.equal(r.models[0].cagrPct, 0.98);
  assert.equal(r.models[0].tradesPerMonth, 0.98);
  assert.equal(r.models[0].grossPerTradePct, 0.9);
  const f = analyzeForward({
    days_running: 10, target_days: [60, 90], started_at: 'x',
    portfolios: [{ name: 'A', balance: 1000, trades: 4, wins: 2, return_pct: 1, trades_per_month: 12.2,
      annualized_return_pct: null, gross_usd: 10, fees_usd: 3, spread_slippage_usd: 1, net_usd: 6 }],
  });
  assert.equal(f.ports[0].annualizedPct, null);       // under 30 days: not shown
  assert.equal(f.ports[0].costsUsd, 4);
  assert.equal(f.ports[0].netUsd, 6);
  assert.equal(f.experiment, null);
});

test('Experiment: kept separate, labeled, execution effect from the twin', () => {
  const f = analyzeForward({
    days_running: 0, target_days: [60, 90], portfolios: [{ name: 'Original swing', balance: 1000, trades: 0, wins: 0 }],
    experiment: {
      name: 'XGBoost limit-order experiment', experimental: true, model: { version: 'v1', experimental: true },
      execution: { trade_through_bps: 5, miss_prob: 0.1, ttl_seconds: 7200 }, clock_running: true, days_running: 3,
      portfolios: [
        { name: 'XGBoost limit orders', balance: 1000, execution: 'limit', trades: 3, wins: 2, net_usd: 2.5 },
        { name: 'XGBoost market orders', balance: 1000, execution: 'market', trades: 3, wins: 2, net_usd: 1.0 },
      ],
    },
  });
  assert.equal(f.ports.length, 1);                     // baselines unchanged
  assert.equal(f.experiment.groups[0].executionEffectUsd, 1.5);
  assert.ok(f.experiment.groups[0].ports.every((p) => p.experimental));
});

test('New Advanced Bot label for trades opened by the round-8 bots', async () => {
  const { botLabel } = await import('../lib/format.js');
  assert.deepEqual(botLabel('Swing bot', '2026-12-21T16:10:35Z'), { text: 'New Advanced Bot', kind: 'new' });
  assert.deepEqual(botLabel('Swing bot', '2026-12-21T08:18:16Z'), { text: 'Swing bot', kind: 'swing' });
  assert.deepEqual(botLabel('Trend bot', '2026-12-20T10:00:00Z'), { text: 'Trend bot', kind: 'trend' });
  assert.equal(botLabel(null, '2026-12-21T16:10:35Z'), null);
});
