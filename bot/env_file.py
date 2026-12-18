"""Loads settings from keys.env (next to this file) so you don't have to set
environment variables by hand. Anything already set in the environment wins."""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "keys.env")


def load():
    if not os.path.exists(PATH):
        return
    with open(PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            if value:
                os.environ.setdefault(name.strip(), value)


def require(*names):
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise SystemExit(
            f"Missing {', '.join(missing)}. Open keys.env in this folder and fill "
            f"{'it' if len(missing) == 1 else 'them'} in (no spaces around the =)."
        )
