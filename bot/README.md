# Trading bots (paper trading)

Runs nonstop on the PC with `live_bots.py`, trades only on the Alpaca **paper** account,
and writes each trade to `data/trades.json`, which feeds the site's trade log. It starts by
itself at Windows sign-in. Activity is logged to `bot/bot.log` on the PC.

The swing bot checks live prices every 20 seconds. The trend bot is checked hourly.
The GitHub workflow is a practice check only: it never places orders.

Two bots run side by side, $1,500 per trade each, so the site can show which works better.

## Swing bot (hourly dips and bounces): `swing_bot.py`

- **Buy** when a coin's live price is 1.5% or more below its 24-hour average. After a sale it waits 30 minutes before buying that coin again.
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

On the PC the keys are in `bot/keys.env` (never committed). The GitHub practice check uses
the `ALPACA_KEY` and `ALPACA_SECRET` repository secrets.

## Running and checking it

- **On the PC:** `start-live-bots.bat` starts it and adds it to Windows startup;
  `stop-live-bots.bat` stops it and removes it from startup. Its decisions are in `bot/bot.log`.
- **Practice check in the cloud:** Actions tab > Trading bots (practice check) > Run workflow.

## Tests

`cd bot && python -m unittest` (offline, fake prices, both bots).
