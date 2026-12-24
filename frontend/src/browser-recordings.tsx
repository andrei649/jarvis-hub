/* The videos of approved browser runs that the hub keeps in its data folder: the owner opens
   and deletes them here. The Operator panel asks for one with the box above its plan. */
import React, { useCallback, useEffect, useRef, useState } from 'react';

import { apiDelete, apiGet, apiGetBlob } from './api/client';
import { ConfirmAction, RISK_TIER } from './confirm';
import { note } from './panel-kit';
import { LABEL_STRONG } from './theme/type';
import { showDateTime } from './clock';

const FILE = /^run-[0-9]{1,18}-[0-9a-f]{8}\.webm$/;

interface Recording { file: string; bytes: number; saved_at: string }
interface RecordingsState { available: boolean; reason: string; detail: string; note: string; rows: Recording[] }

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const words = (value: unknown, limit: number) => (typeof value === 'string' ? value.slice(0, limit) : '');
const reasonOf = (error: unknown) => (error instanceof Error && error.message ? error.message.slice(0, 240) : 'request_failed');

export function videoSize(bytes: number): string {
  return bytes < 100_000 ? `${Math.max(1, Math.round(bytes / 1000))} KB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
}

/** The hub's answer, or null while it is unknown or not this person's to read. */
export function useBrowserRecordings() {
  const [state, setState] = useState<RecordingsState | null>(null);
  const live = useRef(true);
  const reload = useCallback(async () => {
    let next: RecordingsState | null = null;
    try {
      const raw = await apiGet('/api/browser/recordings', { admin: true });
      if (isRecord(raw) && Array.isArray(raw.recordings)) {
        next = {
          available: raw.available === true, reason: words(raw.reason, 64), detail: words(raw.detail, 300),
          note: words(raw.privacy_note, 600),
          rows: raw.recordings.filter((row): row is Recording => isRecord(row) && typeof row.file === 'string'
            && FILE.test(row.file) && typeof row.bytes === 'number' && typeof row.saved_at === 'string'),
        };
      }
    } catch { /* not the owner, or an older hub: nothing is offered */ }
    if (live.current) setState(next);
  }, []);
  useEffect(() => {
    live.current = true;
    void reload();
    return () => { live.current = false; };
  }, [reload]);
  return { state, reload };
}

export function BrowserRecordings({ recordings }: { recordings: ReturnType<typeof useBrowserRecordings> }) {
  const [open, setOpen] = useState<{ file: string; url: string } | null>(null);
  const [error, setError] = useState('');
  const url = useRef('');
  const show = (next: { file: string; url: string } | null) => {
    if (url.current) URL.revokeObjectURL(url.current);
    url.current = next?.url || '';
    setOpen(next);
  };
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; if (url.current) URL.revokeObjectURL(url.current); };
  }, []);

  const play = async (file: string) => {
    setError('');
    try {
      const blob = await apiGetBlob(`/api/browser/recordings/${file}`, { admin: true });
      if (live.current) show({ file, url: URL.createObjectURL(new Blob([blob], { type: 'video/webm' })) });
    } catch (e) { if (live.current) setError(`${file} could not be opened: ${reasonOf(e)}`); }
  };
  const remove = async (file: string) => {
    setError('');
    try {
      await apiDelete(`/api/browser/recordings/${file}`, { admin: true });
      if (open?.file === file) show(null);
    } catch (e) { setError(`${file} was not deleted: ${reasonOf(e)}`); }
    await recordings.reload();
  };

  const rows = recordings.state?.rows ?? [];
  if (!rows.length && !error) return null;
  return (
    <section aria-label="Browser recordings" style={{ ...note, marginTop: 8 }}>
      <strong style={LABEL_STRONG}>Browser recordings</strong>
      {error && <div role="alert" style={{ color: 'var(--red)' }}>{error}</div>}
      <ul style={{ margin: '5px 0', paddingLeft: 18 }}>
        {rows.map((row) => (
          <li key={row.file} style={{ overflowWrap: 'anywhere' }}>
            {row.file} · {videoSize(row.bytes)} · <time dateTime={row.saved_at}>{showDateTime(row.saved_at)}</time>{' '}
            {open?.file === row.file
              ? <button className="tool-btn" type="button" aria-label={`close ${row.file}`} onClick={() => show(null)}>close</button>
              : <button className="tool-btn" type="button" aria-label={`open ${row.file}`} onClick={() => { void play(row.file); }}>open</button>}{' '}
            <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="delete" ariaLabel={`delete ${row.file}`} armedLabel="confirm delete"
              repeatConfirms={false} onConfirm={() => remove(row.file)} />
            {open?.file === row.file && <video controls src={open.url} aria-label={`video ${row.file}`}
              style={{ display: 'block', width: '100%', marginTop: 6 }} />}
          </li>
        ))}
      </ul>
    </section>
  );
}
