export function formatPrice(n) {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—';
  const abs = Math.abs(n);
  const digits = abs >= 1000 ? 2 : abs >= 1 ? 2 : 4;
  return n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function formatUsd(n) {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—';
  return '$' + formatPrice(n);
}

export function formatMoney(n) {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—';
  const sign = n > 0 ? '+' : n < 0 ? '−' : '';
  return sign + '$' + Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function formatPct(n, digits = 2) {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—';
  const sign = n > 0 ? '+' : n < 0 ? '−' : '';
  return `${sign}${Math.abs(n).toFixed(digits)}%`;
}

export function tone(n) {
  if (n === null || n === undefined || !Number.isFinite(n) || n === 0) return 'flat';
  return n > 0 ? 'up' : 'down';
}

export function formatDate(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
}

// "Dec 20, 9:00 AM" in New York time, for trade times.
export function formatWhen(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York',
  });
}

// How long a trade was held: "45m", "2h 51m", "1d 4h".
export function formatHeld(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '—';
  const mins = Math.floor(ms / 60000);
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ${mins % 60}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

// Trades opened by the round-8 bots (installed 21 Dec 2026, 8:44 UTC) are labelled
// "New Advanced Bot" so they can be told apart from the older bots' trades. The trade log
// itself keeps the strategy name the bots use to find their own open trades.
export const NEW_BOTS_FROM = Date.parse('2026-12-21T08:44:08Z');

export function botLabel(bot, openedAt) {
  if (!bot) return null;
  const t = Date.parse(openedAt || '');
  if (Number.isFinite(t) && t >= NEW_BOTS_FROM) return { text: 'New Advanced Bot', kind: 'new' };
  return { text: bot, kind: /swing/i.test(bot) ? 'swing' : /trend/i.test(bot) ? 'trend' : 'other' };
}
