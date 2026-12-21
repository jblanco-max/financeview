"""A pretend Alpaca paper account for the offline tests. Nothing here talks to the internet.

It behaves like Alpaca where it matters for safety: positions and cash change on fills,
buy fees come out of the coins received and sell fees out of the cash, orders are found
by our client order id, and missing positions or orders answer with a 404.
Switches let a test break it on purpose: slow orders, partial fills, lost replies, outages.
"""
from types import SimpleNamespace as NS


class NotFound(Exception):
    status_code = 404


class Outage(Exception):
    status_code = 503


class FakeAlpaca:
    def __init__(self, prices, cash=100_000.0, fee_rate=0.0, holding=None):
        self.prices = prices                 # {"BTC/USD": 100.0}
        self.cash = cash
        self.fee_rate = fee_rate
        self.positions = {}                  # {"BTCUSD": [qty, qty_available]}
        for sym, qty in (holding or {}).items():
            self.positions[sym] = [qty, qty]
        self.orders = {}                     # client id -> order
        self.submitted = []                  # every request that reached the "broker"
        # switches
        self.fill_mode = "fill"              # "fill" | "never" | ("partial", share)
        self.lose_reply = False              # order is placed but the reply never arrives
        self.drop_request = False            # request is lost before it reaches the broker
        self.position_outage = False
        self.order_lookup_outage = False
        self.locked = {}                     # coins held back from qty_available
        self.asset_rules = {}                # {"SOL/USD": (min_order_size, min_trade_increment)}
        self.account_outage = False

    # -- orders
    def submit_order(self, req):
        if self.drop_request:
            raise ConnectionError("connection reset")
        sym = req.symbol
        cid = req.client_order_id
        if cid in self.orders:
            raise Exception("client_order_id must be unique")   # Alpaca refuses duplicates too
        price = self.prices[sym]
        want = req.qty if req.qty is not None else req.notional / price
        order = NS(id=f"alp-{len(self.orders)}", client_order_id=cid, symbol=sym, req=req, side=req.side,
                   notional=req.notional, qty=req.qty, limit_price=getattr(req, "limit_price", None),
                   status="new", filled_qty="0", filled_avg_price=None, want=want, price=price)
        self.orders[cid] = order
        self.submitted.append(req)
        if self.fill_mode == "fill":
            self._fill(order, want, "filled")
        elif isinstance(self.fill_mode, tuple) and self.fill_mode[0] == "partial":
            self._fill(order, want * self.fill_mode[1], "partially_filled")
        if self.lose_reply:
            raise TimeoutError("read timed out")
        return order

    def _fill(self, order, qty, status):
        key = order.symbol.replace("/", "")
        side = str(getattr(order.req.side, "value", order.req.side)).lower()
        pos = self.positions.setdefault(key, [0.0, 0.0])
        price = order.price
        if side == "buy":
            self.cash -= qty * price
            got = qty * (1 - self.fee_rate)
            pos[0] += got
            pos[1] += got
        else:
            if qty > pos[1] + 1e-12:
                raise Exception(f"insufficient qty available: {pos[1]} < {qty}")
            pos[0] -= qty
            pos[1] -= qty
            self.cash += qty * price * (1 - self.fee_rate)
        if pos[0] <= 1e-12:
            del self.positions[key]
        order.filled_qty = str(qty)
        order.filled_avg_price = str(price)
        order.status = status

    def get_order_by_client_id(self, cid):
        if self.order_lookup_outage:
            raise Outage("service unavailable")
        if cid not in self.orders:
            raise NotFound("order not found")
        return self.orders[cid]

    def cancel_order_by_id(self, oid):
        for o in self.orders.values():
            if o.id == oid and o.status in ("new", "partially_filled"):
                o.status = "canceled"

    # -- account
    def get_open_position(self, symbol):
        if self.position_outage:
            raise Outage("service unavailable")
        if symbol not in self.positions:
            raise NotFound("position does not exist")
        qty, avail = self.positions[symbol]
        avail = max(0.0, avail - self.locked.get(symbol, 0.0))
        price = self.prices[f"{symbol[:-3]}/USD"]
        return NS(qty=str(qty), qty_available=str(avail), market_value=str(qty * price))

    def get_all_positions(self):
        if self.position_outage:
            raise Outage("service unavailable")
        return [NS(symbol=s, qty=str(q), market_value=str(q * self.prices[f"{s[:-3]}/USD"]))
                for s, (q, _) in self.positions.items()]

    def get_orders(self, filter=None):
        if self.order_lookup_outage:
            raise Outage("service unavailable")
        return [o for o in self.orders.values() if o.status in ("new", "partially_filled")]

    def get_asset(self, symbol):
        rules = self.asset_rules.get(symbol)
        if rules is None:
            raise NotFound("asset not found")
        return NS(symbol=symbol, min_order_size=str(rules[0]), min_trade_increment=str(rules[1]))

    def get_account(self):
        if self.account_outage:
            raise Outage("service unavailable")
        equity = self.cash + sum(q * self.prices[f"{s[:-3]}/USD"] for s, (q, _) in self.positions.items())
        return NS(cash=str(self.cash), non_marginable_buying_power=str(self.cash), equity=str(equity))
