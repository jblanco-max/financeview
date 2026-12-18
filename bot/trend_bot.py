"""Daily trend bot for BTC, ETH and SOL on an Alpaca *paper* account.

Rule, checked once a day on finished daily candles:
  - Buy when a coin's daily close crosses above its 20-day average
    (yesterday it closed at or below the average, today above it).
  - Sell when it closes below its 20-day average,
    or when it closes 8% or more below the buy price (safety stop).
Each buy is a fixed dollar amount. One position per coin at most.

Every trade is written to trades.json in the site's format and, if
SITE_REPO is set, pushed so the site's trade log updates.

Run:   python trend_bot.py --dry-run   (shows what it would do, no orders)
       python trend_bot.py             (places paper orders)
"""
import argparse
import os
import time
from datetime import datetime, timedelta, timezone

import env_file
from journal import TradeJournal, site_symbol
from publish import publish

env_file.load()

# ---- Settings you may want to change ----
SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD"]
AVG_DAYS = 20
DOLLARS_PER_TRADE = 1500      # trend bot + swing bot, 3 coins each x $1,500, stays under the site's $10,000
STOP_LOSS_PCT = 8
FEE_RATE = 0.0025             # estimate: Alpaca's lowest crypto taker fee
BOT_NAME = "Trend bot"

HERE = os.path.dirname(os.path.abspath(__file__))
# In the cloud these point at the site's own data/trades.json; on a PC they stay next to this file.
JOURNAL = os.environ.get("TRADES_FILE") or os.path.join(HERE, "trades.json")
LOGFILE = os.environ.get("BOT_LOG") or os.path.join(HERE, "bot.log")
MIN_POSITION_USD = 50       # smaller leftovers (fee dust) don't count as holding a coin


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


def wait_for_fill(trading, order_id):
    for _ in range(30):
        o = trading.get_order_by_id(order_id)
        if str(getattr(o.status, "value", o.status)) == "filled":
            return float(o.filled_qty), float(o.filled_avg_price)
        time.sleep(2)
    raise RuntimeError(f"order {order_id} not filled after 60 seconds")


def market(trading, symbol, side, qty=None, notional=None):
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest
    req = MarketOrderRequest(symbol=symbol, qty=qty, notional=notional,
                             side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                             time_in_force=TimeInForce.GTC)
    return wait_for_fill(trading, trading.submit_order(req).id)


def logged_qty(journal, name):
    """How much of this coin the trade log says all bots hold right now."""
    return sum(t["size"] for t in journal.open_trades() if t["symbol"] == name)


def account_holds(trading, symbol, logged=0.0):
    """True if the Alpaca account holds more of this coin than the trade log accounts for.
    Stops a double buy if a trade was placed but never made it into the log."""
    try:
        pos = trading.get_open_position(symbol.replace("/", ""))
        qty, value = float(pos.qty), float(pos.market_value)
    except Exception:
        return False
    if qty <= 0:
        return False
    untracked_value = (qty - logged) * (value / qty)
    return untracked_value >= MIN_POSITION_USD


def held_qty(trading, symbol, recorded):
    """Sell no more than the account actually holds (fees can trim it)."""
    try:
        pos = trading.get_open_position(symbol.replace("/", ""))
        return min(recorded, float(pos.qty_available))
    except Exception:
        return recorded


def run(data_client, trading=None, dry_run=True, now=None, journal_path=JOURNAL):
    from alpaca.data.requests import CryptoBarsRequest
    from alpaca.data.timeframe import TimeFrame

    now = now or datetime.now(timezone.utc)
    journal = TradeJournal(journal_path)
    bars = data_client.get_crypto_bars(CryptoBarsRequest(
        symbol_or_symbols=SYMBOLS, timeframe=TimeFrame.Day, start=now - timedelta(days=60)))
    changed = False

    for sym in SYMBOLS:
        name = site_symbol(sym)
        closes = finished_closes(bars.data.get(sym, []), now)
        open_trade = next((t for t in journal.open_trades()
                           if t["symbol"] == name and t.get("bot") == BOT_NAME), None)
        action, reason = decide(name, closes, open_trade)
        log(("[dry run] " if dry_run and action != "hold" else "") + f"{action.upper()} {reason}")
        if dry_run or action == "hold":
            continue

        if action == "buy" and account_holds(trading, sym, logged_qty(journal, name)):
            log(f"  skipped: the account already holds {name}, but the trade log has no open trade for it")
            continue
        if action == "buy":
            qty, price = market(trading, sym, "buy", notional=DOLLARS_PER_TRADE)
            journal.open_trade(sym, "long", qty, price, reason=reason, bot=BOT_NAME,
                               fees=qty * price * FEE_RATE)
            log(f"  bought {qty} {name} at {money(price)}")
        else:
            qty, price = market(trading, sym, "sell", qty=held_qty(trading, sym, open_trade["size"]))
            journal.close_trade(open_trade["id"], price, exit_reason=reason, fees=qty * price * FEE_RATE)
            log(f"  sold {qty} {name} at {money(price)}")
        changed = True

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
