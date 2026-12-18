"""Offline tests for the swing bot: fake hourly prices and a fake paper account."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import swing_bot as sb
import trend_bot as tb

NOW = datetime(2026, 12, 18, 18, 30, tzinfo=timezone.utc)


def hourly(closes):
    start = NOW.replace(minute=0) - timedelta(hours=len(closes))
    out = [NS(timestamp=start + timedelta(hours=i), close=c) for i, c in enumerate(closes)]
    out.append(NS(timestamp=NOW.replace(minute=0), close=closes[-1] * 10))  # unfinished, ignored
    return out


class FakeData:
    def __init__(self, series):
        self.series = series

    def get_crypto_bars(self, req):
        return NS(data={s: hourly(c) for s, c in self.series.items()})


class FakeAccount:
    def __init__(self, prices, holding=None):
        self.prices, self.orders, self.holding = prices, {}, holding or {}

    def submit_order(self, req):
        price = self.prices[req.symbol]
        qty = req.qty if req.qty is not None else round(req.notional / price, 6)
        oid = f"o{len(self.orders)}"
        self.orders[oid] = NS(status="filled", filled_qty=qty, filled_avg_price=price, req=req)
        return NS(id=oid)

    def get_order_by_id(self, oid):
        return self.orders[oid]

    def get_open_position(self, symbol):
        if symbol not in self.holding:
            raise LookupError(symbol)
        qty, price = self.holding[symbol]
        return NS(qty=str(qty), qty_available=str(qty), market_value=str(qty * price))


class SwingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        tb.LOGFILE = os.path.join(self.dir, "bot.log")
        self.journal = os.path.join(self.dir, "trades.json")

    def trades(self):
        return json.load(open(self.journal))["trades"]

    def go(self, btc, price, account=None):
        data = FakeData({"BTC/USD": btc, "ETH/USD": [100] * 30, "SOL/USD": [100] * 30})
        acct = account or FakeAccount({"BTC/USD": price, "ETH/USD": 100, "SOL/USD": 100})
        sb.run(data, acct, dry_run=False, now=NOW, journal_path=self.journal)
        return acct

    def test_dip_buys_then_take_profit_sells(self):
        self.go([100] * 24 + [97.5], 97.5)              # 2.4% below the average: buy
        t = self.trades()
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["bot"], t[0]["status"]), ("Swing bot", "open"))
        self.go([100] * 24 + [97.5, 99.6], 99.6)        # +2.2% from the buy: take profit
        t = self.trades()[0]
        self.assertEqual(t["status"], "closed")
        self.assertIn("taking profit", t["exitReason"])

    def test_no_dip_no_trade(self):
        self.go([100] * 24 + [99.2], 99.2)
        self.assertEqual(self.trades(), [])

    def test_safety_stop(self):
        self.go([100] * 24 + [97.5], 97.5)
        self.go([100] * 24 + [97.5, 93.0], 93.0)
        self.assertIn("safety stop", self.trades()[0]["exitReason"])

    def test_bounce_to_average_sells_only_above_fees(self):
        self.go([100] * 24 + [97.0], 97.0)
        self.go([97.0] * 24 + [97.2], 97.2)             # at the average but only +0.2%: hold
        self.assertEqual(self.trades()[0]["status"], "open")
        self.go([97.0] * 24 + [97.7], 97.7)             # at/above average and +0.7%: sell
        self.assertIn("Bounced back", self.trades()[0]["exitReason"])

    def test_one_position_per_coin(self):
        self.go([100] * 24 + [97.5], 97.5)
        self.go([100] * 24 + [97.5, 97.4], 97.4)
        self.assertEqual(len(self.trades()), 1)

    def test_trend_position_does_not_block_swing_buy(self):
        # The trend bot already holds 0.02 BTC, and the log knows it.
        json.dump({"mode": "paper", "sample": False, "startingBalance": 10000, "trades": [
            {"id": "t1", "bot": "Trend bot", "symbol": "BTC", "side": "long", "size": 0.02, "entry": 100.0,
             "exit": None, "fees": 0, "openedAt": "2026-12-17T00:00:00Z", "closedAt": None,
             "status": "open", "reason": "x", "exitReason": ""}]}, open(self.journal, "w"))
        acct = FakeAccount({"BTC/USD": 97.5, "ETH/USD": 100, "SOL/USD": 100}, holding={"BTCUSD": (0.02, 97.5)})
        self.go([100] * 24 + [97.5], 97.5, acct)
        self.assertEqual(len(self.trades()), 2)

    def test_untracked_holding_blocks_buy(self):
        acct = FakeAccount({"BTC/USD": 97.5, "ETH/USD": 100, "SOL/USD": 100}, holding={"BTCUSD": (20, 97.5)})
        self.go([100] * 24 + [97.5], 97.5, acct)
        self.assertEqual(self.trades(), [])
        self.assertEqual(acct.orders, {})


if __name__ == "__main__":
    unittest.main()
