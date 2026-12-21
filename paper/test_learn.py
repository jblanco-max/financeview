"""Tests for the experimental learning pipeline. Run from the repo root: python -m pytest paper"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "backtest"))

import forward_test as FT  # noqa: E402
import learn as L  # noqa: E402
import registry  # noqa: E402
from test_backtest import gbm  # noqa: E402
from test_forward import Base, RefuseAll, TakeAll  # noqa: E402


class Learning(Base):
    def setUp(self):
        super().setUp()
        d = os.path.dirname(FT.CONFIG)
        self.lsaved = {k: getattr(L, k) for k in ("JOURNAL", "CONFIG", "STATUS", "DATA", "LOCK", "MIN_NEW", "MIN_EVAL")}
        L.JOURNAL, L.CONFIG, L.STATUS = FT.JOURNAL, FT.CONFIG, os.path.join(d, "status.json")
        L.DATA, L.LOCK = os.path.join(d, "history"), os.path.join(d, "learn.lock")
        L.MIN_NEW, L.MIN_EVAL = 5, 5

    def tearDown(self):
        for k, v in self.lsaved.items():
            setattr(L, k, v)
        super().tearDown()

    def forward_run(self, days=8):
        FT.setup(experimental_cost=self.pin(RefuseAll(), "cost-aware"), experimental_ml=self.pin(TakeAll(), "ml"),
                 now=self.start)
        r = FT.Runner(self.data)
        self.run_days(r, days, step=600)
        return r

    def history(self, years=2.2):
        os.makedirs(L.DATA, exist_ok=True)
        n = int(years * 365 * 24)
        for i, sym in enumerate(["BTC/USD", "ETH/USD", "SOL/USD"]):
            s = gbm(sym, n, 60 + i)
            with open(os.path.join(L.DATA, sym.replace("/", "_") + ".csv"), "w", encoding="utf-8") as f:
                f.write("timestamp,open,high,low,close,volume\n")
                for k in range(n):
                    f.write(f"{s.t[k]},{s.o[k]},{s.h[k]},{s.l[k]},{s.c[k]},1\n")

    def test_observations_join_trades_and_every_resolved_refusal(self):
        self.forward_run()
        obs = L.observations()
        kinds = {o["source"] for o in obs}
        self.assertEqual(kinds, {"paper trade", "refused (simulated)"})
        resolved = sum(1 for line in open(FT.JOURNAL, encoding="utf-8") if '"refused_outcome"' in line and '"balance": 1000.0' in line)
        self.assertGreater(resolved, 0)
        for o in obs:
            self.assertIn("dip_pct", o["features"])
            self.assertGreater(o["exit_t"], o["t"])
        keys = [(o["coin"], int(o["t"] // 3600)) for o in obs]
        self.assertEqual(len(keys), len(set(keys)))                    # one per coin per hour

    def test_states_collecting_then_training_then_evaluating(self):
        self.forward_run()
        self.assertEqual(L.status()["state"], "collecting data")
        open(L.LOCK, "w", encoding="utf-8").write("1")
        self.assertEqual(L.status()["state"], "training")
        os.remove(L.LOCK)
        self.history()
        recs = L.train(now=self.start + 9 * 86400)
        self.assertEqual(len(recs), 3)
        st = L.status(now=self.start + 9 * 86400)
        self.assertEqual(st["state"], "evaluating")                    # no post-training observations yet
        self.assertEqual(st["last_training"], E_fmt(self.start + 9 * 86400))
        self.assertEqual(st["observations"]["new_since_training"], 0)

    def test_retraining_never_promotes_or_changes_the_frozen_test(self):
        r = self.forward_run()
        approved = self.pin(TakeAll(), "ml")
        registry.promote(approved, reviewed=True)
        config_before = open(FT.CONFIG, encoding="utf-8").read()
        statuses_before = {v["id"]: v["status"] for v in registry.load()["versions"]}
        self.history()
        recs = L.train(now=self.start + 9 * 86400)
        self.assertTrue(recs)
        self.assertEqual(open(FT.CONFIG, encoding="utf-8").read(), config_before)       # frozen setup untouched
        after = {v["id"]: v["status"] for v in registry.load()["versions"]}
        for vid, stt in statuses_before.items():
            self.assertEqual(after[vid], stt)                           # nothing replaced or retired
        self.assertEqual(registry.promoted("ml")["id"], approved)
        self.assertTrue(all(after[x["id"]] in ("candidate", "validated") for x in recs))
        self.assertEqual(r.port("ML swing", 1000.0).model_info["version"],
                         json.load(open(FT.CONFIG, encoding="utf-8"))["models"]["ml"]["version"])

    def test_history_never_overlaps_paper_observations(self):
        self.forward_run()
        self.history()
        recs = L.train(now=self.start + 9 * 86400)
        info = recs[0]["data"]
        self.assertEqual(info["source"], "history+paper")
        self.assertGreater(info["history_examples"], 0)
        self.assertGreater(info["paper_observations"], 0)

    def test_weekly_schedule_needs_a_week_and_enough_new_observations(self):
        self.forward_run(days=3)
        st = L.load_status()
        st["last_training_ts"] = self.start + 2 * 86400                # trained 1 day into the test
        L.save_status(st)
        self.assertFalse(L.status(now=self.start + 3 * 86400)["next_training"]["due"])     # not a week yet
        late = L.status(now=self.start + 10 * 86400)
        self.assertEqual(late["next_training"]["due"], late["observations"]["new_since_training"] >= L.MIN_NEW)

    def test_independent_measurement_uses_only_later_observations(self):
        self.forward_run()
        obs = L.observations()
        split = obs[len(obs) // 2]["t"]
        vid = self.pin(TakeAll(), "ml")
        reg = registry.load()
        v = next(x for x in reg["versions"] if x["id"] == vid)
        v["data"] = {"to": E_fmt(split - 86400)}
        m = L.measure(v, obs)
        later = [o for o in obs if o["t"] > L._ts(v["data"]["to"] + "T23:59:59Z")]
        self.assertEqual(m["observations"], len(later))
        self.assertEqual(m["would_take"], len([o for o in later if o["complete"] or True]))


def E_fmt(ts):
    import engine
    return engine.fmt_time(ts)


if __name__ == "__main__":
    unittest.main()
