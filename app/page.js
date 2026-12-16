import MarketBoard from '@/components/MarketBoard';
import InsightsFeed from '@/components/InsightsFeed';
import TradeLog from '@/components/TradeLog';
import { AutoRefresh, MarketStatus, UpdatedAt } from '@/components/LiveBits';
import RingStat from '@/components/RingStat';
import { getMarketSnapshot, REFRESH_SECONDS } from '@/lib/markets';
import { buildPulse } from '@/lib/pulse';
import { analyzeTrades } from '@/lib/trades';
import insights from '@/data/insights.json';
import trades from '@/data/trades.json';

// Rebuild the page with fresh prices at most once a minute.
export const revalidate = 60;

export default async function Home() {
  const snap = await getMarketSnapshot();
  const all = [...snap.crypto, ...snap.indexes, ...snap.stocks];
  const okCount = all.filter((a) => a.ok).length;
  const pulse = buildPulse(snap);
  const livePrices = Object.fromEntries(all.filter((a) => a.ok).map((a) => [a.symbol, a.price]));
  const log = analyzeTrades(trades, livePrices);

  // Scores for the rings at the top.
  const moved = all.filter((a) => a.ok && Number.isFinite(a.changeDay));
  const upCount = moved.filter((a) => a.changeDay > 0).length;
  const breadth = moved.length ? (upCount / moved.length) * 100 : null;
  const breadthTone = breadth === null ? 'flat' : breadth >= 67 ? 'up' : breadth >= 34 ? 'mid' : 'down';
  const volatility = moved.length ? moved.reduce((s, a) => s + Math.abs(a.changeDay), 0) / moved.length : null;
  const winRate = log.stats.winRate;
  const today = new Date(snap.generatedAt).toLocaleDateString('en-US', {
    weekday: 'long',
    month: 'long',
    day: 'numeric',
    timeZone: 'America/New_York',
  });

  return (
    <>
      <AutoRefresh seconds={REFRESH_SECONDS} />
      <header className="topbar">
        <div className="wrap topbar-inner">
          <a className="brand" href="#today">
            <svg className="logo" viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <path d="M12 3a9 9 0 0 1 9 9" />
            </svg>
            <span>Market Insights</span>
          </a>
          <nav className="nav" aria-label="Sections">
            <a href="#today">Today</a>
            <a href="#markets">Markets</a>
            <a href="#insights">Insights</a>
            <a href="#trades">Trade log</a>
          </nav>
          <div className="status">
            <MarketStatus />
            <span className="muted small">
              <UpdatedAt iso={snap.generatedAt} />
            </span>
          </div>
        </div>
      </header>

      <main className="wrap">
        {snap.demo && (
          <div className="notice notice-warn">
            Demo mode: these prices are made up for testing the layout. Remove <code>DEMO_DATA</code> to show live prices.
          </div>
        )}
        {!snap.demo && okCount < all.length && (
          <div className="notice">
            {okCount === 0
              ? 'Live prices could not be loaded just now. The page tries again every minute.'
              : `${all.length - okCount} of ${all.length} prices could not be loaded just now. The page tries again every minute.`}
          </div>
        )}

        <section id="today" className="today" aria-labelledby="today-title">
          <div className="today-head">
            <h1 id="today-title">{today}</h1>
            <p className="muted">How the markets you follow are doing right now.</p>
          </div>
          <div className="rings">
            <RingStat
              size="lg"
              tone={breadthTone}
              value={breadth === null ? null : breadth / 100}
              number={breadth}
              suffix="%"
              label="Breadth"
              caption={moved.length ? `${upCount} of ${moved.length} markets are up today` : 'Waiting for prices'}
            />
            <RingStat
              tone="strain"
              value={volatility === null ? null : volatility / 5}
              number={volatility}
              decimals={1}
              suffix="%"
              label="Volatility"
              caption="Average size of today’s moves, up or down"
              delay={180}
            />
            <RingStat
              tone="sleep"
              value={winRate === null ? null : winRate / 100}
              number={winRate}
              suffix="%"
              label="Win rate"
              caption={log.isSample ? 'Closed trades that made money (sample trades)' : 'Closed trades that made money'}
              delay={360}
            />
          </div>

          <div className="pulse" aria-labelledby="pulse-title">
            <div className="group-head">
              <h2 id="pulse-title">Market pulse</h2>
              <span className="muted small">Written from today&apos;s price moves. Not a prediction.</span>
            </div>
            {pulse.length ? (
              <ul className="pulse-list">
                {pulse.map((n, i) => (
                  <li key={i} className={`pulse-${n.tone}`}>{n.text}</li>
                ))}
              </ul>
            ) : (
              <p className="muted">Notes appear here once prices load.</p>
            )}
          </div>
        </section>

        <section id="markets" className="section">
          <h2>Markets</h2>
          <p className="muted section-sub">Tap a market to see its chart.</p>
          <MarketBoard crypto={snap.crypto} indexes={snap.indexes} stocks={snap.stocks} />
        </section>

        <section id="insights" className="section">
          <h2>Insights</h2>
          <p className="muted section-sub">Your own notes on the market. Edit <code>data/insights.json</code> to add more.</p>
          <InsightsFeed items={insights.items} />
        </section>

        <section id="trades" className="section">
          <h2>Trade log</h2>
          <p className="muted section-sub">Every trade, wins and losses, with the reason it was taken.</p>
          <TradeLog log={log} />
        </section>
      </main>

      <footer className="footer">
        <div className="wrap">
          <p>
            <strong>Not financial advice.</strong> Everything on this site is for information only. Prices can be delayed or
            wrong, and past results do not predict future ones.
          </p>
          <p className="muted small">
            Prices: CoinGecko and Coinbase for crypto, Yahoo Finance for stocks and indexes. Stock data may be delayed up to 15 minutes.
          </p>
        </div>
      </footer>

      <nav className="tabbar" aria-label="Sections">
        <a href="#today">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8" /><path d="M12 4a8 8 0 0 1 8 8" /></svg>
          Today
        </a>
        <a href="#markets">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17l5-6 4 3 7-8" /></svg>
          Markets
        </a>
        <a href="#insights">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5h14v10H9l-4 4z" /></svg>
          Insights
        </a>
        <a href="#trades">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h10" /></svg>
          Trades
        </a>
      </nav>
    </>
  );
}
