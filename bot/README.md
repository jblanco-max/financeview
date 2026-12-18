# Trend bot (paper trading)

Runs every hour on GitHub Actions (`.github/workflows/trend-bot.yml`), trades only on the
Alpaca **paper** account, and writes each trade to `data/trades.json`, which feeds the
site's trade log.

## The rules (checked on finished daily candles)

- **Buy** BTC, ETH or SOL when its daily close crosses above its 20-day average. $3,000 per buy.
- **Sell** when it closes below its 20-day average, or 8% or more below the buy price.
- One position per coin. Checking every hour just means it acts soon after each day's close
  (midnight UTC, 7 PM New York time) instead of the next morning.

Settings are at the top of `trend_bot.py`.

## Keys

In GitHub: Settings > Secrets and variables > Actions > New repository secret.
Add `ALPACA_KEY` and `ALPACA_SECRET` (your paper keys). Until both exist, the bot only does practice runs.

## Running and checking it

- **Run now:** Actions tab > Trend bot > Run workflow (tick "Practice run" for no orders).
- **See its decisions:** Actions tab > Trend bot > open a run > "Run the bot".
- **Pause it:** Actions tab > Trend bot > the ... menu > Disable workflow.

## Tests

`cd bot && python -m unittest` (offline, fake prices).
