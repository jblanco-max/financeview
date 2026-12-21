"""Experimental paper portfolios, kept apart from the frozen forward-test baselines.

    python paper/experiments.py --add VERSION       freeze an XGBoost limit-order experiment
    python paper/experiments.py --status            where it stands
    python paper/experiments.py --remove            archive it (the baselines are untouched)

The experiment runs inside the forward test (paper/forward_test.py) once it is added, but it
has its own settings file (paper/experiments.json), its own books (paper/experiment_state.json)
and its own clock. It never reads or writes the baselines' settings or books, so the eight
frozen baseline portfolios behave exactly as they would without it (a test checks this).

What it runs, at $1,000 and at $100:
  XGBoost limit orders   the pinned XGBoost version decides which dips to buy; buys and
                         profit-taking sales are simulated as resting LIMIT orders
  XGBoost market orders  the same pinned version and the same decisions, executed with
                         market orders: the twin that isolates the effect of execution

The model version is chosen by you with --add and never changes afterwards; nothing here
promotes, deploys or replaces a model, and the experiment is labeled experimental everywhere,
even if the version you pin is later promoted. Paper only: no trading client is ever created.

How limit orders are simulated from live trade prices (checked every 20 seconds):
  - after a signal, a buy order rests at the dip level; it goes in after a delay and expires
    if not filled within its time to live
  - it fills only when a trade prints `trade_through_bps` below the level (being first in the
    queue isn't assumed); partial fills grow with how far the price trades through, smaller
    fills than `min_fill_fraction` are ignored, and `miss_prob` of qualifying checks miss
    anyway (queue position), decided reproducibly per coin and minute
  - fills pay the maker fee plus `extra_adverse_bps` (limit buys tend to fill just before
    the price keeps falling)
  - take-profit and bounce sales rest at the target the same way; a partial sale's remainder
    is sold at market at once; stops are always market orders
Live prices are sampled, not a full order book, so this is an approximation, stated as such.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import forward_test as FT  # noqa: E402
from forward_test import E, F, registry  # noqa: E402

EXP_CONFIG = os.environ.get("EXPERIMENT_CONFIG") or os.path.join(HERE, "experiments.json")
EXP_STATE = os.environ.get("EXPERIMENT_STATE") or os.path.join(HERE, "experiment_state.json")
ALLOWED_MODELS = ("xgboost",)
EXECUTION = {"delay_seconds": 60, "ttl_seconds": 2 * 3600, "trade_through_bps": 5.0, "full_fill_bps": 20.0,
             "min_fill_fraction": 0.1, "miss_prob": 0.10, "extra_adverse_bps": 2.0}
LIMIT_NAME, TWIN_NAME = "XGBoost limit orders", "XGBoost market orders"


def add(version, balances=None, reset=False, now=None):
    """Freezes an experiment around a model version YOU choose. Refuses anything but an
    XGBoost version, refuses to overwrite a running experiment unless reset=True (which
    archives it), and never touches the forward test's own settings or books."""
    now = now or time.time()
    if os.path.exists(EXP_CONFIG) and not reset:
        raise SystemExit("An experiment is already set up; its settings are frozen. Use --remove first.")
    if reset:
        archive()
    v = registry.get(version)
    if v is None:
        raise SystemExit(f"No model version {version}")
    if v["model"] not in ALLOWED_MODELS:
        raise SystemExit(f"{version} is a {v['model']} model; this experiment is for XGBoost only.")
    registry.load_model(version)                             # must load now, not fail later
    cfg = {"name": "XGBoost limit-order experiment", "experimental": True, "set_up_at": FT.iso(now),
           "started_at": None, "started_ts": None, "balances": balances or FT.BALANCES,
           "model": {"version": version, "status_at_setup": v["status"], "experimental": True},
           "costs": asdict(E.Costs()), "execution": dict(EXECUTION),
           "swing_rules": {k: x for k, x in asdict(E.Swing()).items() if k != "name"}}
    FT.atomic_json(EXP_CONFIG, cfg)
    return cfg


def archive():
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for p in (EXP_CONFIG, EXP_STATE):
        if os.path.exists(p):
            os.replace(p, f"{p}.{stamp}.old")


def _u01(*parts):
    h = hashlib.blake2b("|".join(map(str, parts)).encode(), digest_size=8).digest()
    return int.from_bytes(h, "big") / 2 ** 64


class LimitPortfolio(FT.Portfolio):
    """The swing rules and a pinned model, executed with simulated limit orders."""

    def __init__(self, *a, execution=None, **kw):
        super().__init__(*a, **kw)
        self.ex = execution
        self.orders = {}          # coin -> working buy order
        self.stats = {"orders": 0, "filled": 0, "partial": 0, "expired": 0, "missed_checks": 0,
                      "target_partial": 0}

    def _fill_fraction(self, depth_bps):
        if self.ex["full_fill_bps"] <= 0:
            return 1.0
        f = min(1.0, depth_bps / self.ex["full_fill_bps"])
        return f if f >= self.ex["min_fill_fraction"] else 0.0

    def _missed(self, coin, now, what):
        if self.ex["miss_prob"] and _u01(self.name, self.start_cash, coin, int(now // 60), what) < self.ex["miss_prob"]:
            self.stats["missed_checks"] += 1
            return True
        return False

    def limit_buy(self, coin, level, frac, now, prices, order, journal):
        dollars = self.size(coin, prices) * frac
        if not dollars:
            return False
        c = self.costs
        px = level * (1 + self.ex["extra_adverse_bps"] / 10_000)
        got = dollars / px
        self.cash -= dollars
        self.positions[coin] = {"qty": got * (1 - c.maker_fee), "got": got, "fee_rate": c.maker_fee, "cost": dollars,
                                "entry_px": px, "entry_mid": level, "opened": now, "peak": level, "hi": level,
                                "lo": level, "last": level, "reason": "dip (limit)", "condition": order["condition"],
                                "p": order["p"], "edge": order["edge"], "fill_fraction": round(frac, 4),
                                "order_wait_s": round(now - order["placed"], 1)}
        FT._j(journal, {"type": "entry", "portfolio": self.name, "balance": self.start_cash, "experimental": True,
                        "t": FT.iso(now), "coin": coin, "mid": level, "dollars": dollars, "maker": True,
                        "fill_fraction": round(frac, 4), "reason": "dip (limit)", "condition": order["condition"],
                        "prediction": FT._clean(order["pred"])})
        return True

    def sell_parts(self, coin, parts, now, reason, journal):
        """parts: [(mid, maker?, fraction)]."""
        p = self.positions.pop(coin)
        c = self.costs
        sale = fee = 0.0
        for mid, maker, f in parts:
            s_ = p["qty"] * f * (mid if maker else mid * (1 - c.adverse))
            sale += s_
            fee += s_ * (c.maker_fee if maker else c.fee)
        avg_mid = sum(m * f for m, _, f in parts)
        self.cash += sale - fee
        net = sale - fee - p["cost"]
        gross = p["got"] * (avg_mid - p["entry_mid"])
        fees = p["got"] * p.get("fee_rate", c.fee) * avg_mid + fee
        t = {"coin": coin, "opened": FT.iso(p["opened"]), "closed": FT.iso(now), "cost": round(p["cost"], 8),
             "net": round(net, 8), "net_pct": round(net / p["cost"] * 100, 4), "gross": round(gross, 8),
             "fees": round(fees, 8), "spread_slippage": round(gross - net - fees, 8),
             "mfe_pct": round((p["hi"] / p["entry_mid"] - 1) * 100, 3),
             "mae_pct": round((p["lo"] / p["entry_mid"] - 1) * 100, 3),
             "hours": round((now - p["opened"]) / 3600, 2), "reason": p["reason"], "exit_reason": reason,
             "condition": p["condition"], "p": p["p"], "edge": p["edge"],
             "fill_fraction": p.get("fill_fraction"), "exit_maker_share": round(sum(f for _, m, f in parts if m), 4)}
        self.trades.append(t)
        self.cooldown[coin] = now + FT.COOLDOWN
        FT._j(journal, {"type": "exit", "portfolio": self.name, "balance": self.start_cash, "experimental": True,
                        "t": FT.iso(now), **t})
        return t

    def swing_tick(self, coin, price, now, ctx, prices, journal):
        cfg, ex = self.swing, self.ex
        tt = ex["trade_through_bps"] / 10_000
        avg = ctx[4] if ctx else None
        p = self.positions.get(coin)
        if p:
            FT._track(p, price)
            stop = E.swing_stop_level(p["entry_px"], cfg)
            if cfg.trail and p["peak"] >= p["entry_px"] * (1 + cfg.trail / 100):
                stop = max(stop, p["peak"] * (1 - cfg.trail / 100))
            if price <= stop:                                    # stops: market orders
                kind = "stop" if stop == E.swing_stop_level(p["entry_px"], cfg) else "trailing stop"
                self.sell_parts(coin, [(price, False, 1.0)], now, kind, journal)
                return
            target = (E.swing_target_level(p["entry_px"], avg, cfg) if avg is not None
                      else p["entry_px"] * (1 + cfg.tp / 100))
            if price >= target * (1 + tt) and not self._missed(coin, now, "exit"):
                kind = "take profit" if target >= p["entry_px"] * (1 + cfg.tp / 100) - 1e-12 else "bounce"
                f = self._fill_fraction((price / (target * (1 + tt)) - 1) * 10_000)
                if f >= 1.0:
                    self.sell_parts(coin, [(target, True, 1.0)], now, kind, journal)
                elif f > 0:
                    self.stats["target_partial"] += 1
                    self.sell_parts(coin, [(target, True, f), (price, False, 1.0 - f)], now, kind, journal)
            return
        o = self.orders.get(coin)
        if o:
            if now > o["expires"]:
                del self.orders[coin]
                self.stats["expired"] += 1
                FT._j(journal, {"type": "order_expired", "portfolio": self.name, "balance": self.start_cash,
                                "experimental": True, "t": FT.iso(now), "coin": coin, "level": o["level"]})
                return
            if now < o["active_from"] or price > o["level"] * (1 - tt) or self._missed(coin, now, "entry"):
                return
            f = self._fill_fraction((o["level"] * (1 - tt) / price - 1) * 10_000)
            if f <= 0:
                return
            del self.orders[coin]
            if self.limit_buy(coin, o["level"], f, now, prices, o, journal):
                self.stats["filled"] += 1
                self.stats["partial"] += f < 1.0
                if price <= E.swing_stop_level(self.positions[coin]["entry_px"], cfg):
                    self.sell_parts(coin, [(price, False, 1.0)], now, "stop", journal)
            return
        if avg is None or now < self.cooldown.get(coin, 0):
            return
        level = E.swing_buy_level(avg, cfg)
        if price > level:
            return
        feats = F.compute(ctx[0], ctx[1], ctx[2], ctx[3], now, price)
        if getattr(self.model, "needs_complete", False) and any(feats[k] is None for k in F.FEATURES):
            pred = {"take": False, "reason": "missing features (gap or too little history)"}
        else:
            pred = self.model.predict([{"features": feats}])[0]
        if not pred["take"]:
            self.refuse(coin, price, now, feats, pred, journal)
            return
        self.orders[coin] = {"level": level, "placed": now, "active_from": now + ex["delay_seconds"],
                             "expires": now + ex["delay_seconds"] + ex["ttl_seconds"], "p": pred.get("p"),
                             "edge": pred.get("edge"), "pred": pred, "condition": F.condition(feats)}
        self.stats["orders"] += 1
        FT._j(journal, {"type": "order_placed", "portfolio": self.name, "balance": self.start_cash,
                        "experimental": True, "t": FT.iso(now), "coin": coin, "level": level})

    def to_dict(self):
        d = super().to_dict()
        d.update(orders={c: {k: v for k, v in o.items() if k != "pred"} | {"pred": FT._clean(o["pred"])}
                         for c, o in self.orders.items()}, stats=self.stats)
        return d


class Experiments:
    """Owns the experiment's portfolios, books and clock. Ticked by the forward test."""

    def __init__(self, market, cfg=None):
        self.cfg = cfg or json.load(open(EXP_CONFIG, encoding="utf-8"))
        self.market = market
        costs = E.Costs(**{k: v for k, v in self.cfg["costs"].items() if k not in ("qty_step", "min_qty")})
        swing = E.Swing(**self.cfg["swing_rules"])
        info = self.cfg["model"]
        self.load_error = None
        try:
            model = registry.load_model(info["version"])
        except Exception as err:                       # shown in the summary; the clock never starts
            model, self.load_error = None, f"model {info['version']} won't load ({err})"
        self.ports = []
        for cash in self.cfg["balances"]:
            lim = LimitPortfolio(LIMIT_NAME, "swing", cash, costs, swing=swing, model=model, model_info=info,
                                 execution=self.cfg["execution"])
            twin = FT.Portfolio(TWIN_NAME, "swing", cash, costs, swing=swing, model=model, model_info=info)
            self.ports += [lim, twin]
        if os.path.exists(EXP_STATE):
            st = json.load(open(EXP_STATE, encoding="utf-8"))
            for p in self.ports:
                if p.key in st.get("portfolios", {}):
                    p.load(st["portfolios"][p.key])
        self.waiting = None

    @classmethod
    def configured(cls, market):
        return cls(market) if os.path.exists(EXP_CONFIG) else None

    def verify(self, prices, now):
        why = [self.load_error] if self.load_error else []
        for c in FT.COINS:
            if c not in prices:
                why.append(f"no live price for {c}")
            ctx = self.market.context(c, now)
            if not ctx or ctx[4] is None:
                why.append(f"no fresh hourly candles for {c}")
        return why

    def journal(self, rec):
        with open(FT.JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def tick(self, prices, now):
        if not self.cfg.get("started_ts"):
            self.waiting = self.verify(prices, now)
            if self.waiting:
                return                                      # nothing trades before its own clock starts
            self.cfg["started_ts"], self.cfg["started_at"] = now, FT.iso(now)
            FT.atomic_json(EXP_CONFIG, self.cfg)
            FT.log("Experiment verified active: its own clock has started (baselines unaffected).")
        for coin in FT.COINS:
            if coin not in prices:
                continue
            ctx = self.market.context(coin, now)
            for p in self.ports:
                p.swing_tick(coin, prices[coin], now, ctx, prices, self.journal)
                p.shadow_tick(coin, prices[coin], now, ctx, self.journal)
        hour = int(now // 3600) * 3600
        for p in self.ports:
            if not p.curve or p.curve[-1][0] != hour:
                p.curve.append([hour, round(p.equity(prices), 2)])
        FT.atomic_json(EXP_STATE, {"saved": FT.iso(now), "portfolios": {p.key: p.to_dict() for p in self.ports}})

    def summary(self, prices, now):
        started = self.cfg.get("started_ts")
        out = {"name": self.cfg["name"], "experimental": True, "model": self.cfg["model"],
               "execution": self.cfg["execution"], "set_up_at": self.cfg["set_up_at"],
               "started_at": self.cfg.get("started_at"), "clock_running": bool(started),
               "days_running": round((now - started) / E.DAY, 2) if started else 0.0,
               "waiting_for": self.waiting or [], "portfolios": []}
        for p in self.ports:
            tr = p.trades
            eq = p.equity(prices)
            out["portfolios"].append({
                "name": p.name, "balance": p.start_cash, "experimental": True,
                "execution": "limit" if isinstance(p, LimitPortfolio) else "market",
                "equity": round(eq, 2), "return_pct": round((eq / p.start_cash - 1) * 100, 2),
                **FT.pace(eq, p.start_cash, len(tr), (now - started) / E.DAY if started else 0.0),
                "trades": len(tr), "wins": sum(t["net"] > 0 for t in tr),
                "net_usd": round(sum(t["net"] for t in tr), 2), "gross_usd": round(sum(t["gross"] for t in tr), 2),
                "fees_usd": round(sum(t["fees"] for t in tr), 2),
                "spread_slippage_usd": round(sum(t["spread_slippage"] for t in tr), 2),
                "orders": getattr(p, "stats", None), "working_orders": len(getattr(p, "orders", {})),
                "refused": len(p.refused), "open": len(p.positions), "curve": p.curve[-2160:],
                "recent_trades": tr[-10:]})
        return out


def status():
    if not os.path.exists(FT.SUMMARY):
        print("No summary yet.")
        return
    x = json.load(open(FT.SUMMARY, encoding="utf-8")).get("experiment")
    if not x:
        print("No experiment in the summary (add one with --add VERSION).")
        return
    print(f"{x['name']} (EXPERIMENTAL), model {x['model']['version']}; "
          + (f"clock running {x['days_running']:.1f} days" if x["clock_running"]
             else "clock not started: " + "; ".join(x["waiting_for"])))
    for p in x["portfolios"]:
        print(f"  {p['name']} ${p['balance']:,.0f}: ${p['equity']:,.2f} ({p['return_pct']:+.2f}%), {p['trades']} trades, "
              f"fees ${p['fees_usd']:,.2f}" + (f", orders {p['orders']}" if p["orders"] else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--add", metavar="VERSION", help="XGBoost model version to pin (see backtest/models/registry.json)")
    ap.add_argument("--remove", action="store_true", help="archive the experiment (baselines untouched)")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    if a.add:
        cfg = add(a.add)
        print(f"Experiment set up with {a.add} (labeled experimental). It starts with the forward test's next run; "
              "the baseline portfolios are not changed.")
        return cfg
    if a.remove:
        archive()
        print("Experiment archived. The baseline portfolios were not touched.")
        return
    status()


if __name__ == "__main__":
    main()
