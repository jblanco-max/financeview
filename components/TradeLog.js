import LineChart from './LineChart';
import Term from './Term';
import { formatMoney, formatPct, formatUsd, tone } from '@/lib/format';

function Stat({ label, value, t, hint, term }) {
  return (
    <div className="stat" title={term ? undefined : hint}>
      <div className="stat-label">{term ? <Term id={term} align="start">{label}</Term> : label}</div>
      <div className={`stat-value ${t || ''}`}>{value}</div>
    </div>
  );
}

function when(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

export default function TradeLog({ log }) {
  const s = log.stats;
  if (log.rows.length === 0) {
    return (
      <div className="empty" data-reveal>
        <div className="empty-ring" aria-hidden="true" />
        <h3>No trades yet</h3>
        <p className="muted">
          When your bots start trading, each trade shows up here with its result and the reason it was taken. They add trades by writing to <code>data/trades.json</code>, and the stats and balance chart fill in on their own.
        </p>
      </div>
    );
  }
  return (
    <div className="tradelog">
      {log.isSample && (
        <div className="notice">
          These are <strong>sample paper trades</strong> to show the layout. No real money. Your bots can replace them by writing to <code>data/trades.json</code>.
        </div>
      )}

      <div className="stats" data-reveal>
        <Stat term="netResult" label="Net result" value={formatMoney(s.netPnl)} t={tone(s.netPnl)} hint="Profit or loss on closed trades, after fees" />
        <Stat term="returnPct" label="Return" value={formatPct(s.returnPct)} t={tone(s.returnPct)} hint={`On a starting balance of ${formatUsd(log.startingBalance)}`} />
        <Stat term="winRate" label="Win rate" value={s.winRate === null ? '—' : `${s.winRate.toFixed(0)}%`} hint={`${s.wins} wins, ${s.losses} losses`} />
        <Stat term="worstDrop" label="Worst drop" value={s.maxDrawdown ? `−${formatUsd(s.maxDrawdown)}` : '$0.00'} t={s.maxDrawdown ? 'down' : ''} hint={`Biggest fall from a high point: ${formatPct(-s.maxDrawdownPct)}`} />
        <Stat label="Average win" value={formatMoney(s.avgWin)} t="up" />
        <Stat label="Average loss" value={formatMoney(s.avgLoss)} t="down" />
        <Stat term="profitFactor" label="Profit factor" value={s.profitFactor === null ? '—' : s.profitFactor.toFixed(2)} hint="Money won divided by money lost. Above 1 means the wins outweigh the losses." />
        <Stat label="Trades" value={`${s.closedCount} closed · ${s.openCount} open`} />
      </div>

      <div className="panel" data-reveal>
        <div className="group-head">
          <h3>Account balance over time</h3>
          <span className="muted small">Dashed line is the starting balance</span>
        </div>
        <LineChart points={log.curve} tone={tone(s.netPnl)} label="Balance" baseline={log.startingBalance} />
      </div>

      <div className="panel table-wrap" data-reveal>
        <table className="trades">
          <thead>
            <tr>
              <th>Closed</th>
              <th>Market</th>
              <th>Side</th>
              <th className="num">Entry</th>
              <th className="num">Exit</th>
              <th className="num">Result</th>
              <th>Why it opened · why it closed</th>
            </tr>
          </thead>
          <tbody>
            {log.rows.map((t) => {
              const tt = tone(t.pnl);
              return (
                <tr key={t.id} className={t.status === 'open' ? 'row-open' : ''}>
                  <td data-label="Closed">{t.status === 'open' ? <span className="tag">Open</span> : when(t.closedAt)}</td>
                  <td data-label="Market">
                    <strong>{t.symbol}</strong>
                    {t.bot && <div className="muted small">{t.bot}</div>}
                  </td>
                  <td data-label="Side">
                    <span className={`side side-${t.side}`}>{t.side === 'short' ? 'Short' : 'Long'}</span>
                  </td>
                  <td data-label="Entry" className="num">{formatUsd(t.entry)}</td>
                  <td data-label="Exit" className="num">
                    {t.status === 'open' ? (t.exitUsed ? <span title="Live price">{formatUsd(t.exitUsed)}*</span> : '—') : formatUsd(t.exit)}
                  </td>
                  <td data-label="Result" className={`num ${tt}`}>
                    <div>{formatMoney(t.pnl)}</div>
                    <div className="small">{formatPct(t.pnlPct)}</div>
                  </td>
                  <td data-label="Why" className="why">
                    <div>{t.reason}</div>
                    {t.exitReason && <div className="muted small">{t.exitReason}</div>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {log.rows.some((t) => t.status === 'open') && (
          <p className="muted small table-note">* Open trades use the live price, so their result changes until they close. They are not counted in the stats above.</p>
        )}
      </div>
    </div>
  );
}
