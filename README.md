# Market Insights

A clean, readable dashboard for crypto and large US stocks, with your own insights feed and an honest trade log.

> **Not financial advice.** This site shows market data for information only. Prices can be delayed or wrong, and past results do not predict future ones.

## What's on the site

- **Market pulse**: short plain-English notes made automatically from price moves (biggest gainer, weakest, crypto vs stocks, assets near a high or low). They describe what happened, not what will happen.
- **Markets**: live prices for Bitcoin, Ethereum and Solana, the S&P 500 and Nasdaq, and Apple, Microsoft, Nvidia, Amazon, Alphabet, Meta and Tesla. Each card shows the daily and weekly change and a small chart. Tap a card for a bigger chart.
- **Insights**: your own notes, read from `data/insights.json`.
- **Trade log**: every trade with wins, losses, the worst drop and the reason each trade was taken, read from `data/trades.json`. It starts empty until your bots add trades.
- Works on phones and computers, and follows your device's dark or light mode.
- The page refreshes itself every minute.

## Where the prices come from

| Data | Source | Key needed? |
| --- | --- | --- |
| Crypto | CoinGecko public API | No. A free Demo key is optional. |
| Crypto backup | Coinbase Exchange public API | No |
| Stocks and indexes | Yahoo Finance chart data | No |
| Stocks backup | Finnhub | Free key, optional |

Prices are cached for 60 seconds, so the free sources and Vercel's free plan are not overloaded. Stock prices may be delayed up to 15 minutes. Yahoo Finance's chart data is free but unofficial, so if stock prices ever stop loading, add a free Finnhub key (see "Optional settings").

There is also a JSON version of the prices at `/api/markets`, which is handy for checking the sources work or for your bots.

## Put it online (GitHub + Vercel)

You need a free GitHub account and a free Vercel account.

### 1. Put the code on GitHub

Easiest way, no command line:

1. Unzip `market-insights-site.zip`.
2. Go to github.com, click **+** at the top right, then **New repository**.
3. Name it (for example `market-insights`), choose Private or Public, and click **Create repository**.
4. On the next page click **uploading an existing file**.
5. Drag in everything **inside** the unzipped `market-insights-site` folder (not the folder itself), including the `app`, `components`, `data`, `lib` and `tests` folders.
6. Click **Commit changes**.

Or with the command line, from inside the unzipped folder:

```bash
git init
git add .
git commit -m "First version of the market site"
git branch -M main
git remote add origin https://github.com/YOUR-NAME/market-insights.git
git push -u origin main
```

### 2. Deploy on Vercel

1. Go to vercel.com and sign in with GitHub.
2. Click **Add New…**, then **Project**.
3. Find your repository in the list and click **Import**.
4. Leave every setting as it is. Vercel sees that it's a Next.js site.
5. Click **Deploy**. After about a minute you get a link like `market-insights.vercel.app`.

From then on, every time you push a change to GitHub, Vercel updates the site by itself.

## Try it on your own computer first (optional)

You need Node.js 20.9 or newer from nodejs.org.

```bash
npm install
npm run dev      # live prices at http://localhost:3000
npm run demo     # made-up prices, for testing the layout offline
npm test         # checks the price and trade math
```

## Add an insight

Open `data/insights.json` (on GitHub you can click the file, then the pencil icon) and add an item like this to the `items` list:

```json
{
  "id": "btc-2026-12-20",
  "date": "2026-12-20",
  "title": "Bitcoin held its weekly low",
  "body": "Price bounced off last week's low twice. I'm watching for a close above the 20-day average before adding.",
  "tags": ["crypto"],
  "symbols": ["BTC"],
  "stance": "watch",
  "author": "Jon"
}
```

- `stance` can be `watch`, `bullish`, `bearish` or `neutral`.
- `tags` can include `crypto` and `stocks`; they power the filter tabs.
- The feed starts empty. Each note you add shows up after the next deploy.

Commit the change and the site updates in about a minute.

## Connect your trading bots later

The trade log reads `data/trades.json`. Each trade looks like this:

```json
{
  "id": "t14",
  "bot": "Trend bot",
  "symbol": "BTC",
  "side": "long",
  "size": 0.02,
  "entry": 95000,
  "exit": 97000,
  "fees": 3.8,
  "openedAt": "2026-12-20T14:00:00Z",
  "closedAt": "2026-12-21T09:00:00Z",
  "status": "closed",
  "reason": "Why the bot opened the trade, in plain words.",
  "exitReason": "Why it closed."
}
```

- `side` is `long` or `short`. `size` is the number of coins or shares.
- For an open trade, set `"status": "open"` and `"exit": null`. Its result uses the live price, as long as `symbol` matches a symbol on the site (BTC, ETH, SOL, AAPL, MSFT and so on).
- Set `"sample": false` at the top of the file once the trades are real, so the "sample" notice goes away.
- A bot running on your PC can update this file and push it to GitHub with `git commit` and `git push`, and Vercel will redeploy. If you want trades to show up instantly without a redeploy, the next step would be a small database (Vercel offers free ones), which can be added later.

Showing losses and the worst drop next to the wins is on purpose: it's what makes a trade log believable. Paper trade first and only move to real money once the log looks good over many weeks.

## Optional settings

Copy `.env.example` to `.env.local` on your computer, or add these in Vercel under **Project → Settings → Environment Variables**:

| Name | What it does |
| --- | --- |
| `COINGECKO_API_KEY` | Free CoinGecko Demo key, for steadier crypto prices. |
| `FINNHUB_API_KEY` | Free Finnhub key, used only if Yahoo Finance stops answering. Gives prices but no stock charts. |
| `DEMO_DATA` | Set to `1` to show made-up prices. Never set this on the live site. |

After adding a setting in Vercel, redeploy (Deployments → the three dots → Redeploy).

## Change which markets are shown

Edit `lib/symbols.js`. Crypto needs the coin's CoinGecko id (for example `cardano`) and a Coinbase pair (for example `ADA-USD`). Stocks need the Yahoo Finance symbol (for example `JPM`).

## Files

```
app/page.js            the main page
app/globals.css        all the styling (colors are at the top)
app/api/markets/       the JSON price endpoint
components/            cards, charts, insights feed, trade log
lib/markets.js         fetches prices
lib/parsers.js         reads each data source's reply
lib/pulse.js           writes the automatic market notes
lib/trades.js          trade results, win rate and worst drop
lib/symbols.js         the list of markets
data/insights.json     your insights
data/trades.json       your trades
```
