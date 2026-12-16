'use client';

import { useEffect, useId, useRef, useState } from 'react';
import { GLOSSARY } from '@/lib/glossary';

// A word that glows and shows its definition on hover, tap or keyboard focus.
export default function Term({ id, children, align = 'center' }) {
  const def = GLOSSARY[id];
  const tipId = `tip${useId().replace(/:/g, '')}`;
  const ref = useRef(null);
  const [pinned, setPinned] = useState(false);
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const open = pinned || hover || focus;

  useEffect(() => {
    if (!pinned) return;
    const away = (e) => ref.current && !ref.current.contains(e.target) && setPinned(false);
    const esc = (e) => e.key === 'Escape' && setPinned(false);
    document.addEventListener('pointerdown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('pointerdown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [pinned]);

  if (!def) return <>{children}</>;

  return (
    <span ref={ref} className={`term term-${align} ${open ? 'term-on' : ''}`}>
      <button
        type="button"
        className="term-btn"
        aria-describedby={tipId}
        aria-expanded={open}
        onPointerEnter={(e) => e.pointerType === 'mouse' && setHover(true)}
        onPointerLeave={(e) => e.pointerType === 'mouse' && setHover(false)}
        onFocus={(e) => e.target.matches(':focus-visible') && setFocus(true)}
        onBlur={() => setFocus(false)}
        onKeyDown={(e) => e.key === 'Escape' && (setFocus(false), setPinned(false))}
        onClick={() => setPinned((p) => !p)}
      >
        {children}
      </button>
      <span id={tipId} role="tooltip" className="term-tip">
        <strong>{children}</strong>
        {def}
      </span>
    </span>
  );
}
