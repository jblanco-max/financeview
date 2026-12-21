"""Models that decide whether a swing entry is worth its costs.

Every model answers the same question for a candidate entry: what net return should we
expect after fees, spread, slippage and execution uncertainty? An entry is taken only if
that estimate clears MIN_EDGE. The threshold is fixed in advance, not tuned on results.

  rules        the original swing bot: takes every signal
  cost-aware   statistics, no machine learning: average past price move for similar setups
               (dip depth x volatility x trend), shrunk toward the overall average when
               there are few examples, minus explicit costs and an uncertainty margin
  logistic     logistic regression on all features -> chance of a net win
  lightgbm     gradient-boosted trees (LightGBM) -> chance of a net win
  xgboost      gradient-boosted trees (XGBoost) -> chance of a net win
For the three classifiers: expected net = p x average net win - (1 - p) x average net
loss (both from the training data, so they include modeled costs), minus the
execution-uncertainty margin.
"""
import math

import numpy as np

from features import FEATURES

MIN_EDGE = 0.001        # 0.1% of the trade, after every cost, or no trade


class CostModel:
    """Round-trip cost of one trade, as a share of the dollars put in.
    fees: Alpaca's fee on the buy and on the sale. spread and slippage: paid on each fill.
    uncertainty: fills drift further in fast markets, so a margin of `vol_factor` times the
    recent hourly volatility is added (execution uncertainty)."""

    def __init__(self, costs, vol_factor=0.25):
        self.costs, self.vol_factor = costs, vol_factor

    def fixed(self):
        c = self.costs
        entry = c.maker_fee if c.limit_entries else c.fee + c.adverse
        exit_ = c.fee + c.adverse          # conservative: a stop is always a market order
        return entry + exit_

    def uncertainty(self, f):
        v = f.get("vol24")
        return self.vol_factor * v if v is not None else self.vol_factor * 0.01

    def total(self, f):
        return self.fixed() + self.uncertainty(f)


def _matrix(rows):
    return np.array([[r["features"][k] for k in FEATURES] for r in rows], dtype=float)


class Rules:
    name = "rules"
    needs_complete = False

    def fit(self, rows, cost):
        self.base = float(np.mean([r["net"] > 0 for r in rows])) if rows else 0.5
        return self

    def predict(self, rows):
        return [{"p": self.base, "edge": float("inf"), "take": True} for _ in rows]


class CostAware:
    """Average past price move (gross, before costs) for similar setups, shrunk toward the
    overall average, minus costs, minus one standard error (be sure, not hopeful)."""
    name = "cost-aware"
    needs_complete = False
    K = 30          # shrinkage: a bin with 30 examples is weighted half its own, half overall
    Z = 1.0         # standard errors to subtract

    def _key(self, f):
        d = f.get("dip_pct")
        dip = None if d is None else sum(d > e for e in self.edges)
        vr = f.get("vol_ratio")
        vol = None if vr is None else (0 if vr < 0.8 else 1 if vr <= 1.2 else 2)
        up = f.get("uptrend")
        return (dip, vol, up)

    def fit(self, rows, cost):
        self.cost = cost
        dips = sorted(r["features"]["dip_pct"] for r in rows if r["features"].get("dip_pct") is not None)
        self.edges = [dips[int(len(dips) * q)] for q in (0.25, 0.5, 0.75)] if dips else [2, 3, 4]
        g = [r["gross"] for r in rows]
        self.g_mean = float(np.mean(g)) if g else 0.0
        self.g_sd = float(np.std(g)) if len(g) > 1 else 0.02
        self.win_base = float(np.mean([r["net"] > 0 for r in rows])) if rows else 0.5
        self.bins = {}
        for r in rows:
            b = self.bins.setdefault(self._key(r["features"]), [])
            b.append(r)
        self.stats = {}
        for key, rs in self.bins.items():
            n = len(rs)
            gs = [x["gross"] for x in rs]
            mean = (n * float(np.mean(gs)) + self.K * self.g_mean) / (n + self.K)
            sd = float(np.std(gs)) if n > 1 else self.g_sd
            p = (sum(x["net"] > 0 for x in rs) + self.K * self.win_base) / (n + self.K)
            self.stats[key] = (mean, sd / math.sqrt(n + self.K), p, n)
        return self

    def predict(self, rows):
        out = []
        for r in rows:
            f = r["features"]
            mean, se, p, n = self.stats.get(self._key(f), (self.g_mean, self.g_sd / math.sqrt(self.K), self.win_base, 0))
            edge = mean - self.cost.total(f) - self.Z * se
            out.append({"p": p, "edge": edge, "take": edge >= MIN_EDGE, "bin_n": n,
                        "expected_gross": mean, "costs": self.cost.total(f)})
        return out


class _Classifier:
    needs_complete = True

    def fit(self, rows, cost):
        self.cost = cost
        X, y = _matrix(rows), np.array([r["net"] > 0 for r in rows], dtype=int)
        nets = np.array([r["net"] for r in rows])
        self.win = float(nets[nets > 0].mean()) if (nets > 0).any() else 0.0
        self.loss = float(-nets[nets <= 0].mean()) if (nets <= 0).any() else 0.0
        self.base = float(y.mean()) if len(y) else 0.5
        self.constant = len(set(y.tolist())) < 2
        if not self.constant:
            self.model = self.make()
            self.model.fit(X, y)
        return self

    def predict(self, rows):
        if not rows:
            return []
        if self.constant:
            ps = [self.base] * len(rows)
        else:
            ps = self.model.predict_proba(_matrix(rows))[:, 1].tolist()
        out = []
        for r, p in zip(rows, ps):
            edge = p * self.win - (1 - p) * self.loss - self.cost.uncertainty(r["features"])
            out.append({"p": float(p), "edge": float(edge), "take": edge >= MIN_EDGE})
        return out


class Logistic(_Classifier):
    name = "logistic"

    def make(self):
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        return make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=2000))


class LightGBM(_Classifier):
    name = "lightgbm"

    def make(self):
        import lightgbm as lgb
        return lgb.LGBMClassifier(n_estimators=200, learning_rate=0.03, num_leaves=15, min_child_samples=50,
                                  subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
                                  random_state=7, n_jobs=1, verbose=-1)


class XGBoost(_Classifier):
    name = "xgboost"

    def make(self):
        import xgboost as xgb
        return xgb.XGBClassifier(n_estimators=200, learning_rate=0.03, max_depth=4, min_child_weight=20,
                                 subsample=0.8, colsample_bytree=0.8, reg_lambda=1.0, random_state=7,
                                 n_jobs=1, eval_metric="logloss", verbosity=0)


def available():
    """Model classes whose libraries are installed (rules and cost-aware always are)."""
    out = [Rules, CostAware]
    for cls, mod in ((Logistic, "sklearn"), (LightGBM, "lightgbm"), (XGBoost, "xgboost")):
        try:
            __import__(mod)
            out.append(cls)
        except ImportError:
            pass
    return out
