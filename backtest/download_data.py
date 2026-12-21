"""Downloads hourly BTC, ETH and SOL prices from Alpaca into backtest/data/.

    python backtest/download_data.py              (5 years, the default)
    python backtest/download_data.py --years 3

Crypto prices need no Alpaca keys. If bot/keys.env has keys, it also saves each coin's
smallest order size and quantity step (asset_rules.json), so the backtest uses Alpaca's
real limits. It only reads; it never places orders.
"""
import argparse
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=float, default=5)
    ap.add_argument("--out", default=os.path.join(HERE, "data"))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    from alpaca.data.historical import CryptoHistoricalDataClient
    from alpaca.data.requests import CryptoBarsRequest
    from alpaca.data.timeframe import TimeFrame

    client = CryptoHistoricalDataClient()
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=round(args.years * 365.25))
    for sym in SYMBOLS:
        rows, cursor = [], start
        while cursor < end:                       # a year at a time keeps each request small
            chunk_end = min(cursor + timedelta(days=365), end)
            bars = client.get_crypto_bars(CryptoBarsRequest(
                symbol_or_symbols=sym, timeframe=TimeFrame.Hour, start=cursor, end=chunk_end))
            for b in bars.data.get(sym, []):
                rows.append((b.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"), b.open, b.high, b.low, b.close, b.volume))
            print(f"  {sym}: {cursor:%Y-%m-%d} to {chunk_end:%Y-%m-%d}, {len(rows):,} bars so far", flush=True)
            cursor = chunk_end
        rows = sorted(set(rows))
        path = os.path.join(args.out, sym.replace("/", "_") + ".csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
            w.writerows(rows)
        first = rows[0][0] if rows else "none"
        print(f"{sym}: {len(rows):,} hourly bars from {first} saved to {path}")
        if rows and rows[0][0] > (start + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ"):
            print(f"  note: Alpaca's {sym} history starts later than requested")

    report_gaps(args.out)
    save_asset_rules(args.out)


def report_gaps(out):
    """Says plainly where data is missing, so nobody mistakes a gap for a quiet market."""
    sys.path.insert(0, HERE)
    import engine as E
    raw = [E.load_csv(os.path.join(out, s.replace("/", "_") + ".csv"), s) for s in SYMBOLS]
    q = E.data_quality(E.align(raw))
    print("\nData coverage:")
    for sym in SYMBOLS:
        d = q[sym]
        print(f"  {sym}: {d['coverage_pct']}% of hours from {d['first']} to {d['last']}, "
              f"{len(d['gaps'])} gaps of 6h+")
        for g in d["gaps"]:
            if g["hours"] >= 72:
                print(f"    missing {g['from']} to {g['to']} ({g['hours']:,} hours)")
    print(f"  hours with all three coins: {q['all_coins_hours']:,} of {q['timeline_hours']:,}")


def save_asset_rules(out):
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bot"))
    try:
        import env_file
        env_file.load()
        key, secret = os.environ.get("ALPACA_KEY"), os.environ.get("ALPACA_SECRET")
        if not key or not secret:
            print("No Alpaca keys found; the backtest will run without Alpaca's per-coin order rules.")
            return
        from alpaca.trading.client import TradingClient
        trading = TradingClient(key, secret, paper=True)
        rules = {}
        for sym in SYMBOLS:
            a = trading.get_asset(sym)
            rules[sym] = {"min_order_size": float(a.min_order_size or 0) or None,
                          "min_trade_increment": float(a.min_trade_increment or 0) or None}
        with open(os.path.join(out, "asset_rules.json"), "w", encoding="utf-8") as f:
            json.dump(rules, f, indent=2)
        print(f"Alpaca order rules saved: {rules}")
    except Exception as err:
        print(f"Could not read Alpaca's per-coin order rules ({err}); continuing without them.")


if __name__ == "__main__":
    main()
