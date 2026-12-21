"""Tests for the paper forward test. Run from the repo root: python -m pytest paper"""
import json
import math
import os
import random
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "backtest"))

import forward_test as FT  # noqa: E402
import registry  # noqa: E402

DAY = 86400
T0 = 1_780_000_000 // 3600 * 3600


class RefuseAll:
    """A stand-in model that refuses every entry."""
    name = "refuse-all"
    needs_complete = False

    def predict(self, rows):
        return [{"p": 0.3, "edge": -0.01, "take": False} for _ in rows]


class TakeAll(RefuseAll):
    name = "take-all"

    def predict(self, rows):
        return [{"p": 0.6, "edge": 0.01, "take": True} for _ in rows]


class FakeData:
    """Hourly candles and latest trades from one random walk per coin, on a fake clock."""

    def __init__(self, days=260, seed=1):
        self.now = None
        self.fail_bars = False
        self.path = {}
        for k, c in enumerate(FT.COINS):
            rnd, p, pts = random.Random(seed + k), 100.0, []
            for i in range(days * 24 * 3):                       # 20-minute points
                p *= math.exp(rnd.gauss(0, 0.0045))
                pts.append(p)
            self.path[c] = pts

    def price_at(self, c, ts):
        return self.path[c][int((ts - T0) // 1200)]

    def get_crypto_bars(self, req):
        if self.fail_bars:
            raise ConnectionError("bars unavailable")
        start = int(req.start.timestamp()) // 3600 * 3600
        out = {}
        for c in FT.COINS:
            bars = []
            for h in range(max(start, T0), int(self.now) // 3600 * 3600, 3600):
                pts = [self.price_at(c, h + m * 1200) for m in range(3)]
                bars.append(NS(timestamp=datetime.fromtimestamp(h, timezone.utc), open=pts[0], high=max(pts),
                               low=min(pts), close=pts[-1]))
            out[c] = bars
        return NS(data=out)

    def get_crypto_latest_trade(self, req):
        ts = datetime.fromtimestamp(self.now, timezone.utc)
        return {c: NS(price=self.price_at(c, self.now), timestamp=ts) for c in FT.COINS}


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.saved = {k: getattr(FT, k) for k in ("CONFIG", "STATE", "JOURNAL", "SUMMARY", "LOG", "COMMIT_EVERY",
                                                  "LEARN_EVERY")}
        FT.CONFIG, FT.STATE = os.path.join(d, "config.json"), os.path.join(d, "state.json")
        FT.JOURNAL, FT.SUMMARY, FT.LOG = os.path.join(d, "journal.jsonl"), os.path.join(d, "summary.json"), os.path.join(d, "log")
        FT.COMMIT_EVERY = 10 ** 12                                   # no git in tests
        FT.LEARN_EVERY = 10 ** 12                                    # no background training in tests
        self.models_old = registry.MODELS
        registry.MODELS = os.path.join(d, "models")
        self.data = FakeData()
        self.start = T0 + 235 * DAY

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(FT, k, v)
        registry.MODELS = self.models_old

    def pin(self, model, kind):
        fake = {"trading": {"total_return_pct": 5, "trades": 100, "net_pnl_usd": 50}, "prediction": {"brier_skill": 0.01}}
        rules = {"trading": {"total_return_pct": -5, "trades": 300, "net_pnl_usd": -50}, "prediction": {}}
        return registry.register(model, kind, fake, rules, {}, [])["id"]

    def full_setup(self, cost=None, ml=None):
        """All four strategies runnable, so the evaluation clock can start."""
        return FT.setup(experimental_cost=self.pin(cost or RefuseAll(), "cost-aware"),
                        experimental_ml=self.pin(ml or TakeAll(), "ml"), now=self.start)

    def run_days(self, runner, days, step=1200):
        t = self.start
        while t < self.start + days * DAY:
            self.data.now = t
            runner.tick(now=t)
            t += step
        return t


class Isolation(Base):
    def test_never_touches_trading(self):
        src = open(os.path.join(HERE, "forward_test.py"), encoding="utf-8").read()
        for banned in ("TradingClient", "submit_order", "import broker", "keys.env", "trades.json"):
            self.assertNotIn(banned, src.replace("never creates an Alpaca trading client", ""))

    def test_runs_with_trading_client_booby_trapped(self):
        import alpaca.trading.client as tc
        orig = tc.TradingClient
        tc.TradingClient = lambda *a, **k: (_ for _ in ()).throw(AssertionError("trading client created"))
        try:
            self.full_setup()
            self.run_days(FT.Runner(self.data), 1)
        finally:
            tc.TradingClient = orig


class Setup(Base):
    def test_settings_are_frozen(self):
        cfg = FT.setup(now=self.start, allow_partial=True)
        with self.assertRaises(SystemExit):
            FT.setup(now=self.start + 10, allow_partial=True)
        self.assertEqual(json.load(open(FT.CONFIG, encoding="utf-8"))["set_up_at"], cfg["set_up_at"])
        FT.setup(now=self.start + 20, reset=True, allow_partial=True)   # explicit reset archives
        self.assertTrue(any(f.endswith(".old") for f in os.listdir(os.path.dirname(FT.CONFIG))))

    def test_setup_refuses_unless_all_four_can_run(self):
        """Round 6: verify all four portfolios before the evaluation clock."""
        with self.assertRaises(SystemExit) as e:
            FT.setup(now=self.start)
        self.assertIn("All four portfolios must be active", str(e.exception))
        self.assertFalse(os.path.exists(FT.CONFIG))

    def test_model_portfolios_stay_off_without_a_promoted_model(self):
        FT.setup(now=self.start, allow_partial=True)
        r = FT.Runner(self.data)
        off = {p.name: p.disabled for p in r.ports}
        self.assertIsNone(off["Original swing"])
        self.assertIn("no promoted", off["Cost-aware swing"])
        self.assertIn("no promoted", off["ML swing"])

    def test_experimental_pin_is_labeled(self):
        vid = self.pin(TakeAll(), "ml")
        cfg = FT.setup(experimental_ml=vid, now=self.start, allow_partial=True)
        self.assertTrue(cfg["models"]["ml"]["experimental"])
        FT.setup(experimental_ml=vid, now=self.start, reset=True, allow_partial=True)
        self.assertIsNone(FT.Runner(self.data).port("ML swing", 1000.0).disabled)


class Simulation(Base):
    def test_four_portfolios_trade_independently_and_books_balance(self):
        ml = self.pin(TakeAll(), "ml")
        ca = self.pin(RefuseAll(), "cost-aware")
        FT.setup(experimental_ml=ml, experimental_cost=ca, now=self.start)
        r = FT.Runner(self.data)
        end = self.run_days(r, 6)
        swing, trend, cost, mlp = r.ports[:4]                          # the $1,000 group
        self.assertGreater(len(swing.trades), 0)
        self.assertEqual(len(cost.trades), 0)                         # refuses everything
        self.assertGreater(len(cost.refused), 0)
        self.assertEqual(len(mlp.trades), len(swing.trades))          # takes everything: same as original
        prices = {c: self.data.price_at(c, end - 1200) for c in FT.COINS}
        for p in (swing, mlp):
            books = p.start_cash + sum(t["net"] for t in p.trades) + sum(
                x["qty"] * prices[c] - x["cost"] for c, x in p.positions.items())
            self.assertAlmostEqual(p.equity(prices), books, places=6)
        s = json.load(open(FT.SUMMARY, encoding="utf-8"))
        self.assertEqual([(p["name"], p["balance"]) for p in s["portfolios"]],
                         [(n, b) for b in FT.BALANCES for n in FT.NAMES])
        self.assertGreater(s["days_running"], 0)

    def test_refusals_recorded_once_per_hour_and_shadow_outcomes_resolve(self):
        self.full_setup()
        r = FT.Runner(self.data)
        self.run_days(r, 6, step=300)                                  # 5-minute checks
        cost = r.ports[2]
        hours = [(x["coin"], x["t"][:13]) for x in cost.refused]
        self.assertEqual(len(hours), len(set(hours)))
        resolved = [x for x in cost.refused if x["outcome"]]
        self.assertTrue(resolved)
        self.assertIn("net_pct", resolved[0]["outcome"])
        kinds = {json.loads(line)["type"] for line in open(FT.JOURNAL, encoding="utf-8")}
        self.assertTrue({"entry", "exit", "refused", "refused_outcome"} <= kinds)

    def test_overlapping_refusals_each_get_their_own_outcome(self):
        """ChatGPT round 6: two SOL refusals an hour apart, only the first got an outcome."""
        FT.setup(experimental_cost=self.pin(RefuseAll(), "cost-aware"), now=self.start, allow_partial=True)
        r = FT.Runner(self.data)
        port = r.ports[2]
        feats = {k: 0.0 for k in FT.F.FEATURES}
        t = self.start
        port.refuse("SOL/USD", 100.0, t, feats, {"p": 0.3, "edge": -0.01}, r.journal)
        port.refuse("SOL/USD", 99.0, t + 3600, feats, {"p": 0.3, "edge": -0.01}, r.journal)
        self.assertEqual(len(port.refused), 2)
        self.assertNotEqual(port.refused[0]["id"], port.refused[1]["id"])
        self.assertEqual(len(port.shadows), 2)                          # both followed
        port.shadow_tick("SOL/USD", 104.0, t + 7200, None, r.journal)  # past both 2% targets
        self.assertTrue(all(x["outcome"] for x in port.refused))
        self.assertEqual(port.shadows, {})
        ids = [json.loads(line)["id"] for line in open(FT.JOURNAL, encoding="utf-8") if '"refused_outcome"' in line]
        self.assertEqual(sorted(ids), sorted(x["id"] for x in port.refused))

    def test_entries_record_condition_prediction_and_extremes(self):
        self.full_setup()
        r = FT.Runner(self.data)
        self.run_days(r, 6)
        t = r.ports[3].trades[0]
        self.assertIsNotNone(t["condition"])
        self.assertEqual(t["p"], 0.6)
        self.assertLessEqual(t["mae_pct"], 0.0 + 1e-9)
        self.assertGreaterEqual(t["mfe_pct"], 0.0 - 1e-9)

    def test_restart_resumes_the_same_books(self):
        self.full_setup()
        r = FT.Runner(self.data)
        self.run_days(r, 3)
        before = {p.key: (round(p.cash, 6), len(p.trades), sorted(p.positions)) for p in r.ports}
        r2 = FT.Runner(self.data)
        after = {p.key: (round(p.cash, 6), len(p.trades), sorted(p.positions)) for p in r2.ports}
        self.assertEqual(before, after)

    def test_no_entries_on_stale_candles_but_exits_continue(self):
        self.full_setup()
        r = FT.Runner(self.data)
        self.run_days(r, 2)
        swing = r.ports[0]
        def entries():
            return sum(1 for line in open(FT.JOURNAL, encoding="utf-8")
                       if '"type": "entry"' in line and '"portfolio": "Original swing", "balance": 1000.0' in line)
        n_entries = entries()
        self.data.fail_bars = True                                     # candles stop updating
        self.start += 2 * DAY
        self.run_days(r, 2)
        n_after = entries()
        self.assertLessEqual(n_after - n_entries, len(FT.COINS))       # at most the first ~75 min
        self.assertFalse(swing.positions)                              # open trades still closed out


class Freshness(Base):
    def test_price_without_timestamp_is_not_fresh(self):
        """ChatGPT round 8: Market.prices accepted a quote with no timestamp."""
        class NoTs:
            def get_crypto_latest_trade(self, req):
                return {"BTC/USD": NS(price=100.0, timestamp=None),
                        "ETH/USD": NS(price=50.0, timestamp=datetime.fromtimestamp(T0, timezone.utc))}
        m = FT.Market(NoTs())
        self.assertEqual(m.prices(T0 + 10), {"ETH/USD": 50.0})


class Clock(Base):
    def test_clock_starts_only_when_all_four_are_verified_active(self):
        FT.setup(experimental_cost=self.pin(RefuseAll(), "cost-aware"), experimental_ml=self.pin(TakeAll(), "ml"),
                 now=self.start)
        r = FT.Runner(self.data)
        self.assertIsNone(json.load(open(FT.CONFIG, encoding="utf-8"))["started_ts"])
        self.data.fail_bars = True                                     # no candles: can't verify
        self.data.now = self.start
        r.tick(now=self.start)
        self.assertIsNone(r.cfg["started_ts"])
        self.assertTrue(any("no fresh hourly candles" in w for w in r.waiting))
        self.data.fail_bars = False
        r.market.fetched_at = 0
        self.data.now = self.start + 1200
        r.tick(now=self.start + 1200)
        self.assertEqual(r.cfg["started_ts"], self.start + 1200)
        self.assertEqual(json.load(open(FT.CONFIG, encoding="utf-8"))["started_ts"], self.start + 1200)
        s = json.load(open(FT.SUMMARY, encoding="utf-8"))
        self.assertTrue(s["clock_running"])

    def test_nothing_trades_before_the_clock_starts(self):
        """ChatGPT round 6 repro: with only BTC priced, Original swing and ML swing opened BTC
        positions at both balances while started_ts was still None."""
        self.full_setup()
        r = FT.Runner(self.data)
        self.data.now = self.start
        r.market.refresh(self.start)
        avg = r.market.context("BTC/USD", self.start)[4]
        r.market.prices = lambda now: {"BTC/USD": avg * 0.96}           # deep dip, BTC only
        before = {p.key: p.cash for p in r.ports}
        r.tick(now=self.start)
        self.assertIsNone(r.cfg["started_ts"])
        self.assertTrue(any("no live price for ETH/USD" in w for w in r.waiting))
        for p in r.ports:                                                # all eight instances untouched
            self.assertEqual(p.cash, before[p.key])
            self.assertEqual(p.positions, {})
            self.assertEqual(p.trades, [])
            self.assertEqual(p.refused, [])
            self.assertEqual(p.shadows, {})
            self.assertEqual(p.curve, [])
        self.assertFalse(os.path.exists(FT.JOURNAL) and open(FT.JOURNAL, encoding="utf-8").read().strip())
        self.assertFalse(json.load(open(FT.SUMMARY, encoding="utf-8"))["clock_running"])

    def test_partial_setup_never_starts_the_clock_or_trades(self):
        FT.setup(now=self.start, allow_partial=True)
        r = FT.Runner(self.data)
        self.run_days(r, 1)
        self.assertIsNone(r.cfg["started_ts"])
        self.assertTrue(all(not p.trades and not p.positions and not p.curve for p in r.ports))
        s = json.load(open(FT.SUMMARY, encoding="utf-8"))
        self.assertFalse(s["clock_running"])
        self.assertTrue(any("no promoted" in w for w in s["waiting_for"]))


class Balances(Base):
    def test_100_and_1000_portfolios_run_side_by_side(self):
        self.full_setup()
        r = FT.Runner(self.data)
        self.run_days(r, 6)
        big, small = r.port("Original swing", 1000.0), r.port("Original swing", 100.0)
        self.assertTrue(big.trades and small.trades)
        self.assertTrue(all(19.0 <= t["cost"] <= 21.0 for t in small.trades[:3]))    # 20% of about $100
        self.assertTrue(all(t["cost"] > 100 for t in big.trades[:3]))


if __name__ == "__main__":
    unittest.main()
