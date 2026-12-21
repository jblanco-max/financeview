"""Tests for the cost-aware gate, features, ML validation and the model registry.
Run from the repo root: python -m pytest backtest"""
import math
import os
import random
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import engine as E  # noqa: E402
from dataclasses import replace  # noqa: E402
import features as F  # noqa: E402
import models as M  # noqa: E402
import validate as V  # noqa: E402
from test_backtest import gbm  # noqa: E402

T0 = 1_640_995_200
OPEN = E.Costs(max_trade_pct=100, max_coin_pct=100, max_total_pct=100)


def planted(symbol, n, seed, hour=5):
    """A random walk, except every day at `hour` UTC it dips about 3% and then rebounds
    6% the next hour: a real, learnable edge hidden among ordinary dips."""
    rnd = random.Random(seed)
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    p = 100.0
    for i in range(n):
        ts = T0 + i * E.HOUR
        op = p
        if (ts // E.HOUR) % 24 == hour:
            lo, p = op * 0.965, op * 0.975
            hi = op * 1.001
        elif (ts // E.HOUR) % 24 == hour + 1:
            lo, hi, p = op * 0.998, op * 1.07, op * 1.05
        else:
            path = [op]
            for _ in range(4):
                p *= math.exp(rnd.gauss(0, 0.004))
                path.append(p)
            hi, lo = max(path), min(path)
        t.append(ts)
        o.append(op)
        h.append(max(hi, op, p))
        l.append(min(lo, op, p))
        c.append(p)
    return E.Series(symbol, t, o, h, l, c)


class Gate(unittest.TestCase):
    def test_refused_entries_are_recorded_and_not_traded(self):
        s = gbm("SOL/USD", 3000, 3)
        ind = [E.Indicators(s)]
        r_all = E.simulate([s], ind, swing=E.Swing(), costs=OPEN, cash=1e6)
        r_none = E.simulate([s], ind, swing=E.Swing(), costs=OPEN, cash=1e6,
                            gate=lambda k, i, fill: (False, {"reason": "test"}))
        self.assertTrue(r_all.trades)
        self.assertEqual(r_none.trades, [])
        self.assertGreaterEqual(len(r_none.rejected), len(r_all.trades))
        k, i, fill, info = r_none.rejected[0]
        self.assertEqual(info["reason"], "test")

    def test_cost_model(self):
        c = E.Costs()
        cm = M.CostModel(c)
        self.assertAlmostEqual(cm.fixed(), 2 * 0.0025 + 2 * c.adverse)        # 0.8% round trip
        self.assertAlmostEqual(cm.total({"vol24": 0.01}), cm.fixed() + 0.0025)
        self.assertGreater(cm.total({"vol24": 0.03}), cm.total({"vol24": 0.01}))  # fast market: wider margin


class Features(unittest.TestCase):
    def test_features_never_look_ahead(self):
        a = gbm("BTC/USD", 6000, 11)
        b = gbm("BTC/USD", 6000, 11)
        cut = 5500
        for arr in (b.o, b.h, b.l, b.c):
            for i in range(cut, 6000):
                arr[i] *= 2.0                                                  # change only the future
        fa = F.compute(a, E.Indicators(a), F.Extra(a), cut - 1, a.t[cut], a.o[cut])
        fb = F.compute(b, E.Indicators(b), F.Extra(b), cut - 1, b.t[cut], a.o[cut])
        self.assertEqual(fa, fb)

    def test_gap_makes_features_missing_not_guessed(self):
        s = gbm("SOL/USD", 3000, 12)
        for i in range(1988, 1996):
            s.o[i] = s.h[i] = s.l[i] = s.c[i] = None
        ind, ex = E.Indicators(s), F.Extra(s)
        f = F.compute(s, ind, ex, 2015, s.t[2016], s.o[2016])
        self.assertIsNone(f["ret_24h"])          # the price 24h ago (hour 1991) is missing
        self.assertIsNone(f["dip_pct"])          # the 24h average's window has missing hours
        self.assertIsNone(f["vol24"])
        self.assertIsNone(f["drawdown_30d"])     # the 30-day high's window has missing hours
        self.assertIsNotNone(f["ret_1h"])        # both prices exist: a real number

    def test_labels_match_the_engine_exactly(self):
        s = gbm("ETH/USD", 4000, 13)
        ind = [E.Indicators(s)]
        r = E.simulate([s], ind, swing=E.Swing(dollars=1000), costs=E.Costs(max_trade_pct=100, max_coin_pct=100,
                       max_total_pct=100), cash=1e9, keep_curve=False)
        rows, _ = F.candidates([s], ind, E.Swing(), E.Costs())
        by_t = {x["t"]: x for x in rows}
        self.assertGreater(len(r.trades), 30)
        for t in r.trades:
            row = by_t[t.entry_t]
            self.assertAlmostEqual(row["net"], t.pnl / t.cost, places=9)
            self.assertEqual(row["exit_t"], t.exit_t)
            self.assertEqual(row["exit_reason"], t.exit_reason)

    def test_mfe_and_mae_bracket_the_result(self):
        s = gbm("BTC/USD", 3000, 14)
        rows, _ = F.candidates([s], [E.Indicators(s)], E.Swing(), E.Costs())
        for r in rows:
            self.assertLessEqual(r["mae"], r["gross"] + 1e-12)
            self.assertGreaterEqual(r["mfe"], r["gross"] - 1e-12)


class Validation(unittest.TestCase):
    def test_training_never_overlaps_the_test_window(self):
        s = gbm("SOL/USD", 20000, 15)
        ind = [E.Indicators(s)]
        rows, _ = F.candidates([s], ind, E.Swing(), E.Costs())
        for a, b in V.folds(s.t[0] + 200 * E.DAY, s.t[-1]):
            train = V.train_rows(rows, a)
            self.assertTrue(train)
            self.assertTrue(all(r["exit_t"] < a - V.EMBARGO_HOURS * 3600 for r in train))
            self.assertTrue(all(r["t"] < a for r in train))

    def test_no_edge_in_random_prices(self):
        """On a pure random walk, a model that finds skill is leaking the future."""
        series = [gbm(c, 22000, 20 + i) for i, c in enumerate(F.COINS)]
        ind = [E.Indicators(s) for s in series]
        rows, _ = F.candidates(series, ind, E.Swing(), E.Costs(), start=series[0].t[0] + 200 * E.DAY)
        res = V.walk_forward(M.LightGBM, rows, series, ind, E.Swing(), M.CostModel(E.Costs()), E.Costs(), 1000,
                             series[0].t[0] + 200 * E.DAY, series[0].t[-1])
        self.assertLess(abs(res["prediction"]["auc"] - 0.5), 0.04)

    def test_finds_a_real_planted_edge_and_beats_the_rules(self):
        series = [planted(c, 22000, 30 + i) for i, c in enumerate(F.COINS)]
        ind = [E.Indicators(s) for s in series]
        t0 = series[0].t[0] + 200 * E.DAY
        rows, _ = F.candidates(series, ind, E.Swing(), E.Costs(), start=t0)
        cm = M.CostModel(E.Costs())
        rules = V.walk_forward(M.Rules, rows, series, ind, E.Swing(), cm, E.Costs(), 1000, t0, series[0].t[-1])
        gbm_ = V.walk_forward(M.LightGBM, rows, series, ind, E.Swing(), cm, E.Costs(), 1000, t0, series[0].t[-1])
        self.assertGreater(gbm_["prediction"]["auc"], 0.6)
        self.assertGreater(gbm_["trading"]["total_return_pct"], rules["trading"]["total_return_pct"])
        self.assertGreater(gbm_["trading"]["net_pnl_usd"], 0)
        self.assertGreater(gbm_["prediction"]["brier_skill"], 0)


class ExitsAndExecution(unittest.TestCase):
    """Round 7: limit orders and time stops, held to the same exactness as everything else."""
    LIMIT = E.Costs(max_trade_pct=100, max_coin_pct=100, max_total_pct=100, limit_entries=True, limit_targets=True)

    def parity(self, cfg, costs, seed):
        s = gbm("ETH/USD", 5000, seed)
        ind = [E.Indicators(s)]
        r = E.simulate([s], ind, swing=replace(cfg, dollars=1000), costs=costs, cash=1e9, keep_curve=False)
        rows, _ = F.candidates([s], ind, cfg, costs)
        by_t = {x["t"]: x for x in rows}
        self.assertGreater(len(r.trades), 20)
        for t in r.trades:
            row = by_t[t.entry_t]
            self.assertAlmostEqual(row["net"], t.pnl / t.cost, places=9)
            self.assertEqual(row["exit_reason"], t.exit_reason)
            self.assertAlmostEqual(t.gross - t.fees - t.slip_cost, t.pnl, places=9)
        return r

    def test_labels_match_engine_with_limit_orders(self):
        r = self.parity(E.Swing(), self.LIMIT, 41)
        self.assertTrue(all(abs(t.slip_cost) < 1e-6 or t.exit_reason in ("stop", "trailing stop") for t in r.trades))

    def test_labels_match_engine_with_time_stop_and_other_exits(self):
        for i, cfg in enumerate([E.Swing(max_hours=24), E.Swing(tp=5.0), E.Swing(min_gain=1000.0),
                                 E.Swing(trail=2.0, tp=1000.0, min_gain=1000.0), E.Swing(sl=3.0)]):
            r = self.parity(cfg, E.Costs(max_trade_pct=100, max_coin_pct=100, max_total_pct=100), 50 + i)
            if cfg.max_hours:
                self.assertIn("time stop", {t.exit_reason for t in r.trades})
                self.assertTrue(all((t.exit_t - t.entry_t) / 3600 <= 24 for t in r.trades))

    def test_limit_order_needs_the_price_to_trade_through(self):
        s = E.Series("SOL/USD", [T0 + i * 3600 for i in range(60)], [100.0] * 60, [100.0] * 60, [100.0] * 60, [100.0] * 60)
        level = 98.5
        s.l[30] = level * (1 - 0.0004)            # touches, but only 4 bp through: no fill
        s.l[40] = level * (1 - 0.0006)            # 6 bp through: fills at the level
        r = E.simulate([s], [E.Indicators(s)], swing=E.Swing(), costs=self.LIMIT, cash=10_000)
        self.assertEqual(E.entry_fill(s, 30, level, self.LIMIT), (None, False))
        self.assertEqual(E.entry_fill(s, 40, level, self.LIMIT), (level, True))
        self.assertEqual(E.entry_fill(s, 30, level, E.Costs())[0], level)   # a market order would have filled
        s.h[41] = 101.0                                                      # let the limit buy exit
        r = E.simulate([s], [E.Indicators(s)], swing=E.Swing(), costs=self.LIMIT, cash=10_000)
        self.assertEqual((r.trades[0].entry_t - s.t[0]) // 3600, 40)         # the first fill is the trade-through

    def test_maker_fees_are_charged_exactly(self):
        s = E.Series("SOL/USD", [T0 + i * 3600 for i in range(60)], [100.0] * 60, [100.0] * 60, [100.0] * 60, [100.0] * 60)
        s.l[30], s.c[30] = 98.0, 98.5                   # buy limit at 98.5 fills
        s.h[31] = 101.0                                 # bounce: back to the 24h average, which includes the 98.5 close
        c = self.LIMIT
        r = E.simulate([s], [E.Indicators(s)], swing=E.Swing(dollars=1000), costs=c, cash=10_000)
        t = r.trades[0]
        target = (23 * 100 + 98.5) / 24                 # 99.9375, above 98.5 x 1.006
        coins = 1000 / 98.5 * (1 - c.maker_fee)
        self.assertAlmostEqual(t.pnl, coins * target * (1 - c.maker_fee) - 1000, places=9)
        self.assertAlmostEqual(t.slip_cost, 0.0, places=9)

    def test_cost_model_knows_limit_entries(self):
        self.assertLess(M.CostModel(self.LIMIT).fixed(), M.CostModel(E.Costs()).fixed())


class OrderRealism(unittest.TestCase):
    """Round 8: delays, expiry, queue/partial fills, missed fills, adverse selection."""
    BASE = dict(max_trade_pct=100, max_coin_pct=100, max_total_pct=100, limit_entries=True, limit_targets=True)

    def parity(self, costs, seed, cfg=E.Swing()):
        s = gbm("SOL/USD", 6000, seed)
        ind = [E.Indicators(s)]
        r = E.simulate([s], ind, swing=replace(cfg, dollars=1000), costs=costs, cash=1e9, keep_curve=False)
        rows, counts = F.candidates([s], ind, cfg, costs)
        self.assertGreater(len(r.trades), 15)
        prev_exit = -1
        for t in r.trades:
            # the engine's trade comes from the first signal after the previous trade closed
            # (signals while still holding can't be taken, even if their order would fill later)
            row = min((x for x in rows if x["fill_t"] == t.entry_t and x["t"] > prev_exit), key=lambda x: x["t"])
            prev_exit = t.exit_t
            self.assertAlmostEqual(row["net"], t.pnl / t.cost, places=9)
            self.assertEqual(row["exit_reason"], t.exit_reason)
            self.assertAlmostEqual(t.gross - t.fees - t.slip_cost, t.pnl, places=9)
        return r, counts

    def test_parity_with_every_realism_setting(self):
        for n, extra in enumerate([dict(delay_bars=1), dict(order_ttl_bars=3), dict(full_fill_bps=20),
                                   dict(miss_prob=0.3), dict(extra_adverse_bps=5),
                                   dict(delay_bars=1, order_ttl_bars=2, full_fill_bps=20, miss_prob=0.2,
                                        extra_adverse_bps=3, maker_fee=0.0025)]):
            self.parity(E.Costs(**self.BASE, **extra), 70 + n)
        self.parity(E.Costs(max_trade_pct=100, max_coin_pct=100, max_total_pct=100, delay_bars=1), 80)  # market, delayed

    def test_partial_fills_shrink_the_position_and_exits_finish_at_market(self):
        r, _ = self.parity(E.Costs(**self.BASE, full_fill_bps=50), 90)
        sizes = {round(t.cost, 6) for t in r.trades}
        self.assertTrue(any(c < 999.99 for c in sizes))                    # some buys only partly filled
        self.assertTrue(all(c <= 1000 + 1e-6 for c in sizes))

    def test_misses_and_expiry_mean_fewer_trades(self):
        _, c0 = self.parity(E.Costs(**self.BASE), 91)
        _, c1 = self.parity(E.Costs(**self.BASE, miss_prob=0.5), 91)
        self.assertGreater(c1["orders_missed_or_expired"], c0.get("orders_missed_or_expired", 0))
        s = gbm("SOL/USD", 6000, 91)
        ind = [E.Indicators(s)]
        n_ttl1 = len(E.simulate([s], ind, swing=E.Swing(), costs=E.Costs(**self.BASE), cash=1e6).trades)
        n_ttl4 = len(E.simulate([s], ind, swing=E.Swing(), costs=E.Costs(**self.BASE, order_ttl_bars=4), cash=1e6).trades)
        self.assertGreaterEqual(n_ttl4, n_ttl1)                             # a longer-lived order fills more often

    def test_misses_are_reproducible(self):
        a = F.candidates([gbm("SOL/USD", 4000, 92)], [E.Indicators(gbm("SOL/USD", 4000, 92))], E.Swing(),
                         E.Costs(**self.BASE, miss_prob=0.4))[1]
        b = F.candidates([gbm("SOL/USD", 4000, 92)], [E.Indicators(gbm("SOL/USD", 4000, 92))], E.Swing(),
                         E.Costs(**self.BASE, miss_prob=0.4))[1]
        self.assertEqual(a, b)

    def test_adverse_selection_and_higher_maker_fee_cost_money(self):
        s = gbm("SOL/USD", 6000, 93)
        ind = [E.Indicators(s)]
        def net(**kw):
            return E.simulate([s], ind, swing=E.Swing(dollars=1000), costs=E.Costs(**self.BASE, **kw), cash=1e6).end_equity
        self.assertLess(net(extra_adverse_bps=10), net())
        self.assertLess(net(maker_fee=0.0025), net())


class FrozenModelExecution(unittest.TestCase):
    """Round 8: comparing execution with identical, frozen model decisions."""

    @classmethod
    def setUpClass(cls):
        cls.series = [planted(c, 22000, 30 + i) for i, c in enumerate(F.COINS)]
        cls.ind = [E.Indicators(s) for s in cls.series]
        cls.t0, cls.t1 = cls.series[0].t[0] + 200 * E.DAY, cls.series[0].t[-1]
        cls.rows, _ = F.candidates(cls.series, cls.ind, E.Swing(), E.Costs(), start=cls.t0)
        cls.cm = M.CostModel(E.Costs())
        cls.scen = [("market", E.Costs()),
                    ("limit", E.Costs(limit_entries=True, limit_targets=True)),
                    ("limit stress", E.Costs(limit_entries=True, limit_targets=True, maker_fee=0.0025, delay_bars=1,
                                             full_fill_bps=40, miss_prob=0.3, extra_adverse_bps=5))]
        cls.res = V.execution_comparison(M.LightGBM, cls.rows, cls.series, cls.ind, E.Swing(), cls.cm, cls.scen,
                                         1000, cls.t0, cls.t1)

    def test_market_scenario_matches_the_normal_walk_forward(self):
        wf = V.walk_forward(M.LightGBM, self.rows, self.series, self.ind, E.Swing(), self.cm, E.Costs(), 1000,
                            self.t0, self.t1)
        self.assertEqual(self.res["market"]["trading"], wf["trading"])
        self.assertEqual(self.res["market"]["consistency"], wf["consistency"])

    def test_every_scenario_trades_only_signals_the_frozen_model_accepted(self):
        accepted = set()
        for a, b in V.folds(self.t0, self.t1 + 1):
            m = M.LightGBM()
            train = [r for r in V.train_rows(self.rows, a) if r["complete"]]
            if len(train) < 50:
                continue
            m.fit(train, self.cm)
            test = [r for r in self.rows if a <= r["t"] < b and r["complete"]]
            for r, p in zip(test, m.predict(test)):
                if p["take"]:
                    accepted.add((r["coin"], r["t"]))
        self.assertTrue(accepted)
        for label, _ in self.scen:
            n = sum(f["trades"] for f in self.res[label]["folds"])
            self.assertGreater(n, 0)
            self.assertLessEqual(n, len(accepted))     # never more trades than accepted signals

    def test_stress_costs_money_and_frequency_is_reported(self):
        m, st = self.res["limit"]["trading"], self.res["limit stress"]["trading"]
        # Missed fills can skip losing trades, so the total isn't guaranteed to fall;
        # the cost of each trade that does happen is.
        self.assertGreater(st["cost_per_trade_pct"], m["cost_per_trade_pct"])
        self.assertLessEqual(st["trades"], m["trades"] * 1.05)
        for lb, _ in self.scen:
            t = self.res[lb]["trading"]
            self.assertIsNotNone(t["trades_per_month"])
            self.assertAlmostEqual(t["trades_per_month"], t["trades"] / (t["years"] * 12), delta=0.02)


class Registry(unittest.TestCase):
    def setUp(self):
        import registry as R
        self.R = R
        self.old = R.MODELS
        R.MODELS = tempfile.mkdtemp()

    def tearDown(self):
        self.R.MODELS = self.old

    def fake(self, ret, trades, skill):
        return {"trading": {"total_return_pct": ret, "trades": trades, "net_pnl_usd": ret * 10},
                "prediction": {"brier_skill": skill}}

    def test_never_promotes_a_failed_or_unreviewed_model(self):
        rules = self.fake(-20, 500, None)
        bad = self.R.register(M.CostAware(), "cost-aware", self.fake(-5, 100, 0.01), rules, {}, F.FEATURES)
        good = self.R.register(M.CostAware(), "cost-aware", self.fake(8, 100, 0.02), rules, {}, F.FEATURES)
        self.assertEqual(bad["status"], "candidate")
        self.assertEqual(good["status"], "validated")
        self.assertFalse(self.R.promote(bad["id"], reviewed=True)[0])            # failed checks
        self.assertFalse(self.R.promote(good["id"], reviewed=False)[0])          # nobody reviewed it
        self.assertIsNone(self.R.promoted("cost-aware"))
        self.assertTrue(self.R.promote(good["id"], reviewed=True, note="test")[0])
        self.assertEqual(self.R.promoted("cost-aware")["id"], good["id"])

    def test_promoting_a_new_version_retires_the_old_one_and_keeps_history(self):
        rules = self.fake(-20, 500, None)
        a = self.R.register(M.CostAware(), "cost-aware", self.fake(8, 100, 0.02), rules, {}, F.FEATURES)
        b = self.R.register(M.CostAware(), "cost-aware", self.fake(9, 100, 0.02), rules, {}, F.FEATURES)
        self.R.promote(a["id"], reviewed=True)
        self.R.promote(b["id"], reviewed=True)
        st = {v["id"]: v["status"] for v in self.R.load()["versions"]}
        self.assertEqual(st, {a["id"]: "retired", b["id"]: "promoted"})
        self.assertIsInstance(self.R.load_model(a["id"]), M.CostAware)


if __name__ == "__main__":
    unittest.main()
