"""Runs the full backtest and writes backtest/report/report.md and results.json.

    python backtest/run_backtest.py               full run (about 15 minutes)
    python backtest/run_backtest.py --quick       small grid, for a first look
    python backtest/run_backtest.py --evaluate-frozen
                                                  scores the frozen settings on data that
                                                  arrived AFTER they were frozen (the only
                                                  data neither person nor code has seen)

What a full run does, at $100 and $1,000:
  1. Data quality: coverage and every gap of 6+ hours, per coin. Gaps are kept as gaps.
  2. Reproduction of the round-3 result (legacy engine, last 12 months), next to the
     corrected engine, so differences can be traced.
  3. Why the swing bot loses: price moves alone (gross) vs fees vs spread and slippage,
     by exit type and by coin.
  4. Each coin on its own: swing, trend, buy-and-hold, cash, for the whole period and by year.
  5. Four cost scenarios for the current settings.
  6. Research variants (entry filters, market regimes, trend confirmation, profit targets,
     trailing exits, fewer trades), under default and high costs. In-sample: ideas only.
  7. Walk-forward over the whole history: settings chosen on 12 months, traded on the next
     3, with cash as an option and a preference for settings whose neighbors also work.
  8. Freezes the walk-forward's final choice in frozen.json, for --evaluate-frozen later.

The last 12 months were already examined (ChatGPT, Dec 2026), so no part of the existing
history is treated as unseen. Only data after frozen.json's date is.
"""
import argparse
import itertools
import json
import multiprocessing
import os
import sys
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from engine import (DAY, Costs, Indicators, Result, Swing, Trend, align, buy_and_hold,  # noqa: E402
                    data_quality, fmt_time, load_csv, metrics, simulate)

SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD"]
MONTH = 30.44 * DAY
FROZEN = os.path.join(HERE, "frozen.json")

COSTS = {   # Alpaca tier 1: 0.25% taker (market orders), 0.15% maker (resting limit orders)
    "zero (reference)": Costs(fee=0.0, spread_bps=0.0, slippage_bps=0.0),
    "low: limit orders": Costs(fee=0.0015, spread_bps=4.0, slippage_bps=0.0),
    "default: market orders": Costs(fee=0.0025, spread_bps=10.0, slippage_bps=5.0),
    "high: thin or fast market": Costs(fee=0.0025, spread_bps=30.0, slippage_bps=15.0),
}
DEFAULT = "default: market orders"
HIGH = "high: thin or fast market"

SWING_VARIANTS = [
    ("current settings", {}),
    ("entry: dip 2.5%", {"dip": 2.5}), ("entry: dip 4%", {"dip": 4.0}),
    ("entry: wait for the turn-up", {"confirm": True}),
    ("regime: only above 200-day average", {"regime": "above_200d"}),
    ("regime: only in an uptrend (50d > 200d)", {"regime": "uptrend"}),
    ("regime: only in calm markets", {"regime": "calm"}),
    ("target: bounce must gain 1.5%", {"min_gain": 1.5}),
    ("target: no bounce sale (2% target or stop only)", {"min_gain": 1000.0}),
    ("target: take profit 3%", {"tp": 3.0}), ("target: take profit 5%", {"tp": 5.0}),
    ("exit: trailing stop 2% instead of the fixed target", {"trail": 2.0, "tp": 1000.0, "min_gain": 1000.0}),
    ("exit: trailing stop 4% instead of the fixed target", {"trail": 4.0, "tp": 1000.0, "min_gain": 1000.0}),
    ("exit: stop 6%", {"sl": 6.0}),
    ("fewer trades: one per coin per day", {"cooldown_bars": 24}),
    ("fewer trades: one per coin per 3 days", {"cooldown_bars": 72}),
    ("combined: uptrend + turn-up + bounce 1.5% + daily", {"regime": "uptrend", "confirm": True,
                                                          "min_gain": 1.5, "cooldown_bars": 24}),
    ("combined: dip 4% + trailing 3%, no fixed target", {"dip": 4.0, "trail": 3.0, "tp": 1000.0, "min_gain": 1000.0}),
]
TREND_VARIANTS = [
    ("current settings", {}), ("50-day average", {"avg_days": 50}),
    ("confirm: 2 closes above", {"confirm_days": 2}), ("confirm: 3 closes above", {"confirm_days": 3}),
    ("regime: only above 200-day average", {"regime": "above_200d"}),
    ("regime: only in an uptrend (50d > 200d)", {"regime": "uptrend"}),
    ("exit: trailing stop 10%", {"trail": 10.0}), ("exit: stop 5%", {"sl": 5.0}),
    ("exit: stop 12%", {"sl": 12.0}), ("exit: stop on daily closes only", {"live_stop": False}),
    ("combined: 50-day + uptrend + trailing 10%", {"avg_days": 50, "regime": "uptrend", "trail": 10.0}),
]

SWING_GRID = dict(dip=[1.5, 2.5, 4.0], tp=[2.0, 3.0, 5.0], sl=[3.0, 6.0], min_gain=[0.6, 1.5],
                  trail=[0.0, 2.0], regime=["none", "above_200d", "uptrend"], confirm=[False, True],
                  cooldown_bars=[1, 24])
TREND_GRID = dict(avg_days=[20, 50], sl=[5.0, 8.0, 12.0], trail=[0.0, 10.0],
                  regime=["none", "above_200d", "uptrend"], confirm_days=[1, 2])
QUICK_SWING = dict(dip=[1.5, 4.0], tp=[2.0, 5.0], sl=[4.0], min_gain=[0.6, 1.5], trail=[0.0],
                   regime=["none", "uptrend"], confirm=[False], cooldown_bars=[1, 24])
QUICK_TREND = dict(avg_days=[20, 50], sl=[8.0], trail=[0.0, 10.0], regime=["none", "uptrend"],
                   confirm_days=[1])


def log(msg):
    print(msg, flush=True)


def settings(cfg):
    if cfg is None:
        return "cash"
    d = asdict(cfg)
    for k in ("dollars", "pct_of_equity", "name"):
        d.pop(k, None)
    return d


def run(kind, cfg, data, costs, cash, start, end, keep_curve=False):
    series, ind = data
    if cfg is None:                                   # "stay in cash"
        r = Result(cash, cash, [], [], {})
        r.max_dd, r.span, r.open_cost, r.open_value = 0.0, (start, end), 0.0, 0.0
        return r
    kw = {"swing": cfg} if kind == "swing" else {"trend": cfg} if kind == "trend" else cfg
    return simulate(series, ind, costs=costs, cash=cash, start=start, end=end, keep_curve=keep_curve, **kw)


def m_of(*a, **kw):
    return metrics(run(*a, **kw))


# ---------------------------------------------------------------- robust selection

def score(m, min_trades=8):
    """Risk-adjusted, not raw profit: return minus half the worst drawdown. Too few trades
    is too little evidence. Cash scores 0, so a setting must beat doing nothing."""
    if m["trades"] < min_trades:
        return -100.0
    return m["total_return_pct"] - 0.5 * m["max_drawdown_pct"]


def plateau(spec, cands, scores):
    """Each setting's score averaged with its neighbors (one step along one setting), so a
    lone lucky spike loses to a broad area that works. Returns the robust scores."""
    keys = list(spec)
    pos = {}
    for c, sc in zip(cands, scores):
        pos[tuple(spec[k].index(getattr(c, k)) for k in keys)] = sc
    out = []
    for c in cands:
        idx = tuple(spec[k].index(getattr(c, k)) for k in keys)
        vals = [pos[idx]]
        for j in range(len(keys)):
            for step in (-1, 1):
                n = list(idx)
                n[j] += step
                if tuple(n) in pos:
                    vals.append(pos[tuple(n)])
        out.append(sum(vals) / len(vals))
    return out


POOL = None        # worker processes for the settings search (set in main)
_W = {}


def _init_worker(data):
    _W["data"] = data


def _score_job(job):
    kind, cfg, costs, cash, start, end = job
    return score(m_of(kind, cfg, _W["data"], costs, cash, start, end))


def choose(kind, spec, cands, data, costs, cash, start, end):
    """The setting with the best robust score on [start, end), or None (cash) if nothing beats 0."""
    if POOL is not None:
        jobs = [(kind, c, costs, cash, start, end) for c in cands]
        raw = POOL.map(_score_job, jobs, chunksize=max(1, len(jobs) // (8 * (os.cpu_count() or 1))))
    else:
        raw = [score(m_of(kind, c, data, costs, cash, start, end)) for c in cands]
    rob = plateau(spec, cands, raw)
    best = max(range(len(cands)), key=lambda i: rob[i])
    return (cands[best], rob[best], raw[best]) if rob[best] > 0 else (None, 0.0, 0.0)


def grid(cls, spec, base=None):
    keys = list(spec)
    base = base or cls()
    return [replace(base, **dict(zip(keys, combo))) for combo in itertools.product(*(spec[k] for k in keys))]


def walk_forward(kind, spec, cands, base, data, costs, cash, t0, t_end, train_m, test_m):
    """Chooses on each 12-month window (with the starting balance, so choices don't depend
    on luck so far), then trades the next 3 months with the balance carried over from the
    window before, as one continuous account."""
    folds, curves, trades = [], {"chosen": [], "current": []}, {"chosen": [], "current": []}
    bal = {"chosen": cash, "current": cash}
    start = t0
    while start + (train_m + test_m) * MONTH <= t_end + 1:
        train_end = start + train_m * MONTH
        test_end = min(train_end + test_m * MONTH, t_end)
        best, rob, raw = choose(kind, spec, cands, data, costs, cash, start, train_end)
        rets = {}
        for which, cfg in (("chosen", best), ("current", base)):
            r = run(kind, cfg, data, costs, bal[which], train_end, test_end, keep_curve=True)
            curves[which].extend(r.curve if cfg is not None else [(train_end, bal[which]), (test_end, bal[which])])
            trades[which].extend(r.trades)
            rets[which] = (r.end_equity / bal[which] - 1) * 100
            bal[which] = r.end_equity
        folds.append({"train": [fmt_time(start), fmt_time(train_end)], "test": [fmt_time(train_end), fmt_time(test_end)],
                      "chosen": settings(best), "robust_score": round(rob, 2), "train_score": round(raw, 2),
                      "chosen_return_pct": round(rets["chosen"], 2), "current_return_pct": round(rets["current"], 2),
                      "chosen_balance": round(bal["chosen"], 2), "current_balance": round(bal["current"], 2)})
        log(f"    fold {len(folds)}: test {fmt_time(train_end)}..{fmt_time(test_end)}  chosen "
            f"{'cash ' if best is None else ''}{rets['chosen']:+.2f}%  current {rets['current']:+.2f}%")
        start += test_m * MONTH

    def stitched(which):
        curve = curves[which]
        res = Result(cash, bal[which], trades[which], curve, {})
        peak, dd = cash, 0.0
        for _, v in curve:
            peak = max(peak, v)
            dd = max(dd, (peak - v) / peak)
        res.max_dd = dd
        res.span = (curve[0][0], curve[-1][0]) if curve else None
        return metrics(res)
    return {"folds": folds, "chosen": stitched("chosen"), "current": stitched("current"),
            "folds_in_cash": sum(1 for f in folds if f["chosen"] == "cash")}


# ---------------------------------------------------------------- analysis blocks

def exit_breakdown(trades):
    out = {}
    for t in trades:
        e = out.setdefault(t.exit_reason, {"trades": 0, "gross": 0.0, "costs": 0.0, "net": 0.0, "wins": 0})
        e["trades"] += 1
        e["gross"] += t.gross
        e["costs"] += t.fees + t.slip_cost
        e["net"] += t.pnl
        e["wins"] += t.pnl > 0
    for e in out.values():
        e.update(gross=round(e["gross"], 2), costs=round(e["costs"], 2), net=round(e["net"], 2),
                 win_rate_pct=round(e["wins"] / e["trades"] * 100, 1))
        e.pop("wins")
    return out


def diagnose_swing(data, cash, start, end):
    r = run("swing", Swing(), data, COSTS[DEFAULT], cash, start, end, keep_curve=True)
    m = metrics(r)
    by_coin = {}
    for sym in SYMBOLS:
        ts = [t for t in r.trades if t.symbol == sym]
        by_coin[sym] = {"trades": len(ts), "gross": round(sum(t.gross for t in ts), 2),
                        "fees": round(sum(t.fees for t in ts), 2), "spread_slippage": round(sum(t.slip_cost for t in ts), 2),
                        "net": round(sum(t.pnl for t in ts), 2)}
    held = [(t.exit_t - t.entry_t) / 3600 for t in r.trades]
    floor = Costs().min_entry_usd / (Costs().max_trade_pct / 100)
    lows = [e for _, e in r.curve] if r.curve else []
    return {"metrics": m, "by_exit": exit_breakdown(r.trades), "by_coin": by_coin,
            "buy_floor_usd": floor, "fell_below_floor": bool(lows) and min(lows) < floor,
            "avg_hours_held": round(sum(held) / len(held), 1) if held else None,
            "trades_per_month": round(len(r.trades) / max((end - start) / MONTH, 1e-9), 1) if end and start else None,
            "gross_win_rate_pct": round(sum(t.gross > 0 for t in r.trades) / len(r.trades) * 100, 1) if r.trades else None}


def per_coin(series, ind, cash, start, end):
    out = {}
    for k, sym in enumerate(SYMBOLS):
        data = ([series[k]], [ind[k]])
        out[sym] = {"swing": m_of("swing", Swing(), data, COSTS[DEFAULT], cash, start, end),
                    "trend": m_of("trend", Trend(), data, COSTS[DEFAULT], cash, start, end),
                    "buy_and_hold": buy_and_hold(series[k], COSTS[DEFAULT], cash, start, end),
                    "cash": {"end_equity": cash, "total_return_pct": 0.0, "max_drawdown_pct": 0.0}}
    return out


def years_between(t0, t1):
    y0 = datetime.fromtimestamp(t0, timezone.utc).year
    y1 = datetime.fromtimestamp(t1, timezone.utc).year
    for y in range(y0, y1 + 1):
        a = max(t0, datetime(y, 1, 1, tzinfo=timezone.utc).timestamp())
        b = min(t1, datetime(y + 1, 1, 1, tzinfo=timezone.utc).timestamp())
        if b - a > 30 * DAY:
            yield y, a, b


def reproduce_round3(raw, holdout_months, balances):
    """The round-3 engine on the last 12 months, as ChatGPT ran it."""
    import legacy_round3 as L
    series = L.align(raw)
    ind = [L.Indicators(s) for s in series]
    t_h = series[0].t[-1] - holdout_months * MONTH
    out = {"aligned_hours": len(series[0].t)}
    for cash in balances:
        row = {}
        for label, kw in (("swing", {"swing": L.Swing()}), ("trend", {"trend": L.Trend()}),
                          ("both", {"swing": L.Swing(), "trend": L.Trend()})):
            r = L.simulate(series, ind, costs=L.Costs(), cash=cash, start=t_h, keep_curve=False, **kw)
            row[label] = round(r.end_equity, 2)
        out[f"{cash:g}"] = row
    return out


# ---------------------------------------------------------------- main

def load(data_dir):
    raw = []
    for sym in SYMBOLS:
        path = os.path.join(data_dir, sym.replace("/", "_") + ".csv")
        if not os.path.exists(path):
            sys.exit(f"Missing {path}. Run download_data.py first.")
        raw.append(load_csv(path, sym))
    return raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--out", default=os.path.join(HERE, "report"))
    ap.add_argument("--balances", type=float, nargs="+", default=[100.0, 1000.0])
    ap.add_argument("--train-months", type=float, default=12)
    ap.add_argument("--test-months", type=float, default=3)
    ap.add_argument("--quick", action="store_true", help="small grid for a first look")
    ap.add_argument("--refreeze", action="store_true", help="overwrite an existing frozen.json")
    ap.add_argument("--evaluate-frozen", action="store_true",
                    help="score frozen.json only on data after its frozen_at date")
    ap.add_argument("--frozen-file", default=FROZEN)
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1,
                    help="processes for the settings search (default: all cores)")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    raw = load(args.data)
    series = align(raw)
    ind = [Indicators(s) for s in series]
    data = (series, ind)
    t_first, t_last = series[0].t[0], series[0].t[-1]
    started = time.time()

    if args.evaluate_frozen:
        return evaluate_frozen(args, series, ind, data, t_last)

    t0 = t_first + 200 * DAY                     # warm-up so the 200-day average exists
    t_12m = t_last - 12 * MONTH
    q = data_quality(series)
    log(f"Data: {fmt_time(t_first)} to {fmt_time(t_last)}, {q['timeline_hours']:,} hours on the timeline")
    for sym in SYMBOLS:
        d = q[sym]
        log(f"  {sym}: {d['coverage_pct']}% of hours, {len(d['gaps'])} gaps of 6h+, longest {d['longest_gap_hours']:,}h")
    res = {"data": {"from": fmt_time(t_first), "to": fmt_time(t_last), "warmup_until": fmt_time(t0),
                    "last_12m_from": fmt_time(t_12m), "quality": q},
           "costs": {k: {"fee": c.fee, "spread_bps": c.spread_bps, "slippage_bps": c.slippage_bps}
                     for k, c in COSTS.items()},
           "limits_pct": [Costs().max_trade_pct, Costs().max_coin_pct, Costs().max_total_pct],
           "min_entry_usd": Costs().min_entry_usd}

    log("\nReproducing round 3 (legacy engine, last 12 months)")
    res["reproduce_round3"] = reproduce_round3(raw, 12, args.balances)
    res["corrected_last_12m"] = {}
    for cash in args.balances:
        row = {}
        for kind, cfg in (("swing", Swing()), ("trend", Trend()), ("both", {"swing": Swing(), "trend": Trend()})):
            row[kind] = m_of(kind, cfg, data, COSTS[DEFAULT], cash, t_12m, None)
        res["corrected_last_12m"][f"{cash:g}"] = row

    log("Why the swing bot loses")
    res["swing_diagnosis"] = {f"{cash:g}": {"whole_period": diagnose_swing(data, cash, t0, t_last + 1),
                                           "last_12m": diagnose_swing(data, cash, t_12m, t_last + 1)}
                              for cash in args.balances}

    log("Each coin on its own")
    res["per_coin"] = {}
    for cash in args.balances:
        res["per_coin"][f"{cash:g}"] = {
            "whole_period": per_coin(series, ind, cash, t0, None),
            "by_year": {str(y): per_coin(series, ind, cash, a, b) for y, a, b in years_between(t0, t_last)}}

    log("Cost scenarios")
    res["cost_scenarios"] = {}
    for cash in args.balances:
        res["cost_scenarios"][f"{cash:g}"] = {
            name: {kind: m_of(kind, cfg, data, c, cash, t0, None)
                   for kind, cfg in (("swing", Swing()), ("trend", Trend()),
                                     ("both", {"swing": Swing(), "trend": Trend()}))}
            for name, c in COSTS.items()}

    log("Research variants (in-sample)")
    res["variants"] = {}
    for kind, base, variants in (("swing", Swing(), SWING_VARIANTS), ("trend", Trend(), TREND_VARIANTS)):
        res["variants"][kind] = {}
        for cash in args.balances:
            res["variants"][kind][f"{cash:g}"] = [
                {"variant": label, "settings": settings(replace(base, **ch)),
                 "default": m_of(kind, replace(base, **ch), data, COSTS[DEFAULT], cash, t0, None),
                 "high": m_of(kind, replace(base, **ch), data, COSTS[HIGH], cash, t0, None)}
                for label, ch in variants]

    log(f"Walk-forward ({args.jobs} process{'es' if args.jobs > 1 else ''})")
    global POOL
    if args.jobs > 1:
        POOL = multiprocessing.Pool(args.jobs, initializer=_init_worker, initargs=(data,))
    res["walk_forward"] = {}
    frozen = {"frozen_at": fmt_time(t_last), "frozen_at_ts": t_last, "created": fmt_time(time.time()),
              "note": "Evaluate ONLY on data after frozen_at (run_backtest.py --evaluate-frozen).",
              "costs": DEFAULT, "settings": {}}
    for kind, cls, spec in (("swing", Swing, QUICK_SWING if args.quick else SWING_GRID),
                            ("trend", Trend, QUICK_TREND if args.quick else TREND_GRID)):
        cands = grid(cls, spec)
        base = cls()
        res["walk_forward"][kind] = {"combinations": len(cands)}
        for cash in args.balances:
            log(f"  {kind}, ${cash:,.0f}: {len(cands)} combinations")
            wf = walk_forward(kind, spec, cands, base, data, COSTS[DEFAULT], cash, t0, t_last + 1,
                              args.train_months, args.test_months)
            final, rob, raw_sc = choose(kind, spec, cands, data, COSTS[DEFAULT], cash,
                                        t_last - args.train_months * MONTH, t_last + 1)
            wf["final_choice"] = settings(final)
            res["walk_forward"][kind][f"{cash:g}"] = wf
            frozen["settings"].setdefault(kind, {})[f"{cash:g}"] = settings(final)
    if POOL is not None:
        POOL.close()
        POOL.join()
        POOL = None
    res["runtime_seconds"] = round(time.time() - started, 1)

    if os.path.exists(args.frozen_file) and not args.refreeze:
        res["frozen"] = {"written": False, "reason": f"{args.frozen_file} exists; kept (use --refreeze)"}
    else:
        with open(args.frozen_file, "w", encoding="utf-8") as f:
            json.dump(frozen, f, indent=2)
        res["frozen"] = {"written": True, **frozen}
    with open(os.path.join(args.out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    with open(os.path.join(args.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(report(res, args))
    log(f"\nDone in {res['runtime_seconds']:.0f}s. Report: {os.path.join(args.out, 'report.md')}")


def evaluate_frozen(args, series, ind, data, t_last):
    fz = json.load(open(args.frozen_file, encoding="utf-8"))
    start = fz["frozen_at_ts"] + 3600
    if t_last < start + 30 * DAY:
        sys.exit(f"Only {max(0, (t_last - start) / DAY):.0f} days of data after {fz['frozen_at']}. "
                 "Wait until there are at least 30, then download again.")
    out = {"frozen_at": fz["frozen_at"], "evaluated_to": fmt_time(t_last), "results": {}}
    for cash_s in next(iter(fz["settings"].values())):
        cash = float(cash_s)
        row = {}
        for kind, cls in (("swing", Swing), ("trend", Trend)):
            st = fz["settings"][kind][cash_s]
            cfg = None if st == "cash" else cls(**st)
            row[f"{kind}: frozen"] = m_of(kind, cfg, data, COSTS[fz["costs"]], cash, start, None)
            row[f"{kind}: current"] = m_of(kind, cls(), data, COSTS[fz["costs"]], cash, start, None)
        for k, s in enumerate(series):
            row[f"buy and hold {SYMBOLS[k]}"] = buy_and_hold(s, COSTS[fz["costs"]], cash, start, None)
        out["results"][cash_s] = row
    path = os.path.join(args.out, "frozen_evaluation.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    log(f"Frozen settings scored on {fmt_time(start)}..{fmt_time(t_last)}: {path}")


# ---------------------------------------------------------------- report

def v(x, suffix="", money=False):
    if x is None:
        return "n/a"
    return f"${x:,.2f}" if money else f"{x}{suffix}"


HEAD = ("| | Trades | Return | Max drawdown | Win rate | Gross/trade | Costs/trade | Net/trade | "
        "Profit factor | Worst losing streak | Fees | Spread+slippage |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")


def row(label, m):
    if m is None:
        return f"| {label} | no data | | | | | | | | | | |"
    return (f"| {label} | {m['trades']} | {m['total_return_pct']}% | {m['max_drawdown_pct']}% | "
            f"{v(m.get('win_rate_pct'), '%')} | {v(m.get('gross_expectancy_pct'), '%')} | "
            f"{v(m.get('cost_per_trade_pct'), '%')} | {v(m.get('expectancy_pct'), '%')} | "
            f"{v(m.get('profit_factor'))} | {m.get('max_losing_streak', 0)} | {v(m.get('fees_usd'), money=True)} | "
            f"{v(m.get('spread_slippage_usd'), money=True)} |")


def report(res, args):
    d = res["data"]
    L = ["# Backtest report\n",
         f"Data {d['from']} to {d['to']}; results start after a warm-up on {d['warmup_until']}. "
         f"Generated {fmt_time(time.time())}.\n",
         "**Nothing here is unseen data.** The last 12 months were examined in December 2026. "
         "Treat every number as development evidence. Only `--evaluate-frozen`, run on data "
         f"after {res['frozen'].get('frozen_at', 'the frozen date')}, is a genuine out-of-sample test.\n",
         "Per trade: *gross* is the price move alone; *costs* are fees plus spread and slippage; "
         "net = gross - costs. Percentages are of the trade's size.\n"]

    L.append("## 1. Data quality\n")
    L.append("| Coin | First | Last | Hours of data | Coverage | Gaps of 6h+ | Longest gap |\n|---|---|---|---:|---:|---:|---:|")
    q = d["quality"]
    for sym in SYMBOLS:
        x = q[sym]
        L.append(f"| {sym} | {x['first']} | {x['last']} | {x['hours']:,} | {x['coverage_pct']}% | "
                 f"{len(x['gaps'])} | {x['longest_gap_hours']:,} h |")
    L.append(f"\nHours where all three coins have data: {q['all_coins_hours']:,} of {q['timeline_hours']:,}.\n")
    big = [(sym, g) for sym in SYMBOLS for g in q[sym]["gaps"] if g["hours"] >= 72]
    if big:
        L.append("Gaps of 3 days or more (the coin sits out; the others keep trading; averages restart after):\n")
        for sym, g in big:
            L.append(f"- {sym}: {g['from']} to {g['to']} ({g['hours']:,} hours)")
        L.append("")

    L.append("## 2. Reproducing round 3\n")
    L.append("Round-3 engine (frozen copy, `legacy_round3.py`), last 12 months, default costs, "
             f"on {res['reproduce_round3']['aligned_hours']:,} shared hours:\n")
    L.append("| Start | Swing | Trend | Both |\n|---|---:|---:|---:|")
    for cash in args.balances:
        r = res["reproduce_round3"][f"{cash:g}"]
        L.append(f"| ${cash:,.0f} | ${r['swing']:,.2f} | ${r['trend']:,.2f} | ${r['both']:,.2f} |")
    L.append("\nChatGPT reported: $100 → swing $49.91, trend $94.90, both $49.36; $1,000 → swing $361.74, "
             "trend $948.96, both $439.02.\n")
    L.append("Corrected engine (gaps kept, exact fee split), same period:\n")
    L.append(HEAD)
    for cash in args.balances:
        for kind, m in res["corrected_last_12m"][f"{cash:g}"].items():
            L.append(row(f"${cash:,.0f} {kind}", m))
    L.append("")

    L.append("## 3. Why the swing bot loses\n")
    for cash in args.balances:
        for period in ("whole_period", "last_12m"):
            x = res["swing_diagnosis"][f"{cash:g}"][period]
            m = x["metrics"]
            L.append(f"**${cash:,.0f}, {period.replace('_', ' ')}:** {m['trades']} trades "
                     f"({v(x['trades_per_month'])}/month, held {v(x['avg_hours_held'])} h on average). "
                     f"Price moves alone: {v(m['gross_pnl_usd'], money=True)} "
                     f"({v(m['gross_expectancy_pct'], '%')}/trade, {v(x['gross_win_rate_pct'], '%')} positive). "
                     f"Fees {v(m['fees_usd'], money=True)}, spread and slippage "
                     f"{v(m['spread_slippage_usd'], money=True)} ({v(m['cost_per_trade_pct'], '%')}/trade). "
                     f"Net {v(m['net_pnl_usd'], money=True)}.\n")
            if x.get("fell_below_floor"):
                L.append(f"*The balance fell under ${x['buy_floor_usd']:,.0f}: from there, "
                         f"{Costs().max_trade_pct:g}% of equity is under the ${Costs().min_entry_usd:,.0f} "
                         "minimum buy, so the bot could no longer buy. Results at this size stop at "
                         "about that floor; compare per-trade numbers instead.*\n")
            L.append("| Exit | Trades | Gross | Costs | Net | Win rate |\n|---|---:|---:|---:|---:|---:|")
            for ex, e in sorted(x["by_exit"].items()):
                L.append(f"| {ex} | {e['trades']} | ${e['gross']:,.2f} | ${e['costs']:,.2f} | ${e['net']:,.2f} | {e['win_rate_pct']}% |")
            L.append("\n| Coin | Trades | Gross | Fees | Spread+slippage | Net |\n|---|---:|---:|---:|---:|---:|")
            for sym, c in x["by_coin"].items():
                L.append(f"| {sym} | {c['trades']} | ${c['gross']:,.2f} | ${c['fees']:,.2f} | ${c['spread_slippage']:,.2f} | ${c['net']:,.2f} |")
            L.append("")

    L.append("## 4. Each coin on its own, against buy-and-hold and cash\n")
    for cash in args.balances:
        pc = res["per_coin"][f"{cash:g}"]
        L.append(f"**${cash:,.0f}, whole period (default costs)**\n")
        L.append("| Coin | Swing | Trend | Buy and hold | Cash |\n|---|---:|---:|---:|---:|")
        for sym, x in pc["whole_period"].items():
            def cell(m):
                return "n/a" if not m else f"{m['total_return_pct']}% (dd {m['max_drawdown_pct']}%)"
            L.append(f"| {sym} | {cell(x['swing'])} | {cell(x['trend'])} | {cell(x['buy_and_hold'])} | 0% |")
        L.append("\nBy year, return %:\n")
        L.append("| Year | Coin | Swing | Trend | Buy and hold |\n|---|---|---:|---:|---:|")
        for y, coins in pc["by_year"].items():
            for sym, x in coins.items():
                g = lambda m: "n/a" if not m else f"{m['total_return_pct']}%"  # noqa: E731
                L.append(f"| {y} | {sym} | {g(x['swing'])} | {g(x['trend'])} | {g(x['buy_and_hold'])} |")
        L.append("")

    L.append("## 5. Cost scenarios (current settings, whole period)\n")
    L.append("| Scenario | Fee | Spread | Slippage |\n|---|---:|---:|---:|")
    for k, c in res["costs"].items():
        L.append(f"| {k} | {c['fee']*100:g}% | {c['spread_bps']:g} bp | {c['slippage_bps']:g} bp |")
    L.append("")
    for cash in args.balances:
        L.append(f"**${cash:,.0f}**\n")
        L.append(HEAD)
        for name, kinds in res["cost_scenarios"][f"{cash:g}"].items():
            for kind, m in kinds.items():
                L.append(row(f"{name}: {kind}", m))
        L.append("")

    L.append("## 6. Research variants (in-sample: ideas, not evidence)\n")
    L.append(f"At $100, many rows end near -50%: below ${Costs().min_entry_usd / (Costs().max_trade_pct / 100):,.0f}, "
             "the per-trade limit leaves buys under the minimum and trading stops. "
             "Net/trade is the fairer comparison there.\n")
    L.append("Each row changes the current settings as named and runs the whole period. Picking "
             "the best row here would be fitting to history; section 7 is the honest test.\n")
    for kind in ("swing", "trend"):
        for cash in args.balances:
            L.append(f"**{kind.title()}, ${cash:,.0f}**\n")
            L.append("| Variant | Trades | Return (default costs) | Max dd | Net/trade | Return (high costs) |\n"
                     "|---|---:|---:|---:|---:|---:|")
            for x in res["variants"][kind][f"{cash:g}"]:
                a, b = x["default"], x["high"]
                L.append(f"| {x['variant']} | {a['trades']} | {a['total_return_pct']}% | {a['max_drawdown_pct']}% | "
                         f"{v(a['expectancy_pct'], '%')} | {b['total_return_pct']}% |")
            L.append("")

    L.append("## 7. Walk-forward (settings chosen on 12 months, traded on the next 3)\n")
    L.append("Choice rule: return minus half the drawdown, averaged with neighboring settings; "
             "stays in cash when nothing scores above zero. Default costs. The balance carries "
             "from window to window, like one account.\n")
    for kind in ("swing", "trend"):
        wfk = res["walk_forward"][kind]
        for cash in args.balances:
            wf = wfk[f"{cash:g}"]
            L.append(f"**{kind.title()}, ${cash:,.0f}** ({wfk['combinations']} combinations; "
                     f"{wf['folds_in_cash']} of {len(wf['folds'])} windows chose cash)\n")
            L.append(HEAD)
            L.append(row("Chosen each window", wf["chosen"]))
            L.append(row("Current settings, same windows", wf["current"]))
            L.append(f"\nFinal choice, frozen for future testing: `{json.dumps(wf['final_choice'])}`\n")
    fz = res["frozen"]
    L.append("## 8. Frozen for a genuine test\n")
    if fz.get("written"):
        L.append(f"Saved to `backtest/frozen.json` on {fz['created']}, frozen at {fz['frozen_at']}. "
                 "After a few months, download fresh data and run `--evaluate-frozen`.\n")
    else:
        L.append(f"Not overwritten: {fz['reason']}.\n")
    L.append(f"Runtime {res['runtime_seconds']}s. Details for every number: results.json.")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
