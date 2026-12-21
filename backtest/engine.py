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
import bisect
import csv
import hashlib
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import sys

# Windows consoles and pipes default to cp1252: never crash on a character it can't show.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass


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
    """Puts every coin on one full hourly timeline, first hour to last. An hour a coin has
    no candle for stays None: it is NOT dropped, and it is NOT dropped for the other coins
    either (keeping only shared hours silently glued the two sides of a gap together)."""
    first = min(s.t[0] for s in series_list)
    last = max(s.t[-1] for s in series_list)
    grid = list(range(first // HOUR * HOUR, last + 1, HOUR))
    pos = {ts: i for i, ts in enumerate(grid)}
    out = []
    for s in series_list:
        arr = {k: [None] * len(grid) for k in "ohlc"}
        for j, ts in enumerate(s.t):
            i = pos.get(ts // HOUR * HOUR)
            if i is not None:
                arr["o"][i], arr["h"][i], arr["l"][i], arr["c"][i] = s.o[j], s.h[j], s.l[j], s.c[j]
        out.append(Series(s.symbol, grid, arr["o"], arr["h"], arr["l"], arr["c"]))
    return out


def gaps(s, min_hours=6):
    """[(start, end, hours)] of stretches with no candle, on an aligned series."""
    out, start = [], None
    for i, v in enumerate(s.c):
        if v is None and start is None:
            start = i
        elif v is not None and start is not None:
            if i - start >= min_hours:
                out.append((s.t[start], s.t[i], i - start))
            start = None
    if start is not None and len(s.c) - start >= min_hours:
        out.append((s.t[start], s.t[-1] + HOUR, len(s.c) - start))
    return out


def data_quality(series, min_hours=6):
    """Coverage and gaps per coin, and the hours all coins have, for the report."""
    rep = {}
    for s in series:
        have = [i for i, v in enumerate(s.c) if v is not None]
        span = (have[-1] - have[0] + 1) if have else 0
        g = gaps(s, min_hours)
        rep[s.symbol] = {"first": fmt_time(s.t[have[0]]) if have else None,
                         "last": fmt_time(s.t[have[-1]]) if have else None,
                         "hours": len(have), "coverage_pct": round(len(have) / span * 100, 2) if span else 0,
                         "gaps": [{"from": fmt_time(a), "to": fmt_time(b), "hours": h} for a, b, h in g],
                         "longest_gap_hours": max((h for _, _, h in g), default=0)}
    n = len(series[0].t)
    rep["all_coins_hours"] = sum(all(s.c[i] is not None for s in series) for i in range(n))
    rep["timeline_hours"] = n
    return rep


# ---------------------------------------------------------------- indicators (trailing only)

def rolling_mean(values, n):
    """Mean of the last n values; None unless all n are present (never spans a gap)."""
    out, total, run = [None] * len(values), 0.0, 0
    for i, v in enumerate(values):
        if v is None:
            total, run = 0.0, 0
            continue
        total += v
        run += 1
        if run > n:
            total -= values[i - n]
        if run >= n:
            out[i] = total / n
    return out


MIN_DAY_HOURS = 20   # a day with fewer hourly candles than this has no usable daily close


class Indicators:
    """Everything a decision may look at, computed once. Index i means 'known at the close
    of hourly bar i'. Gap-aware: an average is None if its window has a missing candle,
    and a day with under MIN_DAY_HOURS candles has no close."""

    def __init__(self, s: Series):
        n = len(s.t)
        self.avg24 = rolling_mean(s.c, 24)
        # daily candles on calendar UTC days, consecutive (incomplete days are None)
        self.day_of = [ts // DAY for ts in s.t]
        d0 = self.day_of[0]
        ndays = self.day_of[-1] - d0 + 1
        closes, counts = [None] * ndays, [0] * ndays
        for i in range(n):
            if s.c[i] is not None:
                k = self.day_of[i] - d0
                closes[k] = s.c[i]
                counts[k] += 1
        self.dclose = [c if cnt >= MIN_DAY_HOURS else None for c, cnt in zip(closes, counts)]
        self.days = list(range(d0, d0 + ndays))
        self.dsma = {k: rolling_mean(self.dclose, k) for k in (20, 50, 200)}
        self.last_done_day = [self.day_of[i] - d0 - 1 for i in range(n)]
        # volatility: std of hourly log returns over 24h, and its 30-day average
        r = [None] + [math.log(s.c[i] / s.c[i - 1]) if s.c[i] is not None and s.c[i - 1] is not None else None
                      for i in range(1, n)]
        m1 = rolling_mean(r, 24)
        m2 = rolling_mean([x * x if x is not None else None for x in r], 24)
        self.vol24 = [None if a is None else math.sqrt(max(b - a * a, 0.0)) for a, b in zip(m1, m2)]
        self.vol30d = rolling_mean(self.vol24, 720)


# ---------------------------------------------------------------- settings

@dataclass(frozen=True)
class Swing:
    dip: float = 1.5            # % below the 24h average to buy
    tp: float = 2.0             # % take profit
    sl: float = 4.0             # % stop loss
    min_gain: float = 0.6       # % a bounce sale must beat the buy price by
    trail: float = 0.0          # % trailing stop from the peak (0 = off), active once up that much
    regime: str = "none"        # "none" | "above_200d" | "uptrend" | "calm"
    confirm: bool = False       # buy only after the dip turns up: last hour closed below the buy
                                # level and above the hour before; buys at the next open
    cooldown_bars: int = 1      # live: 30 min after a sale. 1 = no re-buy in the sale's own hour
    max_hours: int = 0          # time stop: sell at the open once held this many hours (0 = off)
    dollars: float = 1500.0
    pct_of_equity: float = 0.0  # if > 0, overrides dollars
    name: str = "Swing bot"


@dataclass(frozen=True)
class Trend:
    avg_days: int = 20
    sl: float = 8.0
    trail: float = 0.0
    regime: str = "none"        # "none" | "above_200d" | "uptrend"
    confirm_days: int = 1       # closes above the average needed before buying (1 = the live rule)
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
    # Limit orders (research): a resting order pays the maker fee and no spread or slippage,
    # but fills only if the price trades THROUGH its level by trade_through_bps (queue risk:
    # merely touching it isn't enough, so some fills are missed). Stops stay market orders.
    maker_fee: float = 0.0015
    limit_entries: bool = False     # swing dip buys as resting limit orders at the dip level
    limit_targets: bool = False     # take-profit and bounce sales as resting limit orders
    trade_through_bps: float = 5.0
    # Execution realism (research and stress tests); the defaults reproduce the simple model.
    delay_bars: int = 0             # orders go in this many hours after the signal
    order_ttl_bars: int = 1         # a limit buy stays working this many hours, then expires
    full_fill_bps: float = 0.0      # queue/partial fills: the price must trade this far past the
                                    # trade-through point to fill the whole order (0 = always whole)
    min_fill_fraction: float = 0.1  # smaller partial fills are treated as missed
    miss_prob: float = 0.0          # extra share of qualifying limit fills missed (queue luck),
                                    # decided reproducibly per coin and hour
    extra_adverse_bps: float = 0.0  # extra cost on limit buys: they tend to fill just before
                                    # the price keeps falling (adverse selection stress)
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
    if d < 1 or sma[d] is None or sma[d - 1] is None or closes[d] is None or closes[d - 1] is None:
        return "hold"
    close, prev = closes[d], closes[d - 1]
    if entry is not None:
        if close <= entry * (1 - cfg.sl / 100) or close < sma[d]:
            return "sell"
        return "hold"
    return "buy" if prev <= sma[d - 1] and close > sma[d] else "hold"


def _u01(symbol, ts, salt):
    """A reproducible pseudo-random number in [0, 1) for one coin, hour and purpose."""
    h = hashlib.blake2b(f"{symbol}|{ts}|{salt}".encode(), digest_size=8).digest()
    return int.from_bytes(h, "big") / 2 ** 64


def entry_order(s, i, level, costs):
    """The buy order for a signal at bar i (price reached the dip `level`).
    Returns (fill bar j, mid price, maker?, filled fraction), or None if the order was missed
    or expired. Market orders: filled at once (or at the open of the delayed bar). Limit
    orders: rest at `level` from bar i+delay for order_ttl_bars hours; a bar fills them only
    if its low trades through by trade_through_bps, partly if full_fill_bps is set, and
    miss_prob of qualifying fills are missed anyway."""
    d = costs.delay_bars
    if not costs.limit_entries:
        if d == 0:
            fill, mk = entry_fill(s, i, level, costs)
            return (i, fill, False, 1.0) if fill is not None else None
        j = i + d
        return (j, s.o[j], False, 1.0) if j < len(s.o) and s.o[j] is not None else None
    tt = level * (1 - costs.trade_through_bps / 10_000)
    for j in range(i + d, min(i + d + costs.order_ttl_bars, len(s.l))):
        if s.l[j] is None or s.l[j] > tt:
            continue
        frac = 1.0
        if costs.full_fill_bps > 0:
            frac = min(1.0, (tt - s.l[j]) / level * 10_000 / costs.full_fill_bps)
            if frac < costs.min_fill_fraction:
                continue
        if costs.miss_prob and _u01(s.symbol, s.t[j], "entry") < costs.miss_prob:
            continue
        return j, level, True, frac
    return None


def exit_target(s, j, target, costs):
    """[(mid, maker?, fraction), ...] for a take-profit or bounce sale in bar j, or None.
    Limit sales fill only past the trade-through point; a partial fill's remainder is sold at
    the bar's close by market order (so no position is left half-closed)."""
    if not costs.limit_targets:
        px, mk = target_fill(s, j, target, costs)
        return [(px, mk, 1.0)] if px is not None else None
    tt = target * (1 + costs.trade_through_bps / 10_000)
    if s.h[j] < tt:
        return None
    frac = 1.0
    if costs.full_fill_bps > 0:
        frac = min(1.0, (s.h[j] - tt) / target * 10_000 / costs.full_fill_bps)
        if frac < costs.min_fill_fraction:
            return None
    if costs.miss_prob and _u01(s.symbol, s.t[j], "exit") < costs.miss_prob:
        return None
    return [(target, True, 1.0)] if frac >= 1.0 else [(target, True, frac), (s.c[j], False, 1.0 - frac)]


def entry_fill(s, i, level, costs):
    """(mid price, maker?) of a swing dip buy at `level` during bar i, or (None, False)."""
    if costs.limit_entries:
        if s.l[i] <= level * (1 - costs.trade_through_bps / 10_000):
            return level, True
        return None, False
    if s.o[i] <= level:
        return s.o[i], False
    if s.l[i] <= level:
        return level, False
    return None, False


def target_fill(s, i, target, costs):
    """(mid price, maker?) of a take-profit or bounce sale at `target` during bar i, or (None, False)."""
    if costs.limit_targets:
        if s.h[i] >= target * (1 + costs.trade_through_bps / 10_000):
            return target, True
        return None, False
    if s.o[i] >= target:
        return s.o[i], False
    if s.h[i] >= target:
        return target, False
    return None, False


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
    got: float = 0.0     # coins bought before the fee came out
    fee_rate: float = 0.0  # the buy's fee rate (maker or taker)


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
    gross: float = 0.0   # the price move alone: coins bought x (exit mid - entry mid).
                         # gross - fees - slip_cost == pnl exactly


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
             keep_curve=True, gate=None):
    """Runs the bots on a shared account from bar time start to end (epoch seconds).
    series and ind are lists in the same coin order; all series must be aligned.
    gate(k, i, fill) -> (ok, info), if given, is asked before every swing buy, using only
    data known at that moment (see features.py). A refused buy goes into result.rejected
    as (k, i, fill, info) so its outcome can be simulated afterwards."""
    n = len(series[0].t)
    times = series[0].t
    i0 = 0 if start is None else bisect.bisect_left(times, start)
    i1 = n if end is None else bisect.bisect_left(times, end)
    start_cash = cash
    pos = {}                      # (bot, k) -> Position
    trades, curve = [], []
    blocked = {}
    rejected = []                 # swing buys the gate refused
    pending = {}                  # k -> (fill bar, mid, maker, fraction): an order still working
    cooldown = {}                 # k -> bar index of last swing sale
    peak_eq, max_dd = start_cash, 0.0
    adv = costs.adverse

    last_px = [None] * len(series)        # last known close per coin, for marking through gaps

    def px_at(k, i, field="o"):
        v = getattr(series[k], field)[i]
        return v if v is not None else last_px[k]

    def equity_at(i, price="o"):
        total = cash
        for (b, k), p in pos.items():
            total += p.qty * (px_at(k, i, price) or p.entry_mid)
        return total

    def size(bot_cfg, k, i):
        eq = equity_at(i)
        held_coin = sum(p.qty * (px_at(kk, i) or p.entry_mid) for (b, kk), p in pos.items() if kk == k)
        held_all = sum(p.qty * (px_at(kk, i) or p.entry_mid) for (b, kk), p in pos.items())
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

    def buy(bot_cfg, k, i, mid, reason, maker=False, frac=1.0):
        nonlocal cash
        dollars = size(bot_cfg, k, i) * frac
        if not dollars:
            return
        px = mid * (1 + costs.extra_adverse_bps / 10_000) if maker else mid * (1 + adv)
        fr = costs.maker_fee if maker else costs.fee
        got = dollars / px
        net = got * (1 - fr)
        cash -= dollars
        pos[(bot_cfg.name, k)] = Position(bot_cfg.name, series[k].symbol, net, dollars, px, mid,
                                          times[i], i, mid, reason, got * fr * px,
                                          got * (px - mid), got, fr)

    def sell(key, i, mid, reason, maker=False):
        parts = mid if isinstance(mid, list) else [(mid, maker, 1.0)]
        nonlocal cash
        p = pos[key]
        k = key[1]
        sym = series[k].symbol
        qty = _floor(p.qty, costs.qty_step.get(sym))
        if qty <= 0 or qty < costs.min_qty.get(sym, 0):
            blocked["below broker minimum on exit"] = blocked.get("below broker minimum on exit", 0) + 1
            return False
        sale = fee = 0.0
        for m_, mk_, f_ in parts:
            part = qty * f_ * (m_ if mk_ else m_ * (1 - adv))
            sale += part
            fee += part * (costs.maker_fee if mk_ else costs.fee)
        mid = sum(m_ * f_ for m_, _, f_ in parts)          # average sale mid
        cash += sale - fee
        proceeds = sale - fee
        pnl = proceeds - p.cost
        # Exact split: gross is the price move on the coins bought; the buy fee (paid in
        # coins) is valued at the sale price; spread, slippage and rounding are the rest.
        gross = p.got * (mid - p.entry_mid)
        fees = p.got * p.fee_rate * mid + fee
        slip = gross - pnl - fees
        peak_pnl = p.qty * p.peak * (1 - adv) * (1 - costs.fee) - p.cost
        trades.append(Trade(p.bot, sym, p.entry_t, times[i], p.cost, proceeds, pnl,
                            fees, slip, max(peak_pnl, pnl), p.reason, reason, gross))
        del pos[key]
        if p.bot == (swing.name if swing else None):
            cooldown[k] = i
        return True

    for i in range(max(i0, 1), i1):
        # ---- swing bot: levels from the 24h average of finished hourly closes
        if swing:
            for k, s in enumerate(series):
                if s.o[i] is None:
                    continue                      # no candle: no data, no action (positions held)
                avg = ind[k].avg24[i - 1]
                key = (swing.name, k)
                if avg is None and key not in pos:
                    continue                      # no buys without a full 24h average
                p = pos.get(key)
                if p:
                    if p.entry_bar != i and swing.max_hours and i - p.entry_bar >= swing.max_hours:
                        sell(key, i, s.o[i], "time stop")
                    elif p.entry_bar != i:
                        stop = swing_stop_level(p.entry_px, swing)
                        if swing.trail and p.peak >= p.entry_px * (1 + swing.trail / 100):
                            stop = max(stop, p.peak * (1 - swing.trail / 100))
                        # the live bot compares with its actual fill price, so these do too
                        target = (swing_target_level(p.entry_px, avg, swing) if avg is not None
                                  else p.entry_px * (1 + swing.tp / 100))   # like the live bot
                        kind = "take profit" if target >= p.entry_px * (1 + swing.tp / 100) - 1e-12 else "bounce"
                        trailing = stop > swing_stop_level(p.entry_px, swing)
                        stop_kind = "trailing stop" if trailing else "stop"
                        if s.o[i] <= stop:
                            sell(key, i, s.o[i], stop_kind)
                        elif s.l[i] <= stop:
                            sell(key, i, stop, stop_kind)
                        else:
                            parts = exit_target(s, i, target, costs)
                            if parts:
                                sell(key, i, parts, kind)
                    if key in pos:
                        pos[key].peak = max(pos[key].peak, s.h[i])
                    continue
                if k in pending:                  # an order is working for this coin
                    j_, mid_, mk_, frac_ = pending[k]
                    if j_ == i:
                        del pending[k]
                        buy(swing, k, i, mid_, "dip", maker=mk_, frac=frac_)
                        p = pos.get(key)
                        if p and s.l[i] <= p.entry_px * (1 - swing.sl / 100):
                            sell(key, i, p.entry_px * (1 - swing.sl / 100), "stop")
                    continue
                if (k in cooldown and i - cooldown[k] < swing.cooldown_bars) or not _regime_ok(swing.regime, ind[k], i):
                    continue
                if swing.confirm:
                    # the last finished hour closed below the dip level (vs its own average)
                    # and higher than the hour before: buy at this hour's open
                    c1, c2, a2 = s.c[i - 1], s.c[i - 2] if i >= 2 else None, ind[k].avg24[i - 2] if i >= 2 else None
                    ok = (None not in (c1, c2, a2) and c1 <= swing_buy_level(a2, swing) and c1 > c2)
                    fill, maker, frac, j_fill = (s.o[i] if ok else None), False, 1.0, i
                    if fill is not None and gate is not None:
                        ok_g, info = gate(k, i, fill)
                        if not ok_g:
                            rejected.append((k, i, fill, info))
                            fill = None
                else:
                    level = swing_buy_level(avg, swing)
                    if s.o[i] > level and s.l[i] > level:
                        continue                  # no signal this hour
                    seen = s.o[i] if s.o[i] <= level else level
                    if gate is not None:
                        ok_g, info = gate(k, i, seen)
                        if not ok_g:
                            rejected.append((k, i, seen, info))
                            continue
                    order = entry_order(s, i, level, costs)
                    if order is None:
                        if costs.limit_entries or costs.delay_bars:
                            blocked["order missed or expired"] = blocked.get("order missed or expired", 0) + 1
                        continue
                    j_fill, fill, maker, frac = order
                    if j_fill > i:
                        pending[k] = (j_fill, fill, maker, frac)
                        continue
                if fill is not None:
                    buy(swing, k, i, fill, "dip", maker=maker, frac=frac)
                    p = pos.get(key)
                    if p and s.l[i] <= p.entry_px * (1 - swing.sl / 100):   # worst case inside the bar
                        sell(key, i, p.entry_px * (1 - swing.sl / 100), "stop")

        # ---- trend bot: daily decisions at the first bar of each new day
        if trend:
            new_day = ind[0].day_of[i] != ind[0].day_of[i - 1]
            for k, s in enumerate(series):
                if s.o[i] is None:
                    continue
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
                if action == "buy" and trend.confirm_days > 1:
                    action = "hold"                     # a fresh cross isn't enough
                if (not p and trend.confirm_days > 1 and _above_for(ind[k], trend.avg_days, d, trend.confirm_days)
                        and not _above_for(ind[k], trend.avg_days, d - 1, trend.confirm_days)):
                    action = "buy"                      # the Nth close in a row above the average
                if action == "sell":
                    sell(key, i, s.o[i], "daily close")
                elif action == "buy" and _regime_ok(trend.regime, ind[k], i):
                    buy(trend, k, i, s.o[i], "cross")

        for k, s in enumerate(series):
            if s.c[i] is not None:
                last_px[k] = s.c[i]
        eq = equity_at(i, "c")
        if keep_curve:
            curve.append((times[i], eq))
        peak_eq = max(peak_eq, eq)
        max_dd = max(max_dd, (peak_eq - eq) / peak_eq if peak_eq else 0)

    # close the books at the last bar (open positions marked at the close, not sold)
    end_eq = equity_at(i1 - 1, "c") if i1 > i0 else start_cash
    r = Result(start_cash, end_eq, trades, curve, blocked)
    r.rejected = rejected
    last = i1 - 1 if i1 > i0 else i0
    r.open_cost = sum(p.cost for p in pos.values())
    r.open_value = sum(p.qty * (px_at(k, last, "c") or p.entry_mid) for (b, k), p in pos.items())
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
    if regime == "uptrend":
        d = ind.last_done_day[i]
        if d < 0:
            return False
        c, s50, s200 = ind.dclose[d], ind.dsma[50][d], ind.dsma[200][d]
        return None not in (c, s50, s200) and s50 > s200 and c > s50
    if regime == "calm":
        v, avg = ind.vol24[i - 1], ind.vol30d[i - 1]
        return v is not None and avg is not None and v <= avg
    raise ValueError(regime)


def _above_for(ind, avg_days, d, n):
    """True if the last n daily closes up to day d were all above their average."""
    if d - n + 1 < 0:
        return False
    sma = ind.dsma[avg_days]
    return all(ind.dclose[j] is not None and sma[j] is not None and ind.dclose[j] > sma[j]
               for j in range(d - n + 1, d + 1))


def buy_and_hold(s, costs=Costs(), cash=1000.0, start=None, end=None):
    """Buy at the first open in the window (all of it, after the 0.98 cash rule), hold, and
    value the coins at the last close as if sold (spread, slippage and fee included).
    Returns metrics in the same shape as a strategy run."""
    idx = [i for i, ts in enumerate(s.t) if (start is None or ts >= start) and (end is None or ts < end)
           and s.o[i] is not None]
    if not idx:
        return None
    i0, i1 = idx[0], idx[-1]
    dollars = cash * 0.98
    got = dollars / (s.o[i0] * (1 + costs.adverse))
    coins = got * (1 - costs.fee)
    left = cash - dollars
    curve, peak, dd = [], cash, 0.0
    for i in idx:
        v = left + coins * s.c[i] * (1 - costs.adverse) * (1 - costs.fee)
        curve.append((s.t[i], v))
        peak = max(peak, v)
        dd = max(dd, (peak - v) / peak)
    r = Result(cash, curve[-1][1], [], curve, {})
    r.max_dd, r.span = dd, (s.t[i0], s.t[i1])
    m = metrics(r)
    m["trades"] = 1
    return m


# ---------------------------------------------------------------- metrics

def metrics(r):
    t = r.trades
    wins = [x.pnl for x in t if x.pnl > 0]
    losses = [x.pnl for x in t if x.pnl <= 0]
    fees = sum(x.fees for x in t)
    slip = sum(x.slip_cost for x in t)
    net = sum(x.pnl for x in t)
    pre_cost = net + fees + slip            # == sum of gross: the price moves alone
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
        "years": round(years, 2) if years else None,
        "trades_per_month": round(len(t) / (years * 12), 2) if years else None,
        "win_rate_pct": round(len(wins) / len(t) * 100, 1) if t else None,
        "expectancy_usd": round(net / len(t), 4) if t else None,
        "expectancy_pct": round(sum(x.pnl / x.cost for x in t) / len(t) * 100, 3) if t else None,
        "avg_win_pct": round(sum(x.pnl / x.cost for x in t if x.pnl > 0) / len(wins) * 100, 3) if wins else None,
        "avg_loss_pct": round(sum(x.pnl / x.cost for x in t if x.pnl <= 0) / len(losses) * 100, 3) if losses else None,
        "breakeven_win_rate_pct": (round(-sum(x.pnl / x.cost for x in t if x.pnl <= 0) / len(losses) /
                                         (sum(x.pnl / x.cost for x in t if x.pnl > 0) / len(wins)
                                          - sum(x.pnl / x.cost for x in t if x.pnl <= 0) / len(losses)) * 100, 1)
                                   if wins and losses else None),
        "avg_win_usd": round(sum(wins) / len(wins), 4) if wins else None,
        "avg_loss_usd": round(sum(losses) / len(losses), 4) if losses else None,
        "profit_factor": round(sum(wins) / -sum(losses), 3) if losses and sum(losses) < 0 else None,
        "max_losing_streak": worst,
        "gross_pnl_usd": round(pre_cost, 2),
        "gross_expectancy_pct": round(sum((x.pnl + x.fees + x.slip_cost) / x.cost for x in t) / len(t) * 100, 3) if t else None,
        "cost_per_trade_pct": round(sum((x.fees + x.slip_cost) / x.cost for x in t) / len(t) * 100, 3) if t else None,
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


__all__ = ["entry_order", "exit_target", "entry_fill", "target_fill", "buy_and_hold", "gaps", "data_quality", "swing_buy_level", "swing_stop_level", "swing_target_level", "trend_decide", "Series", "load_csv", "align", "Indicators", "Swing", "Trend", "Costs", "simulate",
           "metrics", "score", "fmt_time", "replace", "HOUR", "DAY"]
