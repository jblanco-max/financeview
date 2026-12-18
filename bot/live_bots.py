"""Runs both bots nonstop on this PC, on the Alpaca PAPER account.

- Swing bot: checks live prices every 20 seconds against each coin's 24-hour average,
  so it buys dips and sells bounces within seconds.
- Trend bot: checked once an hour on finished daily prices (its rules only change daily).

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
LOCK_PORT = 47613           # stops a second copy from running at the same time
HEARTBEAT = os.path.join(HERE, "heartbeat.txt")
GIT = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"


# On Windows, run git with no window, so nothing flashes on screen every few minutes.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(*args):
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
    from alpaca.data.requests import CryptoBarsRequest
    from alpaca.data.timeframe import TimeFrame
    bars = data_client.get_crypto_bars(CryptoBarsRequest(
        symbol_or_symbols=sb.SYMBOLS, timeframe=TimeFrame.Hour, start=now - timedelta(days=2)))
    out = {}
    for sym in sb.SYMBOLS:
        closes = sb.finished_hourly_closes(bars.data.get(sym, []), now)
        if len(closes) >= sb.AVG_HOURS:
            out[sym] = tb.average(closes[-sb.AVG_HOURS:])
    return out


def live_prices(data_client):
    from alpaca.data.requests import CryptoLatestTradeRequest
    trades = data_client.get_crypto_latest_trade(CryptoLatestTradeRequest(symbol_or_symbols=sb.SYMBOLS))
    return {sym: float(t.price) for sym, t in trades.items()}


def swing_check(trading, data_client, averages, cooldown_until, status=False):
    prices = live_prices(data_client)
    journal = TradeJournal(JOURNAL)
    traded = False
    notes = []
    for sym in sb.SYMBOLS:
        if sym not in prices or sym not in averages:
            continue
        name = site_symbol(sym)
        open_trade = next((t for t in journal.open_trades()
                           if t["symbol"] == name and t.get("bot") == sb.BOT_NAME), None)
        action, reason = sb.decide_price(name, prices[sym], averages[sym], open_trade)
        if action == "buy" and time.time() < cooldown_until.get(sym, 0):
            mins = int((cooldown_until[sym] - time.time()) // 60) + 1
            action, reason = "hold", f"{name}: dipped, but pausing {mins} more min after the last sale."
        if action == "hold":
            notes.append(reason)
            continue
        tb.log(f"SWING {action.upper()} {reason}")
        if sb.act(trading, journal, sym, action, reason, open_trade):
            traded = True
            if action == "sell":
                cooldown_until[sym] = time.time() + COOLDOWN
    if status and notes:
        tb.log("status: " + " | ".join(notes))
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
    git("pull", "--rebase", "--autostash")
    averages, cooldown_until = {}, {}
    last_avg = last_trend = last_push = last_status = 0.0

    while True:
        try:
            now = time.time()
            utc_now = datetime.now(timezone.utc)
            if now - last_avg >= AVERAGE_REFRESH:
                averages = hourly_averages(data_client, utc_now)
                last_avg = now
                rotate_log()
            if now - last_trend >= TREND_EVERY:
                if last_trend and update_code():
                    restart(lock)
                tb.run(data_client, trading, dry_run=False, now=utc_now, journal_path=JOURNAL)
                save_locally("Trend bot: update paper trade log")
                last_trend = now
            show_status = now - last_status >= STATUS_EVERY
            if swing_check(trading, data_client, averages, cooldown_until, status=show_status):
                save_locally("Swing bot: update paper trade log")
            if show_status:
                last_status = now
            if now - last_push >= PUSH_EVERY and unpushed():
                push()
                last_push = now
            beat(f"checked live prices; {len(averages)} coins tracked")
        except Exception as err:  # network blips, Alpaca hiccups: wait and keep going
            tb.log(f"error: {err}. Trying again in 60 seconds.")
            time.sleep(60)
            continue
        time.sleep(CHECK_SECONDS)


if __name__ == "__main__":
    main()
