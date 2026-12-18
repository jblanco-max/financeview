"""Swing bot for BTC, ETH and SOL on an Alpaca *paper* account.

Trades the ups and downs on hourly prices, checked every hour:
  - Buy when a coin's last hourly close is 1.5% or more below its 24-hour average (a dip).
  - Sell when it is 2% or more above the buy price (take profit),
    or back up to its 24-hour average while above the buy price plus fees (bounce),
    or 4% or more below the buy price (safety stop).
Each buy is a fixed dollar amount. One swing position per coin at most.

Run:   python swing_bot.py --dry-run   (shows what it would do, no orders)
       python swing_bot.py             (places paper orders)
"""
import argparse
import os
from datetime import datetime, timedelta, timezone

import env_file
import trend_bot as tb  # shared helpers: logging, orders, the trade log guard
from journal import TradeJournal, site_symbol
from publish import publish

env_file.load()

# ---- Settings you may want to change ----
SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD"]
AVG_HOURS = 24
DIP_PCT = 1.5              # how far below the 24-hour average counts as a dip
TAKE_PROFIT_PCT = 2.0
STOP_LOSS_PCT = 4.0
MIN_GAIN_PCT = 0.6         # a bounce sale must beat the buy price by this much (covers fees)
DOLLARS_PER_TRADE = 1500
BOT_NAME = "Swing bot"

money = tb.money


def finished_hourly_closes(bars, now):
    """Closing prices of hourly candles that have fully ended, oldest first."""
    done = [b for b in bars if b.timestamp + timedelta(hours=1) <= now]
    done.sort(key=lambda b: b.timestamp)
    return [float(b.close) for b in done]


def decide(name, closes, open_trade):
    """Hourly check: the last finished hourly close against the 24-hour average.
    Returns ("buy" | "sell" | "hold", plain-English reason)."""
    if len(closes) < AVG_HOURS:
        return "hold", f"{name}: not enough hourly history yet ({len(closes)} hours)."
    return decide_price(name, closes[-1], tb.average(closes[-AVG_HOURS:]), open_trade)


def decide_price(name, close, avg, open_trade):
    """Same rules for any price, including a live one, against a 24-hour average."""
    if open_trade:
        entry = open_trade["entry"]
        change = (close - entry) / entry * 100
        if close <= entry * (1 - STOP_LOSS_PCT / 100):
            return "sell", f"Fell to {money(close)}, {abs(change):.1f}% below the {money(entry)} buy price; safety stop."
        if close >= entry * (1 + TAKE_PROFIT_PCT / 100):
            return "sell", f"Rose to {money(close)}, {change:.1f}% above the {money(entry)} buy price; taking profit."
        if close >= avg and close >= entry * (1 + MIN_GAIN_PCT / 100):
            return "sell", (f"Bounced back to {money(close)}, at its 24-hour average of {money(avg)} "
                            f"and {change:.1f}% above the buy price.")
        return "hold", f"{name}: holding, {money(close)} is {change:+.1f}% from the buy price."

    dip = (avg - close) / avg * 100
    if dip >= DIP_PCT:
        return "buy", f"Dropped to {money(close)}, {dip:.1f}% below its 24-hour average of {money(avg)}; buying the dip."
    side = "below" if close < avg else "above"
    return "hold", f"{name}: {abs(dip):.1f}% {side} its 24-hour average, waiting for a {DIP_PCT}% dip."


def act(trading, journal, sym, action, reason, open_trade):
    """Places the paper order and records it. Returns True if a trade happened."""
    name = site_symbol(sym)
    if action == "buy":
        if tb.account_holds(trading, sym, tb.logged_qty(journal, name)):
            tb.log(f"  skipped: the account holds more {name} than the trade log shows")
            return False
        qty, price = tb.market(trading, sym, "buy", notional=DOLLARS_PER_TRADE)
        journal.open_trade(sym, "long", qty, price, reason=reason, bot=BOT_NAME,
                           fees=qty * price * tb.FEE_RATE)
        tb.log(f"  bought {qty} {name} at {money(price)}")
        return True
    if action == "sell":
        qty, price = tb.market(trading, sym, "sell", qty=tb.held_qty(trading, sym, open_trade["size"]))
        journal.close_trade(open_trade["id"], price, exit_reason=reason, fees=qty * price * tb.FEE_RATE)
        tb.log(f"  sold {qty} {name} at {money(price)}")
        return True
    return False


def run(data_client, trading=None, dry_run=True, now=None, journal_path=tb.JOURNAL):
    from alpaca.data.requests import CryptoBarsRequest
    from alpaca.data.timeframe import TimeFrame

    now = now or datetime.now(timezone.utc)
    journal = TradeJournal(journal_path)
    bars = data_client.get_crypto_bars(CryptoBarsRequest(
        symbol_or_symbols=SYMBOLS, timeframe=TimeFrame.Hour, start=now - timedelta(days=3)))
    changed = False

    for sym in SYMBOLS:
        name = site_symbol(sym)
        closes = finished_hourly_closes(bars.data.get(sym, []), now)
        open_trade = next((t for t in journal.open_trades()
                           if t["symbol"] == name and t.get("bot") == BOT_NAME), None)
        action, reason = decide(name, closes, open_trade)
        tb.log(("[dry run] " if dry_run and action != "hold" else "") + f"SWING {action.upper()} {reason}")
        if dry_run or action == "hold":
            continue

        changed = act(trading, journal, sym, action, reason, open_trade) or changed

    if os.environ.get("SITE_REPO") and not dry_run:
        try:
            tb.log(f"  site: {publish(journal_path, os.environ['SITE_REPO'], force=True)}")
        except Exception as err:
            tb.log(f"  site: push failed, will retry next run ({err})")
    return changed


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="show decisions, place no orders")
    args = p.parse_args()

    from alpaca.data.historical import CryptoHistoricalDataClient
    data_client = CryptoHistoricalDataClient()
    trading = None
    if not args.dry_run:
        from alpaca.trading.client import TradingClient
        env_file.require("ALPACA_KEY", "ALPACA_SECRET")
        trading = TradingClient(os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"], paper=True)
    run(data_client, trading, dry_run=args.dry_run)
