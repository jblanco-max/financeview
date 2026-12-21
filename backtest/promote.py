"""Promote a validated model version for the PAPER forward test. Never automatic.

    python backtest/promote.py --list
    python backtest/promote.py VERSION_ID --reviewed --note "why"

Refuses any version that failed a validation check (see registry.CHECKS).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import registry  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("version", nargs="?")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--reviewed", action="store_true", help="I have read this version's validation results")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    if a.list or not a.version:
        for v in registry.load()["versions"]:
            t = v["validation"]["trading"]
            failed = [k for k, ok in v["checks"].items() if not ok]
            print(f"{v['id']:45} {v['kind']:10} {v['status']:9} out-of-sample {t['total_return_pct']:+.2f}% "
                  f"over {t['trades']} trades; {'passes all checks' if not failed else 'fails: ' + ', '.join(failed)}")
        return
    ok, msg = registry.promote(a.version, reviewed=a.reviewed, note=a.note)
    print(msg)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
