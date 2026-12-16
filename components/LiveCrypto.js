'use client';

import { useEffect, useRef, useState } from 'react';

const FEED = 'wss://ws-feed.exchange.coinbase.com';

// Streams live crypto prices from Coinbase's free public feed, 24/7.
// Returns { prices: { BTC: { price, open24h, time } }, status: 'connecting' | 'live' | 'offline' }.
// Updates are gathered and handed to React once a second so the page stays smooth.
export function useLiveCrypto(symbols, enabled = true) {
  const [prices, setPrices] = useState({});
  const [status, setStatus] = useState(enabled ? 'connecting' : 'offline');
  const key = symbols.join(',');
  const pending = useRef({});

  useEffect(() => {
    if (!enabled || !key || typeof WebSocket === 'undefined') {
      setStatus('offline');
      return;
    }
    const products = key.split(',').map((s) => `${s}-USD`);
    let ws;
    let retry = 2000;
    let retryTimer;
    let closedByUs = false;

    const flush = setInterval(() => {
      const batch = pending.current;
      if (Object.keys(batch).length) {
        pending.current = {};
        setPrices((prev) => ({ ...prev, ...batch }));
      }
    }, 1000);

    const connect = () => {
      closedByUs = false;
      setStatus('connecting');
      ws = new WebSocket(FEED);
      ws.onopen = () => {
        retry = 2000;
        ws.send(JSON.stringify({ type: 'subscribe', product_ids: products, channels: ['ticker'] }));
      };
      ws.onmessage = (e) => {
        let m;
        try {
          m = JSON.parse(e.data);
        } catch {
          return;
        }
        if (m.type === 'subscriptions') setStatus('live');
        if (m.type !== 'ticker' || !m.product_id) return;
        const price = Number(m.price);
        const open24h = Number(m.open_24h);
        if (!Number.isFinite(price)) return;
        pending.current[m.product_id.replace('-USD', '')] = {
          price,
          open24h: Number.isFinite(open24h) && open24h > 0 ? open24h : null,
          time: Date.parse(m.time) || Date.now(),
        };
        setStatus('live');
      };
      ws.onclose = () => {
        if (closedByUs) return;
        setStatus('offline');
        retryTimer = setTimeout(connect, retry);
        retry = Math.min(retry * 2, 30000);
      };
      ws.onerror = () => ws.close();
    };

    const stop = () => {
      closedByUs = true;
      clearTimeout(retryTimer);
      if (ws && ws.readyState <= 1) ws.close();
    };

    // Pause the stream while the tab is hidden, pick it back up when it returns.
    const onVisible = () => {
      if (document.visibilityState === 'hidden') stop();
      else if (!ws || ws.readyState > 1) connect();
    };

    connect();
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearInterval(flush);
      document.removeEventListener('visibilitychange', onVisible);
      stop();
    };
  }, [key, enabled]);

  return { prices, status };
}

// Wraps a number and briefly flashes green or red when it changes.
export function Ticker({ value, children }) {
  const prev = useRef(value);
  const [flash, setFlash] = useState({ dir: null, n: 0 });
  useEffect(() => {
    const before = prev.current;
    prev.current = value;
    if (Number.isFinite(before) && Number.isFinite(value) && before !== value) {
      setFlash((f) => ({ dir: value > before ? 'up' : 'down', n: f.n + 1 }));
    }
  }, [value]);
  return (
    <span key={flash.n} className={flash.dir ? `tick tick-${flash.dir}` : undefined}>
      {children}
    </span>
  );
}
