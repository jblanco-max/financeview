// Turns data/trades.json into rows with profit and loss, plus summary stats.

// An open trade may already have sold part of its coins (t.exits). Then t.size is what is
// still held, t.fees the buy fee, and t.realizedPnl what the sold part made after its fees.
export function tradePnl(t, livePrice) {
  const open = t.status === 'open';
  const exit = open ? livePrice : t.exit;
  const realized = open ? Number(t.realizedPnl) || 0 : 0;
  if (!Number.isFinite(t.entry) || !Number.isFinite(exit) || !Number.isFinite(t.size)) {
    return { pnl: null, pnlPct: null, exitUsed: null, realizedPart: realized, unrealized: null };
  }
  const dir = t.side === 'short' ? -1 : 1;
  const gross = (exit - t.entry) * t.size * dir;
  const pnl = gross - (Number(t.fees) || 0) + realized;
  const basis = t.entry * (Number(t.originalSize) || t.size);
  const pnlPct = (pnl / basis) * 100;
  return { pnl, pnlPct, exitUsed: exit, realizedPart: realized, unrealized: open ? gross : null };
}

const exitFees = (t) => (t.exits || []).reduce((a, e) => a + (Number(e.fees) || 0), 0);
const lastExitAt = (t) => (t.exits && t.exits.length ? t.exits[t.exits.length - 1].at : null);

export function analyzeTrades(data, livePrices = {}) {
  const startingBalance = Number(data.startingBalance) || 10000;
  const rows = (data.trades || []).map((t) => {
    const live = livePrices[t.symbol];
    return { ...t, ...tradePnl(t, live) };
  });

  const closed = rows
    .filter((t) => t.status !== 'open' && Number.isFinite(t.pnl))
    .sort((a, b) => Date.parse(a.closedAt) - Date.parse(b.closedAt));
  const open = rows.filter((t) => t.status === 'open');

  // Realized profit: closed trades, plus the sold part of trades still open.
  const partials = open
    .filter((t) => Number(t.realizedPnl) && lastExitAt(t))
    .map((t) => ({ at: lastExitAt(t), pnl: Number(t.realizedPnl) }));
  const events = [
    ...closed.map((t) => ({ at: t.closedAt, pnl: t.pnl })),
    ...partials,
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));

  let equity = startingBalance;
  let peak = startingBalance;
  let maxDrawdown = 0;
  let maxDrawdownPct = 0;
  const firstOpen = [...closed, ...open].map((t) => Date.parse(t.openedAt)).filter(Number.isFinite);
  const curve = [{ t: firstOpen.length ? Math.min(...firstOpen) : Date.now(), p: startingBalance }];
  for (const t of events) {
    equity += t.pnl;
    curve.push({ t: Date.parse(t.at), p: Math.round(equity * 100) / 100 });
    peak = Math.max(peak, equity);
    const dd = peak - equity;
    if (dd > maxDrawdown) {
      maxDrawdown = dd;
      maxDrawdownPct = (dd / peak) * 100;
    }
  }

  const wins = closed.filter((t) => t.pnl > 0);
  const losses = closed.filter((t) => t.pnl <= 0);
  const sum = (list) => list.reduce((a, t) => a + t.pnl, 0);
  const grossWin = sum(wins);
  const grossLoss = Math.abs(sum(losses));
  const best = closed.reduce((b, t) => (!b || t.pnl > b.pnl ? t : b), null);
  const worst = closed.reduce((w, t) => (!w || t.pnl < w.pnl ? t : w), null);

  const net = sum(closed) + partials.reduce((a, p) => a + p.pnl, 0);
  // Fees on realized profit: everything on closed trades, the sell fees on partial sales.
  const realizedFees = closed.reduce((a, t) => a + (Number(t.fees) || 0), 0)
    + open.reduce((a, t) => a + exitFees(t), 0);
  // All fees paid so far, including buy fees of trades still open.
  const feesPaid = realizedFees + open.reduce((a, t) => a + (Number(t.fees) || 0), 0);
  const price = (t) => (Number.isFinite(t.exitUsed) ? t.exitUsed : t.entry);
  const exposure = open.reduce((a, t) => a + price(t) * t.size, 0);
  const unrealized = open.reduce((a, t) => a + (Number.isFinite(t.unrealized) ? t.unrealized : 0), 0);
  const openBuyFees = open.reduce((a, t) => a + (Number(t.fees) || 0), 0);
  const accountValue = startingBalance + net + unrealized - openBuyFees;

  return {
    mode: data.mode || 'paper',
    isSample: Boolean(data.sample),
    startingBalance,
    rows: [...rows].sort((a, b) => Date.parse(b.closedAt || b.openedAt) - Date.parse(a.closedAt || a.openedAt)),
    curve,
    stats: {
      closedCount: closed.length,
      openCount: open.length,
      wins: wins.length,
      losses: losses.length,
      winRate: closed.length ? (wins.length / closed.length) * 100 : null,
      netPnl: net,
      grossPnl: net + realizedFees,
      realizedFees,
      feesPaid,
      unrealizedPnl: unrealized,
      exposure,
      exposurePct: accountValue > 0 ? (exposure / accountValue) * 100 : null,
      accountValue,
      returnPct: (net / startingBalance) * 100,
      avgWin: wins.length ? grossWin / wins.length : null,
      avgLoss: losses.length ? -grossLoss / losses.length : null,
      profitFactor: grossLoss > 0 ? grossWin / grossLoss : null,
      maxDrawdown,
      maxDrawdownPct,
      equity,
      best,
      worst,
    },
  };
}
