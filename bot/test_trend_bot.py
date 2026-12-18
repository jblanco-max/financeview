"""Offline tests: fake prices and a fake paper account. Run: python -m unittest"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import trend_bot as tb

NOW = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)


def bars(closes, start=None):
    """Daily candles ending yesterday, plus one unfinished candle for today."""
    start = start or NOW.replace(hour=0) - timedelta(days=len(closes))
    out = [NS(timestamp=start + timedelta(days=i), close=c) for i, c in enumerate(closes)]
    out.append(NS(timestamp=NOW.replace(hour=0), close=closes[-1] * 10))  # unfinished, must be ignored
    return out


class FakeData:
    def __init__(self, series):
        self.series = series
        self.requests = []

    def get_crypto_bars(self, req):
        self.requests.append(req)
        return NS(data={s: bars(c) for s, c in self.series.items()})


class FakeAccount:
    def __init__(self, prices):
        self.prices, self.orders = prices, {}

    def submit_order(self, req):
        price = self.prices[req.symbol]
        qty = req.qty if req.qty is not None else round(req.notional / price, 6)
        oid = f"o{len(self.orders)}"
        self.orders[oid] = NS(status="filled", filled_qty=qty, filled_avg_price=price, req=req)
        return NS(id=oid)

    def get_order_by_id(self, oid):
        return self.orders[oid]

    def get_open_position(self, symbol):
        raise LookupError  # fall back to the recorded size


FLAT = [100.0] * 20


class TrendBotTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.journal = os.path.join(self.dir, "trades.json")
        tb.LOGFILE = os.path.join(self.dir, "bot.log")
        os.environ.pop("SITE_REPO", None)

    def trades(self):
        with open(self.journal) as f:
            return json.load(f)["trades"]

    def run_bot(self, series, prices, dry=False, now=NOW):
        acct = FakeAccount(prices)
        tb.run(FakeData(series), acct, dry_run=dry, now=now, journal_path=self.journal)
        return acct

    def test_cross_up_buys_once(self):
        series = {"BTC/USD": FLAT + [110.0], "ETH/USD": FLAT + [99.0], "SOL/USD": FLAT[:10]}
        acct = self.run_bot(series, {"BTC/USD": 110.0})
        t = self.trades()
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["symbol"], t[0]["status"], t[0]["side"]), ("BTC", "open", "long"))
        self.assertAlmostEqual(t[0]["size"] * t[0]["entry"], tb.DOLLARS_PER_TRADE, delta=1)
        self.assertIn("crossing above", t[0]["reason"])
        order = next(iter(acct.orders.values())).req
        self.assertEqual(order.notional, tb.DOLLARS_PER_TRADE)
        # Running again the same day must not buy a second time.
        self.run_bot(series, {"BTC/USD": 110.0})
        self.assertEqual(len(self.trades()), 1)

    def test_already_above_average_is_not_a_cross(self):
        self.run_bot({"BTC/USD": FLAT[:-1] + [110.0, 111.0]}, {})
        self.assertEqual(self.trades(), [])

    def test_close_below_average_sells(self):
        self.run_bot({"BTC/USD": FLAT + [101.0]}, {"BTC/USD": 101.0})
        self.run_bot({"BTC/USD": FLAT + [101.0, 100.5, 99.0]}, {"BTC/USD": 99.0})
        t = self.trades()[0]
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["exit"], 99.0)
        self.assertIn("below its 20-day average", t["exitReason"])

    def test_safety_stop(self):
        self.run_bot({"BTC/USD": FLAT + [110.0]}, {"BTC/USD": 110.0})
        action, reason = tb.decide("BTC", FLAT + [150.0, 100.0], {"entry": 110.0})
        self.assertEqual(action, "sell")
        self.assertIn("safety stop", reason)

    def test_dry_run_places_nothing(self):
        acct = self.run_bot({"BTC/USD": FLAT + [110.0]}, {"BTC/USD": 110.0}, dry=True)
        self.assertEqual(acct.orders, {})
        self.assertEqual(self.trades(), [])

    def test_unfinished_candle_ignored(self):
        closes = tb.finished_closes(bars([1.0, 2.0, 3.0]), NOW)
        self.assertEqual(closes, [1.0, 2.0, 3.0])


if __name__ == "__main__":
    unittest.main()
