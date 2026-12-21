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
  The 8% stop is also checked on live prices every 20 seconds by `live_bots.py`.
- One position per coin. Checking every hour just means it acts soon after each day's close
  (midnight UTC, 7 PM New York time) instead of the next morning.

Settings are at the top of each bot file. Trade size can also be set in `keys.env`:

| Setting | What it does |
|---|---|
| `SWING_TRADE_DOLLARS` / `TREND_TRADE_DOLLARS` | Dollars per buy (default 1500 each) |
| `SWING_TRADE_PCT_OF_EQUITY` / `TREND_TRADE_PCT_OF_EQUITY` | Or a share of account equity instead |
| `MAX_TRADE_DOLLARS` | A cap for every buy |
| `MAX_TRADE_PCT_OF_EQUITY` | One buy at most this share of equity (default 20) |
| `MAX_COIN_EXPOSURE_PCT` | One coin, both bots together, at most this share (default 30) |
| `MAX_TOTAL_EXPOSURE_PCT` | All crypto held at most this share (default 60) |
| `MIN_TRADE_DOLLARS` | Smallest buy (default 10). Never applies to sells |

A buy never spends more than the cash available. The limits count everything the account
holds, including coins the trade log doesn't know about. If the balance or positions can't
be read, no buy is placed. The limits in force are written to `bot.log` at startup.

Sells have no dollar minimum, so a small position that loses value can always be sold.
Only Alpaca's own smallest order size and quantity step for the coin apply.

## When market data is missing

- **Stop-loss and take-profit never need the 24-hour average.** They are checked against
  the buy price on every check.
- **No fresh average, no buy** (and no bounce sale). An average is stale if it hasn't been
  refreshed for 75 minutes or its newest finished hourly candle is over 3 hours old.
- **No live price** (or one over 5 minutes old): stops use Alpaca's own price for the
  position instead. That price is only ever used for exits: a buy always needs a real
  live quote.
- A failed average refresh, trend run or website push is logged and skipped; the exit
  checks still run. Missing-data warnings are logged once, then hourly.
- Buy orders sent but not filled yet, ours or any open at Alpaca, count toward the
  exposure limits.

## Order safety: `broker.py`

- Every order gets a client order id saved to `pending_orders.json` (local, never committed)
  before it is sent, so a timeout or restart is resolved by looking it up, never by resending.
- One unresolved order per bot and coin at most.
- Orders unfilled after 60 seconds are cancelled; any part that filled is recorded.
- Sells never exceed what the account has available. A smaller fill closes only part of the
  trade: the rest stays open (`size` shrinks, `exits` lists each sale, `realizedPnl` shows
  the sold part). A fully closed trade has `size` = coins sold and `exit` = their average price.
- Before any buy the account is compared with the trade log. Untracked coins, missing coins,
  an unresolved order or an Alpaca outage all block new buys of that coin; a mismatch is
  logged once, then hourly.
- If a position can't be read, nothing is bought or sold that check.
- Fees are measured from coins and cash actually received; `feesEstimated: true` marks the
  trades where the 0.25% estimate had to be used.

## Keys

On the PC the keys are in `bot/keys.env` (never committed). The GitHub practice check uses
the `ALPACA_KEY` and `ALPACA_SECRET` repository secrets.

## Running and checking it

- **On the PC:** `start-live-bots.bat` starts it and adds it to Windows startup;
  `stop-live-bots.bat` stops it and removes it from startup. Its decisions are in `bot/bot.log`.
- **Practice check in the cloud:** Actions tab > Trading bots (practice check) > Run workflow.

## Tests

`cd bot && python -m unittest` (offline, fake prices and a fake account in `fake_alpaca.py`;
`test_safety.py` covers the order-safety fixes).
