"""Do better exits or cheaper execution help, measured out of sample?

    python backtest/run_exits.py            (after download_data.py; about 10-15 minutes)
    python backtest/run_exits.py --quick    (fewer variants)

For every exit rule x execution method below, each model is retrained and tested
walk-forward (purged, trained only on the past, traded on the next 3 months, one
continuous $1,000 paper account), exactly as in run_research.py. The variants are FIXED
IN ADVANCE: this compares ideas, it doesn't search for the single best number. The safety
rules stay as they are: the 0.1% minimum expected edge, the uncertainty margin, the
position limits and the promotion checks are not touched.

Execution methods
  market orders      today: 0.25% taker fee, half the spread and slippage on every fill
  limit orders       dip buys and profit-taking sales as resting limit orders: 0.15% maker
                     fee, no spread or slippage, but they fill only when the price trades
                     5 bp THROUGH the level (so some trades are missed). Stops stay market
                     orders.
  high costs         wide spread and extra slippage (a stress test)

Writes report/exit_research.md and report/exit_research.json. Nothing here changes the
live bots, the forward test, or any model's status.
"""
import argparse
import json
import os
import sys
import time
from dataclasses import asdict, replace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import engine as E  # noqa: E402
import models as M  # noqa: E402
import validate as V  # noqa: E402
from features import candidates  # noqa: E402
from run_backtest import load  # noqa: E402

EXITS = [
    ("current: 2% target, 4% stop, bounce sale", {}),
    ("take profit 3%", {"tp": 3.0}),
    ("take profit 5%", {"tp": 5.0}),
    ("no bounce sale (target or stop only)", {"min_gain": 1000.0}),
    ("bounce must gain 1.5%", {"min_gain": 1.5}),
    ("stop 3%", {"sl": 3.0}),
    ("stop 6%", {"sl": 6.0}),
    ("trailing stop 2% instead of a fixed target", {"trail": 2.0, "tp": 1000.0, "min_gain": 1000.0}),
    ("time stop: sell after 24 hours", {"max_hours": 24}),
    ("time stop: sell after 72 hours", {"max_hours": 72}),
]
EXECUTION = [
    ("market orders", E.Costs()),
    ("limit orders", E.Costs(limit_entries=True, limit_targets=True)),
    ("high costs", E.Costs(spread_bps=30.0, slippage_bps=15.0)),
]
QUICK_EXITS = [EXITS[0], EXITS[2], EXITS[3], EXITS[8]]


def log(msg):
    print(msg, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--out", default=os.path.join(HERE, "report"))
    ap.add_argument("--cash", type=float, default=1000.0)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    started = time.time()
    series = E.align(load(a.data))
    ind = [E.Indicators(s) for s in series]
    t0, t_end = series[0].t[0] + 200 * E.DAY, series[0].t[-1] + 1
    classes = [c for c in M.available() if c.name in ("rules", "cost-aware", "lightgbm", "xgboost")]
    res = {"generated": E.fmt_time(time.time()), "cash": a.cash, "min_edge_pct": M.MIN_EDGE * 100,
           "data": {"from": E.fmt_time(series[0].t[0]), "to": E.fmt_time(series[0].t[-1])}, "results": []}
    for ex_label, ex in (QUICK_EXITS if a.quick else EXITS):
        cfg = replace(E.Swing(), **ex)
        for co_label, costs in EXECUTION:
            rows, counts = candidates(series, ind, cfg, costs, start=t0)
            cm = M.CostModel(costs)
            for cls in classes:
                r = V.walk_forward(cls, rows, series, ind, cfg, cm, costs, a.cash, t0, t_end)
                t, p = r["trading"], r["prediction"]
                res["results"].append({"exit": ex_label, "execution": co_label, "model": cls.name,
                                       "settings": {k: v for k, v in asdict(cfg).items() if k in ex},
                                       "signals": counts["signals"], "trading": t, "prediction": p,
                                       "consistency": r["consistency"],
                                       "by_exit": r["by_exit"]})
                log(f"{ex_label[:34]:34} | {co_label:13} | {cls.name:10} {t['total_return_pct']:+8.2f}%  "
                    f"trades {t['trades']:5}  net/trade {t['expectancy_pct']}%  win {t['win_rate_pct']}% "
                    f"(needs {t.get('breakeven_win_rate_pct')}%)")
    res["runtime_seconds"] = round(time.time() - started, 1)
    json.dump(res, open(os.path.join(a.out, "exit_research.json"), "w", encoding="utf-8"), indent=1)
    open(os.path.join(a.out, "exit_research.md"), "w", encoding="utf-8").write(report(res))
    log(f"Done in {res['runtime_seconds']:.0f}s: {os.path.join(a.out, 'exit_research.md')}")


def report(res):
    L = ["# Exits and execution costs, out of sample\n",
         f"Generated {res['generated']}, data {res['data']['from']} to {res['data']['to']}, ${res['cash']:,.0f} per "
         "run, walk-forward (purged; retrained every 3 months). Variants fixed in advance; safety rules unchanged "
         f"(minimum expected edge {res['min_edge_pct']}%). **Not unseen data**: the history has been examined; the "
         "forward test is the only genuinely unseen measurement.\n",
         "Limit orders fill only when price trades 5 bp through the level, so some trades are missed; "
         "stops are always market orders.\n"]
    models = sorted({r["model"] for r in res["results"]}, key=["rules", "cost-aware", "lightgbm", "xgboost"].index)
    for m in models:
        L.append(f"## {m}\n")
        L.append("| Exit rule | Execution | Return | CAGR | Max drawdown | Trades | Trades/month | Win rate | Needs | Avg win | Avg loss | Net/trade | Positive windows |\n"
                 "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for r in [x for x in res["results"] if x["model"] == m]:
            t = r["trading"]
            f = lambda v, s="": "n/a" if v is None else f"{v}{s}"  # noqa: E731
            c = r.get("consistency") or {}
            L.append(f"| {r['exit']} | {r['execution']} | {t['total_return_pct']}% | {f(t.get('cagr_pct'), '%')} | {t['max_drawdown_pct']}% | {t['trades']} | "
                     f"{f(t.get('trades_per_month'))} | {f(t['win_rate_pct'], '%')} | {f(t.get('breakeven_win_rate_pct'), '%')} | {f(t.get('avg_win_pct'), '%')} | "
                     f"{f(t.get('avg_loss_pct'), '%')} | {f(t['expectancy_pct'], '%')} | {f(c.get('positive_folds_pct'), '%')} |")
        L.append("")
    best = sorted([r for r in res["results"] if r["trading"]["trades"] >= 30],
                  key=lambda r: -r["trading"]["total_return_pct"])[:5]
    L.append(f"## Highest returns with 30+ trades (best of {len(res['results'])} combinations: picking the best of many "
             "is itself fitting, so expect the forward result to be lower)\n")
    for r in best:
        L.append(f"- {r['model']}, {r['exit']}, {r['execution']}: {r['trading']['total_return_pct']}% over {r['trading']['trades']} trades")
    L.append(f"\nRuntime {res['runtime_seconds']}s.")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
