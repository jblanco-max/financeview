// Fetches live prices on the server. Results are cached for REFRESH_SECONDS so
// the free data sources (and Vercel's free plan) are not overloaded.
import { CRYPTO, INDEXES, STOCKS } from './symbols.js';
import {
  base,
  parseCoinGeckoMarkets,
  parseCoinbase,
  parseYahooChart,
  parseFinnhubQuote,
} from './parsers.js';
import { demoSnapshot } from './demo.js';

export const REFRESH_SECONDS = 60;
const TIMEOUT_MS = 8000;
const UA = 'Mozilla/5.0 (compatible; MarketInsightsDashboard/1.0)';

async function getJSON(url, headers = {}) {
  const res = await fetch(url, {
    headers: { 'User-Agent': UA, Accept: 'application/json', ...headers },
    next: { revalidate: REFRESH_SECONDS },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!res.ok) throw new Error(`${new URL(url).host} answered ${res.status}`);
  return res.json();
}

async function cryptoFromCoinGecko() {
  const ids = CRYPTO.map((c) => c.id).join(',');
  const key = process.env.COINGECKO_API_KEY;
  const host = key && process.env.COINGECKO_PRO === '1' ? 'https://pro-api.coingecko.com' : 'https://api.coingecko.com';
  const headers = key ? { [process.env.COINGECKO_PRO === '1' ? 'x-cg-pro-api-key' : 'x-cg-demo-api-key']: key } : {};
  const url = `${host}/api/v3/coins/markets?vs_currency=usd&ids=${ids}&sparkline=true&price_change_percentage=24h,7d`;
  return parseCoinGeckoMarkets(await getJSON(url, headers), CRYPTO);
}

async function cryptoFromCoinbase(coin) {
  const root = `https://api.exchange.coinbase.com/products/${coin.coinbase}`;
  const [stats, candles] = await Promise.all([
    getJSON(`${root}/stats`),
    getJSON(`${root}/candles?granularity=3600`).catch(() => []),
  ]);
  return parseCoinbase(stats, candles, coin);
}

async function getCrypto() {
  let rows = [];
  try {
    rows = await cryptoFromCoinGecko();
  } catch (err) {
    rows = CRYPTO.map((c) => ({ ...base(c, 'crypto'), ok: false, error: String(err.message || err) }));
  }
  // Fill any gaps from Coinbase.
  return Promise.all(
    rows.map(async (row, i) => {
      if (row.ok) return row;
      try {
        return await cryptoFromCoinbase(CRYPTO[i]);
      } catch (err) {
        return { ...row, error: `${row.error}; backup: ${err.message || err}` };
      }
    }),
  );
}

async function getStock(item, kind) {
  const path = `/v8/finance/chart/${encodeURIComponent(item.yahoo)}?range=1mo&interval=1d`;
  const errors = [];
  for (const host of ['https://query1.finance.yahoo.com', 'https://query2.finance.yahoo.com']) {
    try {
      return parseYahooChart(await getJSON(host + path), item, kind);
    } catch (err) {
      errors.push(String(err.message || err));
    }
  }
  const key = process.env.FINNHUB_API_KEY;
  if (key && item.finnhub) {
    try {
      const url = `https://finnhub.io/api/v1/quote?symbol=${encodeURIComponent(item.finnhub)}`;
      return parseFinnhubQuote(await getJSON(url, { 'X-Finnhub-Token': key }), item, kind);
    } catch (err) {
      errors.push(String(err.message || err));
    }
  }
  return { ...base(item, kind), ok: false, error: errors.join('; ') };
}

export async function getMarketSnapshot() {
  const generatedAt = new Date().toISOString();
  if (process.env.DEMO_DATA === '1') {
    return { ...demoSnapshot(), generatedAt, demo: true };
  }
  const [crypto, indexes, stocks] = await Promise.all([
    getCrypto(),
    Promise.all(INDEXES.map((s) => getStock(s, 'index'))),
    Promise.all(STOCKS.map((s) => getStock(s, 'stock'))),
  ]);
  return { crypto, indexes, stocks, generatedAt, demo: false };
}
