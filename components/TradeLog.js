import LineChart from './LineChart';
import Term from './Term';
import { botLabel, formatHeld, formatMoney, formatPct, formatUsd, formatWhen, tone } from '@/lib/format';

function Stat({ label, value, t, hint, term }) {
  return (
    <div className="stat" title={term ? undefined : hint}>
      <div className="stat-label">{term ? <Term id={term} align="start">{label}</Term> : label}</div>
      <div className={`stat-value ${t || ''}`}>{value}</div>
    </div>
  );
}

function BotChip({ bot, openedAt }) {
  const label = botLabel(bot, openedAt);
  if (!label) return null;
  return <span className={`bot-chip bot-${label.kind}`}>{label.text}</span>;
}

function Why({ reason, exitReason }) {
  if (!reason && !exitReason) return null;
  return (
    <details className="why">
      <summary>Why the bot did this</summary>
      {reason && <p><span className="muted">Bought: </span>{reason}</p>}
      {exitReason && <p><span className="muted">Sold: </span>{exitReason}</p>}
    </details>
  );
}

function OpenTrade({ t, now }) {
  const tt = tone(t.pnl);
  return (
    <article className={`trade-card trade-open edge-${tt}`}>
      <div className="trade-top">
        <div className="trade-name">
          <strong>{t.symbol}</strong>
          <BotChip bot={t.bot} openedAt={t.openedAt} />
        </div>
        <span className="pill pill-trade-open status-pill"><span className="dot-live" />Open now</span>
      </div>
      <div className={`trade-result ${tt}`}>
        {formatMoney(t.pnl)} <span className="small">{formatPct(t.pnlPct)}</span>
      </div>
      <div className="muted small">Result so far, at the live price. Changes until the bot sells.</div>
      {t.exits && t.exits.length > 0 && (
        <div className="muted small">
          Part already sold ({t.exits.length} sale{t.exits.length > 1 ? 's' : ''}): {formatMoney(t.realizedPart)} locked in, counted in the stats.
        </div>
      )}
      <dl className="trade-facts">
        <div><dt>Bought at</dt><dd>{formatUsd(t.entry)}</dd></div>
        <div><dt>Price now</dt><dd>{formatUsd(t.exitUsed)}</dd></div>
        <div><dt>Opened</dt><dd>{formatWhen(t.openedAt)}</dd></div>
        <div><dt>Held for</dt><dd>{formatHeld(now - Date.parse(t.openedAt))}</dd></div>
      </dl>
      <Why reason={t.reason} />
    </article>
  );
}

function ClosedTrade({ t }) {
  const won = Number.isFinite(t.pnl) && t.pnl > 0;
  const tt = tone(t.pnl);
  return (
    <article className={`trade-row edge-${tt}`}>
      <div className="trade-row-main">
        <div className="trade-name">
          <span className={`pill status-pill ${won ? 'pill-win' : 'pill-loss'}`}>{won ? 'Closed · Win' : 'Closed · Loss'}</span>
          <strong>{t.symbol}</strong>
          <BotChip bot={t.bot} openedAt={t.openedAt} />
        </div>
        <div className="trade-line">
          Bought {formatUsd(t.entry)} → Sold {formatUsd(t.exit)}
        </div>
        <div className="muted small">
          {formatWhen(t.openedAt)} → {formatWhen(t.closedAt)} ET · held {formatHeld(Date.parse(t.closedAt) - Date.parse(t.openedAt))}
        </div>
        <Why reason={t.reason} exitReason={t.exitReason} />
      </div>
      <div className={`trade-row-result ${tt}`}>
        <div className="trade-result">{formatMoney(t.pnl)}</div>
        <div className="small">{formatPct(t.pnlPct)}</div>
      </div>
    </article>
  );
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
  const now = Date.now();
  const open = log.rows.filter((t) => t.status === 'open');
  const closed = log.rows.filter((t) => t.status !== 'open');
  const openPnl = open.reduce((a, t) => a + (Number.isFinite(t.pnl) ? t.pnl : 0), 0);

  return (
    <div className="tradelog">
      {log.isSample && (
        <div className="notice">
          These are <strong>sample paper trades</strong> to show the layout. No real money. Your bots can replace them by writing to <code>data/trades.json</code>.
        </div>
      )}

      <div className="stats" data-reveal>
        <Stat term="netResult" label="Net result" value={formatMoney(s.netPnl)} t={tone(s.netPnl)} hint="Profit or loss on everything sold, after fees" />
        <Stat label="Gross profit" value={formatMoney(s.grossPnl)} t={tone(s.grossPnl)} hint="Profit on everything sold, before fees" />
        <Stat label="Fees paid" value={formatUsd(s.feesPaid)} t={s.feesPaid ? 'down' : ''} hint={`${formatUsd(s.realizedFees)} on sold trades, the rest on buys still open`} />
        <Stat label="In the market now" value={formatUsd(s.exposure)} hint={s.exposurePct === null ? 'Value of open positions' : `${s.exposurePct.toFixed(0)}% of the account, at live prices`} />
        <Stat term="returnPct" label="Return" value={formatPct(s.returnPct)} t={tone(s.returnPct)} hint={`On a starting balance of ${formatUsd(log.startingBalance)}`} />
        <Stat term="winRate" label="Win rate" value={s.winRate === null ? '—' : `${s.winRate.toFixed(0)}%`} hint={`${s.wins} wins, ${s.losses} losses`} />
        <Stat term="worstDrop" label="Worst drop" value={s.maxDrawdown ? `−${formatUsd(s.maxDrawdown)}` : '$0.00'} t={s.maxDrawdown ? 'down' : ''} hint={`Biggest fall from a high point: ${formatPct(-s.maxDrawdownPct)}`} />
        <Stat label="Average win" value={formatMoney(s.avgWin)} t="up" />
        <Stat label="Average loss" value={formatMoney(s.avgLoss)} t="down" />
        <Stat term="profitFactor" label="Profit factor" value={s.profitFactor === null ? '—' : s.profitFactor.toFixed(2)} hint="Money won divided by money lost. Above 1 means the wins outweigh the losses." />
        <Stat label="Trades" value={`${s.closedCount} closed · ${s.openCount} open`} />
      </div>

      <div className="trade-group" data-reveal>
        <div className="group-head">
          <h3>Open now <span className="count">{open.length}</span></h3>
          {open.length > 0 && (
            <span className={`small ${tone(openPnl)}`}>{formatMoney(openPnl)} so far; the unsold part is not counted in the stats yet</span>
          )}
        </div>
        {open.length ? (
          <div className="open-grid">
            {open.map((t) => <OpenTrade key={t.id} t={t} now={now} />)}
          </div>
        ) : (
          <p className="muted panel">Nothing open right now. The bots are watching for their next buy.</p>
        )}
      </div>

      <div className="trade-group" data-reveal>
        <div className="group-head">
          <h3>Closed trades <span className="count">{closed.length}</span></h3>
          <span className="muted small">Newest first · times in New York time</span>
        </div>
        {closed.length ? (
          <div className="panel closed-list">
            {closed.map((t) => <ClosedTrade key={t.id} t={t} />)}
          </div>
        ) : (
          <p className="muted panel">No closed trades yet.</p>
        )}
      </div>

      <div className="panel" data-reveal>
        <div className="group-head">
          <h3>Account balance over time</h3>
          <span className="muted small">Sold trades only · dashed line is the starting balance</span>
        </div>
        <LineChart points={log.curve} tone={tone(s.netPnl)} label="Balance" baseline={log.startingBalance} />
      </div>
    </div>
  );
}
