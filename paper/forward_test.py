"""Paper forward test: four strategies, four separate simulated portfolios, live prices.

    python paper/forward_test.py --setup        once: freezes the settings and starts the clock
    python paper/forward_test.py                runs (start-forward-test.bat does this at sign-in)
    python paper/forward_test.py --status       prints where each portfolio stands

ISOLATED BY DESIGN: this program never creates an Alpaca trading client, never places or
cancels an order, and doesn't read the trade log. It reads public crypto prices (no keys)
and keeps its own simulated books in paper/state.json.

Portfolios, each run twice, at $1,000 and at $100, all starting together:
  Original swing      the swing bot's rules as of setup (frozen copy)
  Original trend      the trend bot's rules as of setup (frozen copy)
  Cost-aware swing    original swing, but only entries the cost-aware model expects to clear
                      fees, spread, slippage and an uncertainty margin
  ML swing            original swing, but only entries the machine-learning model approves
The two model portfolios use the versions pinned at setup: promoted versions by default.
If none is promoted they stay off, unless --experimental pins a candidate on purpose
(labeled experimental everywhere). Settings never change after setup; --reset starts over.

The 60-90 day clock starts only once ALL FOUR strategies are verified active: both model
portfolios pinned and loadable, and live prices plus fresh hourly candles arriving for
every coin. Until then the summary says what it's waiting for.

Everything is recorded in paper/journal.jsonl: every entry and exit (with the market
condition, the model's prediction, and the best and worst price while held), every refused
entry, and what each refused entry would have done (a "shadow" trade with the same exit
rules). data/forward/summary.json feeds the website's Learning page.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "backtest"))
sys.path.insert(0, os.path.join(REPO, "bot"))

import engine as E  # noqa: E402
import features as F  # noqa: E402
import registry  # noqa: E402

# Windows consoles and pipes default to cp1252: never crash on a character it can't show.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass


CONFIG = os.environ.get("FORWARD_CONFIG") or os.path.join(HERE, "forward_config.json")
STATE = os.environ.get("FORWARD_STATE") or os.path.join(HERE, "state.json")
JOURNAL = os.environ.get("FORWARD_JOURNAL") or os.path.join(HERE, "journal.jsonl")
SUMMARY = os.environ.get("FORWARD_SUMMARY") or os.path.join(REPO, "data", "forward", "summary.json")
LOG = os.path.join(HERE, "forward.log")
COINS = F.COINS
CHECK_SECONDS = 20
BAR_REFRESH = 10 * 60
HISTORY_DAYS = 230              # enough hourly candles for the 200-day average
PRICE_MAX_AGE = 5 * 60
AVG_MAX_AGE = 75 * 60
BAR_MAX_AGE = 3 * 60 * 60
COOLDOWN = 30 * 60
SUMMARY_EVERY = 5 * 60
COMMIT_EVERY = 30 * 60
LOCK_PORT = 47614
LEARN_EVERY = 6 * 3600          # how often to ask the learning pipeline whether a weekly retrain is due
TARGET_DAYS = [60, 90]
NAMES = ["Original swing", "Original trend", "Cost-aware swing", "ML swing"]
BALANCES = [1000.0, 100.0]


def log(msg):
    line = f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}  {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- setup (frozen settings)

def setup(experimental_cost=None, experimental_ml=None, balances=None, reset=False, now=None,
          allow_partial=False):
    """Freezes the settings. The clock starts later, once all four strategies are verified
    active (see Runner.verify). Refuses to overwrite a running test unless reset=True
    (which archives the old one), and refuses to set up with a model portfolio that can't
    run unless allow_partial=True (then the clock never starts, so nothing is evaluated)."""
    now = now or time.time()
    if os.path.exists(CONFIG) and not reset:
        raise SystemExit(f"A forward test is already running since {json.load(open(CONFIG, encoding="utf-8"))['started_at']}. "
                         "Its settings are frozen; use --reset to archive it and start over.")
    if reset:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for p in (CONFIG, STATE, JOURNAL):
            if os.path.exists(p):
                os.replace(p, f"{p}.{stamp}.old")
    pins = {}
    for kind, forced in (("cost-aware", experimental_cost), ("ml", experimental_ml)):
        if forced:
            v = registry.get(forced)
            if v is None:
                raise SystemExit(f"No model version {forced}")
            pins[kind] = {"version": forced, "status": v["status"],
                          "experimental": v["status"] not in ("promoted",)}
        else:
            v = registry.promoted(kind)
            pins[kind] = ({"version": v["id"], "status": "promoted", "experimental": False} if v else None)
    missing = [k for k, v in pins.items() if v is None]
    if missing and not allow_partial:
        raise SystemExit(
            f"Can't start: no {' or '.join(missing)} model to run. All four portfolios must be active before "
            "the evaluation clock starts. Promote a validated version (backtest/promote.py), or pin one on "
            "purpose with --experimental-cost-aware / --experimental-ml.")
    for kind, v in pins.items():
        if v:
            registry.load_model(v["version"])          # must load now, not fail later
    cfg = {"set_up_at": iso(now), "started_at": None, "started_ts": None, "balances": balances or BALANCES,
           "costs": asdict(E.Costs()), "partial": bool(missing),
           "swing_rules": {k: v for k, v in asdict(E.Swing()).items() if k not in ("name",)},
           "trend_rules": {k: v for k, v in asdict(E.Trend()).items() if k not in ("name",)},
           "models": pins, "target_days": TARGET_DAYS, "code_version": _git_head()}
    atomic_json(CONFIG, cfg)
    return cfg


def _git_head():
    try:
        return subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=20).stdout.strip() or None
    except Exception:
        return None


# ---------------------------------------------------------------- market data

class Market:
    """Hourly candles per coin (refreshed every 10 minutes) and live prices."""

    def __init__(self, data_client):
        self.client = data_client
        self.bars = {c: {} for c in COINS}       # coin -> {hour_ts: (o, h, l, c)}
        self.fetched_at = 0.0
        self.built = {}

    def refresh(self, now):
        from alpaca.data.requests import CryptoBarsRequest
        from alpaca.data.timeframe import TimeFrame
        first = not any(self.bars.values())
        start = datetime.fromtimestamp(now, timezone.utc) - timedelta(days=HISTORY_DAYS if first else 3)
        res = self.client.get_crypto_bars(CryptoBarsRequest(symbol_or_symbols=COINS, timeframe=TimeFrame.Hour,
                                                            start=start))
        for c in COINS:
            for b in res.data.get(c, []):
                ts = int(b.timestamp.timestamp())
                if ts + 3600 <= now:                              # finished candles only
                    self.bars[c][ts] = (float(b.open), float(b.high), float(b.low), float(b.close))
            cutoff = now - (HISTORY_DAYS + 5) * E.DAY
            for ts in [t for t in self.bars[c] if t < cutoff]:
                del self.bars[c][ts]
        self.fetched_at = now
        self.built = {}
        for c in COINS:
            if not self.bars[c]:
                continue
            ts = sorted(self.bars[c])
            raw = E.Series(c, ts, *[[self.bars[c][t][j] for t in ts] for j in range(4)])
            s = E.align([raw])[0]                                 # full hourly timeline, gaps kept
            self.built[c] = (s, E.Indicators(s), F.Extra(s))

    def prices(self, now):
        from alpaca.data.requests import CryptoLatestTradeRequest
        res = self.client.get_crypto_latest_trade(CryptoLatestTradeRequest(symbol_or_symbols=COINS))
        out = {}
        for c, t in res.items():
            ts = getattr(t, "timestamp", None)
            if ts is None:
                continue                      # no timestamp: can't prove it's fresh, so it isn't
            if now - ts.timestamp() <= PRICE_MAX_AGE:
                out[c] = float(t.price)
        return out

    def context(self, coin, now):
        """(series, indicators, extra, last finished index, fresh 24h average or None)."""
        b = self.built.get(coin)
        if not b:
            return None
        s, ind, ex = b
        last = len(s.t) - 1
        fresh = (now - self.fetched_at <= AVG_MAX_AGE and s.c[last] is not None
                 and now - (s.t[last] + 3600) <= BAR_MAX_AGE)
        return s, ind, ex, last, (ind.avg24[last] if fresh else None)


# ---------------------------------------------------------------- portfolios

class Portfolio:
    def __init__(self, name, kind, cash, costs, swing=None, trend=None, model=None, model_info=None):
        self.name, self.kind = name, kind
        self.key = f"{name} ${cash:,.0f}"
        self.start_cash = self.cash = cash
        self.costs, self.swing, self.trend = costs, swing, trend
        self.model, self.model_info = model, model_info
        self.positions, self.shadows, self.cooldown = {}, {}, {}
        self.trades, self.refused, self.curve = [], [], []
        self.last_refusal = {}
        self.disabled = None
        self.last_day = None

    # --- money
    def equity(self, prices):
        return self.cash + sum(p["qty"] * prices.get(c, p["last"]) for c, p in self.positions.items())

    def size(self, coin, prices):
        eq = self.equity(prices)
        held_coin = sum(p["qty"] * prices.get(c, p["last"]) for c, p in self.positions.items() if c == coin)
        held = sum(p["qty"] * prices.get(c, p["last"]) for c, p in self.positions.items())
        rules = self.swing or self.trend
        want = rules.dollars if not rules.pct_of_equity else eq * rules.pct_of_equity / 100
        d = min(want, eq * self.costs.max_trade_pct / 100, eq * self.costs.max_coin_pct / 100 - held_coin,
                eq * self.costs.max_total_pct / 100 - held, self.cash * 0.98)
        return d if d >= self.costs.min_entry_usd else 0.0

    def buy(self, coin, mid, now, prices, reason, feats=None, pred=None, journal=None):
        dollars = self.size(coin, prices)
        if not dollars:
            return False
        px = mid * (1 + self.costs.adverse)
        got = dollars / px
        self.cash -= dollars
        self.positions[coin] = {"qty": got * (1 - self.costs.fee), "got": got, "cost": dollars, "entry_px": px,
                                "entry_mid": mid, "opened": now, "peak": mid, "hi": mid, "lo": mid, "last": mid,
                                "reason": reason, "condition": F.condition(feats) if feats else None,
                                "p": pred.get("p") if pred else None, "edge": pred.get("edge") if pred else None}
        _j(journal, {"type": "entry", "portfolio": self.name, "balance": self.start_cash, "t": iso(now), "coin": coin, "mid": mid, "dollars": dollars,
                     "reason": reason, "condition": self.positions[coin]["condition"], "features": feats,
                     "prediction": _clean(pred)})
        return True

    def sell(self, coin, mid, now, reason, journal=None):
        p = self.positions.pop(coin)
        px = mid * (1 - self.costs.adverse)
        sale = p["qty"] * px
        fee = sale * self.costs.fee
        self.cash += sale - fee
        net = sale - fee - p["cost"]
        gross = p["got"] * (mid - p["entry_mid"])
        fees = p["got"] * self.costs.fee * mid + fee
        t = {"coin": coin, "opened": iso(p["opened"]), "closed": iso(now), "cost": round(p["cost"], 8),
             "net": round(net, 8), "net_pct": round(net / p["cost"] * 100, 4), "gross": round(gross, 8),
             "fees": round(fees, 8), "spread_slippage": round(gross - net - fees, 8),
             "mfe_pct": round((p["hi"] / p["entry_mid"] - 1) * 100, 3),
             "mae_pct": round((p["lo"] / p["entry_mid"] - 1) * 100, 3),
             "hours": round((now - p["opened"]) / 3600, 2), "reason": p["reason"], "exit_reason": reason,
             "condition": p["condition"], "p": p["p"], "edge": p["edge"]}
        self.trades.append(t)
        if self.kind == "swing":
            self.cooldown[coin] = now + COOLDOWN
        _j(journal, {"type": "exit", "portfolio": self.name, "balance": self.start_cash, "t": iso(now), **t})
        return t

    # --- swing logic (frozen copy of the live bot's rules, via the engine's helpers)
    def swing_exit_due(self, p, price, avg):
        cfg = self.swing
        stop = E.swing_stop_level(p["entry_px"], cfg)
        if cfg.trail and p["peak"] >= p["entry_px"] * (1 + cfg.trail / 100):
            stop = max(stop, p["peak"] * (1 - cfg.trail / 100))
        if price <= stop:
            return "stop" if stop == E.swing_stop_level(p["entry_px"], cfg) else "trailing stop"
        target = (E.swing_target_level(p["entry_px"], avg, cfg) if avg is not None
                  else p["entry_px"] * (1 + cfg.tp / 100))
        if price >= target:
            return "take profit" if target >= p["entry_px"] * (1 + cfg.tp / 100) - 1e-12 else "bounce"
        return None

    def swing_tick(self, coin, price, now, ctx, prices, journal):
        avg = ctx[4] if ctx else None
        p = self.positions.get(coin)
        if p:
            _track(p, price)
            why = self.swing_exit_due(p, price, avg)
            if why:
                self.sell(coin, price, now, why, journal)
            return
        if avg is None or now < self.cooldown.get(coin, 0) or price > E.swing_buy_level(avg, self.swing):
            return
        feats = F.compute(ctx[0], ctx[1], ctx[2], ctx[3], now, price)
        pred = None
        if self.model is not None:
            needs_all = getattr(self.model, "needs_complete", False)
            if needs_all and any(feats[k] is None for k in F.FEATURES):
                pred = {"take": False, "reason": "missing features (gap or too little history)"}
            else:
                pred = self.model.predict([{"features": feats}])[0]
            if not pred["take"]:
                self.refuse(coin, price, now, feats, pred, journal)
                return
        self.buy(coin, price, now, prices, "dip", feats, pred, journal)

    def refuse(self, coin, price, now, feats, pred, journal):
        hour = int(now // 3600)
        if self.last_refusal.get(coin) == hour:
            return                                     # one record per coin per hour
        self.last_refusal[coin] = hour
        rid = uuid.uuid4().hex[:12]
        rec = {"id": rid, "t": iso(now), "coin": coin, "mid": price, "p": pred.get("p"), "edge": pred.get("edge"),
               "reason": pred.get("reason", "expected edge under the minimum after costs"),
               "condition": F.condition(feats), "features": feats, "outcome": None}
        self.refused.append(rec)
        _j(journal, {"type": "refused", "portfolio": self.name, "balance": self.start_cash, **_clean(rec)})
        # every refusal gets its own shadow trade, even if an earlier one on this coin is still open
        px = price * (1 + self.costs.adverse)
        self.shadows[rid] = {"coin": coin, "entry_px": px, "entry_mid": price, "peak": price, "hi": price,
                             "lo": price, "opened": now}

    def shadow_tick(self, coin, price, now, ctx, journal):
        for rid in [r for r, sh in self.shadows.items() if sh["coin"] == coin]:
            sh = self.shadows[rid]
            _track(sh, price)
            why = self.swing_exit_due(sh, price, ctx[4] if ctx else None)
            if not why:
                continue
            del self.shadows[rid]
            c = self.costs
            net = (1 - c.fee) / sh["entry_px"] * price * (1 - c.adverse) * (1 - c.fee) - 1
            out = {"net_pct": round(net * 100, 4), "exit_reason": why, "closed": iso(now),
                   "hours": round((now - sh["opened"]) / 3600, 2),
                   "mfe_pct": round((sh["hi"] / sh["entry_mid"] - 1) * 100, 3),
                   "mae_pct": round((sh["lo"] / sh["entry_mid"] - 1) * 100, 3)}
            rec = next((r for r in self.refused if r.get("id") == rid), None)
            if rec is not None:
                rec["outcome"] = out
            _j(journal, {"type": "refused_outcome", "portfolio": self.name, "balance": self.start_cash, "id": rid, "coin": coin, **out})

    # --- trend logic (frozen copy)
    def trend_tick(self, coin, price, now, ctx, prices, journal):
        p = self.positions.get(coin)
        if p:
            _track(p, price)
            stop = p["entry_px"] * (1 - self.trend.sl / 100)
            if self.trend.trail and p["peak"] >= p["entry_px"] * (1 + self.trend.trail / 100):
                stop = max(stop, p["peak"] * (1 - self.trend.trail / 100))
            if self.trend.live_stop and price <= stop:
                self.sell(coin, price, now, "stop (live price)", journal)
                return
        day = int(now // E.DAY)
        if self.last_day is None or not ctx:
            return
        if day == self.last_day.get(coin):
            return
        s, ind = ctx[0], ctx[1]
        d = day - 1 - ind.days[0]
        if d < 1 or d >= len(ind.dclose):
            return
        self.last_day[coin] = day
        action = E.trend_decide(ind.dclose, ind.dsma[self.trend.avg_days], d,
                                p["entry_px"] if p else None, self.trend)
        if action == "sell" and p:
            self.sell(coin, price, now, "daily close", journal)
        elif action == "buy" and not p:
            feats = F.compute(s, ind, ctx[2], ctx[3], now, price)
            self.buy(coin, price, now, prices, "cross", feats, None, journal)

    # --- state
    def to_dict(self):
        return {k: getattr(self, k) for k in ("name", "kind", "start_cash", "cash", "positions", "shadows",
                                               "cooldown", "trades", "refused", "curve", "last_refusal",
                                               "disabled", "last_day")}

    def load(self, d):
        for k, v in d.items():
            if k not in ("name", "kind", "key", "start_cash"):
                setattr(self, k, v)
        self.last_refusal = {k: int(v) for k, v in (self.last_refusal or {}).items()}


def _track(p, price):
    p["last"] = price
    p["hi"], p["lo"] = max(p["hi"], price), min(p["lo"], price)
    p["peak"] = max(p["peak"], price)


def _clean(d):
    if not d:
        return d
    return {k: (None if isinstance(v, float) and v in (float("inf"), float("-inf")) else v) for k, v in d.items()}


def _j(journal, rec):
    if journal:
        journal(rec)


# ---------------------------------------------------------------- the runner

class Runner:
    def __init__(self, data_client, cfg=None):
        self.cfg = cfg or json.load(open(CONFIG, encoding="utf-8"))
        costs = E.Costs(**{k: v for k, v in self.cfg["costs"].items() if k not in ("qty_step", "min_qty")})
        swing = E.Swing(**self.cfg["swing_rules"])
        trend = E.Trend(**self.cfg["trend_rules"])
        self.market = Market(data_client)
        self.ports = []
        loaded = {}
        for kind in ("cost-aware", "ml"):
            pin = self.cfg["models"].get(kind)
            loaded[kind] = registry.load_model(pin["version"]) if pin else None
        for cash in self.cfg.get("balances") or [self.cfg.get("cash", 1000.0)]:
            group = [Portfolio("Original swing", "swing", cash, costs, swing=swing),
                     Portfolio("Original trend", "trend", cash, costs, trend=trend)]
            for name, kind in (("Cost-aware swing", "cost-aware"), ("ML swing", "ml")):
                pin = self.cfg["models"].get(kind)
                port = Portfolio(name, "swing", cash, costs, swing=swing, model_info=pin)
                if pin is None:
                    port.disabled = f"no promoted {kind} model (see backtest/promote.py)"
                else:
                    port.model = loaded[kind]
                group.append(port)
            group[1].last_day = {}
            self.ports += group
        if os.path.exists(STATE):
            st = json.load(open(STATE, encoding="utf-8"))
            for p in self.ports:
                if p.key in st.get("portfolios", {}):
                    p.load(st["portfolios"][p.key])
                if p.kind == "trend":
                    p.last_day = p.last_day or {}
        self.last_summary = self.last_commit = self.last_learn = 0.0
        self.waiting = None
        # An optional experiment (paper/experiments.py) with its own settings, books and clock.
        # It never reads or changes the baselines above.
        self.experiments = None
        try:
            import experiments
            self.experiments = experiments.Experiments.configured(self.market)
        except Exception as err:
            log(f"experiment not loaded ({err}); baselines continue")

    def port(self, name, cash):
        return next(p for p in self.ports if p.name == name and p.start_cash == cash)

    def verify(self, prices, now):
        """What's stopping the evaluation clock from starting (empty list = all eight portfolio
        instances active and every coin's live price and hourly candles fresh)."""
        why = [f"{p.key}: {p.disabled}" for p in self.ports if p.disabled]
        for p in self.ports:
            rules = p.swing or p.trend
            if rules is None or (p.name in ("Cost-aware swing", "ML swing") and p.model is None and not p.disabled):
                why.append(f"{p.key}: not loaded")
        for c in COINS:
            if c not in prices:
                why.append(f"no live price for {c}")
            ctx = self.market.context(c, now)
            if not ctx or ctx[4] is None:
                why.append(f"no fresh hourly candles for {c}")
        return why

    def journal(self, rec):
        with open(JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def tick(self, now=None):
        now = now or time.time()
        if now - self.market.fetched_at >= BAR_REFRESH:
            try:
                self.market.refresh(now)
            except Exception as err:
                log(f"couldn't refresh hourly candles ({err}); entries pause when they go stale, exits continue")
                self.market.fetched_at = now - BAR_REFRESH + 60
        try:
            prices = self.market.prices(now)
        except Exception as err:
            log(f"couldn't get live prices ({err}); nothing simulated this check")
            return False
        if self.experiments is not None:
            try:
                self.experiments.tick(prices, now)
            except Exception as err:
                log(f"experiment error ({err}); baselines continue")
        if not self.cfg.get("started_ts"):
            self.waiting = self.verify(prices, now)
            if self.cfg.get("partial") and not self.waiting:
                self.waiting = ["set up with --allow-partial: this run is never evaluated"]
            if self.waiting:
                # Not ready: NO portfolio may trade, refuse, record or chart anything yet.
                if now - self.last_summary >= SUMMARY_EVERY:
                    atomic_json(SUMMARY, summary(self, prices, now))
                    self.last_summary = now
                return True
            self.cfg["started_ts"], self.cfg["started_at"] = now, iso(now)
            atomic_json(CONFIG, self.cfg)
            log("All eight portfolio instances verified active: the evaluation clock has started.")
        for coin in COINS:
            if coin not in prices:
                continue
            ctx = self.market.context(coin, now)
            for p in self.ports:
                if p.disabled:
                    continue
                if p.kind == "swing":
                    p.swing_tick(coin, prices[coin], now, ctx, prices, self.journal)
                    p.shadow_tick(coin, prices[coin], now, ctx, self.journal)
                else:
                    p.trend_tick(coin, prices[coin], now, ctx, prices, self.journal)
        for p in self.ports:
            if p.disabled:
                continue
            hour = int(now // 3600) * 3600
            if not p.curve or p.curve[-1][0] != hour:
                p.curve.append([hour, round(p.equity(prices), 2)])
        atomic_json(STATE, {"saved": iso(now), "portfolios": {p.key: p.to_dict() for p in self.ports}})
        if now - self.last_summary >= SUMMARY_EVERY:
            atomic_json(SUMMARY, summary(self, prices, now))
            self.last_summary = now
        if now - self.last_commit >= COMMIT_EVERY:
            self.last_commit = now
            commit_summary()
        if now - self.last_learn >= LEARN_EVERY:
            self.last_learn = now
            self.ask_learning()
        return True

    def ask_learning(self):
        """Runs paper/learn.py --weekly in its own process (it retrains only if a week has
        passed and enough new observations arrived; it never promotes or changes settings)."""
        try:
            subprocess.Popen([sys.executable, os.path.join(HERE, "learn.py"), "--weekly"], cwd=REPO,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as err:
            log(f"couldn't start the learning check ({err})")


def summary(runner, prices, now):
    cfg = runner.cfg
    started = cfg.get("started_ts")
    days = (now - started) / E.DAY if started else 0.0
    out = {"updated": iso(now), "set_up_at": cfg.get("set_up_at"), "started_at": cfg.get("started_at"),
           "clock_running": bool(started), "waiting_for": runner.waiting or [], "partial": cfg.get("partial", False),
           "days_running": round(days, 2), "target_days": cfg["target_days"],
           "balances": cfg.get("balances") or [cfg.get("cash")], "code_version": cfg.get("code_version"),
           "models": cfg["models"], "portfolios": []}
    for p in runner.ports:
        orig = runner.port("Original swing", p.start_cash)
        tr = p.trades
        eq = p.equity(prices) if not p.disabled else p.start_cash
        by_cond = {}
        for t in tr:
            e = by_cond.setdefault(t["condition"] or "unknown", {"trades": 0, "net_usd": 0.0})
            e["trades"] += 1
            e["net_usd"] = round(e["net_usd"] + t["net"], 2)
        resolved = [r for r in p.refused if r["outcome"]]
        calib = [(t["p"], t["net"] > 0) for t in tr if t.get("p") is not None] + \
                [(r["p"], r["outcome"]["net_pct"] > 0) for r in resolved if r.get("p") is not None]
        out["portfolios"].append({
            "name": p.name, "balance": p.start_cash, "kind": p.kind, "disabled": p.disabled, "model": p.model_info,
            "equity": round(eq, 2), "return_pct": round((eq / p.start_cash - 1) * 100, 2), "cash": round(p.cash, 2),
            **pace(eq, p.start_cash, len(tr), days),
            "trades": len(tr), "wins": sum(t["net"] > 0 for t in tr),
            "net_usd": round(sum(t["net"] for t in tr), 2), "gross_usd": round(sum(t["gross"] for t in tr), 2),
            "fees_usd": round(sum(t["fees"] for t in tr), 2),
            "spread_slippage_usd": round(sum(t["spread_slippage"] for t in tr), 2),
            "fees_saved_vs_original_usd": (round(sum(t["fees"] for t in orig.trades) - sum(t["fees"] for t in tr), 2)
                                           if p.kind == "swing" and p is not orig else None),
            "open": [{"coin": c, "entry": round(x["entry_mid"], 4), "price": prices.get(c, x["last"]),
                      "pnl_usd": round(x["qty"] * prices.get(c, x["last"]) - x["cost"], 2), "opened": iso(x["opened"])}
                     for c, x in p.positions.items()],
            "refused": {"count": len(p.refused), "resolved": len(resolved),
                        "would_have_lost": sum(r["outcome"]["net_pct"] <= 0 for r in resolved),
                        "would_have_won": sum(r["outcome"]["net_pct"] > 0 for r in resolved),
                        "avg_net_pct": round(sum(r["outcome"]["net_pct"] for r in resolved) / len(resolved), 3) if resolved else None,
                        "recent": p.refused[-10:]},
            "by_condition": by_cond, "calibration_points": len(calib),
            "calibration": _bins(calib), "curve": p.curve[-2160:], "recent_trades": tr[-15:]})
    if runner.experiments is not None:
        out["experiment"] = runner.experiments.summary(prices, now)
    return out


def pace(equity, start_cash, trades, days):
    """Trading frequency and annualized return. The annualized figure needs 30+ days:
    a few days annualized says more about luck than about the strategy."""
    return {"trades_per_month": round(trades / (days / 30.44), 2) if days >= 1 else None,
            "annualized_return_pct": (round(((equity / start_cash) ** (365.25 / days) - 1) * 100, 2)
                                      if days >= 30 and equity > 0 else None)}


def _bins(points, n=5):
    out = []
    for b in range(n):
        lo, hi = b / n, (b + 1) / n
        sel = [y for p, y in points if lo <= p < hi or (b == n - 1 and p == 1.0)]
        if sel:
            out.append({"predicted": round((lo + hi) / 2, 2), "actual": round(sum(sel) / len(sel), 3), "n": len(sel)})
    return out


def commit_summary():
    """Commits the summary for the website. The live bots push it with their next push."""
    try:
        import gitlock
        with gitlock.held(REPO):
            rel = os.path.relpath(SUMMARY, REPO)
            st = subprocess.run(["git", "-C", REPO, "status", "--porcelain", rel], capture_output=True, text=True, timeout=60)
            if st.stdout.strip():
                subprocess.run(["git", "-C", REPO, "add", rel], capture_output=True, timeout=60)
                subprocess.run(["git", "-C", REPO, "commit", "-m", "Forward test: update summary"],
                               capture_output=True, timeout=60)
    except Exception as err:
        log(f"couldn't commit the summary ({err}); will retry")


def status():
    if not os.path.exists(SUMMARY):
        print("No summary yet.")
        return
    s = json.load(open(SUMMARY, encoding="utf-8"))
    if s["clock_running"]:
        print(f"Evaluation clock running since {s['started_at']} ({s['days_running']:.1f} days; "
              f"target {s['target_days'][0]}-{s['target_days'][1]})")
    else:
        print("Evaluation clock NOT started. Waiting for: " + ("; ".join(s["waiting_for"]) or "first check"))
    for p in s["portfolios"]:
        label = f"{p['name']} ${p['balance']:,.0f}"
        if p["disabled"]:
            print(f"  {label:24} off: {p['disabled']}")
        else:
            print(f"  {label:24} ${p['equity']:,.2f} ({p['return_pct']:+.2f}%), {p['trades']} trades, "
                  f"fees ${p['fees_usd']:,.2f}, refused {p['refused']['count']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setup", action="store_true")
    ap.add_argument("--reset", action="store_true", help="with --setup: archive the current test and start over")
    ap.add_argument("--experimental-cost-aware", metavar="VERSION")
    ap.add_argument("--experimental-ml", metavar="VERSION")
    ap.add_argument("--allow-partial", action="store_true",
                    help="set up even if a model portfolio can't run (the evaluation clock then never starts)")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    if a.status:
        return status()
    if a.setup:
        cfg = setup(a.experimental_cost_aware, a.experimental_ml, reset=a.reset, allow_partial=a.allow_partial)
        print(f"Forward test set up {cfg['set_up_at']}; models: {json.dumps(cfg['models'])}. "
              "The clock starts once all four strategies are verified active.")
        return
    if not os.path.exists(CONFIG):
        raise SystemExit("Run with --setup first.")
    try:
        lock = socket.socket()
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        log("Forward test already running; this copy is closing.")
        return
    from alpaca.data.historical import CryptoHistoricalDataClient   # prices only: no keys, no orders
    runner = Runner(CryptoHistoricalDataClient())
    log(f"Forward test running: {', '.join(p.key + (' (off)' if p.disabled else '') for p in runner.ports)}")
    while True:
        try:
            runner.tick()
        except Exception as err:
            log(f"error: {err}; trying again in 60 seconds")
            time.sleep(60)
            continue
        time.sleep(CHECK_SECONDS)


if __name__ == "__main__":
    main()
