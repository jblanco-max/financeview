import MarketBoard from '@/components/MarketBoard';
import InsightsFeed from '@/components/InsightsFeed';
import TradeLog from '@/components/TradeLog';
import { AutoRefresh, MarketStatus, UpdatedAt } from '@/components/LiveBits';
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

  return (
    <>
      <AutoRefresh seconds={REFRESH_SECONDS} />
      <header className="topbar">
        <div className="wrap topbar-inner">
          <div className="brand">
            <span className="logo" aria-hidden="true">◆</span>
            <span>Market Insights</span>
          </div>
          <nav className="nav" aria-label="Sections">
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

        <section className="pulse panel" aria-labelledby="pulse-title">
          <div className="group-head">
            <h2 id="pulse-title">Market pulse</h2>
            <span className="muted small">Made automatically from today&apos;s price moves. Not a prediction.</span>
          </div>
          {pulse.length ? (
            <ul className="pulse-list">
              {pulse.map((n, i) => (
                <li key={i} className={`pulse-${n.tone}`}>{n.text}</li>
              ))}
            </ul>
          ) : (
            <p className="muted">Waiting for prices.</p>
          )}
        </section>

        <section id="markets" className="section">
          <h2>Markets</h2>
          <p className="muted section-sub">Tap any card to see its chart.</p>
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
    </>
  );
}
