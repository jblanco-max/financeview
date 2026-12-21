"""Runs both bots nonstop on this PC, on the Alpaca PAPER account.

- Swing bot: checks live prices every 20 seconds against each coin's 24-hour average,
  so it buys dips and sells bounces within seconds.
- Trend bot: checked once an hour on finished daily prices (its rules only change daily);
  its 8% safety stop is also checked on live prices every 20 seconds.
- Every check first finishes any order a crash or timeout left unresolved, then compares the
  Alpaca account with the trade log (broker.py) before buying anything.
- Stop-losses and take-profits never wait on market data they don't need: a missing or stale
  24-hour average only blocks new buys (and the bounce sale), and a missing live price falls
  back to Alpaca's own price for the position. Each step has its own error handling, so a
  failed average refresh or trend run can't stop the exit checks.

Every trade goes into ../data/trades.json and is pushed to GitHub, which updates the
website's trade log. Started at sign-in by the "Trading bots" shortcut in the Windows
Startup folder. Everything it does is written to bot.log next to this file.
"""
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import env_file  # noqa: E402

env_file.load()
# This runner pushes the repo's own trade log itself. An empty value (not a missing one)
# stops env_file.load() in the other modules from putting keys.env's SITE_REPO back.
os.environ["SITE_REPO"] = ""
os.environ["TRADES_FILE"] = os.path.join(REPO, "data", "trades.json")

import broker  # noqa: E402
import gitlock  # noqa: E402
import swing_bot as sb  # noqa: E402
import trend_bot as tb  # noqa: E402
from journal import TradeJournal, site_symbol  # noqa: E402

JOURNAL = os.environ["TRADES_FILE"]
CHECK_SECONDS = 20          # how often live prices are checked
AVERAGE_REFRESH = 10 * 60   # how often the 24-hour averages are recalculated
TREND_EVERY = 60 * 60       # trend bot check
PUSH_EVERY = 5 * 60         # at most one website update every 5 minutes
STATUS_EVERY = 30 * 60      # a status line in bot.log every 30 minutes
COOLDOWN = 30 * 60          # after a swing sale, wait this long before buying that coin again
MISMATCH_NOTE_EVERY = 60 * 60  # repeat an account/trade-log mismatch warning at most hourly
AVG_MAX_AGE = 75 * 60       # an average not refreshed for this long is stale: no buys on it
BAR_MAX_AGE = 3 * 60 * 60   # nor if its newest finished hourly candle is older than this
PRICE_MAX_AGE = 5 * 60      # a "latest" trade older than this isn't a live price
DATA_NOTE_EVERY = 60 * 60   # repeat a missing-data warning at most hourly
LOCK_PORT = 47613           # stops a second copy from running at the same time
HEARTBEAT = os.path.join(HERE, "heartbeat.txt")
GIT = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"


# On Windows, run git with no window, so nothing flashes on screen every few minutes.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(*args):
    with gitlock.held(REPO):            # the paper forward test uses the same repo
        return subprocess.run([GIT, "-C", REPO, *args], capture_output=True, text=True, timeout=180,
                              creationflags=NO_WINDOW)


def save_locally(note):
    """Commit the trade log if it changed. Returns True if there was something new."""
    if not git("status", "--porcelain", "data/trades.json").stdout.strip():
        return False
    git("add", "data/trades.json")
    git("commit", "-m", note)
    return True


def unpushed():
    out = git("rev-list", "--count", "@{u}..HEAD").stdout.strip()
    return out.isdigit() and int(out) > 0


def push():
    pull = git("pull", "--rebase", "--autostash")
    if pull.returncode != 0:
        git("rebase", "--abort")
        tb.log(f"  site: could not get the latest from GitHub, will retry ({pull.stderr.strip()[:200]})")
        return False
    res = git("push")
    if res.returncode == 0:
        tb.log("  site: trade log pushed, the website updates in about a minute")
        return True
    tb.log(f"  site: push failed, will retry ({res.stderr.strip()[:200]})")
    return False


def beat(note=""):
    """Writes the time of the latest check, so anyone can see the bots are alive."""
    try:
        with open(HEARTBEAT, "w") as f:
            f.write(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC  {note}\n")
    except OSError:
        pass


def update_code():
    """Gets the latest from GitHub. Returns True if the bot's own code changed."""
    before = git("rev-parse", "HEAD").stdout.strip()
    git("pull", "--rebase", "--autostash")
    after = git("rev-parse", "HEAD").stdout.strip()
    if not before or before == after:
        return False
    changed = git("diff", "--name-only", before, after, "--", "bot/").stdout.split()
    return any(f.endswith(".py") for f in changed)


def restart(lock):
    tb.log("Bot code updated on GitHub; restarting with the new version.")
    lock.close()
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])


def rotate_log():
    try:
        if os.path.getsize(tb.LOGFILE) > 2_000_000:
            os.replace(tb.LOGFILE, tb.LOGFILE.replace(".log", ".old.log"))
    except OSError:
        pass


def hourly_averages(data_client, now):
    """{sym: {"avg": 24-hour average, "bar": end time of its newest finished candle,
    "at": when fetched}} for coins with enough history."""
    from alpaca.data.requests import CryptoBarsRequest
    from alpaca.data.timeframe import TimeFrame
    bars = data_client.get_crypto_bars(CryptoBarsRequest(
        symbol_or_symbols=sb.SYMBOLS, timeframe=TimeFrame.Hour, start=now - timedelta(days=2)))
    out = {}
    for sym in sb.SYMBOLS:
        done = sorted((b for b in bars.data.get(sym, []) if b.timestamp + timedelta(hours=1) <= now),
                      key=lambda b: b.timestamp)
        if len(done) >= sb.AVG_HOURS:
            out[sym] = {"avg": tb.average([float(b.close) for b in done[-sb.AVG_HOURS:]]),
                        "bar": (done[-1].timestamp + timedelta(hours=1)).timestamp(),
                        "at": now.timestamp()}
    return out


def fresh_averages(state, now):
    """The averages safe to buy on: refreshed recently and built on recent candles.
    Anything else is left out, which blocks buys but never exits."""
    return {sym: e["avg"] for sym, e in state.items()
            if now - e["at"] <= AVG_MAX_AGE and now - e["bar"] <= BAR_MAX_AGE}


def live_prices(data_client, now=None):
    """Latest trade prices, leaving out any too old to count as live."""
    from alpaca.data.requests import CryptoLatestTradeRequest
    now = now or time.time()
    trades = data_client.get_crypto_latest_trade(CryptoLatestTradeRequest(symbol_or_symbols=sb.SYMBOLS))
    out = {}
    for sym, t in trades.items():
        ts = getattr(t, "timestamp", None)
        if ts is None or now - ts.timestamp() > PRICE_MAX_AGE:
            continue                          # missing or old timestamp: not a live price
        out[sym] = float(t.price)
    return out


def exit_prices(trading, journal, prices, seen):
    """Fills in a price for every coin with an open trade: the live one if there is one,
    otherwise Alpaca's own valuation of the position, so stops can still be checked."""
    out = dict(prices)
    for name in {t["symbol"] for t in journal.open_trades()}:
        sym = f"{name}/USD"
        if sym in out:
            seen.pop(f"price:{sym}", None)
            continue
        try:
            _, _, price = broker.position(trading, sym)
        except broker.BrokerUnavailable:
            price = None
        if price:
            out[sym] = price
            note_data(seen, f"price:{sym}", f"{name}: no live price; checking its stop on Alpaca's position price.")
        else:
            note_data(seen, f"price:{sym}", f"{name}: no live price and no position price; its stop can't be checked this time.")
    return out


def note_data(seen, key, msg):
    last = seen.get(key)
    if not last or last[0] != msg or time.time() - last[1] >= DATA_NOTE_EVERY:
        tb.log(f"check: {msg}")
        seen[key] = (msg, time.time())


def note_mismatch(recon, seen):
    """Logs an account/trade-log mismatch when it first appears or changes, then hourly."""
    last = seen.get(recon.symbol)
    if recon.state == "ok":
        if last:
            tb.log(f"{site_symbol(recon.symbol)}: account and trade log match again.")
            seen.pop(recon.symbol, None)
        return
    if not last or last[0] != recon.note or time.time() - last[1] >= MISMATCH_NOTE_EVERY:
        tb.log(f"check: {recon.note}")
        seen[recon.symbol] = (recon.note, time.time())


def swing_check(trading, journal, book, prices, averages, cooldown_until, seen, status=False, now=None,
                live=None):
    """prices: a price for every coin with an open trade, live or Alpaca's position value
    (from exit_prices), used only to check exits. live: real live quotes only; a buy needs
    one. averages: only the FRESH 24-hour averages. A coin without a live quote or a fresh
    average can still hit its stop or target, but is never bought.
    live defaults to prices for callers that only ever pass live quotes."""
    live = prices if live is None else live
    now = now or time.time()
    traded = False
    notes = []
    for sym in sb.SYMBOLS:
        name = site_symbol(sym)
        open_trade = next((t for t in journal.open_trades()
                           if t["symbol"] == name and t.get("bot") == sb.BOT_NAME), None)
        if open_trade is None and sym not in live:
            continue                       # no live quote: nothing to buy on
        if open_trade is not None and sym not in prices:
            continue                       # exit_prices() already logged why
        price = prices[sym] if open_trade is not None else live[sym]
        avg = averages.get(sym)
        if avg is None:
            note_data(seen, f"avg:{sym}", f"{name}: no fresh 24-hour average; no new swing buys of it until it's back.")
        else:
            seen.pop(f"avg:{sym}", None)
        action, reason = sb.decide_price(name, price, avg, open_trade)
        if action == "buy" and now < cooldown_until.get(sym, 0):
            mins = int((cooldown_until[sym] - now) // 60) + 1
            action, reason = "hold", f"{name}: dipped, but pausing {mins} more min after the last sale."
        if action == "buy":
            recon = broker.reconcile(trading, journal, book, sym)
            note_mismatch(recon, seen)
            if not recon.can_buy:
                action, reason = "hold", f"{name}: dipped, but not buying until the account and trade log match."
        if action == "hold":
            notes.append(reason)
            continue
        tb.log(f"SWING {action.upper()} {reason}")
        if sb.act(trading, journal, sym, action, reason, open_trade, book):
            traded = True
            if action == "sell":
                cooldown_until[sym] = now + COOLDOWN
    if status and notes:
        tb.log("status: " + " | ".join(notes))
    return traded


def trend_stop_check(trading, journal, book, prices):
    """The trend bot's safety stop on live prices, so a crash between daily closes is caught."""
    traded = False
    for t in [t for t in journal.open_trades() if t.get("bot") == tb.BOT_NAME]:
        sym = f"{t['symbol']}/USD"
        price = prices.get(sym)
        if price is None or not tb.stop_hit(t, price):
            continue
        reason = (f"Fell to {tb.money(price)}, {tb.STOP_LOSS_PCT}% or more below the "
                  f"{tb.money(t['entry'])} buy price; safety stop (live price).")
        tb.log(f"SELL {reason}")
        traded = tb.trade_on(trading, journal, book, sym, "sell", reason, t) or traded
    return traded


def main():
    try:
        lock = socket.socket()
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        tb.log("Live bots are already running; this copy is closing.")
        return

    env_file.require("ALPACA_KEY", "ALPACA_SECRET")
    from alpaca.data.historical import CryptoHistoricalDataClient
    from alpaca.trading.client import TradingClient
    data_client = CryptoHistoricalDataClient()
    trading = TradingClient(os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"], paper=True)

    tb.log(f"Live bots started: swing checks every {CHECK_SECONDS}s, trend check hourly (paper account).")
    tb.log("Limits: " + ", ".join(f"{k}={v:g}" for k, v in broker.limits().items()))
    git("pull", "--rebase", "--autostash")
    state = State()
    while True:
        if not tick(state, data_client, trading, lock):
            time.sleep(60)                 # something unexpected: wait a minute, keep going
            continue
        time.sleep(CHECK_SECONDS)


class State:
    """What the loop remembers between checks."""
    def __init__(self):
        self.averages, self.cooldown_until, self.seen = {}, {}, {}
        self.last_avg = self.last_trend = self.last_push = self.last_status = 0.0


def tick(st, data_client, trading, lock=None, now=None):
    """One full check. Returns False if it had to stop early on an unexpected error.
    Each step is separate: one failing (an average refresh, the trend run, a push) never
    stops the exit checks that follow it."""
    now = now or time.time()
    utc_now = datetime.fromtimestamp(now, timezone.utc)
    if now - st.last_avg >= AVERAGE_REFRESH:
        try:
            st.averages.update(hourly_averages(data_client, utc_now))
            st.last_avg = now
            rotate_log()
        except Exception as err:
            note_data(st.seen, "avg-refresh", f"couldn't refresh the 24-hour averages ({err}); "
                      "buys pause once they go stale, stops keep working.")
            st.last_avg = now - AVERAGE_REFRESH + 60      # try again in a minute
    if now - st.last_trend >= TREND_EVERY:
        try:
            if st.last_trend and update_code():
                restart(lock)
            tb.run(data_client, trading, dry_run=False, now=utc_now, journal_path=JOURNAL)
            save_locally("Trend bot: update paper trade log")
        except Exception as err:
            tb.log(f"error in the hourly trend check: {err}. Swing and stop checks continue.")
        st.last_trend = now
    try:
        journal = TradeJournal(JOURNAL)     # fresh each check: the trend run may have written both
        book = broker.OrderBook()
        try:
            if broker.resolve_all(trading, journal, book):
                save_locally("Bots: record a recovered order")
        except Exception as err:
            tb.log(f"error resolving pending orders: {err}. Exit checks continue.")
        try:
            live = live_prices(data_client, now)
        except Exception as err:
            note_data(st.seen, "prices", f"couldn't get live prices ({err}); using Alpaca's position prices for stops.")
            live = {}
        prices = exit_prices(trading, journal, live, st.seen)   # exits only: may hold position prices
        if trend_stop_check(trading, journal, book, prices):
            save_locally("Trend bot: live safety stop")
        show_status = now - st.last_status >= STATUS_EVERY
        fresh = fresh_averages(st.averages, now)
        if swing_check(trading, journal, book, prices, fresh, st.cooldown_until, st.seen,
                       status=show_status, now=now, live=live):
            save_locally("Swing bot: update paper trade log")
        if show_status:
            st.last_status = now
        beat(f"checked prices; fresh averages for {len(fresh)} of {len(sb.SYMBOLS)} coins")
    except Exception as err:  # network blips, Alpaca hiccups: wait and keep going
        tb.log(f"error: {err}. Trying again in 60 seconds.")
        return False
    try:
        if now - st.last_push >= PUSH_EVERY and unpushed():
            push()
            st.last_push = now
    except Exception as err:
        tb.log(f"website push failed ({err}); will retry.")
    return True


if __name__ == "__main__":
    main()
