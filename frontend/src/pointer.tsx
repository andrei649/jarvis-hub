/* H309 — the model points at the HUD.

   The agent posts a `tip` (one target, one caption) or a `tour` (a title and up to eight
   steps) to the canvas with the `canvas_point` tool. This overlay polls the live tips and
   tours (GET /api/canvas/pointers, aged by the hub's clock), takes the newest one posted in
   the last ten minutes that this viewer has not closed, finds the element that carries its
   `data-anchor`, rings it and draws the caption beside it with an arrow; a tour pages with
   Back and Next. A target not on this screen, or hidden under another layer, is said
   plainly instead of pointing at nothing. A tip an untrusted turn wrote says so.

   H663 — Nerva points at itself too, with a tip of tips.ts, in the same bubble. Neither kind comes
   while the owner is at work: not during a reply or a question, over a dialog, beside a draft or a
   recording. Nerva's own tips wait for twenty quiet seconds as well. A bubble never takes the focus:
   the words are read out once, Escape closes it, and the owner can turn all of it off. */
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { apiGet } from './api/client';
import { defineStrings, fmt, pick, type Lang } from './frame/strings';
import { FRAME_PAGE_ID } from './frame/ids';
import { closeTip, takeTip, tipWords, type Tip } from './tips';
import { LABEL } from './theme/type';
import { areaAnchor, areaOfMode } from './nav/routes';
import { pageForMode } from './nav/areas';

/** The places a tip may point at; agents/core/canvas.py POINTER_ANCHORS holds the same list. */
export const POINTER_ANCHORS = [
  'mode.cockpit', 'mode.chat', 'mode.projects', 'mode.agents', 'mode.trust', 'mode.memory',
  'mode.autonomy', 'mode.build', 'mode.observe', 'mode.interop', 'mode.finance', 'mode.health',
  'mode.knowledge', 'mode.family', 'mode.comms', 'mode.admin',
  'preview', 'composer', 'decisions', 'console',
] as const;
export type PointerAnchor = typeof POINTER_ANCHORS[number];
export const POINTER_TTL_SECONDS = 600;
export const POLL_MS = 5000;
const CLOSED_KEY = 'hud.pointer.closed';
/** How long nothing may have been pressed or moved before Nerva shows a tip of its own. */
export const TIP_IDLE_MS = 20_000;
/** An agent's tip waits only until the typing has stopped. */
const TYPING_MS = 3_000;
const LOOK_MS = 1_000;

const STRINGS = defineStrings({
  en: { tip: 'Tip', tipHead: 'TIP', tour: 'Tour: {title}', guide: 'guide', tourHead: 'TOUR', from: 'from {agent}', own: 'Tip from Nerva',
    untrusted: 'from an untrusted turn — check before acting', close: 'Close', gone: '(not on this screen: {target})',
    back: 'Back', next: 'Next', done: 'Done', off: 'Stop showing tips', escape: 'Escape closes it.',
    offSaid: 'Tips are off. Settings → Personalisation turns them on again.' },
  ro: { tip: 'Sfat', tipHead: 'SFAT', tour: 'Tur: {title}', guide: 'ghid', tourHead: 'TUR', from: 'de la {agent}', own: 'Sfat de la Nerva',
    untrusted: 'dintr-un mesaj nesigur — verifică înainte să acționezi', close: 'Închide', gone: '(nu e pe acest ecran: {target})',
    back: 'Înapoi', next: 'Înainte', done: 'Gata', off: 'Nu mai arăta sfaturi', escape: 'Escape îl închide.',
    offSaid: 'Sfaturile sunt oprite. Le pornești din nou din Setări → Personalizare.' },
});

export type PointerStep = { target: string; caption: string };
export type Pointer = { id: string; kind: 'tip' | 'tour'; title: string; steps: PointerStep[]; untrusted: boolean; agent: string };

const ANCHORS = new Set<string>(POINTER_ANCHORS);

/** A canvas element as a pointer, or null for anything else or anything malformed. */
export function readPointer(el: any): Pointer | null {
  if (!el || typeof el !== 'object' || typeof el.id !== 'string') return null;
  const p = el.payload && typeof el.payload === 'object' ? el.payload : {};
  const step = (s: any): PointerStep | null =>
    s && ANCHORS.has(s.target) && typeof s.caption === 'string' && s.caption ? { target: s.target, caption: s.caption } : null;
  let steps: PointerStep[] = [];
  if (el.type === 'tip') {
    const one = step(p);
    steps = one ? [one] : [];
  } else if (el.type === 'tour' && Array.isArray(p.steps)) {
    steps = p.steps.map(step);
    if (steps.some((s) => s === null)) return null;
  } else {
    return null;
  }
  if (!steps.length) return null;
  return { id: el.id, kind: el.type, title: typeof p.title === 'string' ? p.title : '', steps,
    untrusted: p.untrusted === true, agent: typeof el.agent === 'string' ? el.agent : 'agent' };
}

function readClosed(): string[] {
  try { const v = JSON.parse(sessionStorage.getItem(CLOSED_KEY) || '[]'); return Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []; } catch { return []; }
}
function writeClosed(ids: string[]) {
  try { sessionStorage.setItem(CLOSED_KEY, JSON.stringify(ids.slice(-50))); } catch { /* the close lasts this page */ }
}

/** The newest live pointer the viewer has not closed (elements come newest first). */
export function currentPointer(elements: any[], closed: string[], now = Date.now() / 1000): Pointer | null {
  for (const el of Array.isArray(elements) ? elements : []) {
    const created = Number(el && el.created_at);
    if (!isFinite(created) || now - created > POINTER_TTL_SECONDS) continue;
    const ptr = readPointer(el);
    if (ptr && !closed.includes(ptr.id)) return ptr;
  }
  return null;
}

/** Where a tip may point when the exact `[data-anchor]` is not on this page (PHASE_B_PLAN.md §3.8),
 *  best first, as CSS selectors:
 *    mode.<id>   the contents-column link of that page, or the masthead link of its area
 *                (`data-anchor="area.<id>"`; an area's own landing mode prefers the masthead link)
 *    decisions   the docket register
 *    console     the Find button, else the contents column's "Find a panel"
 *    composer    the composer's own textarea (`[data-composer]`) */
export function anchorFallbacks(target: string): string[] {
  if (target.startsWith('mode.')) {
    const id = target.slice(5);
    const area = areaOfMode(id);
    const contents = `[data-frame="contents"] a[data-page="mode:${id}"]`;
    const masthead = area ? `[data-anchor="${areaAnchor(area)}"]` : null;
    const landing = !!pageForMode(id)?.landing;
    return (landing ? [masthead, contents] : [contents, masthead]).filter((s): s is string => !!s);
  }
  if (target === 'decisions') return ['[data-register="docket"]'];
  if (target === 'console') return ['[data-contents="find-panel"]', '[data-find]'];
  if (target === 'composer') return ['[data-composer]'];
  return [];
}

function usable(el: HTMLElement): DOMRect | null {
  const r = el.getBoundingClientRect();
  if (!r.width && !r.height) return null;
  // Under another layer (the Dossier drawer, the search sheet, Cinema) it is not on this screen;
  // the pointer's own bubble does not count.
  if (typeof document.elementFromPoint === 'function') {
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (hit && !el.contains(hit) && !hit.closest('[data-pointer]')) return null;
  }
  return r;
}

/** The on-screen box of a tip's target. An exact `[data-anchor]` is used when there is one; only
 *  without it do the fallbacks of anchorFallbacks() apply (`fallbacks: false` asks for the exact
 *  anchor alone). */
export function anchorRect(target: string, root: ParentNode = document, fallbacks: boolean = true): DOMRect | null {
  if (!ANCHORS.has(target)) return null;
  const exact = root.querySelector(`[data-anchor="${target}"]`) as HTMLElement | null;
  const rectOf = exact ? usable(exact) : null;
  if (rectOf || !fallbacks) return rectOf;
  for (const selector of anchorFallbacks(target)) {
    const el = root.querySelector(selector) as HTMLElement | null;
    const rect = el ? usable(el) : null;
    if (rect) return rect;
  }
  return null;
}

const sameRect = (a: DOMRect | null, b: DOMRect | null) =>
  a === b || (!!a && !!b && a.left === b.left && a.top === b.top && a.width === b.width && a.height === b.height);

const BUBBLE_WIDTH = 320;

/** `own`: a tip of Nerva's, which is not drawn while its place is off the screen. `say` gets the words to read out. */
export function PointerView({ pointer, onClose, onOff, own = false, lang = 'en', say }: {
  pointer: Pointer; onClose: () => void; onOff?: () => void; own?: boolean; lang?: Lang; say?: (words: string) => void;
}) {
  const s = pick(STRINGS, lang);
  const box = useRef<HTMLDivElement>(null);
  const cameFrom = useRef<HTMLElement | null>(null);
  // Closed, or put away because the owner starts to work, while the focus is inside: it goes back to where it was.
  useLayoutEffect(() => {
    const bubble = box.current;
    return () => {
      if (!bubble?.contains(document.activeElement)) return;
      const back = cameFrom.current?.isConnected ? cameFrom.current : document.getElementById(FRAME_PAGE_ID);
      back?.focus({ preventScroll: true });
    };
  }, []);
  const [index, setIndex] = useState(0);
  const [rect, setRect] = useState<DOMRect | null>(null);
  const step = pointer.steps[Math.min(index, pointer.steps.length - 1)];
  const measure = useCallback(() => {
    const next = anchorRect(step.target);
    setRect((prev) => (sameRect(prev, next) ? prev : next));
  }, [step.target]);
  useLayoutEffect(() => {
    measure();
    window.addEventListener('resize', measure);
    window.addEventListener('scroll', measure, true);
    // Bolt Optimization: Frame-throttle DOM mutation measurements via requestAnimationFrame.
    // MutationObserver firing on document.body for every DOM change triggers anchorRect()
    // and elementFromPoint() synchronously, causing forced layout recalculations (layout thrashing).
    let rafId = 0;
    const scheduleMeasure = () => {
      if (!rafId) {
        rafId = requestAnimationFrame(() => {
          rafId = 0;
          measure();
        });
      }
    };
    // A mode switch or an overlay mounts and unmounts anchors without a resize or a scroll.
    const watch = typeof MutationObserver === 'function' ? new MutationObserver(scheduleMeasure) : null;
    watch?.observe(document.body, { childList: true, subtree: true });
    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      window.removeEventListener('resize', measure); window.removeEventListener('scroll', measure, true); watch?.disconnect();
    };
  }, [measure]);
  const last = index >= pointer.steps.length - 1;
  const tour = pointer.kind === 'tour';
  const unseen = own && !rect;
  const name = own ? s.own : tour ? fmt(s.tour, { title: pointer.title || s.guide }) : s.tip;
  const words = [`${name}${tour ? ` ${index + 1}/${pointer.steps.length}` : ''}: ${step.caption}`, pointer.untrusted ? `(${s.untrusted})` : '', s.escape]
    .filter(Boolean).join(' ');
  useEffect(() => { say?.(words); }, [say, words]);
  useEffect(() => {
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape' && !event.defaultPrevented && !unseen) onClose(); };
    window.addEventListener('keydown', escape);
    return () => window.removeEventListener('keydown', escape);
  }, [onClose, unseen]);
  const left = rect ? Math.max(8, Math.min(rect.left, window.innerWidth - BUBBLE_WIDTH - 8)) : 0;
  // Near the window's bottom the bubble sits above the element, placed by its lower edge;
  // an element too tall to leave room above gets the bubble over its own lower part.
  const low = !!rect && rect.bottom + 12 > window.innerHeight - 120;
  const above = low && rect.top > 160;
  const place: React.CSSProperties = rect
    ? { position: 'fixed', left,
      ...(above ? { bottom: window.innerHeight - rect.top + 12 } : { top: Math.min(rect.bottom + 12, window.innerHeight - 120) }) }
    : { position: 'fixed', left: '50%', bottom: 72, transform: 'translateX(-50%)' };
  const arrow: React.CSSProperties = rect
    ? { left: Math.max(12, Math.min(rect.left + rect.width / 2 - left - 6, BUBBLE_WIDTH - 24)),
      ...(above
        ? { bottom: -7, borderRight: '1px solid var(--accent-light)', borderBottom: '1px solid var(--accent-light)' }
        : { top: -7, borderLeft: '1px solid var(--accent-light)', borderTop: '1px solid var(--accent-light)' }) }
    : {};
  return (
    <>
      {rect && <div data-testid="pointer-ring" aria-hidden="true" style={{ position: 'fixed', left: rect.left - 4, top: rect.top - 4,
        width: rect.width + 8, height: rect.height + 8, border: '2px solid var(--accent-light)', borderRadius: 8,
        boxShadow: '0 0 0 4px var(--accent-faint)', pointerEvents: 'none', zIndex: 60 }}/>}
      <div ref={box} role={own ? 'region' : 'dialog'} aria-label={name} data-pointer={pointer.id} hidden={unseen}
        onFocus={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) cameFrom.current = event.relatedTarget as HTMLElement | null; }}
        style={{ ...place, ...(unseen ? { display: 'none' } : {}), zIndex: 61, width: BUBBLE_WIDTH, maxWidth: 'calc(100vw - 16px)', boxSizing: 'border-box', padding: '10px 12px', borderRadius: 10, background: 'var(--void-2)',
          border: '1px solid var(--accent-light)', fontSize: 'var(--n-fs-ui)', boxShadow: 'var(--n-shadow-2)' }}>
        {rect && <span data-testid="pointer-arrow" aria-hidden="true" style={{ position: 'absolute', ...arrow, width: 12, height: 12,
          transform: 'rotate(45deg)', background: 'var(--void-2)' }}/>}
        <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', marginBottom: 4 }}>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>
            {tour ? `${(pointer.title || s.tourHead).toUpperCase()} · ${index + 1}/${pointer.steps.length}` : s.tipHead}
          </span>
          {!own && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{fmt(s.from, { agent: pointer.agent })}</span>}
          {pointer.untrusted && <span role="note" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>{s.untrusted}</span>}
          <button type="button" aria-label={s.close} onClick={onClose} style={{ marginLeft: 'auto', minWidth: 24, minHeight: 24 }}><span aria-hidden="true">✕</span></button>
        </div>
        <div>{step.caption}</div>
        {!rect && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{fmt(s.gone, { target: step.target })}</div>}
        {tour && (
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 8 }}>
            <button type="button" disabled={index === 0} onClick={() => setIndex((i) => Math.max(0, i - 1))}>{s.back}</button>
            {last
              ? <button type="button" onClick={onClose}>{s.done}</button>
              : <button type="button" onClick={() => setIndex((i) => Math.min(pointer.steps.length - 1, i + 1))}>{s.next}</button>}
          </div>
        )}
        {onOff && <button type="button" className="n-btn n-btn--sm n-btn--bare" style={{ marginTop: 8 }} onClick={onOff}>{s.off}</button>}
      </div>
    </>
  );
}

const EDITABLE = 'textarea, [contenteditable="true"], input:not([type]), input:is([type="text"], [type="search"], [type="email"], [type="url"], [type="tel"], [type="password"], [type="number"])';
const isEditable = (node: EventTarget | null): node is HTMLElement => node instanceof HTMLElement && node.matches(EDITABLE);
const wordsIn = (field: Element | null) => (field instanceof HTMLTextAreaElement || field instanceof HTMLInputElement ? field.value : field?.textContent ?? '').trim();

/** Whether the page itself shows that the owner is in the middle of something. App adds what only it
 *  knows (a reply, a question, the voice). *written* holds the fields the owner wrote in: one that still has
 *  words is a draft, also when the focus has left it. */
export function occupied(written: Set<HTMLElement> = new Set()): boolean {
  if (document.visibilityState === 'hidden') return true;
  if (document.querySelector('dialog[open], [role="dialog"]:not([data-pointer]), [role="alertdialog"], [role="menu"], [data-staged], [data-attached], [data-answering]')) return true;
  if ([...document.querySelectorAll('[data-composer]')].some((field) => wordsIn(field))) return true;
  if (isEditable(document.activeElement) && wordsIn(document.activeElement)) return true;
  for (const field of written) if (!field.isConnected || !wordsIn(field)) written.delete(field);
  if (written.size) return true;
  return [...document.querySelectorAll<HTMLMediaElement>('video, audio')].some((media) => !media.paused && !media.ended);
}

/** Polls the live tips and tours (not the whole canvas) and shows the newest, or else a tip of Nerva's
 *  own (tips.ts), when the owner is not busy. Off in demo mode. `onTipsOff` is absent where an
 *  administrator made the choice. */
export function PointerOverlay({ enabled = true, tips = true, busy = false, lang = 'en', onTipsOff }: {
  enabled?: boolean; tips?: boolean; busy?: boolean; lang?: Lang; onTipsOff?: () => void;
}) {
  const on = enabled && tips;
  const [feed, setFeed] = useState<{ elements: any[]; now?: number }>({ elements: [] });
  const [closed, setClosed] = useState<string[]>(readClosed);
  const [said, setSaid] = useState('');
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    const load = () => apiGet<{ elements?: any[]; now?: number }>('/api/canvas/pointers')
      .then((res) => {
        const now = Number(res && res.now);
        if (live) setFeed({ elements: Array.isArray(res && res.elements) ? res.elements : [], now: now > 0 ? now : undefined });
      })
      .catch(() => { /* the canvas is optional: no overlay */ });
    load();
    const timer = setInterval(load, POLL_MS);
    return () => { live = false; clearInterval(timer); };
  }, [on]);
  // Aged by the hub's clock when it sent one: a device whose clock is off still shows a tip.
  const posted = on ? currentPointer(feed.elements, closed, feed.now) : null;

  // ---- when nobody is disturbed (H663) ----
  const [free, setFree] = useState({ posted: false, own: null as { tip: Tip; target: PointerAnchor } | null });
  const acted = useRef(performance.now());      // the last key, press or movement, or the end of a reply; opening the page counts
  const typed = useRef(-Infinity);
  const written = useRef(new Set<HTMLElement>());
  const drawn = useRef<Tip | null>(null);       // the tip taken from the ring, until it is closed
  const since = useRef(Infinity);               // when it came on the screen; Infinity while it is not there
  const waiting = !!posted;
  const look = useCallback(() => {
    const now = performance.now();
    const working = busy || occupied(written.current);
    if (working) acted.current = now;           // who has just got an answer is reading it
    const calm = on && !working && now - typed.current >= TYPING_MS;
    let own: { tip: Tip; target: PointerAnchor } | null = null;
    if (calm && !waiting && (typed.current < since.current && since.current !== Infinity || now - acted.current >= TIP_IDLE_MS)) {
      const onScreen = (anchor: PointerAnchor) => !!anchorRect(anchor);
      drawn.current ??= takeTip(onScreen);
      const target = drawn.current?.anchors.find(onScreen);
      if (drawn.current && target) own = { tip: drawn.current, target };
    }
    since.current = own ? Math.min(since.current, now) : Infinity;
    const next = { posted: calm && waiting, own };
    setFree((was) => (was.posted === next.posted && was.own?.tip === own?.tip && was.own?.target === own?.target ? was : next));
  }, [on, busy, waiting]);
  useEffect(() => {
    if (!on) { drawn.current = null; look(); return undefined; }
    const act = (event: Event) => {
      const inside = event.target instanceof Element && !!event.target.closest('[data-pointer]');
      if (!inside) acted.current = performance.now();
      // what changes a field is typing; a key alone may be the Escape that closes the bubble
      if (!inside && event.type === 'input') {
        typed.current = performance.now();
        if (isEditable(event.target) && !event.target.matches('[type="search"]')) written.current.add(event.target);
        look();
      }
    };
    const back = () => { acted.current = performance.now(); look(); };
    const heard = ['keydown', 'input', 'pointerdown', 'pointermove', 'wheel', 'touchstart'] as const;
    heard.forEach((name) => window.addEventListener(name, act, { passive: true, capture: true }));
    document.addEventListener('visibilitychange', back);
    look();
    const timer = setInterval(look, LOOK_MS);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', back);
      heard.forEach((name) => window.removeEventListener(name, act, { capture: true }));
    };
  }, [on, look]);
  const pointer = free.posted && !busy ? posted : null;
  const own = on && !busy && !posted ? free.own : null;
  const shown = pointer?.id ?? own?.tip.id;
  // A dialog that opens over a bubble puts it away at once, not at the next look.
  useEffect(() => {
    if (!shown || typeof MutationObserver !== 'function') return undefined;
    let frame = 0;
    const watch = new MutationObserver(() => { frame ||= requestAnimationFrame(() => { frame = 0; look(); }); });
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] });
    return () => { watch.disconnect(); if (frame) cancelAnimationFrame(frame); };
  }, [shown, look]);

  const off = onTipsOff && (() => { onTipsOff(); setSaid(pick(STRINGS, lang).offSaid); });
  const close = useCallback(() => {
    setSaid('');
    if (own) { closeTip(own.tip.id); drawn.current = null; since.current = Infinity; setFree({ posted: false, own: null }); return; }
    if (!pointer) return;
    const next = [...closed, pointer.id];
    setClosed(next); writeClosed(next);
  }, [own, pointer, closed]);
  if (!enabled) return null;
  return <>
    <div aria-live="polite" data-visually-hidden="" data-pointer-said="">{said}</div>
    {/* Keyed by the pointer: a new tour mounts at its first step, never a frame of the old one's. */}
    {pointer && <PointerView key={pointer.id} pointer={pointer} onClose={close} onOff={off} lang={lang} say={setSaid} />}
    {own && <PointerView key={`tip:${own.tip.id}`} own onClose={close} onOff={off} lang={lang} say={setSaid}
      pointer={{ id: `tip:${own.tip.id}`, kind: 'tip', title: '', untrusted: false, agent: 'Nerva', steps: [{ target: own.target, caption: tipWords(own.tip, lang) }] }} />}
  </>;
}
