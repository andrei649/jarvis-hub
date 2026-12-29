import { appUrl } from '../base-path';
import React, { useEffect, useRef, useState } from 'react';
import { getToken, namedWrite } from '../api/client';
import { pageOriginHeaders } from '../api/page-origin';
import { fetchInTime, readLimit } from '../api/read-limit';
import { saveAs } from '../native-files';

export type BinaryItem = { id: string; mime: string; size: number; agent: string; pinned: boolean; created_at?: number; validation?: 'on_download'; filename?: string };
const LIMIT = 16 * 1024 * 1024;
const ENDING: Record<string, string> = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif', 'application/pdf': 'pdf',
  'audio/mpeg': 'mp3', 'audio/wav': 'wav', 'audio/ogg': 'ogg', 'video/mp4': 'mp4', 'video/webm': 'webm', 'video/quicktime': 'mov' };
/** `until`: how long the time limit of a read counts (read-limit.ts). */
async function request(path: string, init: RequestInit = {}, until: 'end' | 'start' | 'quiet' = 'end') {
  const token = getToken();
  const all: RequestInit = { ...init, headers: token ? { 'X-User-Token': token } : pageOriginHeaders(),
    credentials: 'same-origin', redirect: 'error', cache: 'no-store' };
  const response = await (init.method ? namedWrite(init.method, path, fetch(appUrl(path), all))
    : fetchInTime(appUrl(path), all, readLimit(path), until));
  if (!response.ok) throw new Error(`Attachment request failed (${response.status})`);
  return response;
}
/** A picture up to this size is loaded by a grid as soon as its card is seen; a larger one waits for a click. */
const SHOWN_AT_ONCE = 4 * 1024 * 1024;
const AT_A_TIME = 4;
let loading = 0;
const waiting: (() => void)[] = [];
/** At most a few previews load at the same time, so a page of pictures does not hold up the hub. */
async function inTurn(work: () => Promise<void>) {
  if (loading >= AT_A_TIME) await new Promise<void>((resolve) => { waiting.push(resolve); });
  loading += 1;
  try { await work(); } finally { loading -= 1; waiting.shift()?.(); }
}

type DocumentText = { page_count: number | null; pages: { page: number | null; text: string }[]; truncated: boolean };
/** The words of a PDF, page by page. They are text here: nothing in the document runs. */
function PdfText({ id }: { id: string }) {
  const [read, setRead] = useState<DocumentText | null>(null);
  const [problem, setProblem] = useState('');
  const [at, setAt] = useState(0);
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    setProblem('');
    const controller = new AbortController();
    request(`/api/artifacts/${encodeURIComponent(id)}/text`, { signal: controller.signal })
      .then(async (response) => { const found = await response.json(); if (!controller.signal.aborted) setRead(found); })
      .catch((e) => { if (!controller.signal.aborted) setProblem(String(e?.message || e)); });
    return () => controller.abort();
  }, [id, turn]);
  if (problem) return <p role="alert">Not shown: {problem}. You can save it and open it. <button className="tool-btn" onClick={() => setTurn(turn + 1)}>Try again</button></p>;
  if (!read) return <p role="status">Reading the document…</p>;
  const pages = Array.isArray(read.pages) ? read.pages : [];
  if (!pages.length) return <p role="status">{read.page_count ?? 0} page{read.page_count === 1 ? '' : 's'} without text, perhaps a scan. Save it to look at it.</p>;
  const page = pages[Math.min(at, pages.length - 1)];
  return <div role="group" aria-label="Text of the document">
    <pre className="art-doc" tabIndex={0} aria-label={`Page ${page.page}`}>{page.text}</pre>
    <div className="art-actions">
      <button className="tool-btn" disabled={at === 0} onClick={() => setAt(at - 1)}>Page before</button>
      <span>page {page.page} of {read.page_count}{read.truncated ? ' · only the first part is shown' : ''}</span>
      <button className="tool-btn" disabled={at >= pages.length - 1} onClick={() => setAt(at + 1)}>Page after</button>
    </div>
  </div>;
}

/** `atOnce`: in a grid, a picture shows itself when its card is seen. */
export function BinaryCard({ item, refresh, atOnce = false }: { item: BinaryItem; refresh: () => void; atOnce?: boolean }) {
  const card = useRef<HTMLElement | null>(null);
  const [reading, setReading] = useState(false);
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const previewRequest = useRef<AbortController | null>(null);
  const previewURL = useRef('');
  useEffect(() => () => {
    previewRequest.current?.abort();
    previewRequest.current = null;
    if (previewURL.current) URL.revokeObjectURL(previewURL.current);
    previewURL.current = '';
  }, []);
  const load = async () => {
    if (previewRequest.current) return;
    const controller = new AbortController();
    previewRequest.current = controller;
    const current = () => previewRequest.current === controller && !controller.signal.aborted;
    setBusy(true); setError('');
    try {
      const response = await request(`/api/artifacts/${encodeURIComponent(item.id)}/blob`, { signal: controller.signal }, 'quiet');
      if (!current()) return;
      if (Number(response.headers.get('content-length')) > LIMIT) throw new Error('Attachment too large');
      const blob = await response.blob();
      if (!current()) return;
      if (blob.size > LIMIT || blob.type !== item.mime) throw new Error('Invalid attachment response');
      if (previewURL.current) URL.revokeObjectURL(previewURL.current);
      previewURL.current = URL.createObjectURL(blob);
      setUrl(previewURL.current);
    } catch (e) { if (current()) setError(String(e)); }
    finally {
      if (current()) { previewRequest.current = null; setBusy(false); }
    }
  };
  useEffect(() => {
    if (!atOnce || !item.mime.startsWith('image/') || !(item.size <= SHOWN_AT_ONCE) || !card.current) return undefined;
    let seen = false; let gone = false;
    const show = () => { if (!seen) { seen = true; void inTurn(async () => { if (!gone) await load(); }); } };
    if (typeof IntersectionObserver !== 'function') { show(); return () => { gone = true; }; }
    const watch = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) { watch.disconnect(); show(); } });
    watch.observe(card.current);
    return () => { gone = true; watch.disconnect(); };
  }, [item.id, atOnce]);  // eslint-disable-line react-hooks/exhaustive-deps
  const save = async () => {
    setError('');
    try {
      await saveAs(item.filename || `${item.id}.${ENDING[item.mime] || 'bin'}`, () => request(`/api/artifacts/${encodeURIComponent(item.id)}/blob`, {}, 'start'));
    } catch (e) { setError(String(e)); }
  };
  const mutate = async (pin: boolean) => {
    setBusy(true); setError('');
    try {
      await request(`/api/artifacts/${encodeURIComponent(item.id)}${pin ? `/pin?pinned=${!item.pinned}` : ''}`, { method: pin ? 'POST' : 'DELETE' });
      refresh();
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  };
  return <article className="art-card" ref={card} data-type={item.mime.split('/')[0]}>
    <div>{item.mime} · {item.size} bytes</div>
    {item.validation === 'on_download' && <small>Content is validated when loaded.</small>}<small>{item.agent} · {item.id}</small>
    {url && item.mime.startsWith('image/') && <img src={url} alt="Attached image" className="art-img" />}
    {url && item.mime.startsWith('audio/') && <audio controls src={url} />}
    {url && item.mime.startsWith('video/') && <video controls src={url} />}
    {reading && <PdfText id={item.id} />}
    <div className="art-actions" style={{ flexWrap: 'wrap' }}>
      {item.mime === 'application/pdf' && <button className="tool-btn" aria-expanded={reading} onClick={() => setReading(!reading)}>{reading ? 'Hide text' : 'Show text'}</button>}
      {url ? <a className="tool-btn" href={url} download={item.filename || item.id}>Download attachment</a> : <button className="tool-btn" disabled={busy} onClick={load}>Load attachment</button>}
      <button className="tool-btn" disabled={busy} onClick={() => { void save(); }}>Save attachment as…</button>
    {item.id.startsWith('ba-') && <button className="tool-btn" disabled={busy} onClick={() => mutate(true)}>{item.pinned ? 'Unpin attachment' : 'Pin attachment'}</button>}
    {item.id.startsWith('ba-') && <button className="tool-btn" disabled={busy} onClick={() => mutate(false)}>Delete attachment</button>}
    </div>
    {error && <div role="alert">{error}</div>}
  </article>;
}
/** The attachments and the control that adds one. With `onItems` the caller lists them itself. */
export function BinaryArtifacts({ onItems, refreshKey }: { onItems?: (items: BinaryItem[], refresh: () => void) => void; refreshKey?: number }) {
  const [items, setItems] = useState<BinaryItem[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const refresh = async () => {
    try {
      const data = await (await request('/api/artifacts')).json();
      const found: BinaryItem[] = Array.isArray(data.items) ? data.items : [];
      setEnabled(data.enabled === true); setItems(found); setError('');
      onItems?.(found, () => { void refresh(); });
    } catch { setError('Could not load binary attachments.'); }
    finally { setLoading(false); }
  };
  useEffect(() => { void refresh(); }, [refreshKey]);  // eslint-disable-line react-hooks/exhaustive-deps
  const upload = async (file?: File) => {
    if (!file) return;
    if (file.size > LIMIT) { setError('Attachment exceeds 16 MiB.'); return; }
    setBusy(true); setError('');
    const body = new FormData(); body.append('file', file);
    try { await request('/api/artifacts', { method: 'POST', body }); await refresh(); }
    catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  };
  return <section aria-label="Binary attachments">
    {loading ? <p>Loading attachments…</p> : enabled ? <>
      <label>Attach file <input aria-label="Attach file" type="file" disabled={busy}
        accept="image/png,image/jpeg,image/webp,image/gif,application/pdf,audio/mpeg,audio/wav,audio/ogg,video/mp4,video/webm"
        onChange={e => { void upload(e.target.files?.[0]); e.target.value = ''; }} /></label>
      {!onItems && !items.length && <p>No binary attachments yet.</p>}
      {!onItems && items.map(item => <BinaryCard key={item.id} item={item} refresh={refresh} />)}
    </> : !error && <p>Binary attachments are disabled. Enable JARVIS_BINARY_ARTIFACTS on the hub.</p>}
    {error && <p role="alert">{error} <button onClick={refresh}>Retry attachments</button></p>}
  </section>;
}

export async function downloadMediaBundle(ids: string[]) {
  const token = getToken();
  const response = await namedWrite('POST', '/api/media/export', fetch(appUrl('/api/media/export'), {method:'POST', credentials:'same-origin', redirect:'error', cache:'no-store', headers:{'Content-Type':'application/json', ...(token ? {'X-User-Token':token} : {})}, body:JSON.stringify({ids})}));
  if (!response.ok) throw new Error(`Export failed (${response.status})`);
  const blob = await response.blob();
  if (blob.size > 129 * 1024 * 1024 || blob.type !== 'application/zip') throw new Error('Invalid export response');
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a'); link.href = url; link.download = 'nerva-media.zip'; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
