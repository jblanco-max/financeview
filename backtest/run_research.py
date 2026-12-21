"""Machine-learning research: do any entry models beat the original swing bot after costs?

    python backtest/run_research.py              (after download_data.py)
    python backtest/run_research.py --cash 100

1. Builds every swing entry signal in the history (gap-aware), each with its features
   (known at the time) and its outcome: price move, net return after costs, best and worst
   move while held, hours held, exit type.
2. Walk-forward, purged: rules, cost-aware statistics, logistic regression, LightGBM,
   XGBoost. Each trades its own paper account through the engine; the original trend bot,
   cash and buy-and-hold run over the same windows for reference.
3. Trains each non-rules model on all the history and registers it as a new version
   (candidate, or validated if it passed every check). Nothing is promoted.
4. Writes backtest/report/ml_report.md, ml_results.json, and data/learning/research.json
   for the website's Learning page.
"""
import argparse
import json
import os
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import engine as E  # noqa: E402
import models as M  # noqa: E402
import registry  # noqa: E402
import validate as V  # noqa: E402
from features import FEATURES, candidates  # noqa: E402
from run_backtest import COSTS, DEFAULT, SYMBOLS, load  # noqa: E402

SITE_FILE = os.path.join(REPO, "data", "learning", "research.json")


def log(msg):
    print(msg, flush=True)


def reference_runs(series, ind, costs, cash, t_from, t_to):
    """Original trend bot and buy-and-hold over the same test windows as the models."""
    wins = V.folds(t_from, t_to)
    if not wins:
        return {}
    a, b = wins[0][0], wins[-1][1]
    bal, curve, trades = cash, [], []
    for s_, e_ in wins:
        r = E.simulate(series, ind, trend=E.Trend(), costs=costs, cash=bal, start=s_, end=e_, keep_curve=True)
        curve += r.curve
        trades += r.trades
        bal = r.end_equity
    res = E.Result(cash, bal, trades, curve, {})
    peak, dd = cash, 0.0
    for _, v in curve:
        peak, dd = max(peak, v), max(dd, (peak - v) / peak)
    res.max_dd, res.span = dd, (a, b)
    out = {"trend (original)": E.metrics(res), "cash": {"total_return_pct": 0.0, "max_drawdown_pct": 0.0,
                                                          "trades": 0, "net_pnl_usd": 0.0}}
    for s in series:
        out[f"buy and hold {s.symbol}"] = E.buy_and_hold(s, costs, cash, a, b)
    return out


def coverage(series, rows, counts):
    q = E.data_quality(series)
    per = Counter((r["coin"], E.fmt_time(r["t"])[:4]) for r in rows)
    years = sorted({y for _, y in per})
    return {"quality": q, "signals": counts,
            "examples_by_coin_year": {c: {y: per.get((c, y), 0) for y in years} for c in SYMBOLS},
            "examples": len(rows), "complete_examples": sum(r["complete"] for r in rows),
            "first_example": E.fmt_time(rows[0]["t"]) if rows else None,
            "last_example": E.fmt_time(rows[-1]["t"]) if rows else None}


def importance(model):
    m = getattr(model, "model", None)
    imp = getattr(m, "feature_importances_", None)
    if imp is None:
        return None
    pairs = sorted(zip(FEATURES, (float(x) for x in imp)), key=lambda p: -p[1])
    total = sum(v for _, v in pairs) or 1
    return [{"feature": f, "share": round(v / total, 4)} for f, v in pairs[:10]]


WINDOWS = [None, 6, 12, 24]          # months of recent history to train on (None = all before)


def run_models(classes, rows, series, ind, cfg, cost_model, costs, cash, t0, t_end, window=None, quiet=False):
    out = {}
    for cls in classes:
        t = time.time()
        res = V.walk_forward(cls, rows, series, ind, cfg, cost_model, costs, cash, t0, t_end, window_months=window)
        out[cls.name] = res
        if not quiet:
            m, p = res["trading"], res["prediction"]
            log(f"    {cls.name:10} return {m['total_return_pct']:+8.2f}%  trades {m['trades']:5}  net/trade "
                f"{m['expectancy_pct']}%  AUC {p.get('auc')}  Brier skill {p.get('brier_skill')}  ({time.time() - t:.0f}s)")
    rt = out["rules"]["trading"]
    for m in out.values():
        t = m["trading"]
        m["vs_rules"] = {"fees_saved_usd": round(rt["fees_usd"] - t["fees_usd"], 2),
                         "spread_slippage_saved_usd": round(rt["spread_slippage_usd"] - t["spread_slippage_usd"], 2),
                         "net_difference_usd": round(t["net_pnl_usd"] - rt["net_pnl_usd"], 2),
                         "trades_avoided": rt["trades"] - t["trades"]}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--out", default=os.path.join(HERE, "report"))
    ap.add_argument("--site-file", default=SITE_FILE)
    ap.add_argument("--balances", type=float, nargs="+", default=[1000.0, 100.0])
    ap.add_argument("--no-register", action="store_true", help="don't add versions to the registry")
    args = ap.parse_args()
    started = time.time()
    started_at = E.fmt_time(started) + time.strftime(" %H:%M:%S UTC", time.gmtime(started))
    os.makedirs(args.out, exist_ok=True)

    raw = load(args.data)
    series = E.align(raw)
    ind = [E.Indicators(s) for s in series]
    t_first, t_last = series[0].t[0], series[0].t[-1]
    t0 = t_first + 200 * E.DAY
    costs = COSTS[DEFAULT]
    cfg = E.Swing()
    cost_model = M.CostModel(costs)
    candles = {s.symbol: {"candles": len(s.t), "first": E.fmt_time(s.t[0]), "last": E.fmt_time(s.t[-1])} for s in raw}
    log("Candles processed: " + ", ".join(f"{k} {v['candles']:,} ({v['first']} to {v['last']})" for k, v in candles.items()))

    log("Building every swing signal with features and outcome...")
    rows, counts = candidates(series, ind, cfg, costs, start=t0)
    log(f"  {len(rows):,} examples ({sum(r['complete'] for r in rows):,} with every feature); dropped: {counts}")
    cov = coverage(series, rows, counts)
    cov["candles"] = candles

    classes = M.available()
    results = {"generated": E.fmt_time(time.time()), "started_at": started_at, "costs": DEFAULT,
               "min_edge_pct": M.MIN_EDGE * 100,
               "cost_model": {"fixed_round_trip_pct": round(cost_model.fixed() * 100, 3),
                              "uncertainty": f"{cost_model.vol_factor} x hourly volatility"},
               "coverage": cov, "balances": {}, "windows": {}, "versions": []}
    for cash in args.balances:
        log(f"Walk-forward, ${cash:,.0f} per model, training on all earlier history:")
        models = run_models(classes, rows, series, ind, cfg, cost_model, costs, cash, t0, t_last + 1)
        results["balances"][f"{cash:g}"] = {"models": models,
                                           "references": reference_runs(series, ind, costs, cash, t0, t_last + 1)}
    main_cash = f"{args.balances[0]:g}"
    log(f"Training-period comparison (${args.balances[0]:,.0f}):")
    for w in WINDOWS[1:]:
        res = run_models([c for c in classes if c.name in ("rules", "cost-aware", "logistic", "lightgbm")],
                         rows, series, ind, cfg, cost_model, costs, args.balances[0], t0, t_last + 1, window=w, quiet=True)
        results["windows"][f"{w}m"] = {n: {"trading": m["trading"], "prediction": m["prediction"]} for n, m in res.items()}
        log(f"  last {w} months: " + "; ".join(f"{n} {m['trading']['total_return_pct']:+.2f}% ({m['trading']['trades']} trades)"
                                                for n, m in res.items()))
    results["windows"]["all"] = {n: {"trading": m["trading"], "prediction": m["prediction"]}
                                 for n, m in results["balances"][main_cash]["models"].items()
                                 if n in ("rules", "cost-aware", "logistic", "lightgbm")}

    if not args.no_register:
        log("Training on all history and registering versions (never promoted automatically)...")
        data_info = {"from": E.fmt_time(t0), "to": E.fmt_time(t_last), "examples": len(rows), "costs": DEFAULT,
                     "candles": candles, "source": "history"}
        main = results["balances"][main_cash]["models"]
        for cls in classes:
            if cls.name == "rules":
                continue
            model = cls()
            usable = [r for r in rows if r["complete"] or not cls.needs_complete]
            model.fit(usable, cost_model)
            kind = "cost-aware" if cls.name == "cost-aware" else "ml"
            rec = registry.register(model, kind, main[cls.name], main["rules"], data_info, FEATURES)
            imp = importance(model)
            for b in results["balances"].values():
                b["models"][cls.name]["version"] = rec["id"]
                b["models"][cls.name]["importance"] = imp
            log(f"  {rec['id']}: {rec['status']} ({', '.join(k for k, ok in rec['checks'].items() if not ok) or 'all checks passed'})")
    results["versions"] = registry.load()["versions"]
    results["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    results["runtime_seconds"] = round(time.time() - started, 1)
    # backward compatible: the first balance is also at the top level
    results["cash"] = args.balances[0]
    results["models"] = results["balances"][main_cash]["models"]
    results["references"] = results["balances"][main_cash]["references"]

    for b in results["balances"].values():
        for m in b["models"].values():
            m["refused"]["examples"] = m["refused"]["examples"][-25:]
    with open(os.path.join(args.out, "ml_results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    os.makedirs(os.path.dirname(args.site_file), exist_ok=True)
    with open(args.site_file, "w", encoding="utf-8") as f:
        json.dump(site_view(results), f, indent=1)
    with open(os.path.join(args.out, "ml_report.md"), "w", encoding="utf-8") as f:
        f.write(report(results))
    log(f"Done in {results['runtime_seconds']:.0f}s: {os.path.join(args.out, 'ml_report.md')}")


def site_view(res):
    """The compact part the website needs."""
    keep = ("trading", "prediction", "calibration", "refused", "by_condition", "curve", "version", "importance",
            "vs_rules")
    def slim(models):
        return {n: {k: m.get(k) for k in keep} for n, m in models.items()}
    return {"generated": res["generated"], "started_at": res.get("started_at"), "finished_at": res.get("finished_at"),
            "cash": res["cash"], "costs": res["costs"],
            "balances": {c: {"models": slim(b["models"]), "references": b["references"]}
                         for c, b in res.get("balances", {}).items()},
            "windows": res.get("windows", {}),
            "candles": res["coverage"].get("candles"),
            "min_edge_pct": res["min_edge_pct"], "cost_model": res["cost_model"],
            "coverage": {k: res["coverage"][k] for k in ("examples", "complete_examples", "first_example",
                                                         "last_example", "signals", "examples_by_coin_year")}
            | {"quality": {s: {k: res["coverage"]["quality"][s][k] for k in ("first", "last", "coverage_pct", "longest_gap_hours")}
                           for s in SYMBOLS}},
            "models": {n: {k: m.get(k) for k in keep} for n, m in res["models"].items()},
            "references": res["references"],
            "versions": [{k: v.get(k) for k in ("id", "model", "kind", "created", "status", "checks", "data",
                                                  "validation", "promoted_at")} for v in res["versions"]]}


def report(res):
    L = ["# Machine-learning research report\n",
         f"Generated {res['generated']}. Starting balance ${res['cash']:,.0f} per model, costs: {res['costs']}. "
         f"An entry needs an expected net edge of {res['min_edge_pct']:g}% after costs "
         f"(fixed round trip {res['cost_model']['fixed_round_trip_pct']}% plus {res['cost_model']['uncertainty']}).\n",
         "**None of this is unseen data**: the whole history has been examined. These are walk-forward "
         "(out-of-sample in time) results; only the forward test is genuinely new.\n"]
    c = res["coverage"]
    L.append("## Training coverage\n")
    L.append(f"{c['examples']:,} swing signals with known outcomes ({c['complete_examples']:,} with every feature), "
             f"{c['first_example']} to {c['last_example']}. Dropped: {c['signals']['no_outcome_gap_or_end']:,} "
             f"whose trade ran into a gap or the end of the data.\n")
    L.append("| Coin | " + " | ".join(next(iter(c["examples_by_coin_year"].values())).keys()) + " |")
    L.append("|---|" + "---:|" * len(next(iter(c["examples_by_coin_year"].values()))))
    for coin, ys in c["examples_by_coin_year"].items():
        L.append(f"| {coin} | " + " | ".join(str(v) for v in ys.values()) + " |")
    L.append("\n## Walk-forward results\n")
    L.append("| Model | Return | Max drawdown | Trades | Net/trade | Win rate | AUC | Brier skill | Refused signals | Refused: avg net | Fees saved vs rules | Net vs rules |\n"
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for name, m in res["models"].items():
        t, p, r, d = m["trading"], m["prediction"], m["refused"], m["vs_rules"]
        L.append(f"| {name} | {t['total_return_pct']}% | {t['max_drawdown_pct']}% | {t['trades']} | "
                 f"{t['expectancy_pct']}% | {t['win_rate_pct']}% | {p.get('auc')} | {p.get('brier_skill')} | "
                 f"{r['count']} | {r['avg_net_pct']}% | ${d['fees_saved_usd']:,.2f} | ${d['net_difference_usd']:,.2f} |")
    L.append("\nAUC 0.5 = no better than chance. Brier skill above 0 = probabilities beat always guessing "
             "the base rate. *Refused: avg net* is what the refused entries would have made (negative = "
             "the model was right to refuse).\n")
    L.append("**Reference, same windows**\n")
    L.append("| | Return | Max drawdown | Trades |\n|---|---:|---:|---:|")
    for name, m in res["references"].items():
        if m:
            L.append(f"| {name} | {m['total_return_pct']}% | {m['max_drawdown_pct']}% | {m.get('trades', '')} |")
    L.append("\n## Calibration (predicted chance of a net win vs what happened)\n")
    for name, m in res["models"].items():
        if name == "rules" or not m["calibration"]:
            continue
        L.append(f"**{name}**: " + ", ".join(f"{b['predicted']:.2f}→{b['actual']:.2f} (n={b['n']})" for b in m["calibration"]))
        L.append("")
    L.append("## Profit by market condition (walk-forward trades)\n")
    for name, m in res["models"].items():
        L.append(f"**{name}**: " + "; ".join(f"{k}: {v['trades']} trades, ${v['net_usd']:,.2f}" for k, v in m["by_condition"].items()))
        L.append("")
    L.append("## Versions registered\n")
    L.append("| Version | Kind | Status | Failed checks |\n|---|---|---|---|")
    for v in res["versions"][-10:]:
        L.append(f"| {v['id']} | {v['kind']} | {v['status']} | {', '.join(k for k, ok in v['checks'].items() if not ok) or 'none'} |")
    L.append("\nPromotion is manual: `python backtest/promote.py VERSION --reviewed`. It refuses any version "
             "that failed a check.\n")
    L.append(f"Runtime {res['runtime_seconds']}s.")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
