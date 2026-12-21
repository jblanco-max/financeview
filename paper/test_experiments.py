"""Tests for the experimental XGBoost limit-order portfolio. Run: python -m pytest paper"""
import hashlib
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import experiments as X  # noqa: E402
import forward_test as FT  # noqa: E402
from test_forward import DAY, Base, RefuseAll, TakeAll  # noqa: E402


def digest(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest() if os.path.exists(path) else None


class ExpBase(Base):
    def setUp(self):
        super().setUp()
        d = os.path.dirname(FT.CONFIG)
        self.saved_x = (X.EXP_CONFIG, X.EXP_STATE, X.ALLOWED_MODELS)
        X.EXP_CONFIG, X.EXP_STATE = os.path.join(d, "exp.json"), os.path.join(d, "exp_state.json")
        X.ALLOWED_MODELS = ("xgboost", "take-all", "refuse-all")       # stand-ins for an XGBoost version

    def tearDown(self):
        X.EXP_CONFIG, X.EXP_STATE, X.ALLOWED_MODELS = self.saved_x
        super().tearDown()

    def lim(self, r, cash=1000.0):
        return next(p for p in r.experiments.ports if p.name == X.LIMIT_NAME and p.start_cash == cash)

    def twin(self, r, cash=1000.0):
        return next(p for p in r.experiments.ports if p.name == X.TWIN_NAME and p.start_cash == cash)


class Setup(ExpBase):
    def test_only_an_xgboost_version_you_name(self):
        X.ALLOWED_MODELS = ("xgboost",)
        v = self.pin(TakeAll(), "ml")
        with self.assertRaises(SystemExit):
            X.add(v, now=self.start)                                   # not XGBoost
        with self.assertRaises(SystemExit):
            X.add("no-such-version", now=self.start)

    def test_labeled_experimental_frozen_and_baselines_untouched(self):
        self.full_setup()
        before = (digest(FT.CONFIG), digest(FT.STATE))
        cfg = X.add(self.pin(TakeAll(), "ml"), now=self.start)
        self.assertTrue(cfg["experimental"] and cfg["model"]["experimental"])
        self.assertEqual((digest(FT.CONFIG), digest(FT.STATE)), before)
        with self.assertRaises(SystemExit):
            X.add(self.pin(TakeAll(), "ml"), now=self.start)           # frozen once set up


class Isolation(ExpBase):
    def test_baselines_identical_with_and_without_the_experiment(self):
        self.full_setup()
        plain = FT.Runner(self.data)
        self.run_days(plain, 5)
        base = {p.key: (p.trades, p.cash) for p in plain.ports}
        # same test again, now with the experiment running alongside
        os.remove(FT.STATE)
        os.remove(FT.JOURNAL)
        cfg = json.load(open(FT.CONFIG, encoding="utf-8"))
        cfg["started_ts"] = cfg["started_at"] = None
        FT.atomic_json(FT.CONFIG, cfg)
        X.add(self.pin(TakeAll(), "ml"), now=self.start)
        both = FT.Runner(self.data)
        self.run_days(both, 5)
        self.assertEqual({p.key: (p.trades, p.cash) for p in both.ports}, base)
        self.assertTrue(any(p.trades for p in both.experiments.ports))
        st = json.load(open(FT.STATE, encoding="utf-8"))
        self.assertFalse(any("XGBoost" in k for k in st["portfolios"]))     # separate books

    def test_runs_even_while_baselines_wait_and_never_before_its_own_clock(self):
        FT.setup(experimental_cost=self.pin(RefuseAll(), "cost-aware"), now=self.start, allow_partial=True)
        X.add(self.pin(TakeAll(), "ml"), now=self.start)
        r = FT.Runner(self.data)
        self.data.fail_bars = True                                     # no candles: nothing verified
        self.data.now = self.start
        r.tick(now=self.start)
        self.assertIsNone(r.experiments.cfg["started_ts"])
        self.assertFalse(any(p.trades or p.positions or p.orders if hasattr(p, "orders") else p.trades
                             for p in r.experiments.ports))
        self.data.fail_bars = False
        r.market.fetched_at = 0
        self.run_days(r, 4)
        self.assertIsNotNone(r.experiments.cfg["started_ts"])
        self.assertIsNone(r.cfg["started_ts"])                          # the partial baseline never starts
        self.assertTrue(all(not p.trades for p in r.ports))

    def test_model_that_wont_load_keeps_the_clock_stopped(self):
        self.full_setup()
        X.add(self.pin(TakeAll(), "ml"), now=self.start)
        cfg = json.load(open(X.EXP_CONFIG, encoding="utf-8"))
        cfg["model"]["version"] = "missing"
        FT.atomic_json(X.EXP_CONFIG, cfg)
        r = FT.Runner(self.data)
        self.run_days(r, 2)
        self.assertIsNone(r.experiments.cfg["started_ts"])
        self.assertTrue(any("won't load" in w for w in r.experiments.waiting))
        self.assertTrue(any(p.trades for p in r.ports))                 # baselines unaffected


class LimitExecution(ExpBase):
    def go(self, days=6, **execution):
        self.full_setup()
        X.add(self.pin(TakeAll(), "ml"), now=self.start)
        if execution:
            cfg = json.load(open(X.EXP_CONFIG, encoding="utf-8"))
            cfg["execution"].update(execution)
            FT.atomic_json(X.EXP_CONFIG, cfg)
        r = FT.Runner(self.data)
        end = self.run_days(r, days, step=600)
        return r, end

    def test_books_balance_and_fees_are_maker_on_limit_fills(self):
        r, end = self.go()
        lim, twin = self.lim(r), self.twin(r)
        self.assertGreater(len(lim.trades), 0)
        self.assertGreater(len(twin.trades), 0)
        prices = {c: self.data.price_at(c, end - 600) for c in FT.COINS}
        for p in (lim, twin):
            books = p.start_cash + sum(t["net"] for t in p.trades) + sum(
                x["qty"] * prices[c] - x["cost"] for c, x in p.positions.items())
            self.assertAlmostEqual(p.equity(prices), books, places=6)
            for t in p.trades:
                self.assertAlmostEqual(t["gross"] - t["fees"] - t["spread_slippage"], t["net"], places=6)
        # limit entries pay less per trade in fees than market entries
        fee = lambda p: sum(t["fees"] for t in p.trades) / sum(t["cost"] for t in p.trades)  # noqa: E731
        self.assertLess(fee(lim), fee(twin))

    def test_orders_expire_partially_fill_and_miss(self):
        r, _ = self.go(days=8, full_fill_bps=60.0, miss_prob=0.3, ttl_seconds=1200, trade_through_bps=40.0)
        st = self.lim(r).stats
        self.assertGreater(st["orders"], 0)
        self.assertGreater(st["expired"], 0)
        self.assertGreater(st["partial"], 0)
        self.assertGreater(st["missed_checks"], 0)
        self.assertLessEqual(st["filled"] + st["expired"], st["orders"])
        self.assertTrue(any(t["fill_fraction"] < 1 for t in self.lim(r).trades))

    def test_no_fill_before_the_delay(self):
        r, _ = self.go(delay_seconds=900)
        lim = self.lim(r)
        self.assertTrue(all(t["fill_fraction"] is not None for t in lim.trades))
        entries = [json.loads(x) for x in open(FT.JOURNAL, encoding="utf-8")]
        placed = {}
        for e in entries:
            if e.get("portfolio") != X.LIMIT_NAME or e.get("balance") != 1000.0:
                continue
            if e["type"] == "order_placed":
                placed[e["coin"]] = FT.datetime.fromisoformat(e["t"].replace("Z", "+00:00")).timestamp()
            elif e["type"] == "entry":
                t = FT.datetime.fromisoformat(e["t"].replace("Z", "+00:00")).timestamp()
                self.assertGreaterEqual(t - placed[e["coin"]], 900)

    def test_restart_resumes_experiment_books_and_working_orders(self):
        r, end = self.go(days=4)
        snap = {p.key: (len(p.trades), round(p.cash, 6), sorted(getattr(p, "orders", {}))) for p in r.experiments.ports}
        r2 = FT.Runner(self.data)
        self.assertEqual({p.key: (len(p.trades), round(p.cash, 6), sorted(getattr(p, "orders", {})))
                          for p in r2.experiments.ports}, snap)

    def test_summary_shows_the_experiment_labeled_with_pace(self):
        r, _ = self.go(days=3)
        s = json.load(open(FT.SUMMARY, encoding="utf-8"))
        x = s["experiment"]
        self.assertTrue(x["experimental"])
        self.assertEqual({p["execution"] for p in x["portfolios"]}, {"limit", "market"})
        self.assertTrue(all("trades_per_month" in p and p["annualized_return_pct"] is None for p in x["portfolios"]))
        self.assertTrue(all(p["annualized_return_pct"] is None for p in s["portfolios"]))   # under 30 days


if __name__ == "__main__":
    unittest.main()
