"""Experimental learning pipeline: new candidate models from paper results. Paper only.

    python paper/learn.py --check      what the pipeline would do (and refresh status.json)
    python paper/learn.py --weekly     train new candidates if a week has passed AND enough
                                       new observations arrived (the forward test runs this)
    python paper/learn.py --train      train now regardless of the schedule

Separate from the frozen evaluation on purpose:
  - It only READS the forward test's journal. The evaluation portfolios keep the model
    versions pinned at setup; nothing here can change them.
  - New models are registered as candidates (or "validated" if they pass every check).
    It never promotes, never retires anything, and doesn't import or write risk limits.
  - Training data: historical examples up to the forward test's setup date, plus paper
    observations after it, so the two never overlap.

Observations: every completed paper trade of the Original swing portfolio (it takes every
signal), and every refused entry whose shadow trade has finished (simulated outcome), each
with the features recorded at that moment.

States, shown on the website:
  collecting data   waiting for enough new observations (or a week) before training
  training          a training run is in progress
  evaluating        the newest candidate is gathering observations from after its training
                    cutoff; its independently measured performance builds up as they arrive
Plus, separately, which version (if any) a person has approved (promoted).
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "backtest"))

import engine as E  # noqa: E402
import models as M  # noqa: E402
import registry  # noqa: E402
from features import FEATURES  # noqa: E402

JOURNAL = os.environ.get("FORWARD_JOURNAL") or os.path.join(HERE, "journal.jsonl")
CONFIG = os.environ.get("FORWARD_CONFIG") or os.path.join(HERE, "forward_config.json")
STATUS = os.environ.get("LEARN_STATUS") or os.path.join(REPO, "data", "learning", "status.json")
DATA = os.path.join(REPO, "backtest", "data")
WEEK = 7 * 86400
MIN_NEW = 30            # new observations needed before retraining
MIN_EVAL = 30           # post-training observations before a candidate's measurement counts
LOCK = os.path.join(HERE, "learn.lock")


def _ts(s):
    from datetime import datetime
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def observations(journal=None):
    """Paper observations with features and a known net result, oldest first."""
    journal = journal or JOURNAL                     # looked up now, not at import
    if not os.path.exists(journal):
        return []
    entries, refused, out = {}, {}, []
    with open(journal, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind, port = r.get("type"), r.get("portfolio")
            bal = r.get("balance")
            if port == "Original swing" and bal in (None, 1000.0):
                if kind == "entry" and r.get("features"):
                    entries[r["coin"]] = r
                elif kind == "exit" and r["coin"] in entries:
                    e = entries.pop(r["coin"])
                    out.append({"t": _ts(e["t"]), "exit_t": _ts(r["closed"]), "coin": r["coin"],
                                "features": e["features"], "net": r["net_pct"] / 100,
                                # same definition as history: exit mid / entry mid - 1
                                "gross": r["gross"] / r["cost"] * (1 + E.Costs().adverse) if r.get("cost") else None,
                                "source": "paper trade"})
            if kind == "refused" and r.get("features") and r.get("id") and bal in (None, 1000.0):
                refused[r["id"]] = r
            elif kind == "refused_outcome" and r.get("id") in refused:
                q = refused.pop(r["id"])
                out.append({"t": _ts(q["t"]), "exit_t": _ts(r["closed"]), "coin": q["coin"],
                            "features": q["features"], "net": r["net_pct"] / 100, "gross": None,
                            "source": "refused (simulated)"})
    seen, uniq = set(), []
    for o in sorted(out, key=lambda o: o["t"]):
        key = (o["coin"], int(o["t"] // 3600))           # one per coin per hour
        if key not in seen:
            seen.add(key)
            o["complete"] = all(o["features"].get(k) is not None for k in FEATURES)
            if o["gross"] is None:                       # refusals: back out the move from net and costs
                c = E.Costs()
                o["gross"] = (o["net"] + 1) / ((1 - c.fee) ** 2 * (1 - c.adverse) / (1 + c.adverse)) - 1
            uniq.append(o)
    return uniq


def load_status():
    if os.path.exists(STATUS):
        try:
            return json.load(open(STATUS, encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"last_training": None, "last_training_ts": None, "trained_versions": []}


def save_status(st):
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    tmp = STATUS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATUS)


def measure(version, obs):
    """Independently measured performance: the version's predictions on observations that
    happened after its training data ended. Nothing here was seen in training."""
    cutoff = _ts(version["data"]["to"] + "T23:59:59Z") if version.get("data", {}).get("to") else None
    after = [o for o in obs if cutoff and o["t"] > cutoff]
    out = {"observations": len(after), "enough": len(after) >= MIN_EVAL}
    if not after:
        return out
    try:
        model = registry.load_model(version["id"])
    except Exception as err:
        out["error"] = f"couldn't load ({err})"
        return out
    usable = [o for o in after if o["complete"] or not getattr(model, "needs_complete", False)]
    preds = model.predict(usable) if usable else []
    import validate as V
    ps, ys = [p["p"] for p in preds], [int(o["net"] > 0) for o in usable]
    taken = [o["net"] for o, p in zip(usable, preds) if p["take"]]
    skipped = [o["net"] for o, p in zip(usable, preds) if not p["take"]]
    out.update({"prediction": V.prediction_metrics(ps, ys), "calibration": V.calibration(ps, ys, bins=5),
                "would_take": len(taken), "would_skip": len(skipped),
                "taken_avg_net_pct": round(sum(taken) / len(taken) * 100, 3) if taken else None,
                "skipped_avg_net_pct": round(sum(skipped) / len(skipped) * 100, 3) if skipped else None,
                "all_avg_net_pct": round(sum(o["net"] for o in usable) / len(usable) * 100, 3) if usable else None})
    return out


def status(now=None, write=True):
    """Works out the pipeline state and writes data/learning/status.json for the website."""
    now = now or time.time()
    st = load_status()
    obs = observations()
    last = st.get("last_training_ts")
    new = [o for o in obs if not last or o["t"] > last]
    reg = registry.load()["versions"]
    mine = [v for v in reg if v.get("data", {}).get("source") == "history+paper"]
    newest = mine[-1] if mine else None
    if os.path.exists(LOCK):
        state = "training"
    elif newest and not measure(newest, obs).get("enough"):
        state = "evaluating"
    else:
        state = "collecting data"
    due_time = (last or 0) + WEEK
    st.update({
        "updated": E.fmt_time(now), "state": state,
        "observations": {"total": len(obs), "paper_trades": sum(o["source"] == "paper trade" for o in obs),
                         "refused_simulated": sum(o["source"] != "paper trade" for o in obs),
                         "new_since_training": len(new), "needed_to_train": MIN_NEW,
                         "first": E.fmt_time(obs[0]["t"]) if obs else None,
                         "last": E.fmt_time(obs[-1]["t"]) if obs else None},
        "next_training": {"not_before": E.fmt_time(max(due_time, now)) if last else "as soon as enough observations arrive",
                          "due": (now >= due_time) and len(new) >= MIN_NEW},
        "approved": {k: (lambda v: v and {"id": v["id"], "promoted_at": v.get("promoted_at")})(registry.promoted(k))
                     for k in ("cost-aware", "ml")},
        "versions": [{"id": v["id"], "kind": v["kind"], "model": v["model"], "status": v["status"],
                      "created": v["created"], "source": v.get("data", {}).get("source", "history"),
                      "trained_to": v.get("data", {}).get("to"), "checks": v["checks"],
                      "walk_forward": v.get("validation", {}).get("trading"),
                      "independent": measure(v, obs)} for v in reg],
        "history": history_info(),
    })
    if write:
        save_status(st)
    return st


def history_info():
    if not os.path.isdir(DATA):
        return None
    out = {}
    for sym in ("BTC/USD", "ETH/USD", "SOL/USD"):
        p = os.path.join(DATA, sym.replace("/", "_") + ".csv")
        if os.path.exists(p):
            s = E.load_csv(p, sym)
            out[sym] = {"candles": len(s.t), "first": E.fmt_time(s.t[0]), "last": E.fmt_time(s.t[-1])}
    return out or None


def train(now=None):
    """Trains new candidates on history (before the forward test) + paper observations.
    Registers them; never promotes. Returns the new version records."""
    now = now or time.time()
    if os.path.exists(LOCK) and now - os.path.getmtime(LOCK) < 6 * 3600:
        print("A training run is already in progress.")
        return []
    open(LOCK, "w", encoding="utf-8").write(str(os.getpid()))
    try:
        from features import candidates
        from run_backtest import COSTS, DEFAULT, load
        import validate as V
        obs = observations()
        cfg = json.load(open(CONFIG, encoding="utf-8")) if os.path.exists(CONFIG) else {}
        cut = _ts(cfg["set_up_at"]) if cfg.get("set_up_at") else now
        costs = COSTS[DEFAULT]
        cm = M.CostModel(costs)
        rows, series, ind = [], None, None
        if history_info():
            series = E.align(load(DATA))
            ind = [E.Indicators(s) for s in series]
            rows, _ = candidates(series, ind, E.Swing(), costs, start=series[0].t[0] + 200 * E.DAY, end=cut)
            rows = [r for r in rows if r["exit_t"] < cut]          # history never overlaps paper
        paper = [o for o in obs if o["t"] >= cut]
        train_rows = rows + paper
        if len(train_rows) < 200:
            print(f"Only {len(train_rows)} examples; not training. Download history with backtest/download_data.py.")
            return []
        data_info = {"from": E.fmt_time(train_rows[0]["t"]), "to": E.fmt_time(max(r["t"] for r in train_rows)),
                     "examples": len(train_rows), "history_examples": len(rows), "paper_observations": len(paper),
                     "costs": DEFAULT, "source": "history+paper", "candles": history_info()}
        recs = []
        if series is not None:
            t0, t_end = series[0].t[0] + 200 * E.DAY, cut
            rules_v = V.walk_forward(M.Rules, rows, series, ind, E.Swing(), cm, costs, 1000.0, t0, t_end)
        for cls in (M.CostAware, M.Logistic, M.LightGBM):
            model = cls().fit([r for r in train_rows if r["complete"] or not cls.needs_complete], cm)
            if series is not None:
                val = V.walk_forward(cls, rows, series, ind, E.Swing(), cm, costs, 1000.0, t0, t_end)
            else:
                val = {"trading": {"total_return_pct": 0.0, "trades": 0, "net_pnl_usd": 0.0}, "prediction": {}}
                rules_v = {"trading": {"total_return_pct": 0.0}}
            rec = registry.register(model, "cost-aware" if cls is M.CostAware else "ml", val, rules_v, data_info, FEATURES)
            recs.append(rec)
            print(f"  registered {rec['id']} ({rec['status']}); never promoted automatically")
        st = load_status()
        st["last_training"], st["last_training_ts"] = E.fmt_time(now), now
        st.setdefault("trained_versions", []).extend(r["id"] for r in recs)
        save_status(st)
        return recs
    finally:
        try:
            os.remove(LOCK)
        except FileNotFoundError:
            pass


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--weekly", action="store_true")
    g.add_argument("--train", action="store_true")
    a = ap.parse_args()
    st = status()
    if a.train or (a.weekly and st["next_training"]["due"]):
        train()
        st = status()
    o = st["observations"]
    print(f"State: {st['state']}. Observations: {o['total']} ({o['new_since_training']} new; "
          f"{o['needed_to_train']} needed). Last training: {st.get('last_training') or 'never'}.")


if __name__ == "__main__":
    main()
