// The markets shown on the dashboard. Add or remove entries here.
// Crypto ids come from CoinGecko; "coinbase" is the backup price source.

export const CRYPTO = [
  { key: 'BTC', id: 'bitcoin', symbol: 'BTC', name: 'Bitcoin', coinbase: 'BTC-USD' },
  { key: 'ETH', id: 'ethereum', symbol: 'ETH', name: 'Ethereum', coinbase: 'ETH-USD' },
  { key: 'SOL', id: 'solana', symbol: 'SOL', name: 'Solana', coinbase: 'SOL-USD' },
];

// Yahoo Finance symbols. "finnhub" is the backup quote symbol (optional free key).
export const INDEXES = [
  { key: 'SPX', yahoo: '^GSPC', symbol: 'S&P 500', name: 'S&P 500 index', finnhub: null },
  { key: 'NDX', yahoo: '^IXIC', symbol: 'Nasdaq', name: 'Nasdaq Composite index', finnhub: null },
];

export const STOCKS = [
  { key: 'AAPL', yahoo: 'AAPL', symbol: 'AAPL', name: 'Apple', finnhub: 'AAPL' },
  { key: 'MSFT', yahoo: 'MSFT', symbol: 'MSFT', name: 'Microsoft', finnhub: 'MSFT' },
  { key: 'NVDA', yahoo: 'NVDA', symbol: 'NVDA', name: 'Nvidia', finnhub: 'NVDA' },
  { key: 'AMZN', yahoo: 'AMZN', symbol: 'AMZN', name: 'Amazon', finnhub: 'AMZN' },
  { key: 'GOOGL', yahoo: 'GOOGL', symbol: 'GOOGL', name: 'Alphabet', finnhub: 'GOOGL' },
  { key: 'META', yahoo: 'META', symbol: 'META', name: 'Meta', finnhub: 'META' },
  { key: 'TSLA', yahoo: 'TSLA', symbol: 'TSLA', name: 'Tesla', finnhub: 'TSLA' },
];
