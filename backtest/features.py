"""Market features for one entry decision, and the outcome of one swing trade.

The same compute() runs in research (run_research.py) and in the forward test
(paper/forward_test.py), so a model sees identical inputs in both. It only reads candles
that had FINISHED before the decision, plus the price at the decision itself.
Any feature that would need data across a gap is None (gap-aware), never guessed.
"""
from collections import deque

import engine as E

DAY, HOUR = E.DAY, E.HOUR
COINS = ["BTC/USD", "ETH/USD", "SOL/USD"]

FEATURES = ["dip_pct", "ret_1h", "ret_4h", "ret_24h", "ret_72h", "vol24", "vol_ratio",
            "d_sma20", "d_sma50", "d_sma200", "uptrend", "drawdown_30d", "hour", "weekday",
            "is_btc", "is_eth", "is_sol"]


class Extra:
    """Per-coin arrays the features need beyond Indicators (computed once, past-only)."""

    def __init__(self, s):
        n = len(s.c)
        self.max720 = [None] * n          # highest close in the last 720 hours, if all present
        dq, run = deque(), 0
        for i, v in enumerate(s.c):
            if v is None:
                dq.clear()
                run = 0
                continue
            run += 1
            while dq and s.c[dq[-1]] <= v:
                dq.pop()
            dq.append(i)
            while dq[0] <= i - 720:
                dq.popleft()
            if run >= 720:
                self.max720[i] = s.c[dq[0]]


def _ret(c, a, b):
    if a < 0 or c[a] is None or c[b] is None:
        return None
    return c[b] / c[a] - 1


def compute(s, ind, extra, last, now_ts, price):
    """Features for a decision at time now_ts at the given price; `last` is the index of the
    newest FINISHED hourly candle. Returns a dict over FEATURES (values may be None)."""
    c = s.c
    avg = ind.avg24[last] if last >= 0 else None
    d = now_ts // DAY - 1 - ind.days[0]          # yesterday, the newest finished day
    dc = ind.dclose[d] if 0 <= d < len(ind.dclose) else None

    def dsma(n):
        v = ind.dsma[n][d] if 0 <= d < len(ind.dclose) else None
        return None if v is None or dc is None else dc / v - 1

    s50 = ind.dsma[50][d] if 0 <= d < len(ind.dclose) else None
    s200 = ind.dsma[200][d] if 0 <= d < len(ind.dclose) else None
    v24 = ind.vol24[last] if last >= 0 else None
    v30 = ind.vol30d[last] if last >= 0 else None
    mx = extra.max720[last] if last >= 0 else None
    coin = s.symbol
    hour = (now_ts // HOUR) % 24
    return {
        "dip_pct": None if avg is None else (avg - price) / avg * 100,
        "ret_1h": _ret(c, last - 1, last),
        "ret_4h": _ret(c, last - 4, last),
        "ret_24h": _ret(c, last - 24, last),
        "ret_72h": _ret(c, last - 72, last),
        "vol24": v24,
        "vol_ratio": None if v24 is None or not v30 else v24 / v30,
        "d_sma20": dsma(20), "d_sma50": dsma(50), "d_sma200": dsma(200),
        "uptrend": None if s50 is None or s200 is None else float(s50 > s200),
        "drawdown_30d": None if mx is None or c[last] is None else c[last] / mx - 1,
        "hour": float(hour), "weekday": float((now_ts // DAY + 3) % 7),   # 0 = Monday
        "is_btc": float(coin == "BTC/USD"), "is_eth": float(coin == "ETH/USD"), "is_sol": float(coin == "SOL/USD"),
    }


def condition(f):
    """A plain label for the market at entry, for 'profit by market condition'."""
    trend = "uptrend" if f.get("uptrend") == 1.0 else "downtrend" if f.get("uptrend") == 0.0 else "trend unknown"
    vr = f.get("vol_ratio")
    vol = "volatile" if vr is not None and vr > 1.2 else "calm" if vr is not None and vr < 0.8 else \
        "normal volatility" if vr is not None else "volatility unknown"
    return f"{trend}, {vol}"


def follow_trade(s, ind, i, fill, cfg, costs, max_gap=6, maker=False):
    """The swing trade opened at bar i at mid price `fill`, followed with exactly the
    engine's rules until it exits. Returns a dict, or None if a gap of max_gap+ hours
    interrupts it or the data ends first (no reliable outcome).
    Returns: gross (exit mid / entry mid - 1), net (after fee, spread, slippage, as a
    share of dollars spent), mfe / mae (best and worst bar high/low vs entry mid),
    hours held, exit bar, exit reason."""
    adv, fee = costs.adverse, costs.fee
    fee_in = costs.maker_fee if maker else fee
    entry_px = fill * (1 + costs.extra_adverse_bps / 10_000) if maker else fill * (1 + adv)
    parts = None                                     # [(mid, maker, fraction)] of the sale
    stop0 = E.swing_stop_level(entry_px, cfg)
    peak, hi, lo = fill, fill, fill
    j, n, missing = i, len(s.c), 0
    exit_mid = reason = None
    # on the entry bar, only the stop (worst case inside the bar)
    if s.l[i] <= stop0:
        exit_mid, reason, j = stop0, "stop", i
        parts = [(stop0, False, 1.0)]
        lo = min(lo, stop0)
    while exit_mid is None:
        j += 1
        if j >= n:
            return None
        if s.o[j] is None:
            missing += 1
            if missing >= max_gap:
                return None
            continue
        missing = 0
        if cfg.max_hours and j - i >= cfg.max_hours:           # time stop at the open
            exit_mid, reason = s.o[j], "time stop"
            parts = [(exit_mid, False, 1.0)]
            hi, lo = max(hi, s.o[j]), min(lo, s.o[j])
            break
        avg = ind.avg24[j - 1]
        stop = stop0
        if cfg.trail and peak >= entry_px * (1 + cfg.trail / 100):
            stop = max(stop, peak * (1 - cfg.trail / 100))
        target = (E.swing_target_level(entry_px, avg, cfg) if avg is not None
                  else entry_px * (1 + cfg.tp / 100))
        kind = "take profit" if target >= entry_px * (1 + cfg.tp / 100) - 1e-12 else "bounce"
        stop_kind = "trailing stop" if stop > stop0 else "stop"
        if s.o[j] <= stop:
            exit_mid, reason = s.o[j], stop_kind
            parts = [(exit_mid, False, 1.0)]
        elif s.l[j] <= stop:
            exit_mid, reason = stop, stop_kind
            parts = [(exit_mid, False, 1.0)]
        else:
            got_parts = E.exit_target(s, j, target, costs)
            if got_parts:
                parts, reason = got_parts, kind
                exit_mid = sum(m * f for m, _, f in parts)   # average sale mid
        if exit_mid is None:                        # held the whole hour
            hi, lo = max(hi, s.h[j]), min(lo, s.l[j])
            peak = max(peak, s.h[j])
        elif "stop" in reason:                      # went down to the exit; the open is certain
            hi, lo = max(hi, s.o[j]), min(lo, exit_mid)
        else:                                       # went up to the exit
            hi, lo = max(hi, max(m for m, _, _ in parts)), min(lo, s.o[j])
    coins = (1 - fee_in) / entry_px                  # per dollar spent
    proceeds = sum(f * (m if mk else m * (1 - adv)) * (1 - (costs.maker_fee if mk else fee)) for m, mk, f in parts)
    net = coins * proceeds - 1
    return {"gross": exit_mid / fill - 1, "net": net, "mfe": hi / fill - 1, "mae": lo / fill - 1,
            "hours": (s.t[j] - s.t[i]) / HOUR, "exit_bar": j, "exit_t": s.t[j], "exit_reason": reason}


def candidates(series, ind, cfg, costs, start=None, end=None):
    """Every bar where the swing rule would buy (any coin), with features and outcome.
    Rows overlap in time (a candidate can start while an earlier one is still open), as
    they should for learning; validation purges overlaps across train/test boundaries.
    Returns (rows, counts) where counts says how many were dropped and why."""
    rows, counts = [], {"signals": 0, "no_outcome_gap_or_end": 0, "missing_features": 0}
    for k, s in enumerate(series):
        ex = Extra(s)
        for i in range(1, len(s.t)):
            if (start and s.t[i] < start) or (end and s.t[i] >= end) or s.o[i] is None:
                continue
            avg = ind[k].avg24[i - 1]
            if avg is None:
                continue
            level = E.swing_buy_level(avg, cfg)
            if s.o[i] > level and s.l[i] > level:
                continue                                   # no signal this hour
            counts["signals"] += 1
            order = E.entry_order(s, i, level, costs)
            if order is None:
                counts["orders_missed_or_expired"] = counts.get("orders_missed_or_expired", 0) + 1
                continue
            j_fill, fill, maker, _frac = order
            out = follow_trade(s, ind[k], j_fill, fill, cfg, costs, maker=maker)
            if out is None:
                counts["no_outcome_gap_or_end"] += 1
                continue
            f = compute(s, ind[k], ex, i - 1, s.t[i], s.o[i] if s.o[i] <= level else level)
            missing = any(f[name] is None for name in FEATURES)
            counts["missing_features"] += missing
            rows.append({"k": k, "i": i, "t": s.t[i], "fill_t": s.t[j_fill], "coin": s.symbol, "fill": fill, "features": f,
                         "complete": not missing, **out})
    rows.sort(key=lambda r: (r["t"], r["k"]))
    return rows, counts
