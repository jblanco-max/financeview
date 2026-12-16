'use client';

import { useEffect, useState } from 'react';

const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

// Fades sections in as they scroll into view. Without JavaScript nothing is hidden.
export function ScrollReveal() {
  useEffect(() => {
    if (reduced() || !('IntersectionObserver' in window)) return;
    const root = document.documentElement;
    const els = [...document.querySelectorAll('[data-reveal]')];
    // Anything already on screen shows straight away, so nothing flickers.
    const vh = window.innerHeight;
    els.forEach((el) => el.getBoundingClientRect().top < vh * 0.9 && el.classList.add('is-in'));
    root.classList.add('js-reveal');
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((e) => {
          if (e.isIntersecting) {
            e.target.classList.add('is-in');
            io.unobserve(e.target);
          }
        });
      },
      { rootMargin: '0px 0px -12% 0px', threshold: 0.05 },
    );
    els.filter((el) => !el.classList.contains('is-in')).forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, []);
  return null;
}

const SECTIONS = [
  { id: 'today', label: 'Today', icon: <><circle cx="12" cy="12" r="8" /><path d="M12 4a8 8 0 0 1 8 8" /></> },
  { id: 'markets', label: 'Markets', icon: <path d="M3 17l5-6 4 3 7-8" /> },
  { id: 'insights', label: 'Insights', icon: <path d="M5 5h14v10H9l-4 4z" /> },
  { id: 'trades', label: 'Trades', icon: <path d="M4 7h16M4 12h16M4 17h10" /> },
];

// Phone tab bar: slides away while you scroll down, comes back when you scroll up,
// and lights up the section you are looking at.
export function TabBar() {
  const [hidden, setHidden] = useState(false);
  const [active, setActive] = useState('today');

  useEffect(() => {
    // Adds up how far you have scrolled in one direction, so slow scrolls count too.
    let last = window.scrollY;
    let down = 0;
    let up = 0;
    let ticking = false;
    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => {
        const y = window.scrollY;
        const delta = y - last;
        last = y;
        if (delta > 0) {
          down += delta;
          up = 0;
        } else if (delta < 0) {
          up -= delta;
          down = 0;
        }
        const nearBottom = window.innerHeight + y >= document.documentElement.scrollHeight - 40;
        if (y < 80 || nearBottom || up > 14) setHidden(false);
        else if (down > 24) setHidden(true);
        ticking = false;
      });
    };
    window.addEventListener('scroll', onScroll, { passive: true });

    const io = new IntersectionObserver(
      (entries) => entries.forEach((e) => e.isIntersecting && setActive(e.target.id)),
      { rootMargin: '-40% 0px -55% 0px' },
    );
    SECTIONS.forEach((s) => {
      const el = document.getElementById(s.id);
      if (el) io.observe(el);
    });
    return () => {
      window.removeEventListener('scroll', onScroll);
      io.disconnect();
    };
  }, []);

  return (
    <nav className={`tabbar ${hidden ? 'tabbar-hidden' : ''}`} aria-label="Sections">
      {SECTIONS.map((s) => (
        <a key={s.id} href={`#${s.id}`} className={active === s.id ? 'tab-active' : ''} aria-current={active === s.id ? 'true' : undefined}>
          <svg viewBox="0 0 24 24" aria-hidden="true">{s.icon}</svg>
          {s.label}
        </a>
      ))}
    </nav>
  );
}
