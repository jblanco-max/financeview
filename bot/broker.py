"""Everything that places orders or reads positions at Alpaca.

Built so that a slow fill, a lost connection or a restart can never double an order
or lose track of coins:

  - Every order gets our own client order id, saved to pending_orders.json BEFORE it is
    sent. If the send times out, the next check looks the order up by that id instead
    of sending another one.
  - Only one order at a time per bot and coin. A second one is refused while the first
    is unresolved.
  - An order that hasn't filled after FILL_TIMEOUT seconds is cancelled, and whatever
    part did fill is recorded.
  - Sells only what the account actually has available. A smaller fill closes only part
    of the trade; the rest stays open in the trade log.
  - If Alpaca can't be asked about a position, nothing is bought or sold that check.
    The bot never assumes the trade log's number is right.
  - Fees are measured from the account (coins received, cash received) when possible,
    and marked "feesEstimated" when the estimate had to be used.
"""
import json
import math
import os
import tempfile
import time
import uuid
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
PENDING_FILE = os.environ.get("PENDING_FILE") or os.path.join(HERE, "pending_orders.json")

FEE_RATE = 0.0025          # estimate used only when the real fee can't be measured
FEE_TOLERANCE = 0.006      # a gap this small (share of the trade) is fee dust, not a missing position
DUST_USD = 1.0             # leftovers worth less than this count as nothing
MIN_ENTRY_USD = 10.0       # smallest BUY the bots place (keys.env: MIN_TRADE_DOLLARS). Never applied to sells.
# Account-wide limits, across both bots and all coins (keys.env can change them):
MAX_TRADE_PCT_OF_EQUITY = 20    # one buy is at most this share of equity
MAX_COIN_EXPOSURE_PCT = 30      # all holdings of one coin, both bots together
MAX_TOTAL_EXPOSURE_PCT = 60     # everything held in crypto
FILL_TIMEOUT = 60          # seconds before an unfilled order is cancelled
LOST_AFTER = 120           # an order Alpaca has never heard of after this long was never placed
MEASURE_WINDOW = 300       # fees are measured from balance changes only within 5 minutes of the order

OPEN_STATES = {"new", "accepted", "pending_new", "partially_filled", "accepted_for_bidding",
               "pending_cancel", "pending_replace", "calculated", "held"}


class BrokerUnavailable(Exception):
    """Alpaca couldn't be asked. Nothing should be bought or sold on a guess."""


class DuplicateOrder(Exception):
    """An order for this bot and coin is still unresolved."""


def _log(msg):
    import trend_bot as tb
    tb.log(msg)


def _status(order):
    return str(getattr(order.status, "value", order.status)).lower()


def _not_found(err):
    return getattr(err, "status_code", None) == 404


def iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- account reads

def position(trading, symbol):
    """(qty, qty_available, price) of the account's position; (0, 0, None) if there is none.
    Raises BrokerUnavailable on any other error, so callers never act on a guess."""
    try:
        p = trading.get_open_position(symbol.replace("/", ""))
    except Exception as err:
        if _not_found(err):
            return 0.0, 0.0, None
        raise BrokerUnavailable(f"could not read the {symbol} position ({err})") from err
    qty = float(p.qty)
    avail = float(getattr(p, "qty_available", None) or qty)
    price = float(p.market_value) / qty if qty else None
    return qty, avail, price


def _account(trading):
    try:
        return trading.get_account()
    except Exception:
        return None


def buying_power(trading):
    a = _account(trading)
    if a is None:
        return None
    for field in ("non_marginable_buying_power", "cash"):
        v = getattr(a, field, None)
        if v not in (None, ""):
            return float(v)
    return None


def _cash(trading):
    a = _account(trading)
    return float(a.cash) if a is not None and getattr(a, "cash", None) not in (None, "") else None


def _setting(name, default):
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else float(default)


def limits():
    """The account-wide limits in force, for the startup log line."""
    return {"MIN_TRADE_DOLLARS": _setting("MIN_TRADE_DOLLARS", MIN_ENTRY_USD),
            "MAX_TRADE_PCT_OF_EQUITY": _setting("MAX_TRADE_PCT_OF_EQUITY", MAX_TRADE_PCT_OF_EQUITY),
            "MAX_COIN_EXPOSURE_PCT": _setting("MAX_COIN_EXPOSURE_PCT", MAX_COIN_EXPOSURE_PCT),
            "MAX_TOTAL_EXPOSURE_PCT": _setting("MAX_TOTAL_EXPOSURE_PCT", MAX_TOTAL_EXPOSURE_PCT)}


def holdings_value(trading):
    """{"SOL/USD": market value, ...} of everything the account holds, tracked or not.
    Raises BrokerUnavailable: exposure is never assumed to be zero."""
    try:
        positions = trading.get_all_positions()
    except Exception as err:
        raise BrokerUnavailable(f"could not read account positions ({err})") from err
    out = {}
    for p in positions:
        sym = str(p.symbol)
        sym = sym if "/" in sym else (sym[:-3] + "/USD" if sym.endswith("USD") else sym)
        out[sym] = out.get(sym, 0.0) + abs(float(p.market_value))
    return out


def pending_buys(trading, book=None):
    """{"SOL/USD": dollars} of buy orders not filled yet: ours waiting in pending_orders.json,
    plus any other open buy order at Alpaca (placed by hand, or by an older copy).
    Fails closed: an open order that can't be valued raises BrokerUnavailable."""
    from alpaca.trading.enums import QueryOrderStatus
    from alpaca.trading.requests import GetOrdersRequest
    out, ours = {}, set()
    for p in (book.orders if book else []):
        if p["side"] == "buy":
            out[p["symbol"]] = out.get(p["symbol"], 0.0) + float(p.get("notional") or 0)
            ours.add(p["clientOrderId"])
    try:
        orders = trading.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))
    except Exception as err:
        raise BrokerUnavailable(f"could not read open orders ({err})") from err
    for o in orders:
        if str(getattr(o.side, "value", o.side)).lower() != "buy" or o.client_order_id in ours:
            continue
        sym = str(o.symbol)
        sym = sym if "/" in sym else sym[:-3] + "/USD"
        left = None
        if getattr(o, "notional", None) not in (None, ""):
            left = float(o.notional) - float(o.filled_qty or 0) * float(o.filled_avg_price or 0)
        elif getattr(o, "limit_price", None) not in (None, "") and getattr(o, "qty", None) not in (None, ""):
            left = (float(o.qty) - float(o.filled_qty or 0)) * float(o.limit_price)
        if left is None:
            raise BrokerUnavailable(f"can't value the open {sym} buy order {o.client_order_id}")
        out[sym] = out.get(sym, 0.0) + max(left, 0.0)
    return out


def trade_dollars(trading, prefix, default, symbol=None, book=None):
    """How much one buy may spend, and why if it's less than asked. Returns (dollars, note).

    Starts from keys.env (for example SWING_TRADE_DOLLARS=1500 or SWING_TRADE_PCT_OF_EQUITY=10,
    default 1500), then trims it to every limit: MAX_TRADE_DOLLARS, MAX_TRADE_PCT_OF_EQUITY,
    the room left under MAX_COIN_EXPOSURE_PCT and MAX_TOTAL_EXPOSURE_PCT (both bots together,
    untracked coins and buy orders not filled yet included), and the cash available.
    Fails closed: if equity, cash or positions can't be read it raises BrokerUnavailable
    instead of falling back to a default. Returns 0 when the result is below MIN_TRADE_DOLLARS."""
    a = _account(trading)
    try:
        equity = float(a.equity)
        cash = buying_power(trading)
        if cash is None:
            raise ValueError("no cash figure")
    except Exception as err:
        raise BrokerUnavailable(f"could not read the account balance for position sizing ({err})") from err
    held = holdings_value(trading)
    for sym, dollars in pending_buys(trading, book).items():
        held[sym] = held.get(sym, 0.0) + dollars

    lim = limits()
    pct = os.environ.get(f"{prefix}_PCT_OF_EQUITY")
    wanted = equity * float(pct) / 100 if pct else _setting(f"{prefix}_DOLLARS", default)
    caps = [(wanted, "")]
    if os.environ.get("MAX_TRADE_DOLLARS"):
        caps.append((float(os.environ["MAX_TRADE_DOLLARS"]), "MAX_TRADE_DOLLARS"))
    caps.append((equity * lim["MAX_TRADE_PCT_OF_EQUITY"] / 100,
                 f"{lim['MAX_TRADE_PCT_OF_EQUITY']:g}% of equity per trade"))
    if symbol:
        caps.append((equity * lim["MAX_COIN_EXPOSURE_PCT"] / 100 - held.get(symbol, 0.0),
                     f"the {lim['MAX_COIN_EXPOSURE_PCT']:g}% limit for one coin"))
    caps.append((equity * lim["MAX_TOTAL_EXPOSURE_PCT"] / 100 - sum(held.values()),
                 f"the {lim['MAX_TOTAL_EXPOSURE_PCT']:g}% limit for all crypto"))
    caps.append((cash * 0.98, "the cash available"))   # leave room for the fee
    dollars, why = min(caps, key=lambda c: c[0])
    note = f"trimmed to ${max(dollars, 0):,.2f} by {why}" if why else ""
    if dollars < lim["MIN_TRADE_DOLLARS"]:
        return 0.0, (f"no room: {why} leaves ${max(dollars, 0):,.2f}, under the "
                     f"${lim['MIN_TRADE_DOLLARS']:,.2f} minimum buy")
    return round(dollars, 2), note


_RULES = {}


def asset_rules(trading, symbol):
    """(min_order_size, min_trade_increment) in coins, from Alpaca's own asset data.
    Cached. (None, None) if Alpaca can't say; exits then still try, and Alpaca decides."""
    if symbol in _RULES:
        return _RULES[symbol]
    rules = (None, None)
    for name in (symbol, symbol.replace("/", "")):
        try:
            a = trading.get_asset(name)
            rules = (float(a.min_order_size) if getattr(a, "min_order_size", None) not in (None, "") else None,
                     float(a.min_trade_increment) if getattr(a, "min_trade_increment", None) not in (None, "") else None)
            _RULES[symbol] = rules
            break
        except Exception:
            continue
    return rules


# ---------------------------------------------------------------- pending orders

class OrderBook:
    """Orders sent but not yet written to the trade log. Lives in pending_orders.json next
    to the bot (never pushed to the website), so a restart picks up where it left off."""

    def __init__(self, path=None):
        self.path = path or PENDING_FILE
        self.orders = []
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.orders = json.load(f).get("orders", [])

    def get(self, cid):
        return next((o for o in self.orders if o["clientOrderId"] == cid), None)

    def for_coin(self, bot, symbol):
        return next((o for o in self.orders if o["bot"] == bot and o["symbol"] == symbol), None)

    def any_for_symbol(self, symbol):
        return any(o["symbol"] == symbol for o in self.orders)

    def add(self, order):
        self.orders.append(order)
        self.save()

    def remove(self, cid):
        self.orders = [o for o in self.orders if o["clientOrderId"] != cid]
        self.save()

    def update(self, cid, **fields):
        self.get(cid).update(fields)
        self.save()

    def save(self):
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump({"orders": self.orders}, f, indent=2)
        os.replace(tmp, self.path)


def client_id(bot, symbol, side):
    tag = "swing" if "swing" in bot.lower() else "trend"
    return f"{tag}-{symbol.replace('/', '')}-{side}-{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------- placing orders

def _submit(trading, journal, book, *, bot, symbol, side, reason, trade_id=None,
            qty=None, notional=None, clock=time.time, sleep=time.sleep):
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest

    if book.for_coin(bot, symbol):
        raise DuplicateOrder(f"{bot} already has an unresolved {symbol} order")
    pos_qty, _, _ = position(trading, symbol)          # BrokerUnavailable stops us here
    cid = client_id(bot, symbol, side)
    book.add({"clientOrderId": cid, "bot": bot, "symbol": symbol, "side": side,
              "tradeId": trade_id, "qty": qty, "notional": notional, "reason": reason,
              "createdAt": clock(), "positionBefore": pos_qty, "cashBefore": _cash(trading)})
    req = MarketOrderRequest(symbol=symbol, qty=qty, notional=notional, client_order_id=cid,
                             side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                             time_in_force=TimeInForce.GTC)
    try:
        trading.submit_order(req)
    except Exception as err:
        # It may or may not have reached Alpaca. Don't resend: look it up next check.
        _log(f"  order {cid} send failed ({err}); will look it up by id before doing anything else")
        return False
    return resolve(trading, journal, book, cid, wait=FILL_TIMEOUT, clock=clock, sleep=sleep)


def resolve(trading, journal, book, cid, wait=0, clock=time.time, sleep=time.sleep):
    """Finds out what happened to a pending order and writes the result to the trade log.
    Returns True if the trade log changed. Leaves the order pending if Alpaca can't be
    reached or the order is still working."""
    p = book.get(cid)
    if p is None:
        return False
    deadline = clock() + wait
    while True:
        try:
            order = trading.get_order_by_client_id(cid)
        except Exception as err:
            if _not_found(err) and clock() - p["createdAt"] >= LOST_AFTER:
                _log(f"  order {cid} never reached Alpaca; nothing was traded")
                book.remove(cid)
            return False
        state = _status(order)
        if state not in OPEN_STATES:
            break
        if clock() >= deadline:
            if clock() - p["createdAt"] < FILL_TIMEOUT:
                return False                     # still young: check again next time
            _log(f"  order {cid} not filled after {FILL_TIMEOUT}s ({state}); cancelling it")
            try:
                trading.cancel_order_by_id(order.id)
                order = trading.get_order_by_client_id(cid)
            except Exception as err:
                _log(f"  cancel of {cid} not confirmed yet ({err}); will check again")
                return False
            if _status(order) in OPEN_STATES:
                return False
            break
        sleep(2)
    return _apply(trading, journal, book, p, order, clock)


def _apply(trading, journal, book, p, order, clock):
    filled = float(order.filled_qty or 0)
    state = _status(order)
    name = p["symbol"].replace("/USD", "")
    if filled <= 0:
        _log(f"  order {p['clientOrderId']} ended {state} with nothing filled")
        book.remove(p["clientOrderId"])
        return False
    price = float(order.filled_avg_price)
    fresh = clock() - p["createdAt"] <= MEASURE_WINDOW

    if p["side"] == "buy":
        net, fees, estimated = filled, filled * price * FEE_RATE, True
        if fresh:
            try:
                after, _, _ = position(trading, p["symbol"])
                got = after - (p["positionBefore"] or 0)
                if 0 < got <= filled * (1 + 1e-9) and (filled - got) / filled <= 0.01:
                    got = min(got, filled)                # float noise
                    net, fees, estimated = got, (filled - got) * price, False
            except BrokerUnavailable:
                pass
        journal.open_trade(p["symbol"], "long", net, price, reason=p["reason"], bot=p["bot"],
                           fees=fees, fees_estimated=estimated, order_id=p["clientOrderId"],
                           trade_id=p["tradeId"])
        note = "" if state == "filled" else f" (partly filled, order {state})"
        _log(f"  bought {net:.9g} {name} at ${price:,.2f}{note}")
    else:
        proceeds = filled * price
        fees, estimated = proceeds * FEE_RATE, True
        if fresh and p.get("cashBefore") is not None:
            after = _cash(trading)
            if after is not None:
                fee = proceeds - (after - p["cashBefore"])
                if -0.01 <= fee <= proceeds * 0.01:      # a cent of float noise either way is fine
                    fees, estimated = max(fee, 0.0), False
        t = journal.record_exit(p["tradeId"], filled, price, exit_reason=p["reason"], fees=fees,
                                fees_estimated=estimated, order_id=p["clientOrderId"])
        left = "" if t["status"] == "closed" else f"; {t['size']:.9g} {name} still open in the trade log"
        _log(f"  sold {filled:.9g} {name} at ${price:,.2f}{left}")
    book.remove(p["clientOrderId"])
    return True


def resolve_all(trading, journal, book, clock=time.time, sleep=time.sleep):
    changed = False
    for p in list(book.orders):
        changed = resolve(trading, journal, book, p["clientOrderId"], clock=clock, sleep=sleep) or changed
    return changed


# ---------------------------------------------------------------- reconciliation

class Recon:
    def __init__(self, symbol, state, broker=None, logged=0.0, available=None, note=""):
        self.symbol, self.state, self.broker, self.logged = symbol, state, broker, logged
        self.available, self.note = available, note

    @property
    def can_buy(self):
        return self.state == "ok"

    @property
    def can_sell(self):
        return self.state in ("ok", "untracked", "missing")


def reconcile(trading, journal, book, symbol):
    """Compares what Alpaca holds with what the trade log says all bots hold.
      ok         they match (within fee dust)
      untracked  the account holds more than the log shows; no new buys of this coin
      missing    the log shows more than the account holds; no new buys, sells capped
      busy       an order is still being worked out; no new orders
      unknown    Alpaca couldn't be reached; no orders at all"""
    name = symbol.replace("/USD", "")
    logged = sum(t["size"] for t in journal.open_trades() if t["symbol"] == name)
    if book.any_for_symbol(symbol):
        return Recon(symbol, "busy", logged=logged, note=f"{name}: an order is still being confirmed.")
    try:
        qty, avail, price = position(trading, symbol)
    except BrokerUnavailable as err:
        return Recon(symbol, "unknown", logged=logged, note=f"{name}: {err}; not trading it this check.")
    ref = price or next((t["entry"] for t in journal.open_trades() if t["symbol"] == name), None)
    gap = qty - logged
    tol = max(logged * FEE_TOLERANCE, DUST_USD / ref if ref else 0)
    if abs(gap) <= tol:
        return Recon(symbol, "ok", qty, logged, avail)
    value = f" (about ${abs(gap) * ref:,.2f})" if ref else ""
    if gap > 0:
        return Recon(symbol, "untracked", qty, logged, avail,
                     f"{name}: the account holds {gap:.9g} more than the trade log{value}; no new buys until that's sorted out.")
    return Recon(symbol, "missing", qty, logged, avail,
                 f"{name}: the trade log shows {-gap:.9g} more than the account holds{value}; no new buys, sells capped at what's there.")


# ---------------------------------------------------------------- the two actions bots use

def buy(trading, journal, book, bot, symbol, dollars, reason, clock=time.time, sleep=time.sleep):
    if dollars < _setting("MIN_TRADE_DOLLARS", MIN_ENTRY_USD):
        _log(f"  skipped: ${dollars:,.2f} is under the minimum buy for {symbol}")
        return False
    return _submit(trading, journal, book, bot=bot, symbol=symbol, side="buy", reason=reason,
                   trade_id=uuid.uuid4().hex[:10], notional=dollars, clock=clock, sleep=sleep)


_STUCK_NOTED = {}


def sell(trading, journal, book, trade, symbol, reason, clock=time.time, sleep=time.sleep):
    """Sells this trade's coins, but never more than the account has available.
    No dollar minimum: an exit is never refused for being small. Only Alpaca's own
    smallest order size and quantity step for the coin apply."""
    _, avail, _ = position(trading, symbol)            # BrokerUnavailable: no guessing
    remaining = trade["size"]
    min_size, step = asset_rules(trading, symbol)
    step = step or 1e-9
    qty = math.floor(min(remaining, avail) / step + 1e-9) * step   # round down to Alpaca's step
    qty = float(f"{qty:.12g}")
    if qty <= 0:
        _log(f"  can't sell {trade['symbol']}: the account shows only {avail:.9g} available "
             f"against {remaining:.9g} in the trade log; trade left open")
        return False
    if min_size and qty < min_size:
        key = (trade["id"], round(qty, 12))
        if clock() - _STUCK_NOTED.get(key, 0) >= 3600:  # say it once an hour, not every check
            _log(f"  can't sell {qty:.9g} {trade['symbol']}: below Alpaca's smallest order of "
                 f"{min_size:g}. Left open; sell it by hand in Alpaca if it matters.")
            _STUCK_NOTED[key] = clock()
        return False
    return _submit(trading, journal, book, bot=trade["bot"], symbol=symbol, side="sell",
                   reason=reason, trade_id=trade["id"], qty=qty, clock=clock, sleep=sleep)
