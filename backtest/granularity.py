"""Measures how far the hourly backtest lands from the live bot's 20-second checks.

Builds one price path at 20-second steps, then
  - replays it tick by tick through the live swing rules (bot/swing_bot.decide_price, the
    24-hour average of finished hourly closes, the 30-minute cooldown), and
  - runs the hourly backtest on the same path cut into hourly candles,
with the same costs, and compares trades and profit. Used by test_backtest.py and
documented in README.md ("Hourly backtest vs the live bot").

    python backtest/granularity.py      (prints the comparison for a few seeds)
"""
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as E  # noqa: E402

STEP = 20
T0 = 1_640_995_200


def tick_path(seed, days=60, vol_per_hour=0.008):
    rnd = random.Random(seed)
    n = days * 24 * 3600 // STEP
    sd = vol_per_hour / math.sqrt(3600 / STEP)
    p, out = 100.0, []
    for i in range(n):
        p *= math.exp(rnd.gauss(0, sd))
        out.append((T0 + i * STEP, p))
    return out


def to_hourly(ticks, symbol="SOL/USD"):
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    for ts, p in ticks:
        hr = ts // 3600 * 3600
        if not t or t[-1] != hr:
            t.append(hr); o.append(p); h.append(p); l.append(p); c.append(p)  # noqa: E702
        else:
            h[-1] = max(h[-1], p); l[-1] = min(l[-1], p); c[-1] = p  # noqa: E702
    return E.Series(symbol, t, o, h, l, c)


def live_replay(ticks, costs, dollars=1000.0, cooldown=1800):
    """The live swing bot's rules at every 20-second tick."""
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bot"))
    import swing_bot as sb
    adv, fee = costs.adverse, costs.fee
    closes, hour, last = [], None, None
    pos, trades, cool_until = None, [], 0
    for ts, p in ticks:
        hr = ts // 3600
        if hour is not None and hr != hour:
            closes.append(last)             # the previous hour just finished
        hour, last = hr, p
        avg = sum(closes[-24:]) / 24 if len(closes) >= 24 else None
        if avg is None:
            continue
        action, _ = sb.decide_price("SOL", p, avg, pos and {"entry": pos[0]})
        if action == "buy" and ts >= cool_until:
            px = p * (1 + adv)
            pos = (px, dollars / px * (1 - fee))
        elif action == "sell" and pos:
            proceeds = pos[1] * p * (1 - adv) * (1 - fee)
            trades.append(proceeds - dollars)
            pos, cool_until = None, ts + cooldown
    return trades


def backtest(ticks, costs, dollars=1000.0, cooldown_bars=1):
    s = to_hourly(ticks)
    r = E.simulate([s], [E.Indicators(s)], swing=E.Swing(dollars=dollars, cooldown_bars=cooldown_bars),
                   costs=costs, cash=1e9, keep_curve=False)
    return [t.pnl for t in r.trades]


COSTS = E.Costs(max_trade_pct=100, max_coin_pct=100, max_total_pct=100)


def compare(seed, days=60, cooldown_bars=1):
    ticks = tick_path(seed, days)
    live, bt = live_replay(ticks, COSTS), backtest(ticks, COSTS, cooldown_bars=cooldown_bars)
    return {"seed": seed, "live_trades": len(live), "backtest_trades": len(bt),
            "live_net": round(sum(live), 2), "backtest_net": round(sum(bt), 2),
            "live_per_trade": round(sum(live) / len(live), 3) if live else None,
            "backtest_per_trade": round(sum(bt) / len(bt), 3) if bt else None,
            "live_win_rate": round(sum(x > 0 for x in live) / len(live) * 100, 1) if live else None,
            "backtest_win_rate": round(sum(x > 0 for x in bt) / len(bt) * 100, 1) if bt else None}


if __name__ == "__main__":
    for cb in (0, 1, 2):
        print(f"cooldown_bars={cb}")
        for seed in range(1, 6):
            print("  ", compare(seed, cooldown_bars=cb))
