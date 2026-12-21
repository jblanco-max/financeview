"""Daily trend bot for BTC, ETH and SOL on an Alpaca *paper* account.

Rule, checked once a day on finished daily candles:
  - Buy when a coin's daily close crosses above its 20-day average
    (yesterday it closed at or below the average, today above it).
  - Sell when it closes below its 20-day average,
    or when it closes 8% or more below the buy price (safety stop).
  - Between daily closes, live_bots.py also sells on the same 8% stop using live prices.
Each buy is a set dollar amount (keys.env: TREND_TRADE_DOLLARS). One position per coin at most.
Orders go through broker.py, which prevents double orders and partial-sell mix-ups.

Every trade is written to trades.json in the site's format and, if
SITE_REPO is set, pushed so the site's trade log updates.

Run:   python trend_bot.py --dry-run   (shows what it would do, no orders)
       python trend_bot.py             (places paper orders)
"""
import argparse
import os
from datetime import datetime, timedelta, timezone

import broker
import env_file
from broker import FEE_RATE  # noqa: F401  (older code reads tb.FEE_RATE)
from journal import TradeJournal, site_symbol
from publish import publish

env_file.load()

# ---- Settings you may want to change ----
SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD"]
AVG_DAYS = 20
DOLLARS_PER_TRADE = 1500      # default; set TREND_TRADE_DOLLARS or TREND_TRADE_PCT_OF_EQUITY in keys.env
STOP_LOSS_PCT = 8             # checked on live prices by live_bots.py, and on each daily close
BOT_NAME = "Trend bot"

HERE = os.path.dirname(os.path.abspath(__file__))
# In the cloud these point at the site's own data/trades.json; on a PC they stay next to this file.
JOURNAL = os.environ.get("TRADES_FILE") or os.path.join(HERE, "trades.json")
LOGFILE = os.environ.get("BOT_LOG") or os.path.join(HERE, "bot.log")


def log(msg):
    line = f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC  {msg}"
    print(line)
    with open(LOGFILE, "a") as f:
        f.write(line + "\n")


def money(x):
    return f"${x:,.2f}"


def finished_closes(bars, now):
    """Closing prices of daily candles that have fully ended, oldest first."""
    done = [b for b in bars if b.timestamp + timedelta(days=1) <= now]
    done.sort(key=lambda b: b.timestamp)
    return [float(b.close) for b in done]


def average(values):
    return sum(values) / len(values)


def decide(name, closes, open_trade, avg_days=AVG_DAYS, stop_pct=STOP_LOSS_PCT):
    """Returns ("buy" | "sell" | "hold", plain-English reason)."""
    if len(closes) < avg_days + 1:
        return "hold", f"{name}: not enough daily history yet ({len(closes)} days)."
    close, prev = closes[-1], closes[-2]
    avg = average(closes[-avg_days:])
    prev_avg = average(closes[-avg_days - 1:-1])

    if open_trade:
        floor = open_trade["entry"] * (1 - stop_pct / 100)
        if close <= floor:
            return "sell", (f"Closed at {money(close)}, {stop_pct}% or more below the "
                            f"{money(open_trade['entry'])} buy price; safety stop.")
        if close < avg:
            return "sell", f"Closed at {money(close)}, below its {avg_days}-day average of {money(avg)}."
        return "hold", f"{name}: holding, close {money(close)} still above average {money(avg)}."

    if prev <= prev_avg and close > avg:
        return "buy", f"Closed at {money(close)}, crossing above its {avg_days}-day average of {money(avg)}."
    side = "above" if close > avg else "below"
    return "hold", f"{name}: no new cross, close {money(close)} is {side} average {money(avg)}."


def stop_hit(open_trade, price, stop_pct=STOP_LOSS_PCT):
    """Safety stop on any price, including a live one between daily closes."""
    return price <= open_trade["entry"] * (1 - stop_pct / 100)


def trade_on(trading, journal, book, sym, action, reason, open_trade):
    """Places one order the safe way (see broker.py). Returns True if the trade log changed."""
    name = site_symbol(sym)
    try:
        if action == "buy":
            recon = broker.reconcile(trading, journal, book, sym)
            if not recon.can_buy:
                log(f"  skipped: {recon.note}")
                return False
            dollars, note = broker.trade_dollars(trading, "TREND_TRADE", DOLLARS_PER_TRADE, sym, book)
            if not dollars:
                log(f"  skipped {name}: {note}")
                return False
            if note:
                log(f"  size {note}")
            return broker.buy(trading, journal, book, BOT_NAME, sym, dollars, reason)
        return broker.sell(trading, journal, book, open_trade, sym, reason)
    except broker.BrokerUnavailable as err:
        log(f"  skipped {name}: {err}. Nothing traded; will try again next check.")
    except broker.DuplicateOrder as err:
        log(f"  skipped {name}: {err}.")
    return False


def run(data_client, trading=None, dry_run=True, now=None, journal_path=JOURNAL):
    from alpaca.data.requests import CryptoBarsRequest
    from alpaca.data.timeframe import TimeFrame

    now = now or datetime.now(timezone.utc)
    journal = TradeJournal(journal_path)
    book = broker.OrderBook()
    changed = False
    if not dry_run:
        changed = broker.resolve_all(trading, journal, book)   # finish anything a restart cut off
    bars = data_client.get_crypto_bars(CryptoBarsRequest(
        symbol_or_symbols=SYMBOLS, timeframe=TimeFrame.Day, start=now - timedelta(days=60)))

    for sym in SYMBOLS:
        name = site_symbol(sym)
        closes = finished_closes(bars.data.get(sym, []), now)
        open_trade = next((t for t in journal.open_trades()
                           if t["symbol"] == name and t.get("bot") == BOT_NAME), None)
        action, reason = decide(name, closes, open_trade)
        log(("[dry run] " if dry_run and action != "hold" else "") + f"{action.upper()} {reason}")
        if dry_run or action == "hold":
            continue

        changed = trade_on(trading, journal, book, sym, action, reason, open_trade) or changed

    # Publish on every run, not only after a trade, so a push that failed
    # earlier (PC offline, GitHub sign-in expired) is retried the next day.
    if os.environ.get("SITE_REPO") and not dry_run:
        try:
            log(f"  site: {publish(journal_path, os.environ['SITE_REPO'], force=True)}")
        except Exception as err:
            detail = getattr(err, "stderr", "") or err
            log(f"  site: push failed, will retry next run ({str(detail).strip()})")
    return changed


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="show decisions, place no orders")
    args = p.parse_args()

    from alpaca.data.historical import CryptoHistoricalDataClient
    data_client = CryptoHistoricalDataClient()   # crypto prices need no keys
    trading = None
    if not args.dry_run:
        from alpaca.trading.client import TradingClient
        env_file.require("ALPACA_KEY", "ALPACA_SECRET")
        trading = TradingClient(os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"], paper=True)
    run(data_client, trading, dry_run=args.dry_run)
