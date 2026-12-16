'use client';

import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';

// Asks the server for fresh data every `seconds`, only while the tab is visible.
export function AutoRefresh({ seconds = 60 }) {
  const router = useRouter();
  useEffect(() => {
    const id = setInterval(() => {
      if (document.visibilityState === 'visible') router.refresh();
    }, seconds * 1000);
    const onVisible = () => document.visibilityState === 'visible' && router.refresh();
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearInterval(id);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [router, seconds]);
  return null;
}

// Shows the update time in the visitor's own time zone.
export function UpdatedAt({ iso }) {
  const [text, setText] = useState('');
  useEffect(() => {
    setText(new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));
  }, [iso]);
  return <span suppressHydrationWarning>{text ? `Updated ${text}` : 'Updated just now'}</span>;
}

function usMarketOpen(now) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/New_York',
      weekday: 'short',
      hour: 'numeric',
      minute: 'numeric',
      hour12: false,
    })
      .formatToParts(now)
      .map((p) => [p.type, p.value]),
  );
  if (parts.weekday === 'Sat' || parts.weekday === 'Sun') return false;
  const mins = (Number(parts.hour) % 24) * 60 + Number(parts.minute);
  return mins >= 9 * 60 + 30 && mins < 16 * 60;
}

// US stock market open or closed (regular hours, holidays not counted).
export function MarketStatus() {
  const [open, setOpen] = useState(null);
  useEffect(() => {
    const tick = () => setOpen(usMarketOpen(new Date()));
    tick();
    const id = setInterval(tick, 60000);
    return () => clearInterval(id);
  }, []);
  if (open === null) return null;
  return (
    <span className={`pill ${open ? 'pill-open' : 'pill-closed'}`} title="Regular hours 9:30 AM to 4 PM New York time. Holidays are not counted.">
      <span className="dot-live" aria-hidden="true" /> US stocks {open ? 'open' : 'closed'}
    </span>
  );
}
