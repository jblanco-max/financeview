"""FROZEN COPY of the round-3 engine (export of 20 Dec 2026), kept only so the report can
reproduce the results ChatGPT got with it. Known flaws, fixed in engine.py: align() keeps
only hours every coin has (a gap in one coin is glued shut for all), averages and daily
closes run across gaps, and the buy fee is valued at the entry price. Don't build on it.
"""
"""Backtesting engine for the swing and trend bots, on hourly BTC, ETH and SOL prices.

Kept apart from the live bots on purpose: nothing here imports bot/ or places orders.
The rules are re-written with adjustable settings; test_backtest.py checks that the
default settings make the same decisions as bot/swing_bot.py and bot/trend_bot.py.

How a trade is simulated
  - Decisions use only data that existed at the time (finished candles before the bar).
  - The live swing bot looks at prices every 20 seconds, so within each hourly bar a buy
    or sell level counts as reached when the bar's low/high touches it. It fills at that
    level, or at the bar's open if the price had already jumped past it.
  - If a stop and a target are both touched in the same bar, the stop is assumed first.
  - On the bar a position opens, only the stop is checked (the order of moves inside a
    bar is unknown, so the worse case is assumed).
  - Every fill pays half the spread plus slippage against you, then Alpaca's fee:
    buy fees come out of the coins received, sell fees out of the cash.
  - Sizing follows the live limits (share of equity per trade, per coin, all crypto,
    cash available, minimum buy) and quantities round down to the coin's step.
"""
import csv
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

HOUR = 3600
DAY = 86400


# ---------------------------------------------------------------- data

@dataclass
class Series:
    symbol: str
    t: list        # bar start, epoch seconds, hourly
    o: list
    h: list
    l: list        # noqa: E741
    c: list


def load_csv(path, symbol):
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ts = row["timestamp"]
            if ts.isdigit():
                sec = int(ts)
            else:
                sec = int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
            t.append(sec)
            o.append(float(row["open"]))
            h.append(float(row["high"]))
            l.append(float(row["low"]))
            c.append(float(row["close"]))
    order = sorted(range(len(t)), key=t.__getitem__)
    return Series(symbol, [t[i] for i in order], [o[i] for i in order], [h[i] for i in order],
                  [l[i] for i in order], [c[i] for i in order])


def align(series_list):
    """Keeps only the hours every coin has, so the shared account sees one clock."""
    common = set(series_list[0].t)
    for s in series_list[1:]:
        common &= set(s.t)
    out = []
    for s in series_list:
        keep = [i for i, ts in enumerate(s.t) if ts in common]
        out.append(Series(s.symbol, [s.t[i] for i in keep], [s.o[i] for i in keep],
                          [s.h[i] for i in keep], [s.l[i] for i in keep], [s.c[i] for i in keep]))
    return out


# ---------------------------------------------------------------- indicators (trailing only)

def rolling_mean(values, n):
    out, total = [None] * len(values), 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


class Indicators:
    """Everything a decision may look at, computed once. Index i means 'known at the close
    of hourly bar i'."""

    def __init__(self, s: Series):
        n = len(s.t)
        self.avg24 = rolling_mean(s.c, 24)
        # daily candles (UTC days) built from hourly bars
        self.day_of = [ts // DAY for ts in s.t]
        days, closes = [], []
        for i in range(n):
            d = self.day_of[i]
            if not days or days[-1] != d:
                days.append(d)
                closes.append(s.c[i])
            else:
                closes[-1] = s.c[i]
        self.days, self.dclose = days, closes
        self.day_index = {d: k for k, d in enumerate(days)}
        self.dsma = {k: rolling_mean(closes, k) for k in (20, 50, 200)}
        # a day is "finished" for bar i if it is before bar i's day
        self.last_done_day = [self.day_index[self.day_of[i]] - 1 for i in range(n)]
        # volatility: std of hourly log returns over 24h, and its 30-day average
        r = [0.0] + [math.log(s.c[i] / s.c[i - 1]) for i in range(1, n)]
        m1, m2 = rolling_mean(r, 24), rolling_mean([x * x for x in r], 24)
        self.vol24 = [None if a is None else math.sqrt(max(b - a * a, 0.0)) for a, b in zip(m1, m2)]
        filled = [v if v is not None else 0.0 for v in self.vol24]
        self.vol30d = rolling_mean(filled, 720)


# ---------------------------------------------------------------- settings

@dataclass(frozen=True)
class Swing:
    dip: float = 1.5            # % below the 24h average to buy
    tp: float = 2.0             # % take profit
    sl: float = 4.0             # % stop loss
    min_gain: float = 0.6       # % a bounce sale must beat the buy price by
    trail: float = 0.0          # % trailing stop from the peak (0 = off), active once up that much
    regime: str = "none"        # "none" | "above_200d" | "calm"
    cooldown_bars: int = 1      # live: 30 min after a sale. 1 = no re-buy in the sale's own hour
    dollars: float = 1500.0
    pct_of_equity: float = 0.0  # if > 0, overrides dollars
    name: str = "Swing bot"


@dataclass(frozen=True)
class Trend:
    avg_days: int = 20
    sl: float = 8.0
    trail: float = 0.0
    regime: str = "none"        # "none" | "above_200d"
    live_stop: bool = True      # stop also checked on hourly lows (live_bots.py does this)
    dollars: float = 1500.0
    pct_of_equity: float = 0.0
    name: str = "Trend bot"


@dataclass(frozen=True)
class Costs:
    fee: float = 0.0025         # Alpaca crypto taker fee at the lowest volume tier
    spread_bps: float = 10.0    # full bid/ask spread in basis points (0.10%); half is paid per fill
    slippage_bps: float = 5.0   # extra move against you per fill
    min_entry_usd: float = 10.0
    max_trade_pct: float = 20.0
    max_coin_pct: float = 30.0
    max_total_pct: float = 60.0
    qty_step: dict = field(default_factory=dict)      # {"BTC/USD": 1e-9}
    min_qty: dict = field(default_factory=dict)       # {"BTC/USD": 0.0001}

    @property
    def adverse(self):
        return (self.spread_bps / 2 + self.slippage_bps) / 10_000



# ---------------------------------------------------------------- the rules, as pure functions

def swing_buy_level(avg, cfg):
    """Buy when the price is at or below this."""
    return avg * (1 - cfg.dip / 100)


def swing_stop_level(entry, cfg):
    return entry * (1 - cfg.sl / 100)


def swing_target_level(entry, avg, cfg):
    """Sell when the price is at or above this: take profit, or a bounce to the average that
    also beats the buy price by min_gain. (price >= min(tp, max(avg, gain))) is the same as
    (price >= tp) or (price >= avg and price >= gain), the live bot's rule."""
    return min(entry * (1 + cfg.tp / 100), max(avg, entry * (1 + cfg.min_gain / 100)))


def trend_decide(closes, sma, d, entry, cfg):
    """'buy' | 'sell' | 'hold' from finished daily closes up to day d."""
    if d < 1 or sma[d] is None or sma[d - 1] is None:
        return "hold"
    close, prev = closes[d], closes[d - 1]
    if entry is not None:
        if close <= entry * (1 - cfg.sl / 100) or close < sma[d]:
            return "sell"
        return "hold"
    return "buy" if prev <= sma[d - 1] and close > sma[d] else "hold"


# ---------------------------------------------------------------- simulation

@dataclass
class Position:
    bot: str
    symbol: str
    qty: float           # coins held (after the buy fee)
    cost: float          # dollars spent
    entry_px: float      # fill price before fee
    entry_mid: float
    entry_t: int
    entry_bar: int
    peak: float
    reason: str
    fees: float
    slip_cost: float


@dataclass
class Trade:
    bot: str
    symbol: str
    entry_t: int
    exit_t: int
    cost: float
    proceeds: float
    pnl: float           # after fees, spread and slippage
    fees: float
    slip_cost: float
    peak_pnl: float      # best unrealized profit while held (at bar highs)
    reason: str
    exit_reason: str


@dataclass
class Result:
    start_equity: float
    end_equity: float
    trades: list
    curve: list          # (t, equity) at each bar close
    blocked: dict        # why buys were skipped

    def metrics(self):
        return metrics(self)


def _floor(q, step):
    return math.floor(q / step + 1e-9) * step if step else q


def simulate(series, ind, swing=None, trend=None, costs=Costs(), cash=1000.0, start=None, end=None,
             keep_curve=True):
    """Runs the bots on a shared account from bar time start to end (epoch seconds).
    series and ind are lists in the same coin order; all series must be aligned."""
    n = len(series[0].t)
    times = series[0].t
    i0 = next((i for i in range(n) if start is None or times[i] >= start), n)
    i1 = next((i for i in range(n) if end is not None and times[i] >= end), n)
    start_cash = cash
    pos = {}                      # (bot, k) -> Position
    trades, curve = [], []
    blocked = {}
    cooldown = {}                 # k -> bar index of last swing sale
    peak_eq, max_dd = start_cash, 0.0
    adv = costs.adverse

    def equity_at(i, price="o"):
        total = cash
        for (b, k), p in pos.items():
            px = getattr(series[k], price)[i]
            total += p.qty * px
        return total

    def size(bot_cfg, k, i):
        eq = equity_at(i)
        held_coin = sum(p.qty * series[kk].o[i] for (b, kk), p in pos.items() if kk == k)
        held_all = sum(p.qty * series[kk].o[i] for (b, kk), p in pos.items())
        want = eq * bot_cfg.pct_of_equity / 100 if bot_cfg.pct_of_equity else bot_cfg.dollars
        caps = [(want, ""), (eq * costs.max_trade_pct / 100, "per-trade limit"),
                (eq * costs.max_coin_pct / 100 - held_coin, "one-coin limit"),
                (eq * costs.max_total_pct / 100 - held_all, "all-crypto limit"),
                (cash * 0.98, "cash")]
        d, why = min(caps, key=lambda x: x[0])
        if d < costs.min_entry_usd:
            blocked[why or "too small"] = blocked.get(why or "too small", 0) + 1
            return 0.0
        return d

    def buy(bot_cfg, k, i, mid, reason):
        nonlocal cash
        dollars = size(bot_cfg, k, i)
        if not dollars:
            return
        px = mid * (1 + adv)
        got = dollars / px
        net = got * (1 - costs.fee)
        cash -= dollars
        pos[(bot_cfg.name, k)] = Position(bot_cfg.name, series[k].symbol, net, dollars, px, mid,
                                          times[i], i, mid, reason, got * costs.fee * px,
                                          got * (px - mid))

    def sell(key, i, mid, reason):
        nonlocal cash
        p = pos[key]
        k = key[1]
        sym = series[k].symbol
        qty = _floor(p.qty, costs.qty_step.get(sym))
        if qty <= 0 or qty < costs.min_qty.get(sym, 0):
            blocked["below broker minimum on exit"] = blocked.get("below broker minimum on exit", 0) + 1
            return False
        px = mid * (1 - adv)
        gross = qty * px
        fee = gross * costs.fee
        cash += gross - fee
        dust_value = (p.qty - qty) * mid          # rounding leftover is written off at exit
        proceeds = gross - fee
        pnl = proceeds - p.cost
        peak_pnl = p.qty * p.peak * (1 - adv) * (1 - costs.fee) - p.cost
        trades.append(Trade(p.bot, sym, p.entry_t, times[i], p.cost, proceeds, pnl,
                            p.fees + fee, p.slip_cost + qty * (mid - px) + dust_value,
                            max(peak_pnl, pnl), p.reason, reason))
        del pos[key]
        if p.bot == (swing.name if swing else None):
            cooldown[k] = i
        return True

    for i in range(max(i0, 1), i1):
        # ---- swing bot: levels from the 24h average of finished hourly closes
        if swing:
            for k, s in enumerate(series):
                avg = ind[k].avg24[i - 1]
                if avg is None:
                    continue
                key = (swing.name, k)
                p = pos.get(key)
                if p:
                    if p.entry_bar != i:
                        stop = swing_stop_level(p.entry_px, swing)
                        if swing.trail and p.peak >= p.entry_px * (1 + swing.trail / 100):
                            stop = max(stop, p.peak * (1 - swing.trail / 100))
                        # the live bot compares with its actual fill price, so these do too
                        target = swing_target_level(p.entry_px, avg, swing)
                        if s.o[i] <= stop:
                            sell(key, i, s.o[i], "stop")
                        elif s.l[i] <= stop:
                            sell(key, i, stop, "stop")
                        elif s.o[i] >= target:
                            sell(key, i, s.o[i], "target")
                        elif s.h[i] >= target:
                            sell(key, i, target, "target")
                    if key in pos:
                        pos[key].peak = max(pos[key].peak, s.h[i])
                    continue
                if (k in cooldown and i - cooldown[k] < swing.cooldown_bars) or not _regime_ok(swing.regime, ind[k], i):
                    continue
                level = swing_buy_level(avg, swing)
                fill = s.o[i] if s.o[i] <= level else (level if s.l[i] <= level else None)
                if fill is not None:
                    buy(swing, k, i, fill, "dip")
                    p = pos.get(key)
                    if p and s.l[i] <= p.entry_px * (1 - swing.sl / 100):   # worst case inside the bar
                        sell(key, i, p.entry_px * (1 - swing.sl / 100), "stop")

        # ---- trend bot: daily decisions at the first bar of each new day
        if trend:
            new_day = ind[0].day_of[i] != ind[0].day_of[i - 1]
            for k, s in enumerate(series):
                key = (trend.name, k)
                p = pos.get(key)
                if p and trend.live_stop and p.entry_bar != i:
                    stop = p.entry_px * (1 - trend.sl / 100)
                    if trend.trail and p.peak >= p.entry_px * (1 + trend.trail / 100):
                        stop = max(stop, p.peak * (1 - trend.trail / 100))
                    if s.o[i] <= stop:
                        sell(key, i, s.o[i], "stop")
                    elif s.l[i] <= stop:
                        sell(key, i, stop, "stop")
                    if key in pos:
                        pos[key].peak = max(pos[key].peak, s.h[i])
                if not new_day:
                    continue
                d = ind[k].last_done_day[i]
                p = pos.get(key)
                action = trend_decide(ind[k].dclose, ind[k].dsma[trend.avg_days], d,
                                      p.entry_px if p else None, trend)
                if action == "sell":
                    sell(key, i, s.o[i], "daily close")
                elif action == "buy" and _regime_ok(trend.regime, ind[k], i):
                    buy(trend, k, i, s.o[i], "cross")

        eq = equity_at(i, "c")
        if keep_curve:
            curve.append((times[i], eq))
        peak_eq = max(peak_eq, eq)
        max_dd = max(max_dd, (peak_eq - eq) / peak_eq if peak_eq else 0)

    # close the books at the last bar (open positions marked at the close, not sold)
    end_eq = equity_at(i1 - 1, "c") if i1 > i0 else start_cash
    r = Result(start_cash, end_eq, trades, curve, blocked)
    r.max_dd = max_dd
    r.span = (times[i0] if i0 < n else None, times[i1 - 1] if i1 > i0 else None)
    return r


def _regime_ok(regime, ind, i):
    if regime == "none":
        return True
    if regime == "above_200d":
        d = ind.last_done_day[i]
        sma = ind.dsma[200][d] if d >= 0 else None
        return sma is not None and ind.dclose[d] > sma
    if regime == "calm":
        v, avg = ind.vol24[i - 1], ind.vol30d[i - 1]
        return v is not None and avg is not None and v <= avg
    raise ValueError(regime)


# ---------------------------------------------------------------- metrics

def metrics(r):
    t = r.trades
    wins = [x.pnl for x in t if x.pnl > 0]
    losses = [x.pnl for x in t if x.pnl <= 0]
    fees = sum(x.fees for x in t)
    slip = sum(x.slip_cost for x in t)
    net = sum(x.pnl for x in t)
    pre_cost = net + fees + slip
    streak = worst = 0
    for x in sorted(t, key=lambda x: x.exit_t):
        streak = streak + 1 if x.pnl <= 0 else 0
        worst = max(worst, streak)
    giveback = [x.peak_pnl - x.pnl for x in t if x.peak_pnl > 0]
    peaks = [x.peak_pnl for x in t if x.peak_pnl > 0]
    years = None
    if r.span and r.span[0] is not None and r.span[1] is not None and r.span[1] > r.span[0]:
        years = (r.span[1] - r.span[0]) / (365.25 * DAY)
    total_ret = r.end_equity / r.start_equity - 1
    return {
        "start_equity": round(r.start_equity, 2),
        "end_equity": round(r.end_equity, 2),
        "total_return_pct": round(total_ret * 100, 2),
        "cagr_pct": round(((1 + total_ret) ** (1 / years) - 1) * 100, 2) if years and total_ret > -1 else None,
        "max_drawdown_pct": round(getattr(r, "max_dd", 0) * 100, 2),
        "trades": len(t),
        "win_rate_pct": round(len(wins) / len(t) * 100, 1) if t else None,
        "expectancy_usd": round(net / len(t), 4) if t else None,
        "expectancy_pct": round(sum(x.pnl / x.cost for x in t) / len(t) * 100, 3) if t else None,
        "avg_win_usd": round(sum(wins) / len(wins), 4) if wins else None,
        "avg_loss_usd": round(sum(losses) / len(losses), 4) if losses else None,
        "profit_factor": round(sum(wins) / -sum(losses), 3) if losses and sum(losses) < 0 else None,
        "max_losing_streak": worst,
        "net_pnl_usd": round(net, 2),
        "fees_usd": round(fees, 2),
        "spread_slippage_usd": round(slip, 2),
        "fee_drag_pct": round(fees / pre_cost * 100, 1) if pre_cost > 0 else None,
        "cost_drag_pct": round((fees + slip) / pre_cost * 100, 1) if pre_cost > 0 else None,
        "giveback_usd": round(sum(giveback), 2),
        "giveback_pct_of_peak": round(sum(giveback) / sum(peaks) * 100, 1) if peaks else None,
        "buys_blocked": dict(r.blocked),
    }


def score(m, min_trades=10):
    """How a walk-forward training window ranks settings: return, penalized for drawdown.
    Too few trades means too little evidence, so it ranks last."""
    if m["trades"] < min_trades:
        return -1e9
    return m["total_return_pct"] - 0.5 * m["max_drawdown_pct"]


def fmt_time(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


__all__ = ["swing_buy_level", "swing_stop_level", "swing_target_level", "trend_decide", "Series", "load_csv", "align", "Indicators", "Swing", "Trend", "Costs", "simulate",
           "metrics", "score", "fmt_time", "replace", "HOUR", "DAY"]
