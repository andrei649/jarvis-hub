/* H243 — a slash line completes as it is typed: the command's name, then its arguments, from the
   hub's live catalog (POST /api/commands/complete), for whoever the chat would answer.

   Tab (or a click) takes the marked row, the arrow keys mark another, Esc closes the list. Enter
   sends what is typed, unless a row was marked with the arrow keys: then it takes that row. Only
   the word being typed is replaced, and nothing is run. A list is only shown for the line it was
   asked for; a hub that does not answer leaves the box as it was. */
import React, { useEffect, useId, useState } from 'react';
import { apiFetchOnce } from './api/client';
import { isNetworkedOrigin, loadOwnerSession, ownerSession } from './api/owner-session';

export const COMPLETE_PATH = '/api/commands/complete';
/** agents/core/command_completion.py MAX_LINE: a longer line is somebody writing. */
const MAX_LINE = 400;
const ASK_AFTER_MS = 120;

export type SlashItem = { value: string; description: string; kind: string; usage: string };

/** `line` with the word being typed replaced by `value`, ready for the next one. */
export function acceptWord(line: string, value: string): string {
  return `${line.replace(/\S*$/, '')}${value} `;
}

const asks = (line: string) => line.startsWith('/') && line.length <= MAX_LINE && !line.includes('\n');

async function read(line: string, agent: string | undefined, signal: AbortSignal): Promise<SlashItem[]> {
  if (isNetworkedOrigin() && !ownerSession()) await loadOwnerSession();     // a POST needs its CSRF token
  const res = await apiFetchOnce(COMPLETE_PATH, { method: 'POST', admin: true, body: { line, ...(agent && { agent }) }, signal });
  if (!res.ok) return [];
  const body = await res.json();
  return Array.isArray(body?.items) ? body.items.filter((item: any) => typeof item?.value === 'string' && item.value) : [];
}

export interface SlashCompletion {
  items: SlashItem[];
  active: number;
  listId: string;
  /** For the input: which row is marked. */
  activeId: string | undefined;
  /** True when the key was for the list; the input then does nothing with it. */
  onKey: (event: React.KeyboardEvent) => boolean;
  take: (value: string) => void;
}

export function useSlashComplete(line: string, onChange: (line: string) => void,
  { agent, on = true }: { agent?: string; on?: boolean } = {}): SlashCompletion {
  const listId = useId();
  const [found, setFound] = useState<{ line: string; agent?: string; items: SlashItem[] } | null>(null);
  const [marked, setMarked] = useState<{ line: string; at: number } | null>(null);
  const [closed, setClosed] = useState<string | null>(null);
  const wanted = on && asks(line);
  useEffect(() => {
    if (!wanted) return;
    const stop = new AbortController();
    const timer = setTimeout(() => {
      read(line, agent, stop.signal).catch(() => [])
        .then((items) => { if (!stop.signal.aborted) setFound({ line, agent, items }); });
    }, ASK_AFTER_MS);
    return () => { clearTimeout(timer); stop.abort(); };
  }, [wanted, line, agent]);
  const items = wanted && closed !== line && found?.line === line && found.agent === agent ? found.items : [];
  const chosen = marked?.line === line && marked.at < items.length;
  const active = chosen ? marked.at : 0;
  const take = (value: string) => onChange(acceptWord(line, value));
  const onKey = (event: React.KeyboardEvent) => {
    if (!items.length || event.nativeEvent.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return false;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      const step = event.key === 'ArrowDown' ? 1 : -1;
      setMarked({ line, at: chosen ? (active + step + items.length) % items.length : step > 0 && items.length > 1 ? 1 : step > 0 ? 0 : items.length - 1 });
    } else if (event.key === 'Tab' || (event.key === 'Enter' && chosen)) take(items[active].value);
    else if (event.key === 'Escape') setClosed(line);
    else return false;
    event.preventDefault();
    event.stopPropagation();
    return true;
  };
  return { items, active, listId, activeId: items.length ? `${listId}-${active}` : undefined, onKey, take };
}

/** The list over (or, with `below`, under) the input; its parent is positioned. */
export function SlashHints({ of, below = false }: { of: SlashCompletion; below?: boolean }) {
  const { items, active, listId, take } = of;
  useEffect(() => {
    const row = items.length ? document.getElementById(`${listId}-${active}`) : null;
    if (row && typeof row.scrollIntoView === 'function') row.scrollIntoView({ block: 'nearest' });
  }, [items, active, listId]);
  return (
    <>
      {items.length > 0 && <span role="status" data-visually-hidden="">Suggestions are listed. Tab takes the marked one.</span>}
      {items.length > 0 && <div role="listbox" id={listId} aria-label="slash command suggestions"
        style={{ position: 'absolute', ...(below ? { top: '100%', marginTop: 6 } : { bottom: '100%', marginBottom: 6 }), left: 0, zIndex: 25,
          maxHeight: 220, overflowY: 'auto', minWidth: 'min(280px, 100%)', maxWidth: '100%', padding: '4px 0', borderRadius: 8, background: 'var(--void-2)',
          border: '1px solid var(--panel-line)', fontSize: 'var(--n-fs-meta)' }}>
        {items.map((item, i) => (
          <div key={item.value} id={`${listId}-${i}`} role="option" aria-selected={i === active}
            onMouseDown={(e) => { e.preventDefault(); take(item.value); }}
            style={{ padding: '3px 10px', cursor: 'pointer', display: 'flex', gap: 10, alignItems: 'baseline', color: 'var(--ink-2)',
              background: i === active ? 'var(--panel-line)' : undefined }}>
            <span style={{ fontFamily: 'var(--font-mono)', color: i === active ? 'var(--accent-light)' : undefined, flex: 'none' }}>
              {item.value}{i === active ? '  ⇥' : ''}</span>
            {item.description && <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{item.description}</span>}
          </div>
        ))}
      </div>}
    </>
  );
}
