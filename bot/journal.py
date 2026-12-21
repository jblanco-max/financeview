"""Keeps your bot's trades in the exact format the site's trade log reads
(data/trades.json). The bot calls open_trade() after a buy fills and
close_trade() after the matching sell fills. Nothing here talks to a broker.
"""
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone

FEE_TOLERANCE = 0.006   # same as broker.py: a gap this small is fee dust
DUST_USD = 1.0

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

    def open_trade(self, broker_symbol, side, size, entry, reason, bot, fees=0.0,
                   fees_estimated=False, order_id=None, trade_id=None):
        trade = {
            "id": trade_id or uuid.uuid4().hex[:10],
            "bot": bot,
            "symbol": site_symbol(broker_symbol),
            "side": side,                 # "long" or "short"
            "size": float(size),          # coins held now (after any partial sells)
            "entry": float(entry),        # average fill price
            "exit": None,                 # average sell price once fully closed
            "fees": round(float(fees), 2),
            "openedAt": now_iso(),
            "closedAt": None,
            "status": "open",
            "reason": reason,             # one plain sentence: why it opened
            "exitReason": "",
            "originalSize": float(size),
            "entryOrderId": order_id,     # our client order id at Alpaca
            "exits": [],                  # every sell, including partial ones
        }
        if fees_estimated:
            trade["feesEstimated"] = True
        self.data["trades"].append(trade)
        self.save()
        return trade["id"]

    def record_exit(self, trade_id, qty, price, exit_reason, fees=0.0, fees_estimated=False,
                    order_id=None):
        """Records a sell of qty coins. The trade closes only when what's left is fee dust;
        otherwise it stays open with the smaller size, and realizedPnl shows what the
        sold part made so far."""
        t = self._find(trade_id)
        if t["status"] != "open":
            raise ValueError(f"trade {trade_id} is already closed")
        qty, price = float(qty), float(price)
        t.setdefault("originalSize", t["size"])
        t.setdefault("exits", [])
        entry_fees = t.setdefault("entryFees", t["fees"])
        t["exits"].append({"qty": qty, "price": price, "fees": round(float(fees), 2),
                           "at": now_iso(), "orderId": order_id, "reason": exit_reason,
                           **({"feesEstimated": True} if fees_estimated else {})})
        if fees_estimated:
            t["feesEstimated"] = True
        sold = sum(e["qty"] for e in t["exits"])
        exit_fees = sum(e["fees"] for e in t["exits"])
        remaining = t["size"] - qty
        dust = max(t["originalSize"] * FEE_TOLERANCE, DUST_USD / price)
        if remaining <= dust:
            # Fully closed. size becomes the coins sold and exit their average price,
            # so the site's (exit - entry) * size - fees is the real profit.
            t["size"] = sold
            t["exit"] = sum(e["qty"] * e["price"] for e in t["exits"]) / sold
            t["fees"] = round(entry_fees + exit_fees, 2)
            t["closedAt"] = now_iso()
            t["status"] = "closed"
            t["exitReason"] = exit_reason
            t.pop("realizedPnl", None)
            if remaining > 1e-12:
                t["dustLeft"] = remaining
        else:
            t["size"] = remaining
            t["realizedPnl"] = round(sum((e["price"] - t["entry"]) * e["qty"] for e in t["exits"])
                                     - exit_fees, 2)
        self.save()
        return t

    def close_trade(self, trade_id, exit_price, exit_reason, fees=0.0):
        """Closes the whole trade at one price (kept for older callers)."""
        t = self._find(trade_id)
        return self.record_exit(trade_id, t["size"], exit_price, exit_reason, fees)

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
