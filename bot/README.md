# Trading bots (paper trading)

Runs every hour on GitHub Actions (`.github/workflows/trend-bot.yml`), trades only on the
Alpaca **paper** account, and writes each trade to `data/trades.json`, which feeds the
site's trade log.

Two bots run side by side, $1,500 per trade each, so the site can show which works better.

## Swing bot (hourly dips and bounces): `swing_bot.py`

- **Buy** when a coin's hourly close is 1.5% or more below its 24-hour average.
- **Sell** at 2% above the buy price, or when it bounces back to its 24-hour average while
  at least 0.6% above the buy price (covers fees), or at 4% below the buy price (safety stop).
- Trades often, in falling and rising markets. Each round trip pays about 0.5% in fees.

## Trend bot (daily trends): `trend_bot.py`, checked on finished daily candles

- **Buy** BTC, ETH or SOL when its daily close crosses above its 20-day average.
- **Sell** when it closes below its 20-day average, or 8% or more below the buy price.
- One position per coin. Checking every hour just means it acts soon after each day's close
  (midnight UTC, 7 PM New York time) instead of the next morning.

Settings are at the top of each bot file.

## Keys

In GitHub: Settings > Secrets and variables > Actions > New repository secret.
Add `ALPACA_KEY` and `ALPACA_SECRET` (your paper keys). Until both exist, the bot only does practice runs.

## Running and checking it

- **Run now:** Actions tab > Trading bots > Run workflow (tick "Practice run" for no orders).
- **See its decisions:** Actions tab > Trading bots > open a run > "Run the bots".
- **Pause it:** Actions tab > Trading bots > the ... menu > Disable workflow.

## Tests

`cd bot && python -m unittest` (offline, fake prices, both bots).
