"""Chronological walk-forward validation of the entry models.

For each test window (3 months), a model is trained only on candidates whose trade had
fully ENDED at least EMBARGO_HOURS before the window starts (purged, so no outcome that
overlaps the test window can leak into training). It then trades the window through the
real engine, on its own account, with the balance carried from window to window.

Tracked per model: trading results (same metrics as the backtest), prediction quality
(AUC, Brier score vs the always-guess-the-base-rate Brier, log loss), calibration (do
60% predictions win 60% of the time?), what the refused entries would have done, and
profit by market condition.
"""
import math

import numpy as np

import engine as E
from features import condition

MONTH = 30.44 * E.DAY
EMBARGO_HOURS = 24


def folds(t_from, t_to, train_months=12, test_months=3):
    out, start = [], t_from + train_months * MONTH
    while start + test_months * MONTH <= t_to + 1:
        out.append((start, start + test_months * MONTH))
        start += test_months * MONTH
    return out


def train_rows(rows, test_start, window_months=None):
    """Only candidates whose outcome was known before the window (minus the embargo).
    window_months: use only that much recent history (None = everything before)."""
    lo = test_start - window_months * MONTH if window_months else -1
    return [r for r in rows if r["exit_t"] < test_start - EMBARGO_HOURS * 3600 and r["t"] >= lo]


def prediction_metrics(ps, ys):
    if not ps:
        return {"n": 0}
    ps, ys = np.clip(np.array(ps, float), 1e-6, 1 - 1e-6), np.array(ys, int)
    base = ys.mean()
    out = {"n": int(len(ys)), "base_rate": round(float(base), 4),
           "brier": round(float(np.mean((ps - ys) ** 2)), 5),
           "brier_base_rate": round(float(np.mean((base - ys) ** 2)), 5),
           "log_loss": round(float(-np.mean(ys * np.log(ps) + (1 - ys) * np.log(1 - ps))), 5)}
    out["brier_skill"] = round(1 - out["brier"] / out["brier_base_rate"], 4) if out["brier_base_rate"] else None
    if 0 < ys.sum() < len(ys):
        from sklearn.metrics import roc_auc_score
        out["auc"] = round(float(roc_auc_score(ys, ps)), 4)
    else:
        out["auc"] = None
    return out


def calibration(ps, ys, bins=10):
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [y for p, y in zip(ps, ys) if lo <= p < hi or (b == bins - 1 and p == 1.0)]
        if sel:
            out.append({"from": lo, "to": hi, "n": len(sel), "predicted": round((lo + hi) / 2, 2),
                        "actual": round(sum(sel) / len(sel), 4)})
    return out


def walk_forward(model_cls, rows, series, ind, cfg, cost_model, costs, cash, t_from, t_to,
                 train_months=12, test_months=3, window_months=None):
    by_key = {(r["k"], r["i"]): r for r in rows}
    bal = cash
    curve, trades, rejected, ps, ys, fold_log = [], [], [], [], [], []
    for a, b in folds(t_from, t_to, train_months, test_months):
        train = train_rows(rows, a, window_months)
        test = [r for r in rows if a <= r["t"] < b]
        model = model_cls()
        usable_train = [r for r in train if r["complete"] or not model.needs_complete]
        if len(usable_train) < 50:
            fold_log.append({"test": [E.fmt_time(a), E.fmt_time(b)], "skipped": "under 50 training examples"})
            continue
        model.fit(usable_train, cost_model)
        usable_test = [r for r in test if r["complete"] or not model.needs_complete]
        preds = dict(zip([(r["k"], r["i"]) for r in usable_test], model.predict(usable_test)))
        for r in usable_test:
            ps.append(preds[(r["k"], r["i"])]["p"])
            ys.append(int(r["net"] > 0))

        def gate(k, i, fill, preds=preds):
            p = preds.get((k, i))
            if p is None:
                return False, {"reason": "no features (gap or too little history)"}
            return p["take"], p

        res = E.simulate(series, ind, swing=cfg, costs=costs, cash=bal, start=a, end=b, keep_curve=True,
                         gate=None if model_cls.name == "rules" else gate)
        curve.extend(res.curve)
        trades.extend(res.trades)
        for k, i, fill, info in res.rejected:
            r = by_key.get((k, i))
            rejected.append({"t": series[k].t[i], "coin": series[k].symbol, "edge": info.get("edge"),
                             "reason": info.get("reason", "expected edge under the minimum"),
                             "net": r["net"] if r else None, "gross": r["gross"] if r else None,
                             "condition": condition(r["features"]) if r else None})
        fold_log.append({"test": [E.fmt_time(a), E.fmt_time(b)], "train_examples": len(usable_train),
                         "return_pct": round((res.end_equity / bal - 1) * 100, 2), "trades": len(res.trades),
                         "refused": len(res.rejected)})
        bal = res.end_equity

    stitched = E.Result(cash, bal, trades, curve, {})
    peak, dd = cash, 0.0
    for _, v in curve:
        peak, dd = max(peak, v), max(dd, (peak - v) / max(peak, 1e-9))
    stitched.max_dd, stitched.span = dd, (curve[0][0], curve[-1][0]) if curve else None
    return {"model": model_cls.name, "window_months": window_months, "trading": E.metrics(stitched),
            "consistency": consistency(fold_log), "prediction": prediction_metrics(ps, ys),
            "calibration": calibration(ps, ys), "refused": refused_summary(rejected, trades, costs),
            "by_condition": by_condition(trades, rows), "by_exit": _by_exit(trades), "folds": fold_log,
            "curve": [(t, round(v, 2)) for t, v in curve[::24]]}


def refused_summary(rejected, trades, costs):
    """What refused entries would have done. A refusal is counted per hourly signal (a dip
    lasting 3 hours is 3 refusals); dollar savings are measured against the original bot
    on the same windows instead (see vs_rules in run_research.py)."""
    known = [r for r in rejected if r["net"] is not None]
    return {"count": len(rejected), "with_outcome": len(known),
            "would_have_lost": sum(r["net"] <= 0 for r in known),
            "would_have_won": sum(r["net"] > 0 for r in known),
            "avg_net_pct": round(float(np.mean([r["net"] for r in known])) * 100, 3) if known else None,
            "examples": known[-25:]}


def by_condition(trades, rows):
    lookup = {(r["coin"], r["t"]): r for r in rows}
    out = {}
    for t in trades:
        r = lookup.get((t.symbol, t.entry_t))
        c = condition(r["features"]) if r else "unknown"
        e = out.setdefault(c, {"trades": 0, "net_usd": 0.0, "wins": 0})
        e["trades"] += 1
        e["net_usd"] += t.pnl
        e["wins"] += t.pnl > 0
    for e in out.values():
        e["net_usd"] = round(e["net_usd"], 2)
        e["win_rate_pct"] = round(e.pop("wins") / e["trades"] * 100, 1)
    return dict(sorted(out.items()))


def _by_exit(trades):
    out = {}
    for t in trades:
        e = out.setdefault(t.exit_reason, {"trades": 0, "net_pct_sum": 0.0, "gross_pct_sum": 0.0, "wins": 0})
        e["trades"] += 1
        e["net_pct_sum"] += t.pnl / t.cost * 100
        e["gross_pct_sum"] += t.gross / t.cost * 100
        e["wins"] += t.pnl > 0
    return {k: {"trades": e["trades"], "avg_net_pct": round(e["net_pct_sum"] / e["trades"], 3),
                "avg_gross_pct": round(e["gross_pct_sum"] / e["trades"], 3),
                "win_rate_pct": round(e["wins"] / e["trades"] * 100, 1)} for k, e in sorted(out.items())}


def finite(x):
    return x is not None and not (isinstance(x, float) and (math.isinf(x) or math.isnan(x)))


def consistency(fold_log):
    """How evenly the result is spread over time: a total made in one lucky quarter is weaker
    evidence than the same total made a little at a time."""
    rs = [f["return_pct"] for f in fold_log if "return_pct" in f]
    traded = [f["return_pct"] for f in fold_log if f.get("trades")]
    return {"folds": len(rs), "folds_with_trades": len(traded),
            "positive_folds_pct": round(sum(r > 0 for r in traded) / len(traded) * 100, 1) if traded else None,
            "worst_fold_pct": min(rs) if rs else None, "best_fold_pct": max(rs) if rs else None,
            "best_fold_share_of_gain_pct": (round(max(rs) / sum(r for r in rs if r > 0) * 100, 1)
                                            if rs and any(r > 0 for r in rs) else None)}


def execution_comparison(model_cls, basis_rows, series, ind, cfg, cost_model, scenarios, cash, t_from, t_to,
                         train_months=12, test_months=3):
    """Isolate the effect of execution. In each fold the model is trained ONCE (on the basis
    labels) and its predictions, made only from information known at the signal hour, are
    frozen; every execution scenario then trades the same signals with the same yes/no
    decisions. Any difference between scenarios is therefore the execution alone.
    scenarios: [(label, Costs)]. Returns {label: result} with one continuous account each."""
    out = {label: {"bal": cash, "curve": [], "trades": [], "folds": [], "blocked": {}} for label, _ in scenarios}
    for a, b in folds(t_from, t_to, train_months, test_months):
        model = model_cls()
        train = [r for r in train_rows(basis_rows, a) if r["complete"] or not model.needs_complete]
        if len(train) < 50:
            continue
        model.fit(train, cost_model)
        test = [r for r in basis_rows if a <= r["t"] < b and (r["complete"] or not model.needs_complete)]
        preds = dict(zip([(r["k"], r["i"]) for r in test], model.predict(test)))

        def gate(k, i, fill, preds=preds):
            p = preds.get((k, i))
            return (False, {"reason": "no features"}) if p is None else (p["take"], p)

        for label, costs in scenarios:
            o = out[label]
            res = E.simulate(series, ind, swing=cfg, costs=costs, cash=o["bal"], start=a, end=b, keep_curve=True,
                             gate=None if model_cls.name == "rules" else gate)
            o["curve"].extend(res.curve)
            o["trades"].extend(res.trades)
            for key, v in res.blocked.items():
                o["blocked"][key] = o["blocked"].get(key, 0) + v
            o["folds"].append({"test": [E.fmt_time(a), E.fmt_time(b)], "trades": len(res.trades),
                               "return_pct": round((res.end_equity / o["bal"] - 1) * 100, 2)})
            o["bal"] = res.end_equity
    result = {}
    for label, o in out.items():
        st = E.Result(cash, o["bal"], o["trades"], o["curve"], o["blocked"])
        peak, dd = cash, 0.0
        for _, v in o["curve"]:
            peak, dd = max(peak, v), max(dd, (peak - v) / max(peak, 1e-9))
        st.max_dd, st.span = dd, (o["curve"][0][0], o["curve"][-1][0]) if o["curve"] else None
        result[label] = {"trading": E.metrics(st), "consistency": consistency(o["folds"]),
                         "by_exit": _by_exit(o["trades"]), "folds": o["folds"]}
    return result
