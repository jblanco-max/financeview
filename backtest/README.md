# Backtest

Tests the swing and trend bots on past hourly prices for BTC, ETH and SOL. It is separate
from the live bots: nothing here imports `bot/` or places orders, and `live_bots.py` never
restarts for changes in this folder.

## Run it

On the PC, double-click `run-backtest.bat` in the TradingBot folder. Or by hand:

```
python backtest/download_data.py      # 5 years of hourly prices into backtest/data/
python backtest/run_backtest.py       # writes backtest/report/report.md and results.json
python backtest/run_backtest.py --quick   # small grid, for a first look
```

Options: `--balances 100 1000`, `--train-months 12`, `--test-months 3`, `--refreeze`,
`--evaluate-frozen`. Cost scenarios are at the top of `run_backtest.py`.

## What it does

A full run (`report.md`, `results.json`), at $100 and $1,000:

1. **Data quality.** Coverage and every gap of 6+ hours per coin. Coins share one full
   hourly timeline; a missing hour stays missing. A coin sits out its gaps while the others
   keep trading, and averages restart after a gap instead of running across it.
2. **Reproduction of round 3.** `legacy_round3.py` is a frozen copy of the round-3 engine,
   run as ChatGPT ran it, next to the corrected engine on the same period.
3. **Why the swing bot loses.** Every trade's result split exactly into the price move
   (gross), fees, and spread plus slippage; by exit type (stop, trailing stop, take profit,
   bounce) and by coin.
4. **Each coin alone** against buy-and-hold and cash, for the whole period and each year.
5. **Four cost scenarios**: zero (reference), limit orders (0.15% fee), market orders
   (0.25%, the default), and a thin or fast market (wider spread, more slippage).
6. **Research variants**, one idea at a time: entry filters (deeper dip, wait for the
   turn-up), market regimes (above the 200-day average, 50-day over 200-day, calm), trend
   confirmation (2 or 3 closes above), profit targets, trailing exits, fewer trades (one per
   coin per day or per 3 days). In-sample: ideas, not evidence.
7. **Walk-forward over the whole history.** Settings are chosen on 12 months and traded on
   the next 3, then the window slides. The choice isn't raw profit: return minus half the
   drawdown, averaged with neighboring settings (so a lone lucky spike loses to a broad area
   that works), and **cash** whenever nothing scores above zero.
8. **Freezing.** The final choice goes into `frozen.json` with the date of the last candle.
   It is never overwritten unless `--refreeze` is given.

## Unseen data

The whole existing history has now been looked at (the last 12 months in December 2026),
so nothing in it counts as unseen. The only genuinely unseen data is what arrives after
`frozen.json`'s date. A few months from now:

```
python backtest/download_data.py
python backtest/run_backtest.py --evaluate-frozen
```

scores the frozen settings, the current settings and buy-and-hold on that new data only
(it refuses with under 30 days). Don't change the settings in between, or the test is spent.

## How trades are simulated

- Same rules as the live bots (`test_backtest.py` checks the default settings decide
  exactly like `bot/swing_bot.py` and `bot/trend_bot.py`).
- Only data that existed at the time is used.
- Within an hour, a level counts as reached when the bar's low or high touches it. If a
  stop and a target are both touched, the stop is assumed first.
- Every fill pays half the spread plus slippage, then Alpaca's 0.25% fee (from the coins on
  buys, from the cash on sells).
- Sizing uses the live limits: 20% of equity per trade, 30% per coin, 60% in all crypto,
  the cash available, a $10 minimum buy. Quantities follow Alpaca's per-coin rules when
  `asset_rules.json` was saved by the downloader.

## Hourly backtest vs the live bot

The live swing bot checks prices every 20 seconds; the backtest only has hourly candles.

| | Live bot | Backtest | Effect |
|---|---|---|---|
| Price checks | every 20 s | the hour's high and low | a level counts as reached if touched in the hour |
| Fill price | market price at the check, a little past the level | exactly the level (or the open if it jumped past), plus fixed spread and slippage | live sells a few cents better, buys a few cents worse |
| Order of moves in an hour | what really happened | the worse case: stop before target; on the buy's hour only the stop is checked | backtest a little pessimistic |
| 24-hour average | refreshed every 10 min, from finished hourly closes, so it changes once an hour | the same, from finished closes | the same |
| Cooldown after a sale | 30 minutes | no re-buy in the sale's own hour (`cooldown_bars=1`, the default; 0 behaves the same) | see below |
| Missing or stale data | stops and targets keep working; buys pause | data is always there | live trades a little less |
| Order problems | timeouts, partial fills, refusals, account mismatches block buys | not modeled | live trades a little less |

**Cooldown.** With a sale at a random time in hour *i*, the live bot's 30 minutes block on
average about 1/8 of hour *i+1* and leave about 1/8 of hour *i* open. Blocking hour *i* only
(the default) trades those two slices against each other. `cooldown_bars=2` also blocks
all of hour *i+1*, a stricter test; the research variants also try 24 and 72.

**Measured** (`python backtest/granularity.py`): one random 60-day price path at 20-second
steps, replayed through the live rules tick by tick and through the backtest as hourly
candles, same costs, five seeds:

| Seed | Live trades | Backtest trades | Live net | Backtest net | Live win rate | Backtest win rate |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 52 | 53 | −$229 | −$237 | 81% | 59% |
| 2 | 62 | 63 | −$645 | −$654 | 65% | 56% |
| 3 | 63 | 62 | −$323 | −$352 | 78% | 52% |
| 4 | 60 | 59 | −$578 | −$540 | 70% | 56% |
| 5 | 72 | 66 | −$551 | −$533 | 71% | 53% |

Trade counts and net profit stay within about 10% (the test allows 15%). **Win rate does not
carry over:** many bounce sales end within cents of break-even, so a fill a hair above or
below the level flips them between win and loss. Judge the backtest by net profit,
expectancy and drawdown, not win rate. (The paths are random, so the losses say nothing
about the strategy: they're mostly costs.)

A related check in the tests: with these costs (about 0.7% for a round trip), a sale at
exactly the 0.6% minimum bounce is a small loss.

## Metrics

Return, CAGR, max drawdown, trades, win rate, expectancy ($ and % per trade), profit factor,
worst losing streak, fees, spread and slippage, fee drag (fees ÷ profit before fees), and
giveback (how much of the best open profit was gone by the sale). Buys skipped by a limit
are counted by reason.

## Limits

Hourly bars can't show the exact order of moves inside an hour, so the worse case is
assumed. Spread and slippage are fixed estimates, not measured. When a coin's data
resumes after a gap, an open position is valued at the last price before the gap and
sold at the first open after it if a stop was crossed; real prices moved in between.
Past results don't predict future ones.

## Machine-learning research

`python backtest/run_research.py` (or `run-research.bat`) asks whether any model can pick
which swing entries are worth their costs.

- **Examples:** every swing signal in the history, with features known at that moment
  (`features.py`: dip depth, recent returns, volatility, distance from the 20/50/200-day
  averages, trend, 30-day drawdown, hour, weekday, coin) and its outcome under the exact
  engine rules (net after costs, best and worst move while held, hours, exit type).
  Gap-aware: a feature whose window has missing hours is None, and a trade running into
  a gap has no outcome.
- **Models** (`models.py`): the original rules; cost-aware statistics (average past move
  for similar setups, shrunk toward the overall average, minus explicit costs: fees,
  spread, slippage, and an uncertainty margin that widens with volatility); logistic
  regression; LightGBM; XGBoost. An entry needs an expected 0.1% after all costs, a
  threshold fixed in advance.
- **Validation** (`validate.py`): walk-forward; each 3-month window trains only on
  examples whose trade ended at least 24 hours before it (purged); each model trades its
  own account through the engine. Reports AUC, Brier skill, calibration, what refused
  entries would have done, fees saved and net difference vs the rules, profit by market
  condition, and the original trend bot, cash and buy-and-hold for reference.
- **Versions** (`registry.py`, `models/`): every trained model is kept with its data range,
  features and validation. Statuses: candidate, validated (passed every check), promoted,
  retired. **Nothing is promoted automatically**: `python backtest/promote.py VERSION
  --reviewed` refuses any version that failed a check (30+ out-of-sample trades, beats
  cash, beats the rules, Brier skill above zero).

Outputs: `report/ml_report.md`, `report/ml_results.json`, and `data/learning/research.json`
for the website.

Tests check that features never look ahead, labels match the engine trade for trade,
training never overlaps the test window, models find no skill in random prices (a skill
there would mean leakage), and that LightGBM does find a planted, real pattern.

## Why a model made or lost money (`analyze_results.py`)

`python backtest/analyze_results.py report/ml_results.json --out report/analysis.md`
explains any research run from its saved results: win rate vs the break-even win rate the
model's own win and loss sizes require, profit before costs vs costs per trade, how much
of the best open profit the exits gave back, and for models that refused everything,
whether any of their confidence bands won often enough to pay.

## Exits and execution (`run_exits.py`)

Fixed, pre-chosen exit rules (targets of 2/3/5%, no bounce sale, a 1.5% bounce, stops of
3/4/6%, a 2% trailing stop instead of a target, time stops of 24 and 72 hours) x three
execution methods (market orders; limit orders; high costs), each model retrained and
tested walk-forward. Safety rules unchanged.

**Limit orders** (`Costs(limit_entries=True, limit_targets=True)`): dip buys and
profit-taking sales rest as limit orders, paying Alpaca's 0.15% maker fee and no spread or
slippage, but fill only when the price trades 5 bp *through* the level, so some trades
are missed and the ones that fill are, more often, falling ones. Stops stay market
orders. **Time stop** (`Swing(max_hours=N)`): sell at the open after N hours. Both are
mirrored exactly in the trade labels (tested).

## Execution realism and stress tests (`run_execution.py`)

Order settings in `Costs` (defaults reproduce the simple model exactly):
`delay_bars` (orders go in hours after the signal), `order_ttl_bars` (a limit buy expires
if unfilled), `full_fill_bps` (partial fills: the price must trade this far past the
trade-through point to fill the whole order, a stand-in for queue position),
`min_fill_fraction`, `miss_prob` (qualifying fills missed anyway, decided reproducibly per
coin and hour), `extra_adverse_bps` (adverse selection on limit buys). A partial target
sale sells the remainder at market at the bar close. The trade labels in `features.py`
follow the same rules exactly (tests check every setting).

`run_execution.py` isolates execution: in each walk-forward window the model is trained once
and its decisions frozen, then traded under seven scenarios (market today, 1-hour delay,
wide spread, 0.40% taker fee, optimistic limit, realistic limit, limit stress). Reports
return, annualized return, trades per month, gross and net per trade and the share of
3-month windows that made money. The number of combinations is printed at the top: the
best of many is not an estimate.

## Tests

`python -m pytest backtest` (offline, synthetic prices).
