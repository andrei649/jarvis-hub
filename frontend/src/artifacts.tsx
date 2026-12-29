import { appUrl, internalLink } from './base-path';
import { openWorkshopImport } from './workshop-import';
/* HUD v2 · ARTIFACTS — saved-response workspace over the governed Agent Canvas
   (H12.18 backend). The cockpit gets a third center tab that lists Canvas
   elements from GET /api/canvas and lets the owner pin/unpin/delete them, plus
   an explicit per-message save control that posts a completed assistant reply
   as a `markdown` element through the unchanged POST /api/canvas/post contract.

   Safety posture (the whole point of the governed canvas):
   - every type renders through React text nodes — no dangerouslySetInnerHTML,
     no iframes, no script/HTML pass-through; unknown markup stays literal text;
   - same-origin images (single leading '/', never '//' or '/\') render
     directly; remote http(s) images sit behind an explicit consent click and
     load with referrerPolicy="no-referrer";
   - nothing here auto-saves — a reply is persisted only on a user click. */
import { BinaryArtifacts, BinaryCard, type BinaryItem } from './panels/binary-artifacts';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { apiGet, apiPost, apiDelete } from './api/client';
import { Markdown } from './markdown';
import { OfficeExportButton } from './office-export';
import { WorkshopProjects, type WorkshopRef } from './workshop-projects';
import { showDateTime } from './clock';
import { defineStrings, fmt, pick, plural } from './frame/strings';

/* Canvas bounds Markdown bodies to 4,000 chars (agents/core/canvas.py). Send no
   more than the backend keeps, and disclose visibly when the copy was cut. */
export const MARKDOWN_LIMIT = 4000;

const I18N = defineStrings({
  en: {
    tab: 'Artifacts',
    loading: 'Loading artifacts…',
    empty: 'No artifacts yet — save an assistant reply from the conversation, or let an agent post to the canvas.',
    loadError: 'Couldn’t load artifacts.',
    retry: 'retry',
    refresh: 'refresh',
    pin: 'pin', unpin: 'unpin', del: 'delete',
    pinError: '⚠ pin change failed — the element may have been removed; refresh and try again.',
    delError: '⚠ delete failed — refresh and try again.',
    loadRemote: 'Remote image — click to load',
    save: '⬒ save', saving: 'saving…', saved: '✓ saved',
    savedTrunc: '✓ saved · truncated to 4,000 chars',
    saveError: '⚠ save failed — retry',
    saveTitle: 'save to artifacts',
    filter: 'show one type', all: 'All', pages: 'pages', previous: '← newer', next: 'older →',
  },
  ro: {
    tab: 'Artefacte',
    loading: 'Se încarcă artefactele…',
    empty: 'Niciun artefact încă — salvează un răspuns al asistentului din conversație, sau lasă un agent să posteze pe canvas.',
    loadError: 'Artefactele nu au putut fi încărcate.',
    retry: 'reîncearcă',
    refresh: 'reîmprospătează',
    pin: 'fixează', unpin: 'defixează', del: 'șterge',
    pinError: '⚠ fixarea a eșuat — elementul poate a fost șters; reîmprospătează și reîncearcă.',
    delError: '⚠ ștergerea a eșuat — reîmprospătează și reîncearcă.',
    loadRemote: 'Imagine externă — clic pentru a o încărca',
    save: '⬒ salvează', saving: 'se salvează…', saved: '✓ salvat',
    savedTrunc: '✓ salvat · trunchiat la 4.000 caractere',
    saveError: '⚠ salvarea a eșuat — reîncearcă',
    saveTitle: 'salvează în artefacte',
    filter: 'arată un singur tip', all: 'Toate', pages: 'pagini', previous: '← mai noi', next: 'mai vechi →',
  },
});
const same = (one: string, other: string) => ({ one, few: other, other });
/** How many of each type there are, and which of them a page shows. */
const COUNTS = defineStrings({
  en: {
    all: same('{n} artifact', '{n} artifacts'), image: same('{n} image', '{n} images'), file: same('{n} file', '{n} files'),
    link: same('{n} link', '{n} links'), note: same('{n} note', '{n} notes'), data: same('{n} table or number', '{n} tables and numbers'),
    guide: same('{n} tip', '{n} tips'), range: '{from}–{to} of {counted}',
  },
  ro: {
    all: { one: '{n} artefact', few: '{n} artefacte', other: '{n} de artefacte' }, image: { one: '{n} imagine', few: '{n} imagini', other: '{n} de imagini' },
    file: { one: '{n} fișier', few: '{n} fișiere', other: '{n} de fișiere' }, link: { one: '{n} link', few: '{n} linkuri', other: '{n} de linkuri' },
    note: { one: '{n} notă', few: '{n} note', other: '{n} de note' }, data: { one: '{n} tabel sau cifră', few: '{n} tabele și cifre', other: '{n} de tabele și cifre' },
    guide: { one: '{n} indicație', few: '{n} indicații', other: '{n} de indicații' }, range: '{from}–{to} din {counted}',
  },
});
const labels = (lang) => I18N[lang === 'ro' ? 'ro' : 'en'];
export function artifactsTabLabel(lang) { return labels(lang).tab; }

/* ── URL classification (mirrors the backend _safe_url discipline) ──────────
   Browsers strip ASCII TAB/LF/CR from a URL before parsing, so "/<TAB>/host"
   resolves to "//host" (protocol-relative, cross-origin). Normalize the same
   way before classifying AND before rendering, so a control-char URL can't be
   smuggled past the same-origin branch into an ungated <img>/<a>. New backend
   data is already clean; this also covers elements posted before the fix. */
function cleanUrl(u) { return String(u || '').replace(/[\t\n\r]/g, ''); }
function isSameOriginPath(u) {
  const s = cleanUrl(u);
  return s.startsWith('/') && !s.startsWith('//') && !s.startsWith('/\\');
}
function isRemoteHttp(u) { return /^https?:\/\//i.test(cleanUrl(u)); }

/* ── Markdown bodies: the shared, React-only renderer (markdown.tsx, H168) ──
   Raw HTML stays literal text and only http(s)/same-origin links render, which is
   the safety property the tests pin. The canvas keeps at most MARKDOWN_LIMIT code
   points; an element stored before that bound is shown cut the same way. */
function MarkdownBody({ body }) {
  const cps = Array.from(String(body || ''));
  const text = cps.length > MARKDOWN_LIMIT ? cps.slice(0, MARKDOWN_LIMIT).join('') : cps.join('');
  return <Markdown text={text} className="md art-md" breaks />;
}

/* Remote images stay behind an explicit consent click; loading uses
   no-referrer so the page URL never leaks to the remote host. */
function ImageRefBody({ payload, L }) {
  const [consented, setConsented] = useState(false);
  const src = cleanUrl(payload.src);
  const alt = String(payload.alt || payload.title || 'artifact image');
  if (isSameOriginPath(src)) return <img className="art-img" src={internalLink(src)} alt={alt} loading="lazy" />;
  if (!isRemoteHttp(src)) return <div className="art-plain">{src}</div>;  // inert (e.g. //host)
  if (!consented) {
    let host = ''; try { host = new URL(src).host; } catch { /* keep empty */ }
    return (
      <button className="art-consent" onClick={() => setConsented(true)}>
        {L.loadRemote}{host ? ` (${host})` : ''}
      </button>
    );
  }
  return <img className="art-img" src={src} alt={alt} referrerPolicy="no-referrer" loading="lazy" />;
}

function LinkBody({ payload }) {
  const url = cleanUrl(payload.url);
  const label = String(payload.label || payload.title || url);
  if (!isSameOriginPath(url) && !isRemoteHttp(url)) {
    return <div className="art-plain">{label}{label !== url ? ` · ${url}` : ''}</div>;
  }
  return <a className="art-link" href={internalLink(url)} target="_blank" rel="noopener noreferrer">{label} ↗</a>;
}

function ArtifactBody({ el, L }) {
  const p = el.payload || {};
  switch (el.type) {
    case 'text':
      return (<>
        {p.title && <div className="art-title">{p.title}</div>}
        <div className="art-plain">{p.body}</div>
      </>);
    case 'markdown':
      return (<>
        {p.title && <div className="art-title">{p.title}</div>}
        <MarkdownBody body={p.body} />
      </>);
    case 'list':
      return (<>
        {p.title && <div className="art-title">{p.title}</div>}
        <ul className="art-md">{(p.items || []).map((it, i) => <li key={i}>{String(it)}</li>)}</ul>
      </>);
    case 'link':
      return <LinkBody payload={p} />;
    case 'metric':
      return (
        <div className="art-metric">
          <span className="art-mlabel">{p.label}</span>
          <span className="art-mvalue">{p.value}</span>
          {p.delta && <span className="art-mdelta">{p.delta}</span>}
        </div>
      );
    case 'table':
      return (<>
        {p.title && <div className="art-title">{p.title}</div>}
        <div className="art-table-wrap">
          <table className="art-table">
            {Array.isArray(p.columns) && p.columns.length > 0 && (
              <thead><tr>{p.columns.map((c, i) => <th key={i}>{String(c)}</th>)}</tr></thead>
            )}
            <tbody>
              {(p.rows || []).map((r, i) => (
                <tr key={i}>{(Array.isArray(r) ? r : []).map((c, j) => <td key={j}>{String(c)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      </>);
    case 'image_ref':
      return (<>
        {p.title && <div className="art-title">{p.title}</div>}
        <ImageRefBody payload={p} L={L} />
      </>);
    case 'tip':
      return <div className="art-plain">→ {String(p.target)}: {String(p.caption)}{p.untrusted ? ' (from an untrusted turn)' : ''}</div>;
    case 'tour':
      return (<>
        {p.title && <div className="art-title">{p.title}</div>}
        <ol className="art-md">{(p.steps || []).map((st, i) => <li key={i}>→ {String(st && st.target)}: {String(st && st.caption)}</li>)}</ol>
        {p.untrusted && <div className="art-plain">(from an untrusted turn)</div>}
      </>);
    default:
      // future/unknown types stay inert: a JSON snapshot as plain text
      return <div className="art-plain">{JSON.stringify(p)}</div>;
  }
}

function fmtWhen(ts) {
  const n = Number(ts);
  if (!isFinite(n) || n <= 0) return '—';
  return showDateTime(n * 1000) || '—';
}

function ArtifactCard({ el, L, onPin, onDelete, lang, exportAllowed }) {
  const p = el.payload || {};
  function openInWorkshop() {
    const title = p.title || p.label || String(el.type);
    if (!p.untrusted && ['text', 'markdown'].includes(el.type) && typeof p.body === 'string') {
      openWorkshopImport({ title, kind: el.type === 'text' ? 'note' : 'markdown', content: p.body });
    } else if (el.type === 'table' && Array.isArray(p.columns) && p.columns.length
        && new Set(p.columns).size === p.columns.length && !p.untrusted && Array.isArray(p.rows)
        && p.rows.length && p.rows.every(row => Array.isArray(row) && row.length === p.columns.length)) {
      const rows = p.rows.map(row => Object.fromEntries(p.columns.map((key, index) => [key, row[index]])));
      openWorkshopImport({ title, kind: 'data', content: JSON.stringify(rows, null, 2) });
    } else {
      openWorkshopImport({ title, kind: 'code', content: JSON.stringify(p, null, 2) });
    }
  }
  return (
    <div className="art-card" data-type={el.type}>
      <span className="bk tl"></span><span className="bk tr"></span><span className="bk bl"></span><span className="bk br"></span>
      <div className="art-head">
        <span className="art-agent">{String(el.agent || 'agent').toUpperCase()}</span>
        <span className="art-type">{el.type}</span>
        {el.pinned && <span className="art-pin-badge">◆ pinned</span>}
        <span className="art-ts">{fmtWhen(el.created_at)}</span>
      </div>
      <div className="art-body"><ArtifactBody el={el} L={L} /></div>
      <div className="art-actions">
        <button type="button" className="tool-btn" onClick={openInWorkshop}>
          {lang === 'ro' ? 'Deschide în atelier' : 'Open in Workshop'}
        </button>
        {exportAllowed && el.type === 'markdown' && typeof p.body === 'string' && p.body && <>
          <OfficeExportButton data={{ format: 'docx', text: Array.from(p.body).slice(0, MARKDOWN_LIMIT).join('') }} lang={lang} />
          <OfficeExportButton data={{ format: 'pptx', text: Array.from(p.body).slice(0, MARKDOWN_LIMIT).join('') }} lang={lang} />
        </>}
        {exportAllowed && el.type === 'table' && Array.isArray(p.columns) && p.columns.length > 0 &&
          <OfficeExportButton data={{ format: 'xlsx', rows: [p.columns.map(String), ...(Array.isArray(p.rows) ? p.rows : []).map(row => Array.isArray(row) ? row.map(String) : [])] }} lang={lang} />}
        <button className="tool-btn" onClick={() => onPin(el)}>{el.pinned ? L.unpin : L.pin}</button>
        <button className="tool-btn danger" onClick={() => onDelete(el)}>{L.del}</button>
      </div>
    </div>
  );
}

/* ── types and pages (H198) ───────────────────────────────────────────────────
   One list, newest first, of what the canvas keeps (at most 200 elements and 20 tips) and of the
   attachments (at most 200). Both come whole, so a filter, its counts and its pages always agree,
   also when something is deleted or arrives in between. */
export const PAGE_SIZE = 24;
const KINDS = ['image', 'file', 'link', 'note', 'data', 'guide'] as const;
type Kind = (typeof KINDS)[number];
const KIND_OF: Record<string, Kind> = { image_ref: 'image', link: 'link', text: 'note', markdown: 'note', list: 'note', metric: 'data', table: 'data', tip: 'guide', tour: 'guide' };
type Item = { key: string; kind: Kind; at: number; el?: any; file?: BinaryItem };

function itemsOf(els: any[], files: BinaryItem[]): Item[] {
  const all: Item[] = [
    ...els.map((el) => ({ key: `c:${el.id}`, kind: KIND_OF[el.type] || 'note', at: Number(el.created_at) || 0, el })),
    ...files.map((file) => ({ key: `b:${file.id}`, kind: (String(file.mime).startsWith('image/') ? 'image' : 'file') as Kind, at: Number(file.created_at) || 0, file })),
  ];
  return all.sort((a, b) => b.at - a.at);
}

function Pages({ L, from, to, total, range, onMove }: { L: any; from: number; to: number; total: number; range: string; onMove: (step: number) => void }) {
  return (
    <nav className="art-pages" aria-label={L.pages}>
      <button type="button" className="tool-btn" disabled={from <= 1} onClick={() => onMove(-1)}>{L.previous}</button>
      <span role="status">{range}</span>
      <button type="button" className="tool-btn" disabled={to >= total} onClick={() => onMove(1)}>{L.next}</button>
    </nav>
  );
}

/* ── the Artifacts center-tab panel ──────────────────────────────────────── */
function ArtifactsPanel({ refreshKey = 0, lang, exportAllowed = true, onDiscussProject, onInspectBlend }: {
  refreshKey?: number; lang?: string; exportAllowed?: boolean; onDiscussProject?: (project: WorkshopRef) => void;
  onInspectBlend?: (file: File) => boolean;
}) {
  const L = labels(lang);
  const [els, setEls] = useState<any[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [actionErr, setActionErr] = useState<string | null>(null);
  const blendPicker = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<BinaryItem[]>([]);
  const refreshFiles = useRef<() => void>(() => {});
  const takeFiles = useCallback((items: BinaryItem[], again: () => void) => { setFiles(items); refreshFiles.current = again; }, []);
  const [kind, setKind] = useState<Kind | 'all'>('all');
  const [page, setPage] = useState(0);
  const items = useMemo(() => itemsOf(els || [], files), [els, files]);
  const shown = kind === 'all' ? items : items.filter((item) => item.kind === kind);
  const last = Math.max(0, Math.ceil(shown.length / PAGE_SIZE) - 1);
  const at = Math.min(page, last);            // the last item of the last page was deleted: one page back
  const rows = shown.slice(at * PAGE_SIZE, (at + 1) * PAGE_SIZE);
  const C = pick(COUNTS, lang);
  const counted = (which: Kind | 'all', count: number) => plural(lang, C[which], count);
  const top = useRef<HTMLDivElement>(null);
  const move = (step: number) => { setPage(at + step); top.current?.scrollIntoView?.({ block: 'start' }); };

  const load = useCallback(() => {
    setLoading(true); setLoadErr(null); setActionErr(null);
    apiGet('/api/canvas')
      .then((r: any) => { setEls(Array.isArray(r?.elements) ? r.elements : []); setLoading(false); })
      .catch(() => { setLoadErr(L.loadError); setLoading(false); });
  }, [L.loadError]);
  useEffect(() => { load(); }, [load, refreshKey]);

  const togglePin = (el) => {
    const want = !el.pinned;
    apiPost(`/api/canvas/${encodeURIComponent(el.id)}/pin?pinned=${want}`)
      .then((updated: any) => {
        setActionErr(null);
        const pinned = updated && typeof updated.pinned === 'boolean' ? updated.pinned : want;
        setEls((cur) => (cur || []).map((e) => (e.id === el.id ? { ...e, pinned } : e)));
      })
      .catch(() => setActionErr(L.pinError));
  };
  const remove = (el) => {
    apiDelete(`/api/canvas/${encodeURIComponent(el.id)}`)
      .then(() => { setActionErr(null); setEls((cur) => (cur || []).filter((e) => e.id !== el.id)); })
      .catch(() => setActionErr(L.delError));
  };

  return (
    <div className="artifacts">
      <div className="art-toolbar">
        <span className="art-count">
          {els !== null && !loading && !loadErr ? counted('all', items.length) : ''}
        </span>
        <a className="tool-btn" href={appUrl('/os/?studio=robot')} target="_blank" rel="noreferrer">
          {lang === 'ro' ? 'Deschide atelierul 3D' : 'Open 3D workshop'}
        </a>
        {exportAllowed && onInspectBlend && <>
          <input hidden type="file" ref={blendPicker} accept=".blend" aria-label={lang === 'ro' ? 'Alege un proiect Blender' : 'Choose a Blender project'}
            onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (!file) return;
              if (!/\.blend$/i.test(file.name)) { setActionErr(lang === 'ro' ? 'Alege un fișier .blend.' : 'Choose a .blend file.'); return; }
              if (!onInspectBlend(file)) setActionErr(lang === 'ro'
                ? 'Încheie sau elimină atașamentul sau comanda din ciornă, apoi alege din nou proiectul.'
                : 'Finish or remove the current attachment or slash command, then choose the project again.');
            }}/>
          <button type="button" className="tool-btn" onClick={() => blendPicker.current?.click()}>
            {lang === 'ro' ? 'Inspectează un fișier Blender' : 'Inspect Blender file'}
          </button>
        </>}
        <button className="tool-btn" onClick={() => { load(); refreshFiles.current(); }} title="refresh artifacts">↻ {L.refresh}</button>
      </div>
      {exportAllowed && <WorkshopProjects lang={lang} actionLabel={lang === 'ro' ? 'Discută în chat' : 'Discuss in chat'}
        onChoose={onDiscussProject}/>}
      <BinaryArtifacts onItems={takeFiles} />
      {actionErr && <div className="art-note err" role="alert">{actionErr}</div>}
      {loading && <div className="art-note">{L.loading}</div>}
      {!loading && loadErr && (
        <div className="art-note err" role="alert">
          {loadErr} <button className="tool-btn" onClick={load}>{L.retry}</button>
        </div>
      )}
      {!loading && !loadErr && !items.length && <div className="art-note">{L.empty}</div>}
      {!loading && items.length > 0 && <>
        <div ref={top} className="art-kinds" role="group" aria-label={L.filter}>
          {(['all', ...KINDS] as const).map((which) => {
            const count = which === 'all' ? items.length : items.filter((item) => item.kind === which).length;
            return (which === 'all' || which === kind || count > 0) && (
              <button key={which} type="button" className="tool-btn" aria-pressed={kind === which} onClick={() => { setKind(which); setPage(0); }}>
                {which === 'all' ? L.all : counted(which, count)}
              </button>
            );
          })}
        </div>
        {!shown.length && kind !== 'all' && <div className="art-note">{counted(kind, 0)}</div>}
        <div className={`art-list art-grid${kind === 'image' ? ' art-grid--images' : ''}`}>
          {rows.map((item) => (item.file
            ? <BinaryCard key={item.key} item={item.file} refresh={() => refreshFiles.current()} atOnce />
            : <ArtifactCard key={item.key} el={item.el} L={L} onPin={togglePin} onDelete={remove} lang={lang} exportAllowed={exportAllowed} />))}
        </div>
        {shown.length > PAGE_SIZE && <Pages L={L} from={at * PAGE_SIZE + 1} to={at * PAGE_SIZE + rows.length} total={shown.length}
          range={fmt(C.range, { from: at * PAGE_SIZE + 1, to: at * PAGE_SIZE + rows.length, counted: counted(kind, shown.length) })} onMove={move} />}
      </>}
    </div>
  );
}

/* Replies already saved this session, keyed by the message OBJECT (a stable
   reference in the cockpit's `messages` state across center-tab / mode switches).
   A WeakSet so it can't leak, and so a SaveArtifactButton that remounts (e.g. the
   user switches the center tab away and back) restores its 'saved' state instead
   of offering a second save that would duplicate the canvas element. */
const _savedMessages = new WeakSet<object>();

/* ── explicit save-response control (rendered per completed assistant reply) ──
   Never auto-fires: state machine idle → saving (click-locked) → saved /
   saved·truncated / error (retryable). Posts the exact unchanged canvas
   contract with the ACTUAL responding agent. */
function SaveArtifactButton({ message, onSaved, lang }: { message: any; onSaved?: () => void; lang?: string }) {
  const L = labels(lang);
  const [state, setState] = useState(() =>
    message && typeof message === 'object' && _savedMessages.has(message) ? 'saved' : 'idle');
  // idle | saving | saved | saved-trunc | error

  const save = () => {
    if (state === 'saving' || state === 'saved' || state === 'saved-trunc') return;
    const full = String((message && message.text) || '');
    if (!full) return;
    // Truncate on a code-point boundary so an astral char at the limit is never
    // split into a lone UTF-16 surrogate (which would poison the canvas store on
    // its UTF-8 write). Matches the backend's code-point [:4000] bound.
    const cps = Array.from(full);
    const truncated = cps.length > MARKDOWN_LIMIT;
    const body = truncated ? cps.slice(0, MARKDOWN_LIMIT).join('') : full;
    setState('saving');
    apiPost('/api/canvas/post', {
      agent: String((message && message.who) || 'jarvis'),
      type: 'markdown',
      payload: { title: 'Saved response', body },
      pinned: false,
    }).then(() => {
      if (message && typeof message === 'object') _savedMessages.add(message);
      setState(truncated ? 'saved-trunc' : 'saved');
      if (onSaved) onSaved();
    }).catch(() => setState('error'));
  };

  const label = state === 'saving' ? L.saving
    : state === 'saved' ? L.saved
    : state === 'saved-trunc' ? L.savedTrunc
    : state === 'error' ? L.saveError
    : L.save;
  const cls = 'art-save' + (state === 'saved' || state === 'saved-trunc' ? ' ok' : state === 'error' ? ' err' : '');
  return (
    <button className={cls} onClick={save} disabled={state === 'saving'}
      title={L.saveTitle} aria-label={L.saveTitle}>
      {label}
    </button>
  );
}

export { ArtifactsPanel, SaveArtifactButton };
