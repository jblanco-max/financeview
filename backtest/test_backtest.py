"""Tests for the backtester. Run from the repo root: python -m pytest backtest"""
import math
import os
import random
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bot"))

import engine as E  # noqa: E402

T0 = 1_640_995_200   # 2022-01-01 00:00 UTC


def flat_series(symbol, n, price=100.0):
    t = [T0 + i * E.HOUR for i in range(n)]
    return E.Series(symbol, t, [price] * n, [price] * n, [price] * n, [price] * n)


def set_bar(s, i, o=None, h=None, l=None, c=None):  # noqa: E741
    for arr, v in ((s.o, o), (s.h, h), (s.l, l), (s.c, c)):
        if v is not None:
            arr[i] = v


def gbm(symbol, n, seed, vol=0.008, drift=0.0):
    rnd = random.Random(seed)
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    p = 100.0
    for i in range(n):
        op = p
        path = [op]
        for _ in range(4):
            p *= math.exp(rnd.gauss(drift / 4, vol / 2))
            path.append(p)
        t.append(T0 + i * E.HOUR)
        o.append(op)
        h.append(max(path))
        l.append(min(path))
        c.append(p)
    return E.Series(symbol, t, o, h, l, c)


def run(series, **kw):
    ind = [E.Indicators(s) for s in series]
    return E.simulate(series, ind, **kw)


NO_COSTS = E.Costs(fee=0.0, spread_bps=0.0, slippage_bps=0.0, max_trade_pct=100, max_coin_pct=100,
                   max_total_pct=100)


class MatchesLiveBots(unittest.TestCase):
    """The default settings must decide exactly like bot/swing_bot.py and bot/trend_bot.py."""

    def test_swing_rules_match_live_bot(self):
        import swing_bot as sb
        cfg = E.Swing()
        rnd = random.Random(1)
        for _ in range(20_000):
            avg = rnd.uniform(50, 150)
            price = avg * rnd.uniform(0.9, 1.1)
            if rnd.random() < 0.5:
                live, _ = sb.decide_price("X", price, avg, None)
                sim = "buy" if price <= E.swing_buy_level(avg, cfg) else "hold"
            else:
                entry = avg * rnd.uniform(0.92, 1.08)
                live, _ = sb.decide_price("X", price, avg, {"entry": entry})
                sim = ("sell" if price <= E.swing_stop_level(entry, cfg)
                       or price >= E.swing_target_level(entry, avg, cfg) else "hold")
            self.assertEqual(live, sim, (price, avg))

    def test_trend_rules_match_live_bot(self):
        import trend_bot as tb
        cfg = E.Trend()
        rnd = random.Random(2)
        for _ in range(3_000):
            closes = [100 * math.exp(rnd.gauss(0, 0.03))]
            for _ in range(30):
                closes.append(closes[-1] * math.exp(rnd.gauss(0, 0.03)))
            sma = E.rolling_mean(closes, cfg.avg_days)
            entry = None if rnd.random() < 0.5 else closes[-1] * rnd.uniform(0.85, 1.15)
            live, _ = tb.decide("X", closes, {"entry": entry} if entry else None)
            sim = E.trend_decide(closes, sma, len(closes) - 1, entry, cfg)
            self.assertEqual(live, sim)


class Execution(unittest.TestCase):
    def test_round_trip_profit_is_exact(self):
        s = flat_series("SOL/USD", 60)
        set_bar(s, 30, l=98.0, c=99.0)          # dips 2% below the $100 average: buy at 98.5
        set_bar(s, 31, h=101.0, c=100.0)        # reaches the average and > +0.6%: sell at 100
        costs = E.Costs(fee=0.0025, spread_bps=10, slippage_bps=5, max_trade_pct=100,
                        max_coin_pct=100, max_total_pct=100)
        r = run([s], swing=E.Swing(dollars=500), costs=costs, cash=1000)
        self.assertEqual(len(r.trades), 1)
        adv = 0.001
        buy_px = 98.5 * (1 + adv)
        coins = 500 / buy_px * (1 - 0.0025)
        sell_px = max(100.0, buy_px * 1.006) * (1 - adv)
        proceeds = coins * sell_px * (1 - 0.0025)
        self.assertAlmostEqual(r.trades[0].pnl, proceeds - 500, places=9)
        self.assertAlmostEqual(r.end_equity, 1000 + proceeds - 500, places=9)

    def test_stop_assumed_before_target_in_same_bar(self):
        s = flat_series("SOL/USD", 60)
        set_bar(s, 30, l=98.0, c=98.5)
        set_bar(s, 31, h=110.0, l=90.0, c=100.0)
        r = run([s], swing=E.Swing(), costs=NO_COSTS, cash=10_000)
        self.assertEqual(r.trades[0].exit_reason, "stop")
        self.assertLess(r.trades[0].pnl, 0)

    def test_gap_through_stop_fills_at_open(self):
        s = flat_series("SOL/USD", 60)
        set_bar(s, 30, l=98.0, c=98.5)
        set_bar(s, 31, o=80.0, h=81.0, l=79.0, c=80.0)
        r = run([s], swing=E.Swing(dollars=1000), costs=NO_COSTS, cash=10_000)
        coins = 1000 / 98.5
        self.assertAlmostEqual(r.trades[0].pnl, coins * 80.0 - 1000, places=9)

    def test_no_lookahead(self):
        a = [gbm("BTC/USD", 3000, 7)]
        b = [gbm("BTC/USD", 3000, 7)]
        for arr in (b[0].o, b[0].h, b[0].l, b[0].c):
            for i in range(2000, 3000):
                arr[i] *= 3.0                    # wild future
        ra = run(a, swing=E.Swing(), trend=E.Trend(), costs=E.Costs(), cash=1000)
        rb = run(b, swing=E.Swing(), trend=E.Trend(), costs=E.Costs(), cash=1000)
        cut = a[0].t[1999]
        ea = [(x.entry_t, x.exit_t, round(x.pnl, 9)) for x in ra.trades if x.exit_t <= cut]
        eb = [(x.entry_t, x.exit_t, round(x.pnl, 9)) for x in rb.trades if x.exit_t <= cut]
        self.assertTrue(ea)
        self.assertEqual(ea, eb)


class SmallAccounts(unittest.TestCase):
    def test_100_dollar_account_respects_limits(self):
        series = [gbm(s, 4000, i) for i, s in enumerate(["BTC/USD", "ETH/USD", "SOL/USD"])]
        r = run(series, swing=E.Swing(), costs=E.Costs(), cash=100)
        self.assertTrue(r.trades)
        eq = dict(r.curve)                                              # equity at each bar close
        times = sorted(eq)
        for t in r.trades:
            before = max(x for x in times if x < t.entry_t)
            self.assertLessEqual(t.cost, 0.2 * eq[before] * 1.05)       # 20% of equity, not $1,500
        self.assertLess(max(t.cost for t in r.trades), 40)
        self.assertTrue(all(t.cost >= 10.0 for t in r.trades))          # minimum buy

    def test_too_small_for_minimum_is_skipped(self):
        s = flat_series("SOL/USD", 60)
        set_bar(s, 30, l=98.0, c=98.5)
        r = run([s], swing=E.Swing(), costs=E.Costs(), cash=40)          # 20% of $40 = $8
        self.assertEqual(r.trades, [])
        self.assertIn("per-trade limit", r.blocked)

    def test_exit_below_broker_minimum_is_blocked(self):
        s = flat_series("SOL/USD", 60)
        set_bar(s, 30, l=98.0, c=98.5)
        set_bar(s, 31, h=101.0)
        costs = E.Costs(fee=0, spread_bps=0, slippage_bps=0, min_qty={"SOL/USD": 1.0})
        r = run([s], swing=E.Swing(), costs=costs, cash=100)              # $20 buys 0.2 SOL
        self.assertEqual(r.trades, [])
        self.assertIn("below broker minimum on exit", r.blocked)


class Metrics(unittest.TestCase):
    def test_hand_example(self):
        def tr(pnl, fees, peak, i):
            return E.Trade("b", "X", i, i + 1, 100, 100 + pnl, pnl, fees, 0.0, peak, "", "")
        trades = [tr(10, 1, 15, 1), tr(-4, 1, 2, 2), tr(-6, 1, 0, 3), tr(5, 1, 5, 4)]
        r = E.Result(1000, 1005, trades, [], {})
        r.max_dd, r.span = 0.02, (0, 365.25 * E.DAY)
        m = E.metrics(r)
        self.assertEqual(m["trades"], 4)
        self.assertEqual(m["win_rate_pct"], 50.0)
        self.assertEqual(m["profit_factor"], 1.5)
        self.assertEqual(m["max_losing_streak"], 2)
        self.assertEqual(m["expectancy_usd"], 1.25)
        self.assertEqual(m["fee_drag_pct"], round(4 / 9 * 100, 1))
        self.assertEqual(m["giveback_usd"], 5 + 6 + 0)          # 15-10, 2-(-4), 5-5
        self.assertEqual(m["cagr_pct"], 0.5)


class WalkForward(unittest.TestCase):
    def test_runner_end_to_end(self):
        """Synthetic prices (with a 40-day hole in SOL): checks the pipeline, not any strategy."""
        d = tempfile.mkdtemp()
        n = int(2.4 * 365 * 24)
        for i, sym in enumerate(["BTC/USD", "ETH/USD", "SOL/USD"]):
            s = gbm(sym, n, 10 + i)
            with open(os.path.join(d, sym.replace("/", "_") + ".csv"), "w", encoding="utf-8") as f:
                f.write("timestamp,open,high,low,close,volume\n")
                for k in range(n):
                    if sym == "SOL/USD" and 9000 <= k < 9960:
                        continue
                    f.write(f"{s.t[k]},{s.o[k]},{s.h[k]},{s.l[k]},{s.c[k]},1\n")
        out = os.path.join(d, "report")
        frozen = os.path.join(d, "frozen.json")
        cmd = [sys.executable, os.path.join(HERE, "run_backtest.py"), "--data", d, "--out", out, "--quick",
               "--train-months", "6", "--test-months", "3", "--frozen-file", frozen]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        self.assertEqual(res.returncode, 0, res.stderr[-3000:])
        import json
        r = json.load(open(os.path.join(out, "results.json"), encoding="utf-8"))
        sol = r["data"]["quality"]["SOL/USD"]
        self.assertEqual(sol["longest_gap_hours"], 960)
        self.assertLess(r["data"]["quality"]["all_coins_hours"], r["data"]["quality"]["timeline_hours"])
        self.assertIn("swing", r["reproduce_round3"]["100"])
        for kind in ("swing", "trend"):
            for cash in ("100", "1000"):
                folds = r["walk_forward"][kind][cash]["folds"]
                self.assertTrue(folds)
                for f in folds:
                    self.assertLessEqual(f["train"][1], f["test"][0])     # never trades on its training data
        m = r["swing_diagnosis"]["1000"]["whole_period"]["metrics"]
        self.assertAlmostEqual(m["gross_pnl_usd"] - m["fees_usd"] - m["spread_slippage_usd"], m["net_pnl_usd"], delta=0.05)
        self.assertTrue(os.path.exists(frozen))
        self.assertIn("buy_and_hold", r["per_coin"]["100"]["whole_period"]["BTC/USD"])
        report = open(os.path.join(out, "report.md"), encoding="utf-8").read()
        self.assertIn("Gaps of 3 days or more", report)
        # a second run must not overwrite the frozen settings
        before = open(frozen, encoding="utf-8").read()
        subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        self.assertEqual(open(frozen, encoding="utf-8").read(), before)
        # and evaluating them refuses: there is no data after the freeze yet
        ev = subprocess.run(cmd[:2] + ["--data", d, "--out", out, "--evaluate-frozen", "--frozen-file", frozen],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertNotEqual(ev.returncode, 0)
        self.assertIn("days of data after", ev.stderr + ev.stdout)
        # pretend the freeze happened 4 months before the data ends: now it evaluates
        fz = json.load(open(frozen, encoding="utf-8"))
        fz["frozen_at_ts"] -= 120 * 86400
        json.dump(fz, open(frozen, "w", encoding="utf-8"))
        ev = subprocess.run(cmd[:2] + ["--data", d, "--out", out, "--evaluate-frozen", "--frozen-file", frozen],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(ev.returncode, 0, ev.stderr[-2000:])
        e = json.load(open(os.path.join(out, "frozen_evaluation.json"), encoding="utf-8"))
        self.assertIn("swing: frozen", e["results"]["100"])
        self.assertIn("buy and hold BTC/USD", e["results"]["1000"])


class LiveVsHourly(unittest.TestCase):
    """Documented in README.md, "Hourly backtest vs the live bot"."""

    def test_cooldown_in_bars(self):
        s = flat_series("SOL/USD", 80)
        set_bar(s, 30, l=98.0, c=98.5)          # buy
        set_bar(s, 31, h=101.0, c=100.0)        # sell at the bounce
        set_bar(s, 32, l=98.0, c=98.5)          # dips again the next hour
        hours = lambda r: [(t.entry_t - s.t[0]) // 3600 for t in r.trades]  # noqa: E731
        self.assertEqual(hours(run([s], swing=E.Swing(), costs=NO_COSTS, cash=10_000)), [30, 32])
        self.assertEqual(hours(run([s], swing=E.Swing(cooldown_bars=0), costs=NO_COSTS, cash=10_000)), [30, 32])
        self.assertEqual(hours(run([s], swing=E.Swing(cooldown_bars=2), costs=NO_COSTS, cash=10_000)), [30])

    def test_hourly_backtest_tracks_20_second_replay(self):
        """Same price path, live rules every 20 s vs hourly candles: trade count and net profit
        stay within 15%. Win rate is NOT compared: many bounce sales end within cents of
        break-even, so it swings between the two."""
        import granularity as G
        for seed in (1, 3, 5):
            r = G.compare(seed, days=60)
            self.assertGreater(r["live_trades"], 20)
            self.assertLessEqual(abs(r["backtest_trades"] - r["live_trades"]), 0.15 * r["live_trades"], r)
            self.assertLessEqual(abs(r["backtest_net"] - r["live_net"]), 0.15 * abs(r["live_net"]), r)

    def test_minimum_bounce_sale_loses_after_costs(self):
        """With default costs, a sale at exactly the 0.6% minimum bounce is a small loss."""
        c = E.Costs()
        buy = 100 * (1 + c.adverse)
        coins = 1000 / buy * (1 - c.fee)
        sale = coins * buy * 1.006 * (1 - c.adverse) * (1 - c.fee)
        self.assertLess(sale - 1000, 0)


class Audit(unittest.TestCase):
    """The backtest's money math, checked against first principles."""

    def setUp(self):
        self.series = [gbm(sym, 6000, 20 + i) for i, sym in enumerate(["BTC/USD", "ETH/USD", "SOL/USD"])]

    def test_net_equals_gross_minus_fees_minus_spread_exactly(self):
        r = run(self.series, swing=E.Swing(), trend=E.Trend(), costs=E.Costs(), cash=1000)
        self.assertGreater(len(r.trades), 50)
        for t in r.trades:
            self.assertAlmostEqual(t.gross - t.fees - t.slip_cost, t.pnl, places=9)
            self.assertGreaterEqual(t.fees, 0)

    def test_spread_and_slippage_match_the_cost_model(self):
        """Per trade, spread+slippage = adverse x (buy value + sale value), give or take
        quantity rounding (none here)."""
        c = E.Costs()
        r = run(self.series, swing=E.Swing(), costs=c, cash=1000)
        for t in r.trades:
            buy_value = t.cost                               # dollars in at the ask
            sale_value = (t.proceeds) / (1 - c.fee)          # before the sale fee
            expected = buy_value * c.adverse / (1 + c.adverse) + sale_value * c.adverse / (1 - c.adverse)
            self.assertAlmostEqual(t.slip_cost, expected, delta=expected * 1e-6 + 1e-9)

    def test_cash_is_conserved(self):
        """End equity = start + closed trades' profit + (open positions' value - their cost),
        to the cent, with both bots sharing one account."""
        for end in (self.series[0].t[-1], self.series[0].t[3333]):
            r = run(self.series, swing=E.Swing(), trend=E.Trend(), costs=E.Costs(), cash=1000, end=end)
            books = 1000 + sum(t.pnl for t in r.trades) + r.open_value - r.open_cost
            self.assertAlmostEqual(r.end_equity, books, places=6)

    def test_zero_costs_means_net_equals_gross(self):
        r = run(self.series, swing=E.Swing(), costs=NO_COSTS, cash=1000)
        for t in r.trades:
            self.assertAlmostEqual(t.pnl, t.gross, places=9)
            self.assertAlmostEqual(t.fees, 0, places=12)

    def test_buy_and_hold(self):
        s = flat_series("BTC/USD", 100)
        for i in range(50, 100):
            set_bar(s, i, o=110.0, h=110.0, l=110.0, c=110.0)
        m = E.buy_and_hold(s, NO_COSTS, cash=1000)
        self.assertAlmostEqual(m["end_equity"], 20 + 980 * 1.1, places=2)
        c = E.Costs()
        m2 = E.buy_and_hold(s, c, cash=1000)
        got = 980 / (100 * (1 + c.adverse)) * (1 - c.fee)
        self.assertAlmostEqual(m2["end_equity"], round(20 + got * 110 * (1 - c.adverse) * (1 - c.fee), 2), places=2)

    def test_metrics_gross_and_cost_per_trade(self):
        r = run(self.series, swing=E.Swing(), costs=E.Costs(), cash=1000)
        m = E.metrics(r)
        self.assertAlmostEqual(m["gross_pnl_usd"], round(sum(t.gross for t in r.trades), 2), places=1)
        self.assertAlmostEqual(m["gross_expectancy_pct"] - m["cost_per_trade_pct"], m["expectancy_pct"], places=2)


class Gaps(unittest.TestCase):
    """A coin missing data must not glue the two sides of a gap together, for it or others."""

    def two_coins_with_gap(self):
        a, b = gbm("BTC/USD", 2000, 31), gbm("SOL/USD", 2000, 32)
        keep = [i for i in range(2000) if not 800 <= i < 1300]            # SOL: 500-hour hole
        b = E.Series("SOL/USD", [b.t[i] for i in keep], [b.o[i] for i in keep], [b.h[i] for i in keep],
                     [b.l[i] for i in keep], [b.c[i] for i in keep])
        return a, b

    def test_align_keeps_every_hour_and_marks_the_gap(self):
        a, b = self.two_coins_with_gap()
        x, y = E.align([a, b])
        self.assertEqual(len(x.t), 2000)                                  # BTC loses nothing
        self.assertEqual(sum(v is None for v in y.c), 500)
        q = E.data_quality([x, y])
        self.assertEqual(q["SOL/USD"]["longest_gap_hours"], 500)
        self.assertEqual(q["SOL/USD"]["gaps"][0]["hours"], 500)
        self.assertEqual(q["all_coins_hours"], 1500)

    def test_averages_never_span_a_gap(self):
        _, b = self.two_coins_with_gap()
        _, y = E.align([gbm("BTC/USD", 2000, 31), b])
        ind = E.Indicators(y)
        for i in range(1300, 1323):
            self.assertIsNone(ind.avg24[i])                               # rebuilding after the hole
        self.assertIsNotNone(ind.avg24[1323])

    def test_no_trading_in_the_gap_and_stop_on_reopen(self):
        s = flat_series("SOL/USD", 200)
        set_bar(s, 30, l=98.0, c=98.5)                                    # buy
        for i in range(31, 100):                                          # then the data disappears
            s.o[i] = s.h[i] = s.l[i] = s.c[i] = None
        set_bar(s, 100, o=80.0, h=81.0, l=79.0, c=80.0)                   # reopens far lower
        r = run([s], swing=E.Swing(dollars=1000), costs=NO_COSTS, cash=10_000)
        self.assertEqual(len(r.trades), 1)
        self.assertEqual(r.trades[0].exit_t, s.t[100])                    # sold on the first bar back
        self.assertAlmostEqual(r.trades[0].pnl, 1000 / 98.5 * 80 - 1000, places=9)

    def test_other_coins_keep_trading_through_one_coins_gap(self):
        a, b = self.two_coins_with_gap()
        x, y = E.align([a, b])
        r = run([x, y], swing=E.Swing(), costs=E.Costs(), cash=1000)
        btc_in_gap = [t for t in r.trades if t.symbol == "BTC/USD" and x.t[800] <= t.entry_t < x.t[1300]]
        sol_in_gap = [t for t in r.trades if t.symbol == "SOL/USD" and x.t[800] <= t.entry_t < x.t[1300]]
        self.assertTrue(btc_in_gap)
        self.assertFalse(sol_in_gap)


class ResearchOptions(unittest.TestCase):
    def test_confirm_waits_for_the_turn(self):
        s = flat_series("SOL/USD", 60)
        set_bar(s, 30, l=97.5, c=97.6)            # dips below the 98.5 level...
        set_bar(s, 31, l=97.0, c=97.2)            # ...keeps falling
        set_bar(s, 32, l=97.1, c=97.8)            # turns up, still below the level
        set_bar(s, 45, h=103.0)                   # later rally closes both positions
        plain = run([s], swing=E.Swing(), costs=NO_COSTS, cash=10_000)
        conf = run([s], swing=E.Swing(confirm=True), costs=NO_COSTS, cash=10_000)
        first = lambda r: (r.trades[0].entry_t - s.t[0]) // 3600 if r.trades else None  # noqa: E731
        self.assertEqual(first(plain), 30)
        self.assertEqual(first(conf), 33)          # buys at the open after the turn-up hour


if __name__ == "__main__":
    unittest.main()
