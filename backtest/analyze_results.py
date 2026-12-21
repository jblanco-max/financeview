"""Explains a research run: why each model made or lost money.

    python backtest/analyze_results.py [backtest/report/ml_results.json] [--out analysis.md]

Works only from what run_research.py saved, so anyone can rerun it on the same file.
For each model and balance: win rate vs the break-even win rate its own win/loss sizes
require, profit before costs vs costs per trade, how much of the best open profit the
exits gave back, and, for models that refused every entry, whether anything they could
have taken would have paid (from their calibration).
"""
import argparse
import json
import os
import sys


def breakeven(avg_win, avg_loss):
    """Win rate needed to break even with these average win and loss sizes."""
    if not avg_win or avg_loss is None or avg_loss >= 0:
        return None
    return -avg_loss / (avg_win - avg_loss) * 100


def model_rows(models):
    out = []
    for name, m in models.items():
        t = m["trading"]
        n = t.get("trades") or 0
        wr = t.get("win_rate_pct")
        be = breakeven(t.get("avg_win_usd"), t.get("avg_loss_usd"))
        gross, cost = t.get("gross_expectancy_pct"), t.get("cost_per_trade_pct")
        out.append({
            "model": name, "trades": n, "win_rate": wr, "breakeven_win_rate": round(be, 1) if be else None,
            "win_rate_gap": round(wr - be, 1) if wr is not None and be is not None else None,
            "avg_win_usd": t.get("avg_win_usd"), "avg_loss_usd": t.get("avg_loss_usd"),
            "payoff_ratio": round(t["avg_win_usd"] / -t["avg_loss_usd"], 3) if n and t.get("avg_loss_usd") else None,
            "gross_per_trade_pct": gross, "costs_per_trade_pct": cost,
            "net_per_trade_pct": t.get("expectancy_pct"),
            "costs_share_of_gross_pct": round(cost / gross * 100, 1) if gross and gross > 0 and cost else None,
            "gross_usd": t.get("gross_pnl_usd"), "fees_usd": t.get("fees_usd"),
            "spread_slippage_usd": t.get("spread_slippage_usd"), "net_usd": t.get("net_pnl_usd"),
            "giveback_pct_of_peak": t.get("giveback_pct_of_peak"), "end_equity": t.get("end_equity"),
            "refused": m.get("refused", {}).get("count"), "refused_avg_net_pct": m.get("refused", {}).get("avg_net_pct"),
            "calibration": m.get("calibration", []), "auc": m.get("prediction", {}).get("auc"),
            "brier_skill": m.get("prediction", {}).get("brier_skill"),
        })
    return out


def analyze(res):
    bal = res.get("balances") or {str(int(res.get("cash", 1000))): {"models": res["models"]}}
    out = {"generated_from": res.get("generated"), "min_edge_pct": res.get("min_edge_pct"),
           "cost_model": res.get("cost_model"), "balances": {}}
    for cash, b in bal.items():
        rows = model_rows(b["models"])
        rules = next((r for r in rows if r["model"] == "rules"), None)
        need = rules["breakeven_win_rate"] if rules else None
        for r in rows:
            if r["trades"] == 0 and r["calibration"]:
                top = [c for c in r["calibration"] if c["n"] >= 5]
                best = max(top, key=lambda c: c["actual"]) if top else None
                r["best_bucket"] = best
                r["any_bucket_above_rules_breakeven"] = bool(best and need and best["actual"] * 100 > need)
        out["balances"][cash] = rows
    out["windows"] = {w: {n: m["trading"] for n, m in ms.items()} for w, ms in (res.get("windows") or {}).items()}
    return out


def fmt(x, s="", d=None):
    if x is None:
        return "n/a"
    return f"{round(x, d) if d is not None else x}{s}"


def report(a):
    L = ["# Why the models made or lost money\n",
         f"From research run {a['generated_from']}. An entry must expect {a['min_edge_pct']}% after a "
         f"{a['cost_model']['fixed_round_trip_pct']}% round trip in costs plus {a['cost_model']['uncertainty']}.\n"]
    for cash, rows in a["balances"].items():
        L.append(f"## ${float(cash):,.0f} start\n")
        L.append("| Model | Trades | Win rate | Break-even win rate | Avg win | Avg loss | Payoff (win/loss) | "
                 "Gross/trade | Costs/trade | Net/trade | Costs as % of gross | Peak profit given back |\n"
                 "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for r in rows:
            L.append(f"| {r['model']} | {r['trades']} | {fmt(r['win_rate'], '%')} | {fmt(r['breakeven_win_rate'], '%')} | "
                     f"{fmt(r['avg_win_usd'], '', 2) if r['avg_win_usd'] is None else '$' + format(r['avg_win_usd'], '.2f')} | "
                     f"{'n/a' if r['avg_loss_usd'] is None else '$' + format(r['avg_loss_usd'], '.2f')} | "
                     f"{fmt(r['payoff_ratio'])} | {fmt(r['gross_per_trade_pct'], '%')} | {fmt(r['costs_per_trade_pct'], '%')} | "
                     f"{fmt(r['net_per_trade_pct'], '%')} | {fmt(r['costs_share_of_gross_pct'], '%')} | {fmt(r['giveback_pct_of_peak'], '%')} |")
        L.append("")
        for r in rows:
            if r["trades"]:
                L.append(f"- **{r['model']}**: wins {fmt(r['win_rate'], '%')} of trades but needs "
                         f"{fmt(r['breakeven_win_rate'], '%')} to break even, because an average loss is "
                         f"{fmt(1 / r['payoff_ratio'] if r['payoff_ratio'] else None, 'x', 1)} an average win. "
                         f"Before costs it made {fmt(r['gross_per_trade_pct'], '%')} a trade; costs took "
                         f"{fmt(r['costs_per_trade_pct'], '%')}. Fees ${r['fees_usd']:,.2f} + spread and slippage "
                         f"${r['spread_slippage_usd']:,.2f} vs ${r['gross_usd']:,.2f} made before costs.")
            elif r.get("best_bucket"):
                b = r["best_bucket"]
                L.append(f"- **{r['model']}** refused all {r['refused']:,} signals (they'd have averaged "
                         f"{fmt(r['refused_avg_net_pct'], '%')} each). Its most reliable confidence band "
                         f"(predicted ~{b['predicted']:.0%}, n={b['n']}) actually won {b['actual']:.0%}; the original "
                         f"rules' win/loss sizes need about {fmt(next((x['breakeven_win_rate'] for x in rows if x['model'] == 'rules'), None), '%')}. "
                         f"{'Nothing it could pick cleared that bar, so refusing everything was correct.' if not r['any_bucket_above_rules_breakeven'] else 'Some band cleared it: worth a closer look.'}")
        L.append("")
    if a["windows"]:
        L.append("## Training period (walk-forward return, trades)\n")
        names = list(next(iter(a["windows"].values())).keys())
        L.append("| Trained on | " + " | ".join(names) + " |\n|---|" + "---:|" * len(names))
        for w, ms in a["windows"].items():
            L.append(f"| {w} | " + " | ".join(f"{ms[n]['total_return_pct']}% ({ms[n]['trades']})" for n in names) + " |")
        L.append("")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results", nargs="?", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                             "report", "ml_results.json"))
    ap.add_argument("--out")
    a = ap.parse_args()
    res = json.load(open(a.results, encoding="utf-8"))
    out = analyze(res)
    text = report(out)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)
        json.dump(out, open(os.path.splitext(a.out)[0] + ".json", "w", encoding="utf-8"), indent=1)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
