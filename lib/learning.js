// Shapes the research results (data/learning/research.json, written by
// backtest/run_research.py) and the paper forward test (data/forward/summary.json, written
// by paper/forward_test.py) for the Learning page. Either file may be a placeholder.

const MODEL_LABELS = {
  rules: 'Original swing rules',
  'cost-aware': 'Cost-aware (statistics)',
  logistic: 'Logistic regression',
  lightgbm: 'LightGBM',
  xgboost: 'XGBoost',
};

export function modelLabel(name) {
  return MODEL_LABELS[name] || name;
}

const num = (x) => (Number.isFinite(x) ? x : null);
export const MIN_TRADES = 30;   // fewer out-of-sample trades than this is too little to judge

function refLabel(name) {
  if (name === 'trend (original)') return 'Original trend bot';
  if (name === 'cash') return 'Cash';
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function shapeModels(modelsObj) {
  return Object.entries(modelsObj || {}).map(([name, m]) => ({
    name,
    label: modelLabel(name),
    version: m.version || null,
    returnPct: num(m.trading?.total_return_pct),
    cagrPct: num(m.trading?.cagr_pct),                               // annualized
    tradesPerMonth: num(m.trading?.trades_per_month),
    grossPerTradePct: num(m.trading?.gross_expectancy_pct),          // before fees, spread and slippage
    costPerTradePct: num(m.trading?.cost_per_trade_pct),
    drawdownPct: num(m.trading?.max_drawdown_pct),
    trades: m.trading?.trades ?? 0,
    netPerTradePct: num(m.trading?.expectancy_pct),
    winRate: num(m.trading?.win_rate_pct),
    fees: num(m.trading?.fees_usd),
    auc: name === 'rules' ? null : num(m.prediction?.auc),           // the rules make no predictions
    brierSkill: name === 'rules' ? null : num(m.prediction?.brier_skill),
    feesSaved: num(m.vs_rules?.fees_saved_usd),
    netVsRules: num(m.vs_rules?.net_difference_usd),
    refused: m.refused || { count: 0 },
    calibration: m.calibration || [],
    byCondition: Object.entries(m.by_condition || {}).map(([cond, v]) => ({ cond, ...v })),
    curve: (m.curve || []).map(([t, p]) => ({ t: t * 1000, p })),
    importance: m.importance || null,
  }));
}

function summarize(models, references) {
  const best = models
    .filter((m) => m.name !== 'rules' && m.returnPct !== null && m.trades >= MIN_TRADES)
    .sort((a, b) => b.returnPct - a.returnPct)[0] || null;
  const rules = models.find((m) => m.name === 'rules') || null;
  const stayedOut = models.filter((m) => m.name !== 'rules' && m.trades < MIN_TRADES).map((m) => m.label);
  return {
    models, best, rules, stayedOut,
    anyBeatsRules: !!(best && rules && best.returnPct > rules.returnPct),
    references: Object.entries(references || {}).filter(([, m]) => m).map(([name, m]) => ({
      name: refLabel(name), returnPct: num(m.total_return_pct), drawdownPct: num(m.max_drawdown_pct), trades: m.trades ?? null,
    })),
  };
}

export function analyzeResearch(r) {
  if (!r || r.empty || !r.models) return { ready: false, note: r?.note || null };
  const balances = r.balances && Object.keys(r.balances).length
    ? Object.entries(r.balances).map(([cash, b]) => ({ cash: Number(cash), ...summarize(shapeModels(b.models), b.references) }))
    : [{ cash: r.cash, ...summarize(shapeModels(r.models), r.references) }];
  balances.sort((a, b) => b.cash - a.cash);
  const windows = Object.entries(r.windows || {}).map(([w, ms]) => ({
    window: w === 'all' ? 'All earlier history' : `Last ${w.replace('m', '')} months`,
    order: w === 'all' ? 999 : Number(w.replace('m', '')),
    models: Object.fromEntries(Object.entries(ms).map(([n, m]) => [n, {
      returnPct: num(m.trading?.total_return_pct), trades: m.trading?.trades ?? 0, auc: n === 'rules' ? null : num(m.prediction?.auc),
    }])),
  })).sort((a, b) => a.order - b.order);
  const main = balances[0];
  return {
    ready: true,
    generated: r.generated,
    startedAt: r.started_at || null,
    finishedAt: r.finished_at || null,
    cash: main.cash,
    minEdgePct: r.min_edge_pct,
    costModel: r.cost_model,
    coverage: r.coverage,
    candles: r.candles || null,
    balances,
    windows,
    ...main,
    versions: [...(r.versions || [])].reverse(),
  };
}

const STATE_LABELS = {
  'collecting data': 'Collecting data',
  training: 'Training',
  evaluating: 'Evaluating',
};

export function analyzeStatus(st) {
  if (!st || st.empty || !st.state) return { ready: false, note: st?.note || null };
  const approved = Object.entries(st.approved || {}).filter(([, v]) => v).map(([kind, v]) => ({ kind, ...v }));
  return {
    ready: true,
    state: st.state,
    stateLabel: STATE_LABELS[st.state] || st.state,
    approved,
    lastTraining: st.last_training || null,
    nextTraining: st.next_training || null,
    observations: st.observations || {},
    history: st.history || null,
    updated: st.updated,
    versions: [...(st.versions || [])].reverse(),
  };
}

function shapePort(p) {
  return {
    ...p,
    tradesPerMonth: num(p.trades_per_month),
    annualizedPct: num(p.annualized_return_pct),     // null until 30+ days: shorter is mostly luck
    netUsd: num(p.net_usd),
    grossUsd: num(p.gross_usd),
    costsUsd: num(p.fees_usd) !== null ? (p.fees_usd || 0) + (p.spread_slippage_usd || 0) : null,
    curve: (p.curve || []).map(([t, v]) => ({ t: t * 1000, p: v })),
    winRate: p.trades ? (p.wins / p.trades) * 100 : null,
  };
}

export function analyzeExperiment(x) {
  if (!x || !x.portfolios) return null;
  const ports = x.portfolios.map((p) => ({ ...shapePort(p), experimental: true, execution: p.execution }));
  const balances = [...new Set(ports.map((p) => p.balance))].sort((a, b) => b - a);
  return {
    name: x.name,
    model: x.model,
    execution: x.execution || {},
    clockRunning: !!x.clock_running,
    startedAt: x.started_at || null,
    days: x.days_running || 0,
    waitingFor: x.waiting_for || [],
    groups: balances.map((b) => {
      const g = ports.filter((p) => p.balance === b);
      const lim = g.find((p) => p.execution === 'limit');
      const mkt = g.find((p) => p.execution === 'market');
      return {
        balance: b, ports: g,
        // same model, same decisions: the difference is the execution
        executionEffectUsd: lim && mkt && lim.netUsd !== null && mkt.netUsd !== null
          ? Math.round((lim.netUsd - mkt.netUsd) * 100) / 100 : null,
      };
    }),
  };
}

export function analyzeForward(s) {
  if (!s || s.empty || !s.portfolios) return { ready: false, note: s?.note || null };
  const ports = s.portfolios.map((p) => ({
    ...shapePort(p),
    balance: p.balance ?? s.cash_each ?? 1000,
    experimental: !!p.model?.experimental,
  }));
  const [lo, hi] = s.target_days || [60, 90];
  const balances = [...new Set(ports.map((p) => p.balance))].sort((a, b) => b - a);
  return {
    ready: true,
    updated: s.updated,
    setUpAt: s.set_up_at || null,
    startedAt: s.started_at,
    clockRunning: s.clock_running ?? !!s.started_at,
    waitingFor: s.waiting_for || [],
    groups: balances.map((b) => ({ balance: b, ports: ports.filter((p) => p.balance === b) })),
    days: s.days_running,
    target: [lo, hi],
    progressPct: Math.min(100, (s.days_running / lo) * 100),
    enoughData: s.days_running >= lo,
    cash: s.cash_each ?? balances[0],
    ports,
    leader: [...ports].filter((p) => !p.disabled).sort((a, b) => b.return_pct - a.return_pct)[0] || null,
    experiment: analyzeExperiment(s.experiment),
  };
}
