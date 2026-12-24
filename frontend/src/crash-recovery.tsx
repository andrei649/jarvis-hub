/* H210 — when the page itself breaks.

   `AppBoundary` sits around the whole app: an error in the shell (the frame, the composer, a
   dialog) would otherwise leave an empty page. The page then reloads by itself, at most twice in
   five minutes, and only if that loses nothing the owner typed and the hub answers. Otherwise a
   screen says what happened, gives back the text that was not sent, and offers the reload.

   The budget lives in index.html (`window.__nervaRecovery`), which also covers a bundle that never
   starts. Where it is missing (no session storage, a page served some other way) nothing reloads
   by itself. Details stay in this browser: nothing is reported anywhere (docs/PRIVACY.md). */
import React, { useState } from 'react';
import { readCachedAppearance } from './appearance';
import { defineStrings, fmt, pick, type Lang } from './frame/strings';

export type RecoveryEnd = 'reloading' | 'spent' | 'held' | 'offline';
export interface PageRecovery {
  reload(): void;
  answers(): Promise<boolean>;
  recover(why: string, may?: () => boolean): Promise<RecoveryEnd>;
  mounted(): void;
  takeNote(): { why: string; at: number } | null;
}
declare global { interface Window { __nervaRecovery?: PageRecovery } }

export const CRASH_STRINGS = defineStrings({
  en: {
    title: 'Nerva stopped on this screen',
    lead: 'Something in the page broke. The hub is a separate program: what it has saved is still there.',
    reloading: 'The page broke and is loading again…',
    held: 'It was not reloaded by itself, because text on this page may not be saved, or a reply was still being written.',
    offline: 'The hub does not answer. Start Nerva on its machine first, then reload.',
    spent: 'It will not reload by itself again now. If it breaks again after you reload, restart Nerva on its machine.',
    kept: 'Text that was on this screen and may not be saved. Copy it before you reload.',
    keptLabel: 'Text to keep {n}',
    check: 'If a reply was being written, check the saved conversation before you send the message again.',
    reload: 'Reload page', anyway: 'Reload anyway', again: 'Try again',
    details: 'Details', copyText: 'Copy text', copyDetail: 'Copy details', copied: 'Copied.', notCopied: 'It could not be copied. Select it and copy it by hand.',
    route: 'This page could not load.',
    note: 'The page broke at {time} and loaded again by itself.', dismiss: 'Dismiss',
  },
  ro: {
    title: 'Nerva s-a oprit pe acest ecran',
    lead: 'Ceva din pagină s-a stricat. Hubul este un program separat: ce a salvat este tot acolo.',
    reloading: 'Pagina s-a stricat și se încarcă din nou…',
    held: 'Nu s-a reîncărcat singură, pentru că pe pagină este text care poate nu e salvat sau un răspuns era încă în curs de scriere.',
    offline: 'Hubul nu răspunde. Pornește întâi Nerva pe calculatorul lui, apoi reîncarcă.',
    spent: 'Nu se mai reîncarcă singură acum. Dacă se strică din nou după ce reîncarci, repornește Nerva pe calculatorul ei.',
    kept: 'Text care era pe acest ecran și poate nu este salvat. Copiază-l înainte să reîncarci.',
    keptLabel: 'Text de păstrat {n}',
    check: 'Dacă un răspuns era în curs de scriere, verifică conversația salvată înainte să trimiți din nou mesajul.',
    reload: 'Reîncarcă pagina', anyway: 'Reîncarcă oricum', again: 'Încearcă din nou',
    details: 'Detalii', copyText: 'Copiază textul', copyDetail: 'Copiază detaliile', copied: 'Copiat.', notCopied: 'Nu s-a putut copia. Selectează și copiază manual.',
    route: 'Această pagină nu s-a putut încărca.',
    note: 'Pagina s-a stricat la {time} și s-a încărcat singură din nou.', dismiss: 'Închide',
  },
});

export function pageLang(): Lang {
  try { return readCachedAppearance().lang === 'ro' ? 'ro' : 'en'; } catch { return 'en'; }
}

// ---- what a reload would lose ------------------------------------------------------------------

export type Unsent = { busy: boolean; texts: readonly string[] };
const keepers = new Set<() => Unsent>();

/** The app says what it holds only in memory; returns how to stop. */
export function keepUnsent(read: () => Unsent): () => void {
  keepers.add(read);
  return () => { keepers.delete(read); };
}

const NOT_TYPED = /^(?:button|checkbox|color|file|hidden|image|radio|range|reset|submit)$/;

/** What the app holds, and what any form on the page shows. A page that prefills a field counts as
    typed: then the owner is asked, which is the safe side. A secret is held, but never shown. */
export function unsentNow(): Unsent {
  let busy = false;
  const texts = new Set<string>();
  for (const read of keepers) {
    try {
      const held = read();
      busy = busy || held.busy;
      held.texts.forEach((text) => { if (text.trim()) texts.add(text); });
    } catch { busy = true; }   // it cannot be read, so it may hold something
  }
  document.querySelectorAll('textarea').forEach((field) => { if (field.value.trim()) texts.add(field.value); });
  document.querySelectorAll('input').forEach((field) => {
    if (NOT_TYPED.test(field.type) || !field.value.trim()) return;
    if (field.type === 'password') busy = true; else texts.add(field.value);
  });
  document.querySelectorAll('[contenteditable="true"]').forEach((field) => { if (field.textContent?.trim()) texts.add(field.textContent); });
  return { busy, texts: [...texts] };
}
export const losesNothing = () => { const now = unsentNow(); return !now.busy && !now.texts.length; };

// ---- what went wrong ---------------------------------------------------------------------------

/** A page file that did not load: the only way on is a fresh page, whatever the owner does. */
export function isPageFileFailure(error: unknown): boolean {
  const said = error instanceof Error ? `${error.name} ${error.message}` : String(error);
  return /dynamically imported module|importing a module script failed|unable to preload css|loading (?:css )?chunk/i.test(said);
}

export function describeError(error: unknown): string {
  const said = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
  return said.slice(0, 300);
}

export function recoverPage(error: unknown, may: () => boolean = losesNothing): Promise<RecoveryEnd> {
  const page = window.__nervaRecovery;
  return page ? page.recover(describeError(error), may) : Promise.resolve('spent');
}

// ---- controls ----------------------------------------------------------------------------------

/** Asks the hub first: reloading without it swaps this screen for the browser's error page. */
export function ReloadButton({ lang }: { lang: Lang }) {
  const s = pick(CRASH_STRINGS, lang);
  const [state, setState] = useState<'idle' | 'asking' | 'offline'>('idle');
  const press = async () => {
    const page = window.__nervaRecovery;
    if (state === 'offline' || !page) { page ? page.reload() : window.location.reload(); return; }
    setState('asking');
    if (!await page.answers()) { setState('offline'); return; }
    page.reload();
    setState('idle');   // the browser may ask, and the owner may stay
  };
  return <>
    <button type="button" className="tool-btn" disabled={state === 'asking'} onClick={() => { void press(); }}>
      {state === 'offline' ? s.anyway : s.reload}
    </button>
    {state === 'offline' && <span role="status"> {s.offline}</span>}
  </>;
}

export function CopyButton({ text, label, lang, className = 'tool-btn' }: { text: string; label: string; lang: Lang; className?: string }) {
  const s = pick(CRASH_STRINGS, lang);
  const [said, setSaid] = useState('');
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setSaid(s.copied); } catch { setSaid(s.notCopied); }
  };
  return <><button type="button" className={className} onClick={() => { void copy(); }}>{label}</button>{said && <span role="status"> {said}</span>}</>;
}

/** Text that went away with the broken screen, for the owner to copy. */
export function KeptTexts({ texts, lang }: { texts: readonly string[]; lang: Lang }) {
  const s = pick(CRASH_STRINGS, lang);
  if (!texts.length) return null;
  return <>
    <p>{s.kept}</p>
    {texts.map((text, i) => (
      <div key={i}>
        <textarea readOnly rows={text.length > 80 || text.includes('\n') ? 4 : 1} value={text} aria-label={fmt(s.keptLabel, { n: i + 1 })} style={{ width: '100%' }} />
        <CopyButton text={text} label={s.copyText} lang={lang} />
      </div>
    ))}
  </>;
}

// ---- the screen --------------------------------------------------------------------------------

type Crash = { error: unknown; kept: Unsent; stack: string; end: RecoveryEnd | null };

function CrashScreen({ crash }: { crash: Crash }) {
  const lang = pageLang();
  const s = pick(CRASH_STRINGS, lang);
  if (crash.end === null || crash.end === 'reloading') return <div role="status" style={{ padding: 24 }}>{s.reloading}</div>;
  const detail = `${describeError(crash.error)}\n${crash.stack}`.trim().slice(0, 4000);
  return (
    <div className="n-crash" role="alert" lang={lang} style={{ maxWidth: '42rem', margin: '10vh auto', padding: 24, overflowWrap: 'anywhere' }}>
      <h1 style={{ fontSize: '1.25rem' }}>{s.title}</h1>
      <p>{s.lead} {s[crash.end]}</p>
      <KeptTexts texts={crash.kept.texts} lang={lang} />
      {crash.kept.busy && <p>{s.check}</p>}
      <p><ReloadButton lang={lang} /></p>
      <details>
        <summary>{s.details}</summary>
        <pre style={{ whiteSpace: 'pre-wrap', fontSize: 'var(--n-fs-meta)' }}>{detail}</pre>
        <CopyButton text={detail} label={s.copyDetail} lang={lang} />
      </details>
    </div>
  );
}

export class AppBoundary extends React.Component<{ children: React.ReactNode }, { crash: Crash | null }> {
  state: { crash: Crash | null } = { crash: null };
  private gone = false;
  // Runs before React takes the broken screen down, so what was typed on it can still be read.
  static getDerivedStateFromError(error: unknown) { return { crash: { error, kept: unsentNow(), stack: '', end: null } }; }
  componentDidMount() { this.gone = false; window.__nervaRecovery?.mounted(); }
  componentWillUnmount() { this.gone = true; }
  componentDidCatch(error: unknown, info: React.ErrorInfo) {
    const kept = this.state.crash?.kept;
    void recoverPage(error, () => !kept || (!kept.busy && !kept.texts.length)).then((end) => {
      if (!this.gone) this.setState({ crash: { error, kept: kept ?? { busy: false, texts: [] }, stack: String(info.componentStack || ''), end } });
    });
  }
  render() { return this.state.crash ? <CrashScreen crash={this.state.crash} /> : this.props.children; }
}

/** After an automatic reload: says that it happened, once. */
export function ReloadedNote() {
  const [note, setNote] = useState(() => window.__nervaRecovery?.takeNote() ?? null);
  if (!note) return null;
  const lang = pageLang();
  const s = pick(CRASH_STRINGS, lang);
  const time = new Date(note.at).toLocaleTimeString(lang === 'ro' ? 'ro-RO' : 'en-GB', { hour: '2-digit', minute: '2-digit' });
  return (
    <div className="gateway-bar" data-testid="reloaded-note">
      <span role="status">{fmt(s.note, { time })}</span>
      <details><summary>{s.details}</summary><code>{note.why}</code> <CopyButton text={note.why} label={s.copyDetail} lang={lang} /></details>
      <button type="button" className="tool-btn" onClick={() => setNote(null)}>{s.dismiss}</button>
    </div>
  );
}
