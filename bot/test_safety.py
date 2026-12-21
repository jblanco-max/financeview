"""Regression tests for the order and position safety fixes (broker.py, journal.py).

Each test names the defect it guards against. Run: python -m unittest   (or pytest)
"""
import json
import os
import tempfile
import unittest

import broker
import live_bots
import swing_bot as sb
import trend_bot as tb
from fake_alpaca import FakeAlpaca
from journal import TradeJournal


class Clock:
    """Fake time, so timeout tests don't wait a real minute."""
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        tb.LOGFILE = os.path.join(self.dir, "bot.log")
        broker.PENDING_FILE = os.path.join(self.dir, "pending_orders.json")
        self.journal_path = os.path.join(self.dir, "trades.json")
        self.journal = TradeJournal(self.journal_path)
        self.book = broker.OrderBook()
        self.acct = FakeAlpaca({"BTC/USD": 100.0, "ETH/USD": 50.0, "SOL/USD": 55.0})
        self.clock = Clock()
        for k in ("SWING_TRADE_DOLLARS", "SWING_TRADE_PCT_OF_EQUITY", "TREND_TRADE_DOLLARS",
                  "TREND_TRADE_PCT_OF_EQUITY", "MAX_TRADE_DOLLARS"):
            os.environ.pop(k, None)

    def buy(self, sym="SOL/USD", dollars=1500, bot="Trend bot"):
        return broker.buy(self.acct, self.journal, self.book, bot, sym, dollars, "test buy",
                          clock=self.clock, sleep=self.clock.sleep)

    def sell(self, trade, sym="SOL/USD"):
        return broker.sell(self.acct, self.journal, self.book, trade, sym, "test sell",
                           clock=self.clock, sleep=self.clock.sleep)

    def log(self):
        return open(tb.LOGFILE).read() if os.path.exists(tb.LOGFILE) else ""


class PartialClose(Base):
    def test_partial_sell_keeps_rest_open(self):
        """The reported defect: bought 27.272727 SOL, only 5 could be sold, whole trade
        was marked closed. Now the trade stays open with the 22.272727 left."""
        self.buy()
        t = self.journal.open_trades()[0]
        self.assertAlmostEqual(t["size"], 1500 / 55, places=6)           # 27.272727...
        self.acct.locked["SOLUSD"] = t["size"] - 5                         # only 5 available
        self.assertTrue(self.sell(t))
        t = self.journal.open_trades()[0]
        self.assertEqual(t["status"], "open")
        self.assertAlmostEqual(t["size"], 1500 / 55 - 5, places=6)
        self.assertEqual(len(t["exits"]), 1)
        self.assertAlmostEqual(t["exits"][0]["qty"], 5, places=9)
        self.assertIn("realizedPnl", t)
        self.assertIn("still open in the trade log", self.log())

        # The rest frees up and sells: now it closes, with the full size and average exit.
        self.acct.locked.clear()
        self.acct.prices["SOL/USD"] = 60.0
        self.assertTrue(self.sell(t))
        closed = self.journal.data["trades"][0]
        self.assertEqual(closed["status"], "closed")
        self.assertAlmostEqual(closed["size"], 1500 / 55, places=6)
        expected_exit = (5 * 55 + (1500 / 55 - 5) * 60) / (1500 / 55)
        self.assertAlmostEqual(closed["exit"], expected_exit, places=6)
        self.assertEqual(len(closed["exits"]), 2)

    def test_nothing_available_places_no_order_and_keeps_trade(self):
        self.buy()
        t = self.journal.open_trades()[0]
        self.acct.locked["SOLUSD"] = t["size"]
        self.assertFalse(self.sell(t))
        self.assertEqual(len(self.acct.submitted), 1)                     # only the buy
        self.assertEqual(self.journal.open_trades()[0]["status"], "open")

    def test_fee_dust_still_closes_fully(self):
        """A buy whose fee came out of the coins leaves a hair less than recorded: still a full close."""
        self.journal.open_trade("SOL/USD", "long", 10.0, 55.0, "x", "Trend bot", fees_estimated=True)
        self.acct.positions["SOLUSD"] = [9.975, 9.975]
        self.assertTrue(self.sell(self.journal.open_trades()[0]))
        self.assertEqual(self.journal.data["trades"][0]["status"], "closed")

    def test_record_exit_twice_on_closed_trade_refused(self):
        tid = self.journal.open_trade("SOL/USD", "long", 1.0, 55.0, "x", "Trend bot")
        self.journal.record_exit(tid, 1.0, 56.0, "done")
        with self.assertRaises(ValueError):
            self.journal.record_exit(tid, 1.0, 56.0, "again")


class NoGuessing(Base):
    def test_sell_with_position_outage_places_nothing(self):
        """The removed fallback: a failed position read used to sell the recorded size."""
        self.buy()
        t = self.journal.open_trades()[0]
        self.acct.position_outage = True
        with self.assertRaises(broker.BrokerUnavailable):
            self.sell(t)
        self.assertEqual(len(self.acct.submitted), 1)
        self.assertEqual(self.journal.open_trades()[0]["status"], "open")

    def test_buy_with_position_outage_places_nothing(self):
        """account_holds() used to answer 'no' on any error, letting a buy through."""
        self.acct.position_outage = True
        self.assertEqual(broker.reconcile(self.acct, self.journal, self.book, "SOL/USD").state, "unknown")
        with self.assertRaises(broker.BrokerUnavailable):
            self.buy()
        self.assertEqual(self.acct.submitted, [])

    def test_bot_level_outage_is_logged_not_crashed(self):
        self.acct.position_outage = True
        self.assertFalse(sb.act(self.acct, self.journal, "SOL/USD", "buy", "dip", None, self.book))
        self.assertIn("not trading it this check", self.log())
        self.assertEqual(self.acct.submitted, [])


class OrderRecovery(Base):
    def test_lost_reply_is_recovered_not_resent(self):
        """Order reached Alpaca but the reply timed out: no second order, recorded once."""
        self.acct.lose_reply = True
        self.assertFalse(self.buy())
        self.assertEqual(self.journal.open_trades(), [])
        self.assertEqual(len(self.book.orders), 1)
        self.acct.lose_reply = False
        # A new buy for the same coin is refused while the first is unresolved...
        with self.assertRaises(broker.DuplicateOrder):
            self.buy()
        # ...and the next check finds the order by its id and records it.
        self.assertTrue(broker.resolve_all(self.acct, self.journal, self.book, clock=self.clock))
        self.assertEqual(len(self.journal.open_trades()), 1)
        self.assertEqual(len(self.acct.submitted), 1)
        self.assertEqual(self.book.orders, [])

    def test_pending_order_survives_restart(self):
        self.acct.lose_reply = True
        self.buy()
        reloaded = broker.OrderBook()                                       # as after a restart
        self.assertEqual(len(reloaded.orders), 1)
        self.acct.lose_reply = False
        broker.resolve_all(self.acct, self.journal, reloaded, clock=self.clock)
        self.assertEqual(len(self.journal.open_trades()), 1)

    def test_request_that_never_arrived_is_dropped_after_a_while(self):
        self.acct.drop_request = True
        self.assertFalse(self.buy())
        self.assertFalse(broker.resolve_all(self.acct, self.journal, self.book, clock=self.clock))
        self.assertEqual(len(self.book.orders), 1)                         # too soon to give up
        self.clock.t += broker.LOST_AFTER
        broker.resolve_all(self.acct, self.journal, self.book, clock=self.clock)
        self.assertEqual(self.book.orders, [])
        self.assertEqual(self.journal.open_trades(), [])
        self.acct.drop_request = False
        self.assertTrue(self.buy())                                         # free to trade again

    def test_unfilled_order_is_cancelled_after_timeout(self):
        self.acct.fill_mode = "never"
        self.assertFalse(self.buy())
        order = next(iter(self.acct.orders.values()))
        self.assertEqual(order.status, "canceled")
        self.assertEqual(self.journal.open_trades(), [])
        self.assertEqual(self.book.orders, [])
        self.assertGreaterEqual(self.clock.t - 1_000_000, broker.FILL_TIMEOUT)

    def test_partial_fill_then_timeout_records_only_the_filled_part(self):
        self.acct.fill_mode = ("partial", 0.4)
        self.assertTrue(self.buy())
        t = self.journal.open_trades()[0]
        self.assertAlmostEqual(t["size"], 0.4 * 1500 / 55, places=6)
        self.assertIn("partly filled", self.log())

    def test_lookup_outage_leaves_order_pending(self):
        self.acct.lose_reply = True
        self.buy()
        self.acct.order_lookup_outage = True
        self.clock.t += 10 * broker.LOST_AFTER
        broker.resolve_all(self.acct, self.journal, self.book, clock=self.clock)
        self.assertEqual(len(self.book.orders), 1)                         # never dropped on an outage


class OrderIds(Base):
    def test_client_order_ids_are_saved_on_the_trade(self):
        self.buy()
        t = self.journal.open_trades()[0]
        buy_req = self.acct.submitted[0]
        self.assertEqual(t["entryOrderId"], buy_req.client_order_id)
        self.assertTrue(buy_req.client_order_id.startswith("trend-SOLUSD-buy-"))
        self.sell(t)
        closed = self.journal.data["trades"][0]
        self.assertEqual(closed["exits"][0]["orderId"], self.acct.submitted[1].client_order_id)
        # Saved to disk, not only in memory.
        on_disk = json.load(open(self.journal_path))["trades"][0]
        self.assertEqual(on_disk["entryOrderId"], buy_req.client_order_id)


class Sizing(Base):
    def dollars(self, prefix="SWING_TRADE", sym="SOL/USD"):
        return broker.trade_dollars(self.acct, prefix, 1500, sym)[0]

    def test_default_and_setting(self):
        self.assertEqual(self.dollars(), 1500)                            # $100k account
        os.environ["SWING_TRADE_DOLLARS"] = "750"
        self.assertEqual(self.dollars(), 750)

    def test_share_of_equity_and_caps(self):
        os.environ["SWING_TRADE_PCT_OF_EQUITY"] = "5"
        self.assertEqual(self.dollars(), 5000)                            # 5% of $100k
        os.environ["MAX_TRADE_DOLLARS"] = "2000"
        self.assertEqual(self.dollars(), 2000)
        os.environ["SWING_TRADE_PCT_OF_EQUITY"] = "50"
        os.environ.pop("MAX_TRADE_DOLLARS")
        self.assertEqual(self.dollars(), 20000)                           # 20% per-trade cap

    def test_100_dollar_account_does_not_spend_it_all(self):
        """ChatGPT bug 2: a $100 account got a $98 buy from the $1,500 default."""
        self.acct.cash = 100
        dollars, note = broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD")
        self.assertEqual(dollars, 20)                                      # 20% of equity
        self.assertIn("20% of equity per trade", note)

    def test_fails_closed_when_balance_unknown(self):
        """ChatGPT bug 2: with no balance it fell back to $1,500."""
        self.acct.account_outage = True
        with self.assertRaises(broker.BrokerUnavailable):
            broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD")
        self.assertFalse(sb.act(self.acct, self.journal, "BTC/USD", "buy", "dip", None, self.book))
        self.assertEqual(self.acct.submitted, [])

    def test_fails_closed_when_positions_unknown(self):
        self.acct.get_all_positions = lambda: (_ for _ in ()).throw(RuntimeError("timeout"))
        with self.assertRaises(broker.BrokerUnavailable):
            broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD")

    def test_one_coin_limit_counts_both_bots(self):
        self.acct.cash = 75
        self.acct.positions["SOLUSD"] = [25 / 55, 25 / 55]                # trend bot's $25 of SOL
        dollars, note = broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD")
        self.assertEqual(dollars, 0)                                       # 30% of $100 = $30, $5 left
        self.assertIn("one coin", note)
        self.assertEqual(self.dollars(sym="BTC/USD"), 20)                  # other coins still fine

    def test_total_limit_counts_every_coin_tracked_or_not(self):
        self.acct.cash = 45
        self.acct.positions["BTCUSD"] = [0.25, 0.25]                       # $25
        self.acct.positions["ETHUSD"] = [0.6, 0.6]                         # $30, untracked
        dollars, note = broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD")
        self.assertEqual(dollars, 0)                                       # 60% of $100 = $60, $5 left
        self.assertIn("all crypto", note)

    def test_never_more_than_cash(self):
        os.environ["MAX_TRADE_PCT_OF_EQUITY"] = "100"
        os.environ["MAX_COIN_EXPOSURE_PCT"] = "100"
        os.environ["MAX_TOTAL_EXPOSURE_PCT"] = "100"
        try:
            self.acct.cash = 1000
            self.assertEqual(self.dollars(), 980)
            self.acct.cash = 5
            self.assertEqual(self.dollars(), 0)
        finally:
            for k in ("MAX_TRADE_PCT_OF_EQUITY", "MAX_COIN_EXPOSURE_PCT", "MAX_TOTAL_EXPOSURE_PCT"):
                os.environ.pop(k)
        self.assertFalse(self.buy(dollars=0))
        self.assertEqual(self.acct.submitted, [])

    def test_swing_bot_uses_the_setting(self):
        os.environ["SWING_TRADE_DOLLARS"] = "600"
        sb.act(self.acct, self.journal, "SOL/USD", "buy", "dip", None, self.book)
        self.assertEqual(self.acct.submitted[0].notional, 600)


class SmallPositions(Base):
    def setUp(self):
        super().setUp()
        broker._RULES.clear()
        broker._STUCK_NOTED.clear()

    def test_small_position_below_entry_minimum_can_still_exit(self):
        """ChatGPT bug 1: $10 of SOL at $55 fell to $52 ($9.45), the stop fired, and the
        $10 minimum refused the sale. Exits have no dollar minimum now."""
        self.acct.asset_rules["SOL/USD"] = (0.01, 1e-9)
        self.buy(dollars=10, bot="Swing bot")
        t = self.journal.open_trades()[0]
        self.acct.prices["SOL/USD"] = 52.0
        action, _ = sb.decide_price("SOL", 52.0, 55.0, t)
        self.assertEqual(action, "sell")                                   # stop-loss triggered
        self.assertTrue(sb.act(self.acct, self.journal, "SOL/USD", "sell", "stop", t, self.book))
        closed = self.journal.data["trades"][0]
        self.assertEqual(closed["status"], "closed")
        self.assertLess(closed["size"] * closed["exit"], 10)               # sold at under $10

    def test_entry_minimum_still_applies_to_buys(self):
        self.assertFalse(self.buy(dollars=9.99))
        self.assertEqual(self.acct.submitted, [])

    def test_sell_rounds_down_to_alpacas_step(self):
        self.acct.asset_rules["SOL/USD"] = (0.01, 0.001)
        tid = self.journal.open_trade("SOL/USD", "long", 0.18187, 55.0, "x", "Swing bot")
        self.acct.positions["SOLUSD"] = [0.18187, 0.18187]
        self.sell(self.journal._find(tid))
        self.assertAlmostEqual(self.acct.submitted[0].qty, 0.181, places=12)

    def test_below_alpacas_smallest_order_is_reported_once_not_spammed(self):
        self.acct.asset_rules["SOL/USD"] = (0.01, 1e-9)
        tid = self.journal.open_trade("SOL/USD", "long", 0.005, 55.0, "x", "Swing bot")
        self.acct.positions["SOLUSD"] = [0.005, 0.005]
        for _ in range(3):
            self.assertFalse(self.sell(self.journal._find(tid)))
        self.assertEqual(self.acct.submitted, [])
        self.assertEqual(self.log().count("below Alpaca's smallest order"), 1)
        self.assertEqual(self.journal.open_trades()[0]["status"], "open")

    def test_unknown_asset_rules_still_try_to_exit(self):
        tid = self.journal.open_trade("SOL/USD", "long", 0.1, 55.0, "x", "Swing bot")
        self.acct.positions["SOLUSD"] = [0.1, 0.1]
        self.assertTrue(self.sell(self.journal._find(tid)))                 # Alpaca decides


class LiveStop(Base):
    def test_trend_stop_fires_on_live_price_between_daily_closes(self):
        """The trend bot's 8% stop used to wait for a finished daily candle."""
        self.buy(bot="Trend bot")
        entry = self.journal.open_trades()[0]["entry"]
        self.assertFalse(live_bots.trend_stop_check(self.acct, self.journal, self.book,
                                                    {"SOL/USD": entry * 0.95}))
        self.assertEqual(self.journal.open_trades()[0]["status"], "open")
        self.acct.prices["SOL/USD"] = entry * 0.91
        self.assertTrue(live_bots.trend_stop_check(self.acct, self.journal, self.book,
                                                   {"SOL/USD": entry * 0.91}))
        t = self.journal.data["trades"][0]
        self.assertEqual(t["status"], "closed")
        self.assertIn("safety stop (live price)", t["exitReason"])

    def test_live_stop_ignores_swing_trades(self):
        self.buy(bot="Swing bot")
        entry = self.journal.open_trades()[0]["entry"]
        self.assertFalse(live_bots.trend_stop_check(self.acct, self.journal, self.book,
                                                    {"SOL/USD": entry * 0.5}))


class Fees(Base):
    def test_real_fees_measured_and_profit_matches_cash(self):
        """Fees used to be a flat 0.25% estimate. Now the coins and cash actually received
        are measured, and the site's formula gives the real profit to the cent."""
        self.acct.fee_rate = 0.0025
        cash0 = self.acct.cash
        self.buy()
        t = self.journal.open_trades()[0]
        self.assertNotIn("feesEstimated", t)
        self.assertAlmostEqual(t["size"], 1500 / 55 * 0.9975, places=6)   # coins actually received
        self.acct.prices["SOL/USD"] = 58.0
        self.sell(t)
        t = self.journal.data["trades"][0]
        self.assertEqual(t["status"], "closed")
        self.assertNotIn("feesEstimated", t)
        site_pnl = (t["exit"] - t["entry"]) * t["size"] - t["fees"]       # lib/trades.js
        self.assertAlmostEqual(site_pnl, self.acct.cash - cash0, delta=0.02)

    def test_zero_fee_is_measured_not_estimated(self):
        """Float noise made a real $0 sell fee look negative, so the estimate was used."""
        self.journal.open_trade("ETH/USD", "long", 0.951045606, 1542.75, "x", "Trend bot", fees=3.68)
        self.acct.positions["ETHUSD"] = [0.951045606, 0.951045606]
        self.acct.prices["ETH/USD"] = 1560.0
        self.sell(self.journal.open_trades()[0], "ETH/USD")
        t = self.journal.data["trades"][0]
        self.assertNotIn("feesEstimated", t)
        self.assertEqual(t["fees"], 3.68)

    def test_fee_marked_estimated_when_it_cannot_be_measured(self):
        self.acct.fee_rate = 0.0025
        self.acct.lose_reply = True
        self.buy()
        self.acct.lose_reply = False
        self.clock.t += broker.MEASURE_WINDOW + 1                         # resolved much later
        broker.resolve_all(self.acct, self.journal, self.book, clock=self.clock)
        self.assertTrue(self.journal.open_trades()[0]["feesEstimated"])


class Reconcile(Base):
    def state(self, sym="SOL/USD"):
        return broker.reconcile(self.acct, self.journal, self.book, sym).state

    def test_states(self):
        self.assertEqual(self.state(), "ok")                               # nothing anywhere
        self.acct.positions["SOLUSD"] = [3.0, 3.0]
        self.assertEqual(self.state(), "untracked")
        self.journal.open_trade("SOL/USD", "long", 3.01, 55, "x", "Trend bot")
        self.assertEqual(self.state(), "ok")                               # within fee dust
        self.journal.open_trade("SOL/USD", "long", 2.0, 55, "x", "Swing bot")
        self.assertEqual(self.state(), "missing")
        self.acct.lose_reply = True
        broker.buy(self.acct, self.journal, self.book, "Swing bot", "BTC/USD", 500, "x",
                   clock=self.clock, sleep=self.clock.sleep)
        self.assertEqual(self.state("BTC/USD"), "busy")

    def test_swing_check_does_not_spam_or_buy_with_untracked_coins(self):
        """The 77 'skipped' lines in a day: a mismatch is now reported once, then hourly."""
        self.acct.positions["SOLUSD"] = [10.0, 10.0]
        seen, cool = {}, {}
        for _ in range(5):
            live_bots.swing_check(self.acct, self.journal, self.book, {"SOL/USD": 50.0},
                                  {"SOL/USD": 55.0}, cool, seen)
        log = self.log()
        self.assertEqual(log.count("check: SOL"), 1)
        self.assertNotIn("SWING BUY", log)
        self.assertEqual(self.acct.submitted, [])
        self.acct.positions.clear()                                        # sorted out
        live_bots.swing_check(self.acct, self.journal, self.book, {"SOL/USD": 50.0},
                              {"SOL/USD": 55.0}, cool, seen)
        self.assertIn("match again", self.log())
        self.assertEqual(len(self.acct.submitted), 1)


class FakeData:
    """Pretend market-data client: hourly candles and latest trades, with switches to break it."""
    def __init__(self, prices, now, avg_price=None, hours=48):
        self.prices, self.now = prices, now          # now: epoch seconds
        self.avg_price = avg_price or {}             # candle close per coin; default the live price
        self.hours = hours
        self.bars_fail = self.trades_fail = False
        self.trade_age = 0                           # seconds since the "latest" trade

    def get_crypto_bars(self, req):
        if self.bars_fail:
            raise ConnectionError("bars request timed out")
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace as NS
        top = datetime.fromtimestamp(self.now // 3600 * 3600, timezone.utc)
        data = {}
        for sym in ("BTC/USD", "ETH/USD", "SOL/USD"):
            close = self.avg_price.get(sym, self.prices.get(sym, 100.0))
            data[sym] = [NS(timestamp=top - timedelta(hours=h), close=close) for h in range(1, self.hours + 1)]
        return NS(data=data)

    def get_crypto_latest_trade(self, req):
        if self.trades_fail:
            raise ConnectionError("latest trade request failed")
        from datetime import datetime, timezone
        from types import SimpleNamespace as NS
        ts = datetime.fromtimestamp(self.now - self.trade_age, timezone.utc)
        return {s: NS(price=p, timestamp=ts) for s, p in self.prices.items()}


class MarketData(Base):
    """ChatGPT round 3: with no 24-hour average, the swing bot skipped its stop-loss."""

    def setUp(self):
        super().setUp()
        self.now = 1_800_000_000.0
        self.seen, self.cool = {}, {}
        # restore anything a test swaps out
        self._saved = {k: getattr(live_bots, k) for k in
                       ("JOURNAL", "save_locally", "push", "unpushed", "rotate_log", "beat", "update_code")}
        self._run = tb.run
        live_bots.JOURNAL = self.journal_path
        for k in ("save_locally", "push", "rotate_log", "beat"):
            setattr(live_bots, k, lambda *a, **kw: None)
        live_bots.unpushed = lambda: False
        live_bots.update_code = lambda: False
        tb.run = lambda *a, **kw: False

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(live_bots, k, v)
        tb.run = self._run

    def swing_sol(self, price=55.0):
        self.acct.prices["SOL/USD"] = price
        self.buy(bot="Swing bot")
        return self.journal.open_trades()[0]

    def check(self, prices, averages):
        return live_bots.swing_check(self.acct, self.journal, self.book, prices, averages,
                                     self.cool, self.seen, now=self.now)

    def test_stop_sells_with_no_average(self):
        """The reported case: bought SOL at $55, fell to $52 (past the 4% stop), no average."""
        t = self.swing_sol()
        self.acct.prices["SOL/USD"] = 52.0
        self.assertEqual(sb.decide_price("SOL", 52.0, None, t)[0], "sell")
        self.assertTrue(self.check({"SOL/USD": 52.0}, {}))
        self.assertEqual(self.journal.data["trades"][0]["status"], "closed")

    def test_take_profit_sells_with_no_average(self):
        t = self.swing_sol()
        price = t["entry"] * 1.021
        self.acct.prices["SOL/USD"] = price
        self.assertTrue(self.check({"SOL/USD": price}, {}))
        self.assertIn("taking profit", self.journal.data["trades"][0]["exitReason"])

    def test_bounce_sale_waits_for_an_average(self):
        """The bounce rule needs the average, so without one it holds (stops still apply)."""
        t = self.swing_sol()
        price = t["entry"] * 1.01                     # above +0.6% but under the 2% target
        self.assertEqual(sb.decide_price("SOL", price, None, t)[0], "hold")
        self.assertEqual(sb.decide_price("SOL", price, price * 0.99, t)[0], "sell")

    def test_no_buy_without_an_average_and_it_is_said_once(self):
        for _ in range(4):
            self.check({"SOL/USD": 40.0}, {})
        self.assertEqual(self.acct.submitted, [])
        self.assertEqual(self.log().count("no fresh 24-hour average"), 1)

    def test_hourly_decide_applies_stop_with_short_history(self):
        t = {"entry": 55.0}
        self.assertEqual(sb.decide("SOL", [55, 54, 52.0], t)[0], "sell")
        self.assertEqual(sb.decide("SOL", [55, 54, 52.0], None)[0], "hold")

    def test_stale_averages_are_not_used_for_buys(self):
        st = {"SOL/USD": {"avg": 55.0, "at": self.now - 60, "bar": self.now - 1800}}
        self.assertEqual(live_bots.fresh_averages(st, self.now), {"SOL/USD": 55.0})
        st["SOL/USD"]["at"] = self.now - live_bots.AVG_MAX_AGE - 1          # refresh failing
        self.assertEqual(live_bots.fresh_averages(st, self.now), {})
        st["SOL/USD"].update(at=self.now - 60, bar=self.now - live_bots.BAR_MAX_AGE - 1)   # feed stuck
        self.assertEqual(live_bots.fresh_averages(st, self.now), {})

    def test_price_without_timestamp_is_not_fresh(self):
        """ChatGPT round 8: a quote with no timestamp was accepted as live."""
        from types import SimpleNamespace as NS

        class NoTs:
            def get_crypto_latest_trade(self, req):
                return {"SOL/USD": NS(price=52.0, timestamp=None)}
        self.assertEqual(live_bots.live_prices(NoTs(), self.now), {})

    def test_stale_live_price_is_dropped(self):
        d = FakeData({"SOL/USD": 52.0}, self.now)
        self.assertEqual(live_bots.live_prices(d, self.now), {"SOL/USD": 52.0})
        d.trade_age = live_bots.PRICE_MAX_AGE + 1
        self.assertEqual(live_bots.live_prices(d, self.now), {})

    def test_no_live_price_falls_back_to_position_price_for_the_stop(self):
        self.swing_sol()
        self.acct.prices["SOL/USD"] = 52.0
        prices = live_bots.exit_prices(self.acct, self.journal, {}, self.seen)
        self.assertAlmostEqual(prices["SOL/USD"], 52.0)
        self.assertTrue(self.check(prices, {}))
        self.assertEqual(self.journal.data["trades"][0]["status"], "closed")
        self.assertIn("Alpaca's position price", self.log())

    def test_position_price_never_triggers_a_swing_buy(self):
        """ChatGPT round 4: with no live quote, the trend bot's position price let the swing
        bot buy SOL. Position prices are for exits only."""
        self.buy(bot="Trend bot")                                       # trend holds SOL at $55
        self.acct.prices["SOL/USD"] = 52.0                               # 5.5% below the $55 average
        prices = live_bots.exit_prices(self.acct, self.journal, {}, self.seen)
        self.assertIn("SOL/USD", prices)                                 # there for the stop check
        live_bots.swing_check(self.acct, self.journal, self.book, prices, {"SOL/USD": 55.0},
                              self.cool, self.seen, now=self.now, live={})
        self.assertEqual(len(self.acct.submitted), 1)                    # only the trend buy
        live_bots.swing_check(self.acct, self.journal, self.book, prices, {"SOL/USD": 55.0},
                              self.cool, self.seen, now=self.now, live={"SOL/USD": 52.0})
        self.assertEqual(len(self.acct.submitted), 2)                    # a real quote: buys

    def test_tick_with_no_quotes_buys_nothing_but_still_stops(self):
        self.buy(bot="Trend bot")
        self.buy(sym="BTC/USD", bot="Swing bot")
        self.acct.prices.update({"SOL/USD": 52.0, "BTC/USD": 95.0})      # SOL dips, BTC hits its stop
        data = FakeData({"SOL/USD": 52.0, "BTC/USD": 95.0}, self.now, avg_price={"SOL/USD": 55.0, "BTC/USD": 100.0})
        data.trades_fail = True
        st = live_bots.State()
        live_bots.tick(st, data, self.acct, now=self.now)
        j = TradeJournal(self.journal_path)
        btc = next(t for t in j.data["trades"] if t["symbol"] == "BTC")
        self.assertEqual(btc["status"], "closed")                        # stop worked on position price
        self.assertFalse([r for r in self.acct.submitted[2:] if r.side.value == "buy"])

    def test_no_price_at_all_is_logged_not_crashed(self):
        self.swing_sol()
        self.acct.position_outage = True
        prices = live_bots.exit_prices(self.acct, self.journal, {}, self.seen)
        self.assertNotIn("SOL/USD", prices)
        self.assertFalse(self.check(prices, {}))
        self.assertIn("can't be checked", self.log())

    def test_failed_average_refresh_does_not_block_the_stop(self):
        self.swing_sol()
        self.acct.prices["SOL/USD"] = 52.0
        data = FakeData({"SOL/USD": 52.0}, self.now)
        data.bars_fail = True
        st = live_bots.State()
        self.assertTrue(live_bots.tick(st, data, self.acct, now=self.now))
        self.assertEqual(TradeJournal(self.journal_path).data["trades"][0]["status"], "closed")
        self.assertIn("couldn't refresh the 24-hour averages", self.log())

    def test_failed_trend_run_and_price_feed_do_not_block_the_stop(self):
        self.swing_sol()
        self.acct.prices["SOL/USD"] = 52.0
        data = FakeData({"SOL/USD": 52.0}, self.now)
        data.trades_fail = True

        def broken(*a, **kw):
            raise RuntimeError("daily bars unavailable")
        tb.run = broken
        self.assertTrue(live_bots.tick(live_bots.State(), data, self.acct, now=self.now))
        self.assertEqual(TradeJournal(self.journal_path).data["trades"][0]["status"], "closed")
        self.assertIn("error in the hourly trend check", self.log())

    def test_average_comes_back_and_buys_resume(self):
        data = FakeData({"SOL/USD": 53.0}, self.now, avg_price={"SOL/USD": 55.0})
        data.bars_fail = True
        st = live_bots.State()
        live_bots.tick(st, data, self.acct, now=self.now)
        self.assertEqual(self.acct.submitted, [])                       # 3.6% dip, but no average
        data.bars_fail = False
        live_bots.tick(st, data, self.acct, now=self.now + 120)
        self.assertEqual(len(self.acct.submitted), 1)                   # average back: buys the dip

    def test_cooldown_is_30_minutes_in_the_live_bot(self):
        t = self.swing_sol()
        self.acct.prices["SOL/USD"] = 52.0
        self.check({"SOL/USD": 52.0}, {"SOL/USD": 55.0})                # stop: sold
        self.assertEqual(len(self.acct.submitted), 2)
        self.now += 29 * 60
        self.check({"SOL/USD": 52.0}, {"SOL/USD": 55.0})                # dip, 29 min later
        self.assertEqual(len(self.acct.submitted), 2)
        self.now += 2 * 60
        self.check({"SOL/USD": 52.0}, {"SOL/USD": 55.0})                # 31 min later: buys
        self.assertEqual(len(self.acct.submitted), 3)
        self.assertTrue(t)


class PendingExposure(Base):
    """Buy orders not filled yet count toward the account-wide limits."""

    def test_our_pending_buy_counts(self):
        self.acct.cash = 70
        self.acct.positions["ETHUSD"] = [0.6, 0.6]                       # $30 held: equity $100
        self.assertEqual(broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD", self.book)[0], 20)
        self.book.add({"clientOrderId": "swing-BTCUSD-buy-x", "bot": "Swing bot", "symbol": "BTC/USD",
                       "side": "buy", "notional": 25.0, "createdAt": 0})  # sent, not filled yet
        dollars, note = broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD", self.book)
        self.assertEqual(dollars, 0)                                    # $60 cap - $30 - $25 = $5
        self.assertIn("all crypto", note)

    def test_open_order_at_alpaca_counts(self):
        self.acct.cash = 100
        self.acct.fill_mode = "never"
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import LimitOrderRequest
        self.acct.submit_order(LimitOrderRequest(symbol="ETH/USD", qty=0.9, limit_price=50, side=OrderSide.BUY,
                                                 time_in_force=TimeInForce.GTC, client_order_id="by-hand-1"))
        held = broker.pending_buys(self.acct, self.book)
        self.assertAlmostEqual(held["ETH/USD"], 45.0)
        dollars, note = broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD", self.book)
        self.assertEqual(dollars, 15)                                   # 60% of $100 - $45
        self.assertIn("all crypto", note)

    def test_open_orders_unreadable_means_no_buy(self):
        self.acct.order_lookup_outage = True
        with self.assertRaises(broker.BrokerUnavailable):
            broker.trade_dollars(self.acct, "SWING_TRADE", 1500, "SOL/USD", self.book)



if __name__ == "__main__":
    unittest.main()
