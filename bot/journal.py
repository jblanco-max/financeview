"""Keeps your bot's trades in the exact format the site's trade log reads
(data/trades.json). The bot calls open_trade() after a buy fills and
close_trade() after the matching sell fills. Nothing here talks to a broker.
"""
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone

# Site symbols (lib/symbols.js keys). Alpaca crypto uses "BTC/USD" style names.
ALPACA_TO_SITE = {"BTC/USD": "BTC", "ETH/USD": "ETH", "SOL/USD": "SOL"}
SITE_SYMBOLS = {"BTC", "ETH", "SOL", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA"}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def site_symbol(broker_symbol):
    sym = ALPACA_TO_SITE.get(broker_symbol, broker_symbol.replace("/USD", ""))
    if sym not in SITE_SYMBOLS:
        # The site still lists it, but open trades won't get a live price.
        print(f"note: {sym} is not on the site's market list (lib/symbols.js)")
    return sym


class TradeJournal:
    def __init__(self, path, starting_balance=10000):
        self.path = path
        if os.path.exists(path):
            with open(path) as f:
                self.data = json.load(f)
        else:
            self.data = {"mode": "paper", "sample": False,
                         "startingBalance": starting_balance, "trades": []}
            self.save()
        # First real run: drop the sample trades so they never mix with real ones.
        if self.data.get("sample"):
            self.data = {"mode": "paper", "sample": False,
                         "startingBalance": starting_balance, "trades": []}
            self.save()

    def open_trade(self, broker_symbol, side, size, entry, reason, bot, fees=0.0):
        trade = {
            "id": uuid.uuid4().hex[:10],
            "bot": bot,
            "symbol": site_symbol(broker_symbol),
            "side": side,                 # "long" or "short"
            "size": float(size),          # coins or shares actually filled
            "entry": float(entry),        # average fill price
            "exit": None,
            "fees": round(float(fees), 2),
            "openedAt": now_iso(),
            "closedAt": None,
            "status": "open",
            "reason": reason,             # one plain sentence: why it opened
            "exitReason": "",
        }
        self.data["trades"].append(trade)
        self.save()
        return trade["id"]

    def close_trade(self, trade_id, exit_price, exit_reason, fees=0.0):
        t = self._find(trade_id)
        t["exit"] = float(exit_price)
        t["fees"] = round(t["fees"] + float(fees), 2)
        t["closedAt"] = now_iso()
        t["status"] = "closed"
        t["exitReason"] = exit_reason
        self.save()
        return t

    def open_trades(self):
        return [t for t in self.data["trades"] if t["status"] == "open"]

    def _find(self, trade_id):
        for t in self.data["trades"]:
            if t["id"] == trade_id:
                return t
        raise KeyError(trade_id)

    def save(self):
        # Write to a temp file then swap, so a crash never leaves half a file.
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=2)
            f.write("\n")
        os.replace(tmp, self.path)
