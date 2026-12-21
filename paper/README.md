# Paper forward test

Four strategies run side by side on live prices, each twice (at $1,000 and at $100), in
separate simulated portfolios that all start together. It's the only genuinely unseen test: the
whole price history has already been examined.

**Isolated from trading.** `forward_test.py` never creates an Alpaca trading client and
never places an order (a test fails if that code appears). It reads public prices with no
keys and keeps its own books in `state.json`.

| Portfolio | What it does |
|---|---|
| Original swing | The swing bot's rules, copied at setup and frozen |
| Original trend | The trend bot's rules, copied at setup and frozen |
| Cost-aware swing | Original swing, taking only entries the cost-aware model expects to clear fees, spread, slippage and an uncertainty margin |
| ML swing | Original swing, taking only entries the machine-learning model approves |

The two model portfolios use the versions **promoted** at setup (`backtest/promote.py`).
With none promoted they stay off. `--experimental-cost-aware VERSION` /
`--experimental-ml VERSION` pins a candidate on purpose, labeled experimental everywhere.

## Run

```
python paper/forward_test.py --setup      # once: freezes settings, starts the clock
python paper/forward_test.py              # runs; start-forward-test.bat does this at sign-in
python paper/forward_test.py --status
```

Settings never change after setup (the whole point). `--setup --reset` archives the old
test and starts a new one.

**The evaluation clock starts only when all four strategies are verified active**: setup
refuses unless both model portfolios have a version to run (promoted, or pinned as
experimental), and the clock starts on the first check where live prices and fresh hourly
candles arrive for every coin. `--allow-partial` sets up anyway but the clock never starts.

## What it records

`journal.jsonl` (local): every entry and exit with the market condition, the model's
prediction, the best and worst price while held, and the net result after costs; every
refused entry (once per coin per hour) with its own ID and features; and for each refusal,
what it would have done (its own shadow trade with the same exit rules, even when an
earlier refusal on the same coin is still being followed).

`data/forward/summary.json` (committed every 30 minutes, pushed by the live bots): the
summary the website's Learning page shows.

Judge it after 60 to 90 days, not before. A few weeks can easily be luck.

## Experimental XGBoost limit-order portfolio (`experiments.py`)

    python paper/experiments.py --add VERSION     pin an XGBoost version you choose
    python paper/experiments.py --status
    python paper/experiments.py --remove          archive it

Runs inside the forward test but with its own settings (`experiments.json`), books
(`experiment_state.json`) and clock; the baselines' settings and books are never read or
written (a test runs the baselines with and without it and checks they are identical).
Two portfolios per balance: XGBoost with simulated limit orders, and its market-order twin
with the same model and decisions. Limit orders: delay, time to live, trade-through, partial
fills, reproducible misses, maker fee plus adverse selection; stops are market orders.
Labeled experimental everywhere; nothing is promoted or deployed. The summary adds trades
per month and, after 30 days, the annualized return.

## Experimental learning pipeline (`learn.py`)

Separate from the frozen evaluation. It reads the journal (completed paper trades of the
Original swing portfolio, and refused entries whose shadow trade finished), adds historical
examples from before the forward test started (never overlapping), and trains new
candidate models. The forward test asks it every 6 hours whether a retrain is due; it
retrains only if **a week has passed and 30+ new observations** have arrived.

It never promotes, never retires, never changes the forward test's pinned models, and
doesn't import or write risk limits. Each version's performance is **measured
independently** on observations from after its training data ended.

States (on the website): collecting data, training, evaluating; plus, separately, which
version a person has approved. `python paper/learn.py --check` prints the state.
