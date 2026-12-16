// Pure functions that turn each data source's reply into one shape:
// { key, symbol, name, kind, price, changeDay, changeWeek, series, seriesLabel, source, ok }
// changeDay and changeWeek are percentages (2.5 means +2.5%).

const HOUR = 60 * 60 * 1000;

function pct(now, before) {
  if (!Number.isFinite(now) || !Number.isFinite(before) || before === 0) return null;
  return (now / before - 1) * 100;
}

function num(v) {
  const n = typeof v === 'string' ? Number(v) : v;
  return Number.isFinite(n) ? n : null;
}

// CoinGecko /coins/markets?sparkline=true&price_change_percentage=24h,7d
export function parseCoinGeckoMarkets(json, coins) {
  if (!Array.isArray(json)) throw new Error('Unexpected CoinGecko reply');
  return coins.map((coin) => {
    const row = json.find((r) => r && r.id === coin.id);
    if (!row || num(row.current_price) === null) {
      return { ...base(coin, 'crypto'), ok: false, error: 'No price returned' };
    }
    const prices = (row.sparkline_in_7d && row.sparkline_in_7d.price) || [];
    const end = Date.parse(row.last_updated) || Date.now();
    const step = prices.length > 1 ? (7 * 24 * HOUR) / (prices.length - 1) : HOUR;
    const series = prices
      .map((p, i) => ({ t: Math.round(end - (prices.length - 1 - i) * step), p: num(p) }))
      .filter((pt) => pt.p !== null);
    const price = num(row.current_price);
    if (series.length) series[series.length - 1] = { t: end, p: price };
    return {
      ...base(coin, 'crypto'),
      price,
      changeDay: num(row.price_change_percentage_24h_in_currency) ?? num(row.price_change_percentage_24h),
      changeWeek: num(row.price_change_percentage_7d_in_currency),
      series,
      seriesLabel: '7 days',
      dayLabel: '24h',
      weekLabel: '7d',
      source: 'CoinGecko',
      ok: true,
    };
  });
}

// Coinbase Exchange public API: /products/X/stats and /products/X/candles?granularity=3600
// Candles come newest first as [time, low, high, open, close, volume].
export function parseCoinbase(stats, candles, coin) {
  const last = num(stats && stats.last);
  const open = num(stats && stats.open);
  if (last === null) throw new Error('No Coinbase price');
  const rows = Array.isArray(candles) ? [...candles].sort((a, b) => a[0] - b[0]) : [];
  const week = rows.slice(-169);
  const series = week.map((r) => ({ t: r[0] * 1000, p: num(r[4]) })).filter((pt) => pt.p !== null);
  if (series.length) series.push({ t: Date.now(), p: last });
  const weekAgo = week.length ? num(week[0][4]) : null;
  return {
    ...base(coin, 'crypto'),
    price: last,
    changeDay: pct(last, open),
    changeWeek: week.length >= 160 ? pct(last, weekAgo) : null,
    series,
    seriesLabel: '7 days',
    dayLabel: '24h',
    weekLabel: '7d',
    source: 'Coinbase',
    ok: true,
  };
}

function exchangeDay(epochSeconds, gmtoffset) {
  const d = new Date((epochSeconds + (gmtoffset || 0)) * 1000);
  return d.toISOString().slice(0, 10);
}

// Yahoo Finance /v8/finance/chart/SYMBOL?range=1mo&interval=1d
export function parseYahooChart(json, item, kind) {
  const result = json && json.chart && json.chart.result && json.chart.result[0];
  if (!result) {
    const msg = json && json.chart && json.chart.error && json.chart.error.description;
    throw new Error(msg || 'Unexpected Yahoo reply');
  }
  const meta = result.meta || {};
  const price = num(meta.regularMarketPrice);
  if (price === null) throw new Error('No Yahoo price');
  const times = result.timestamp || [];
  const closes = (result.indicators && result.indicators.quote && result.indicators.quote[0] && result.indicators.quote[0].close) || [];
  const bars = [];
  for (let i = 0; i < times.length; i++) {
    const p = num(closes[i]);
    if (p !== null) bars.push({ t: times[i], p });
  }

  let changeDay = null;
  let changeWeek = null;
  const series = bars.map((b) => ({ t: b.t * 1000, p: b.p }));

  if (bars.length) {
    const lastBar = bars[bars.length - 1];
    const marketTime = num(meta.regularMarketTime) ?? lastBar.t;
    const lastIsToday = exchangeDay(lastBar.t, meta.gmtoffset) === exchangeDay(marketTime, meta.gmtoffset);
    const prevIdx = lastIsToday ? bars.length - 2 : bars.length - 1;
    if (prevIdx >= 0) changeDay = pct(price, bars[prevIdx].p);
    const weekIdx = prevIdx - 4;
    if (weekIdx >= 0) changeWeek = pct(price, bars[weekIdx].p);
    if (lastIsToday) series[series.length - 1] = { t: marketTime * 1000, p: price };
    else series.push({ t: marketTime * 1000, p: price });
  }
  if (changeDay === null && num(meta.previousClose) !== null) changeDay = pct(price, num(meta.previousClose));

  return {
    ...base(item, kind),
    price,
    changeDay,
    changeWeek,
    series,
    seriesLabel: '1 month',
    dayLabel: '1 day',
    weekLabel: '5 days',
    source: 'Yahoo Finance',
    marketTime: num(meta.regularMarketTime) ? meta.regularMarketTime * 1000 : null,
    ok: true,
  };
}

// Finnhub /quote (backup, needs a free key). Gives price and day change only.
export function parseFinnhubQuote(json, item, kind) {
  const price = num(json && json.c);
  if (!price) throw new Error('No Finnhub price');
  return {
    ...base(item, kind),
    price,
    changeDay: num(json.dp),
    changeWeek: null,
    series: [],
    seriesLabel: '',
    dayLabel: '1 day',
    weekLabel: '5 days',
    source: 'Finnhub',
    ok: true,
  };
}

export function base(item, kind) {
  return {
    key: item.key,
    symbol: item.symbol,
    name: item.name,
    kind,
    price: null,
    changeDay: null,
    changeWeek: null,
    series: [],
    seriesLabel: '',
    dayLabel: kind === 'crypto' ? '24h' : '1 day',
    weekLabel: kind === 'crypto' ? '7d' : '5 days',
    source: null,
  };
}
