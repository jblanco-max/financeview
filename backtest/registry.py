"""Model versions: every trained model is kept with its data range, settings and validation.

Statuses
  candidate   trained; did not pass every promotion check
  validated   passed every check in walk-forward; still NOT used by anything
  promoted    chosen by a person (promote.py --reviewed) for the paper forward test
  retired     replaced by a newer promoted version
Nothing is ever promoted automatically. research registers candidates/validated only.
"""
import hashlib
import json
import os
import pickle
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.environ.get("MODELS_DIR") or os.path.join(HERE, "models")

CHECKS = {
    "min_oos_trades": 30,          # enough out-of-sample trades to mean something
    "beats_cash": True,            # positive net result out of sample
    "beats_rules": True,           # better than the original swing bot on the same windows
    "brier_skill_positive": True,  # probabilities better than always guessing the base rate
}


def _path(*p):
    return os.path.join(MODELS, *p)


def load():
    if os.path.exists(_path("registry.json")):
        with open(_path("registry.json"), encoding="utf-8") as f:
            return json.load(f)
    return {"versions": []}


def save(reg):
    os.makedirs(MODELS, exist_ok=True)
    tmp = _path("registry.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2)
    os.replace(tmp, _path("registry.json"))


def check(validation, rules_validation):
    """Which promotion checks a walk-forward result passes. Returns {check: bool}."""
    t, p = validation["trading"], validation["prediction"]
    rt = rules_validation["trading"]
    return {
        "min_oos_trades": t["trades"] >= CHECKS["min_oos_trades"],
        "beats_cash": t["net_pnl_usd"] > 0,
        "beats_rules": t["total_return_pct"] > rt["total_return_pct"],
        "brier_skill_positive": (p.get("brier_skill") or 0) > 0,
    }


def register(model, kind, validation, rules_validation, data_info, features):
    """Saves a trained model as a new version. Returns the version record."""
    checks = check(validation, rules_validation)
    blob = pickle.dumps(model)
    vid = f"{time.strftime('%Y%m%d-%H%M%S')}-{model.name}-{hashlib.sha256(blob).hexdigest()[:6]}{uuid.uuid4().hex[:4]}"
    os.makedirs(_path(vid), exist_ok=True)
    with open(_path(vid, "model.pkl"), "wb") as f:
        f.write(blob)
    rec = {"id": vid, "model": model.name, "kind": kind, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "status": "validated" if all(checks.values()) else "candidate", "checks": checks,
           "data": data_info, "features": features,
           "validation": {"trading": validation["trading"], "prediction": validation["prediction"]},
           "promoted_at": None, "promoted_note": None}
    with open(_path(vid, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=2)
    reg = load()
    reg["versions"].append(rec)
    save(reg)
    return rec


def get(vid):
    return next((v for v in load()["versions"] if v["id"] == vid), None)


def load_model(vid):
    """Our own pickled model files only (written by register())."""
    with open(_path(vid, "model.pkl"), "rb") as f:
        return pickle.load(f)


def promoted(kind):
    return next((v for v in load()["versions"] if v["kind"] == kind and v["status"] == "promoted"), None)


def promote(vid, reviewed=False, note=""):
    """Promotes a version for the paper forward test. Refuses unless every check passed AND
    a person confirms they reviewed it. Returns (ok, message)."""
    reg = load()
    v = next((x for x in reg["versions"] if x["id"] == vid), None)
    if v is None:
        return False, f"no version {vid}"
    failed = [k for k, ok in v["checks"].items() if not ok]
    if failed:
        return False, f"{vid} failed: {', '.join(failed)}. Not promoted."
    if not reviewed:
        return False, "Promotion needs --reviewed: confirm you've read its validation results."
    for x in reg["versions"]:
        if x["kind"] == v["kind"] and x["status"] == "promoted":
            x["status"] = "retired"
    v["status"], v["promoted_at"], v["promoted_note"] = "promoted", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), note
    save(reg)
    return True, f"{vid} promoted for {v['kind']} paper trading."
