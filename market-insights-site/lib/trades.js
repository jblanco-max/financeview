// Turns data/trades.json into rows with profit and loss, plus summary stats.

export function tradePnl(t, livePrice) {
  const exit = t.status === 'open' ? livePrice : t.exit;
  if (!Number.isFinite(t.entry) || !Number.isFinite(exit) || !Number.isFinite(t.size)) {
    return { pnl: null, pnlPct: null, exitUsed: null };
  }
  const dir = t.side === 'short' ? -1 : 1;
  const gross = (exit - t.entry) * t.size * dir;
  const pnl = gross - (Number(t.fees) || 0);
  const pnlPct = (pnl / (t.entry * t.size)) * 100;
  return { pnl, pnlPct, exitUsed: exit };
}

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

  let equity = startingBalance;
  let peak = startingBalance;
  let maxDrawdown = 0;
  let maxDrawdownPct = 0;
  const curve = [{ t: Date.parse(closed[0]?.openedAt || Date.now()), p: startingBalance }];
  for (const t of closed) {
    equity += t.pnl;
    curve.push({ t: Date.parse(t.closedAt), p: Math.round(equity * 100) / 100 });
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
      netPnl: sum(closed),
      returnPct: (sum(closed) / startingBalance) * 100,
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
