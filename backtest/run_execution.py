"""How much of a result is the model, and how much is the execution?

    python backtest/run_execution.py            (after download_data.py; roughly 10-20 minutes)
    python backtest/run_execution.py --quick    (current exits only, fewer scenarios)

For each model, every 3-month test window uses ONE model, trained once on the past (purged
walk-forward, as in run_research.py), with its predictions frozen. The same signals and the
same take/refuse decisions are then traded under every execution scenario below, so any
difference between scenarios is the execution alone, not a different model.

The scenarios include deliberately unfavourable ones (stress tests): higher fees, a one-hour
delay, partial fills, missed fills, orders that expire, and adverse selection (limit buys
that fill just before the price keeps falling). All scenarios and exit rules are FIXED IN
ADVANCE. The safety rules are not changed: the 0.1% minimum expected edge, the uncertainty
margin and the position limits stay as they are.

Writes report/execution_research.md and .json. Nothing here touches the live bots, the
forward test, the frozen baseline portfolios or any model's status. It is paper research.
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

LIMIT = dict(limit_entries=True, limit_targets=True)
SCENARIOS = [
    ("market orders (today)", E.Costs()),
    ("market, 1-hour delay", E.Costs(delay_bars=1)),
    ("market, wide spread + slippage", E.Costs(spread_bps=30.0, slippage_bps=15.0)),
    ("market, higher fees (0.40% taker)", E.Costs(fee=0.0040)),
    ("limit, optimistic (fills on touch)", E.Costs(**LIMIT, trade_through_bps=0.0)),
    ("limit, realistic", E.Costs(**LIMIT, order_ttl_bars=2, full_fill_bps=20.0, miss_prob=0.10,
                                 extra_adverse_bps=2.0)),
    ("limit, stress", E.Costs(**LIMIT, maker_fee=0.0025, delay_bars=1, order_ttl_bars=1, full_fill_bps=40.0,
                              miss_prob=0.30, extra_adverse_bps=5.0)),
]
QUICK_SCENARIOS = [SCENARIOS[0], SCENARIOS[1], SCENARIOS[5], SCENARIOS[6]]
EXITS = [
    ("current: 2% target, 4% stop, bounce sale", {}),
    ("take profit 5%", {"tp": 5.0}),
    ("time stop: sell after 72 hours", {"max_hours": 72}),
]
BASIS = E.Costs()        # the labels every model is trained on: today's market execution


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
    classes = [c for c in M.available() if c.name in ("rules", "cost-aware", "xgboost")]
    scenarios = QUICK_SCENARIOS if a.quick else SCENARIOS
    exits = EXITS[:1] if a.quick else EXITS
    res = {"generated": E.fmt_time(time.time()), "cash": a.cash, "min_edge_pct": M.MIN_EDGE * 100,
           "data": {"from": E.fmt_time(series[0].t[0]), "to": E.fmt_time(series[0].t[-1])},
           "scenarios": [{"label": lb, "costs": asdict(c)} for lb, c in scenarios],
           "variants_tested": len(classes) * len(scenarios) * len(exits), "results": []}
    for ex_label, ex in exits:
        cfg = replace(E.Swing(), **ex)
        rows, counts = candidates(series, ind, cfg, BASIS, start=t0)
        cm = M.CostModel(BASIS)
        for cls in classes:
            by = V.execution_comparison(cls, rows, series, ind, cfg, cm, scenarios, a.cash, t0, t_end)
            for lb, _ in scenarios:
                r = by[lb]
                t = r["trading"]
                res["results"].append({"exit": ex_label, "model": cls.name, "execution": lb, **r})
                log(f"{ex_label[:26]:26} | {cls.name:10} | {lb[:34]:34} {t['total_return_pct']:+8.2f}%  "
                    f"CAGR {t['cagr_pct']}%  trades {t['trades']} ({t['trades_per_month']}/mo)  "
                    f"gross/trade {t['gross_expectancy_pct']}%  net/trade {t['expectancy_pct']}%")
    res["runtime_seconds"] = round(time.time() - started, 1)
    json.dump(res, open(os.path.join(a.out, "execution_research.json"), "w", encoding="utf-8"), indent=1)
    open(os.path.join(a.out, "execution_research.md"), "w", encoding="utf-8").write(report(res))
    log(f"Done in {res['runtime_seconds']:.0f}s: {os.path.join(a.out, 'execution_research.md')}")


def report(res):
    f = lambda v, s="": "n/a" if v is None else f"{v}{s}"  # noqa: E731
    L = ["# Execution research: same frozen models, different execution\n",
         f"Generated {res['generated']}; data {res['data']['from']} to {res['data']['to']}; ${res['cash']:,.0f} per run; "
         "purged walk-forward, retrained every 3 months. Within each window every scenario trades the same model's "
         "same decisions, so differences are execution only.\n",
         f"**{res['variants_tested']} combinations were run.** The best of them is not an estimate of what the strategy "
         "will earn: picking the best of many results on history that has already been examined is itself a form of "
         "fitting (selection bias). Only the forward test measures unseen data.\n",
         "Columns: CAGR is the annualized return; trades/month is trading frequency; gross is the price move per "
         "trade before costs and net is after fees, spread and slippage; positive windows is the share of 3-month "
         "test windows (with trades) that made money.\n"]
    for ex in dict.fromkeys(r["exit"] for r in res["results"]):
        L.append(f"## Exit rule: {ex}\n")
        for m in dict.fromkeys(r["model"] for r in res["results"] if r["exit"] == ex):
            L.append(f"### {m}\n")
            L.append("| Execution | Return | CAGR | Max drawdown | Trades | Trades/month | Win rate | Needs | "
                     "Gross/trade | Net/trade | Positive windows |\n|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
            for r in [x for x in res["results"] if x["exit"] == ex and x["model"] == m]:
                t, c = r["trading"], r["consistency"]
                L.append(f"| {r['execution']} | {t['total_return_pct']}% | {f(t['cagr_pct'], '%')} | {t['max_drawdown_pct']}% | "
                         f"{t['trades']} | {f(t['trades_per_month'])} | {f(t['win_rate_pct'], '%')} | "
                         f"{f(t.get('breakeven_win_rate_pct'), '%')} | {f(t['gross_expectancy_pct'], '%')} | "
                         f"{f(t['expectancy_pct'], '%')} | {f(c['positive_folds_pct'], '%')} |")
            L.append("")
    L.append("## How to read this\n")
    L.append("- If a model only makes money in the optimistic limit-order row, the edge is the execution assumption, "
             "not the prediction.")
    L.append("- A result that survives the stress rows with most windows positive is worth a forward test; nothing "
             "here promotes or deploys anything.")
    L.append(f"\nRuntime {res['runtime_seconds']}s.")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
