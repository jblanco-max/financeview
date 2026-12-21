import LineChart from './LineChart';
import { formatMoney, formatPct, formatUsd, formatWhen, tone } from '@/lib/format';
import { MIN_TRADES, modelLabel } from '@/lib/learning';

const pct = (x, d = 2) => (x === null || x === undefined ? '—' : formatPct(x, d));
const usd = (x) => (x === null || x === undefined ? '—'
  : `${x < 0 ? '−' : ''}$${Math.abs(x).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const drop = (x) => (x === null || x === undefined ? '—' : x === 0 ? '0%' : `−${x}%`);
const n2 = (x, d = 3) => (x === null || x === undefined ? '—' : Number(x).toFixed(d));

function Stat({ label, value, t, hint }) {
  return (
    <div className="stat" title={hint}>
      <div className="stat-label">{label}</div>
      <div className={`stat-value ${t || ''}`}>{value}</div>
    </div>
  );
}

function Empty({ title, note }) {
  return (
    <div className="empty">
      <div className="empty-ring empty-ring-blue" aria-hidden="true" />
      <h3>{title}</h3>
      <p className="muted">{note}</p>
    </div>
  );
}

const STATE_HELP = {
  'collecting data': 'Waiting for enough new paper observations (and a week) before training new candidates.',
  training: 'A training run is in progress.',
  evaluating: 'The newest candidate is being measured on observations from after its training. It isn’t used until a person approves it.',
};

export function TrainingStatus({ st, r }) {
  const candles = st.ready && st.history ? st.history : r.ready ? r.candles : null;
  return (
    <div className="learning-block">
      <div className="state-row">
        {['collecting data', 'training', 'evaluating'].map((k) => (
          <span key={k} className={`state-chip ${st.ready && st.state === k ? 'state-on' : ''}`}>{k[0].toUpperCase() + k.slice(1)}</span>
        ))}
        <span className={`state-chip ${st.ready && st.approved.length ? 'state-approved' : ''}`}>
          Approved: {st.ready && st.approved.length ? st.approved.map((a) => `${a.kind} ${a.id}`).join(', ') : 'none'}
        </span>
      </div>
      <p className="muted small">{st.ready ? STATE_HELP[st.state] : (st.note || 'The learning pipeline hasn’t run yet.')}</p>
      <div className="stats">
        <Stat label="Last training" value={st.ready && st.lastTraining ? st.lastTraining : r.ready && r.finishedAt ? r.finishedAt.slice(0, 10) : 'never'}
          hint={r.ready ? `Historical research ran ${r.startedAt || r.generated} to ${r.finishedAt || ''}` : 'No training has happened yet'} />
        <Stat label="Next training" value={st.ready && st.nextTraining ? (st.nextTraining.due ? 'due now' : String(st.nextTraining.not_before).slice(0, 10)) : '—'} />
        <Stat label="Paper observations" value={st.ready ? (st.observations.total ?? 0).toLocaleString() : '0'}
          hint={st.ready ? `${st.observations.paper_trades ?? 0} paper trades, ${st.observations.refused_simulated ?? 0} refused entries with simulated outcomes` : ''} />
        <Stat label="New since training" value={st.ready ? `${st.observations.new_since_training ?? 0} / ${st.observations.needed_to_train ?? 30}` : '—'} hint="New observations needed before the next retraining" />
      </div>
      {candles ? (
        <div className="panel table-panel">
          <table className="ltable">
            <thead><tr><th>Coin</th><th>Hourly candles trained on</th><th>From</th><th>To</th></tr></thead>
            <tbody>
              {Object.entries(candles).map(([coin, c]) => (
                <tr key={coin}><td>{coin}</td><td>{c.candles.toLocaleString()}</td><td>{c.first}</td><td>{c.last}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted small">No historical candles processed yet.</p>
      )}
    </div>
  );
}

function Portfolios({ ports, cash }) {
  return (
    <div className="forward-grid">
      {ports.map((p) => (
        <article key={`${p.name}-${p.balance}`} className={`trade-card ${p.disabled ? 'card-off' : ''}`}>
          <div className="trade-top">
            <strong>{p.name}</strong>
            {p.disabled ? <span className="pill">Off</span> : p.experimental ? <span className="pill pill-warn">Experimental</span> : null}
          </div>
          {p.disabled ? (
            <p className="muted small">{p.disabled}</p>
          ) : (
            <>
              <div className={`trade-result ${tone(p.return_pct)}`}>
                {usd(p.equity)} <span className="small">{pct(p.return_pct)}</span>
              </div>
              <dl className="trade-facts">
                <div><dt>Trades</dt><dd>{p.trades}{p.winRate !== null ? ` · ${p.winRate.toFixed(0)}% won` : ''}</dd></div>
                <div><dt>Trades per month</dt><dd>{p.tradesPerMonth === null ? '—' : p.tradesPerMonth}</dd></div>
                <div title="Shown after 30 days; a shorter period annualized is mostly luck"><dt>Per year</dt>
                  <dd className={tone(p.annualizedPct)}>{p.annualizedPct === null ? 'after 30 days' : pct(p.annualizedPct)}</dd></div>
                <div><dt>Before costs</dt><dd className={tone(p.gross_usd)}>{formatMoney(p.gross_usd)}</dd></div>
                <div><dt>Costs</dt><dd>{usd(p.costsUsd)}</dd></div>
                <div><dt>After costs</dt><dd className={tone(p.netUsd)}>{formatMoney(p.netUsd)}</dd></div>
                {p.orders && <div><dt>Limit orders</dt><dd>{p.orders.filled} filled ({p.orders.partial} partly) · {p.orders.expired} expired · {p.working_orders} working</dd></div>}
                {p.model && typeof p.refused === 'object' && <div><dt>Entries refused</dt><dd>{p.refused.count}</dd></div>}
                {p.model && typeof p.refused === 'object' && (
                  <div><dt>Refusals checked</dt><dd>{p.refused.resolved
                    ? `${p.refused.would_have_lost} of ${p.refused.resolved} would have lost` : 'none yet'}</dd></div>
                )}
                {p.fees_saved_vs_original_usd !== null && p.fees_saved_vs_original_usd !== undefined && (
                  <div><dt>Fees saved vs original</dt><dd>{usd(p.fees_saved_vs_original_usd)}</dd></div>
                )}
                {Array.isArray(p.open) && <div><dt>Open</dt><dd>{p.open.length ? p.open.map((o) => o.coin.replace('/USD', '')).join(', ') : 'none'}</dd></div>}
              </dl>
              {p.curve.length > 1 && <LineChart points={p.curve} tone={tone(p.return_pct)} label="Balance" baseline={cash} />}
            </>
          )}
        </article>
      ))}
    </div>
  );
}

function Experiment({ x }) {
  const e = x.execution;
  return (
    <div>
      <h3>Experiment: {x.name}</h3>
      <div className="notice notice-warn">
        <strong>Experimental, paper only.</strong> Model {x.model?.version} was pinned by hand and is never promoted or
        deployed from here. It runs apart from the frozen baselines above, with its own clock
        {x.clockRunning ? ` (started ${formatWhen(x.startedAt)}, ${x.days.toFixed(1)} days)` : `, not started yet: ${x.waitingFor.join('; ') || 'first check'}`}.
        Both portfolios use the same model and decisions; only the execution differs. Limit orders here fill only when the
        price trades {e.trade_through_bps} bp through, may fill partly, miss {Math.round((e.miss_prob || 0) * 100)}% of the
        time and expire after {Math.round((e.ttl_seconds || 0) / 3600)} h.
      </div>
      {x.groups.map((g) => (
        <div key={g.balance}>
          <h3>{usd(g.balance)} each{g.executionEffectUsd !== null ? <span className="muted small"> · limit minus market, after costs: {formatMoney(g.executionEffectUsd)}</span> : null}</h3>
          <Portfolios ports={g.ports} cash={g.balance} />
        </div>
      ))}
    </div>
  );
}

export function ForwardTest({ f }) {
  if (!f.ready) return <Empty title="Not started yet" note={f.note || 'Run start-forward-test.bat on the PC.'} />;
  return (
    <div className="learning-block">
      {f.clockRunning ? (
        <div className="notice">
          <strong>Paper only.</strong> Clock started {formatWhen(f.startedAt)}, once all four strategies were verified
          active. This is the only genuinely unseen test: {f.days.toFixed(1)} of {f.target[0]}–{f.target[1]} days so far.
          {!f.enoughData && ' Too early to judge: a few weeks of results can easily be luck.'}
        </div>
      ) : (
        <div className="notice notice-warn">
          <strong>Evaluation clock not started.</strong> It starts only when all four strategies are active. Waiting for:{' '}
          {f.waitingFor.length ? f.waitingFor.join('; ') : 'the first check'}.
        </div>
      )}
      {f.clockRunning && (
        <div className="progress" aria-label="Days toward the target">
          <div className="progress-fill" style={{ width: `${f.progressPct}%` }} />
        </div>
      )}
      {f.groups.map((g) => (
        <div key={g.balance}>
          <h3>{usd(g.balance)} each</h3>
          <Portfolios ports={g.ports} cash={g.balance} />
        </div>
      ))}
      {f.experiment && <Experiment x={f.experiment} />}
    </div>
  );
}

export function Research({ r, versions = null }) {
  if (!r.ready) return <Empty title="No research results yet" note={r.note || 'Run run-research.bat on the PC.'} />;
  const c = r.coverage || {};
  return (
    <div className="learning-block">
      <div className="notice">
        Walk-forward results: each model was trained only on the past and tested on the next three months, again and
        again, on its own {formatUsd(r.cash)} account. The history has all been looked at before, so these are evidence,
        not proof. Run {formatWhen(r.generated)}.{' '}
        {r.anyBeatsRules
          ? `${r.best.label} did best among models with ${MIN_TRADES}+ trades: ${pct(r.best.returnPct)} vs ${pct(r.rules.returnPct)} for the original rules.`
          : `No model beat the original rules with enough trades (${MIN_TRADES}+) to count.`}
        {r.stayedOut.length > 0 && ` ${r.stayedOut.join(', ')} traded too little to judge: mostly staying out, which avoids the rules' losses but proves no edge.`}
      </div>

      <h3>Training coverage</h3>
      <div className="stats">
        <Stat label="Examples" value={(c.examples ?? 0).toLocaleString()} hint="Every swing signal in the history with a known outcome" />
        <Stat label="With every feature" value={(c.complete_examples ?? 0).toLocaleString()} />
        <Stat label="From" value={c.first_example || '—'} />
        <Stat label="To" value={c.last_example || '—'} />
      </div>
      {c.quality && (
        <div className="panel table-panel">
          <table className="ltable">
            <thead><tr><th>Coin</th><th>Data from</th><th>To</th><th>Hours covered</th><th>Longest gap</th></tr></thead>
            <tbody>
              {Object.entries(c.quality).map(([coin, q]) => (
                <tr key={coin}><td>{coin}</td><td>{q.first}</td><td>{q.last}</td><td>{q.coverage_pct}%</td>
                  <td>{q.longest_gap_hours ? `${q.longest_gap_hours.toLocaleString()} h` : 'none'}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {r.balances.map((bal) => (
      <div key={bal.cash}>
      <h3>Model performance, {usd(bal.cash)} start</h3>
      <div className="panel table-panel">
        <table className="ltable">
          <thead><tr><th>Model</th><th>Return</th><th>Per year</th><th>Worst drop</th><th>Trades</th><th>Per month</th><th>Before costs / trade</th><th>Net per trade</th><th>AUC</th><th>Brier skill</th><th>Fees saved vs rules</th><th>Net vs rules</th></tr></thead>
          <tbody>
            {bal.models.map((m) => (
              <tr key={m.name}>
                <td>{m.label}</td>
                <td className={tone(m.returnPct)}>{pct(m.returnPct)}</td>
                <td className={tone(m.cagrPct)}>{pct(m.cagrPct)}</td>
                <td>{drop(m.drawdownPct)}</td>
                <td>{m.trades}</td>
                <td>{m.tradesPerMonth ?? '—'}</td>
                <td className={tone(m.grossPerTradePct)}>{pct(m.grossPerTradePct, 3)}</td>
                <td className={tone(m.netPerTradePct)}>{pct(m.netPerTradePct, 3)}</td>
                <td>{n2(m.auc)}</td>
                <td className={tone(m.brierSkill)}>{n2(m.brierSkill, 4)}</td>
                <td>{m.name === 'rules' ? '—' : usd(m.feesSaved)}</td>
                <td className={tone(m.netVsRules)}>{m.name === 'rules' ? '—' : formatMoney(m.netVsRules)}</td>
              </tr>
            ))}
            {bal.references.map((x) => (
              <tr key={x.name} className="muted">
                <td>{x.name}</td><td>{pct(x.returnPct)}</td><td>—</td><td>{drop(x.drawdownPct)}</td>
                <td>{x.trades ?? ''}</td><td colSpan={7}>reference</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="muted small">
          Per year is the annualized return; before costs is the price move per trade, net is after fees, spread and slippage.
          AUC 0.5 is a coin flip. Brier skill above 0 means its probabilities beat always guessing the average. An entry
          needs an expected {r.minEdgePct}% after a {r.costModel?.fixed_round_trip_pct}% round trip in costs plus a margin for fast markets.
          {bal.anyBeatsRules ? ` Best with ${MIN_TRADES}+ trades: ${bal.best.label}.` : ` No model beat the rules with ${MIN_TRADES}+ trades.`}
        </p>
      </div>
      </div>
      ))}

      {r.windows.length > 0 && (
        <>
          <h3>Training period compared ({usd(r.cash)} start)</h3>
          <div className="panel table-panel">
            <table className="ltable">
              <thead><tr><th>Trained on</th>{Object.keys(r.windows[0].models).map((n) => <th key={n}>{modelLabel(n)}</th>)}</tr></thead>
              <tbody>
                {r.windows.map((w) => (
                  <tr key={w.window}><td>{w.window}</td>
                    {Object.entries(w.models).map(([n, m]) => (
                      <td key={n} className={tone(m.returnPct)}>{pct(m.returnPct)} <span className="muted small">({m.trades})</span></td>
                    ))}</tr>
                ))}
              </tbody>
            </table>
            <p className="muted small">Same walk-forward windows; each model trained only on the stated amount of recent history. Trades in brackets.</p>
          </div>
        </>
      )}

      <h3>Prediction accuracy</h3>
      <div className="calib-grid">
        {r.models.filter((m) => m.name !== 'rules' && m.calibration.length).map((m) => (
          <div key={m.name} className="panel">
            <strong>{m.label}</strong>
            <table className="ltable compact">
              <thead><tr><th>Predicted win chance</th><th>Actually won</th><th>Signals</th></tr></thead>
              <tbody>
                {m.calibration.map((b) => (
                  <tr key={b.from}><td>{Math.round(b.from * 100)}–{Math.round(b.to * 100)}%</td>
                    <td>{(b.actual * 100).toFixed(0)}%</td><td>{b.n.toLocaleString()}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>

      <h3>Refused trades</h3>
      <div className="panel table-panel">
        <table className="ltable">
          <thead><tr><th>Model</th><th>Refused signals</th><th>Would have lost</th><th>Would have won</th><th>Their average result</th></tr></thead>
          <tbody>
            {r.models.filter((m) => m.name !== 'rules').map((m) => (
              <tr key={m.name}><td>{m.label}</td><td>{(m.refused.count ?? 0).toLocaleString()}</td>
                <td>{(m.refused.would_have_lost ?? 0).toLocaleString()}</td><td>{(m.refused.would_have_won ?? 0).toLocaleString()}</td>
                <td className={tone(-(m.refused.avg_net_pct ?? 0))}>{pct(m.refused.avg_net_pct, 3)}</td></tr>
            ))}
          </tbody>
        </table>
        <p className="muted small">What each refused signal would have made with the same exit rules and costs. Negative means refusing was right.</p>
      </div>

      <h3>Profit by market condition</h3>
      <div className="calib-grid">
        {r.models.filter((m) => m.byCondition.length).map((m) => (
          <div key={m.name} className="panel">
            <strong>{m.label}</strong>
            <table className="ltable compact">
              <thead><tr><th>Market</th><th>Trades</th><th>Net</th></tr></thead>
              <tbody>
                {m.byCondition.map((b) => (
                  <tr key={b.cond}><td>{b.cond}</td><td>{b.trades}</td><td className={tone(b.net_usd)}>{formatMoney(b.net_usd)}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>

      <h3>Model versions</h3>
      <div className="panel table-panel">
        <table className="ltable">
          <thead><tr><th>Version</th><th>Kind</th><th>Status</th><th>Trained on data to</th><th>Walk-forward</th><th>Measured after training</th><th>Failed checks</th></tr></thead>
          <tbody>
            {(versions || r.versions).map((v) => {
              const wf = v.walk_forward || v.validation?.trading;
              const ind = v.independent;
              return (
                <tr key={v.id}>
                  <td className="mono">{v.id}</td><td>{v.kind}</td>
                  <td><span className={`pill ${v.status === 'promoted' ? 'pill-win' : v.status === 'validated' ? 'pill-trade-open' : ''}`}>{v.status}</span></td>
                  <td>{v.trained_to || v.data?.to || '—'}</td>
                  <td>{wf ? `${pct(wf.total_return_pct)} · ${wf.trades} trades` : '—'}</td>
                  <td className="small">{ind && ind.observations
                    ? `${ind.observations} obs${ind.enough ? '' : ' (too few)'}; taken avg ${pct(ind.taken_avg_net_pct, 3)}, skipped avg ${pct(ind.skipped_avg_net_pct, 3)}`
                    : 'no later observations yet'}</td>
                  <td className="small">{Object.entries(v.checks || {}).filter(([, ok]) => !ok).map(([k]) => k.replaceAll('_', ' ')).join(', ') || 'none'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className="muted small">Nothing is promoted automatically. A version must pass every check, then a person promotes it.</p>
      </div>
    </div>
  );
}
