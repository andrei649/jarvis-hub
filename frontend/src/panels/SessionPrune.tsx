/* H141 — delete several chats at once: a review first, then a confirmation that covers
   exactly what the review showed, then an undo.

   The hub does the judging. `POST /sessions/prune/review` answers which chats a selection or
   a rule means, each with a revision; `POST /sessions/prune` deletes those and refuses the
   whole request (409, nothing deleted by it) when one of them changed since. Every chat is backed
   up before it goes, and `POST /sessions/deleted/{set}/restore` brings a delete back. If the
   answer to a delete is lost, or a chat could not be deleted or only in part, "try again"
   sends the same request, which goes on where the first one stopped and deletes nothing else.
   A continued chat that lost some of its parts is called that, never "not deleted".

   H438 — a rule is the filter the hub shares between its list, its stats and this review
   (agents/core/session_filter.py). The review can also put its chats in the archive instead.
   H218 — "erase for good" asks for an approval to erase the kept copies of a delete; nothing
   goes before the owner accepts that card. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { refusalReason } from '../panel-kit';
import { showDate } from '../clock';

export type PruneSelection = { session_ids: string[] } | {
  older_than_days?: number; empty_only?: true; visitors?: true; source?: string; archived?: 'active' | 'archived';
  title?: string; model?: string; provider?: string; telegram?: 'only' | 'hide'; min_cost_usd?: number; max_cost_usd?: number;
  min_tokens?: number; max_tokens?: number; min_tool_calls?: number; max_tool_calls?: number };
type Chat = { session_id: string; title: string; revision: string; turns: number; last_activity: string | null;
  source: string; archived: boolean; pinned: boolean; scheduled: boolean; sessions: number; empty: boolean };
type Left = { session_id: string; title?: string; reason: string; detail?: string };
/** A chat a delete did not finish: `sessions` of its `parts` are gone. */
type Stopped = Left & { sessions: number; parts: number };
type Changed = { reason: 'changed'; changed: Stopped[]; left: string[]; set_id: string | null };
type Review = { chats: Chat[]; total: number; more: number; skipped: Left[]; skipped_total: number;
  undo: { kept_until_newer_deletes: number } };
type Pruned = { ok: boolean; set_id: string | null; deleted: { session_id: string; title: string }[]; failed: Stopped[];
  undo: { kept_until_newer_deletes: number } };
type DeletedSet = { set_id: string; conversations: number; titles: string[]; deleted_at: string; back: boolean;
  other_version?: boolean; readable: boolean };
type Restored = { ok: boolean; restored: { session_id: string; title: string; existing: boolean; other_version?: boolean; recall: number | null }[]; failed: Left[] };

const WHY: Record<string, string> = {
  in_use: 'open now', pinned: 'pinned', scheduled: 'has a schedule or a running task', not_found: 'not found',
  changed: 'changed since the review', session_busy: 'busy with a turn', backup_failed: 'its backup could not be written',
  recall_unavailable: 'long-term recall did not answer', store_unavailable: 'the chat store did not answer',
  unreadable: 'it cannot be read', files_left: 'a saved file could not be removed',
  other_version: 'a different version of this chat is open; delete that one first, then bring this one back', id_in_use: 'another chat has its id now',
  imported_again: 'the same chat was imported again since', parent_missing: 'the chat it continues is gone',
  copy_unreadable: 'its kept copy cannot be read',
};
export const whyLeft = (row: Left) => row.detail || WHY[row.reason] || row.reason;
const stopped = (row: Stopped) => {
  const name = row.title || row.session_id;
  if (!row.sessions) return `Not deleted: ${name} (${whyLeft(row)})`;
  return row.sessions === row.parts ? `Deleted, with something left: ${name} (${whyLeft(row)})`
    : `Partly deleted: ${name}, ${row.sessions} of ${row.parts} parts (${whyLeft(row)})`;
};
/** The rest of the shared filter: the request field, its label, and whether it is a number. */
const MORE: [keyof Exclude<PruneSelection, { session_ids: string[] }>, string, 'text' | 'whole' | 'money'][] = [
  ['title', 'Title holds', 'text'], ['model', 'Model', 'text'], ['provider', 'Provider', 'text'],
  ['min_cost_usd', 'Cost at least $', 'money'], ['max_cost_usd', 'Cost at most $', 'money'],
  ['min_tokens', 'Tokens at least', 'whole'], ['max_tokens', 'Tokens at most', 'whole'],
  ['min_tool_calls', 'Tool calls at least', 'whole'], ['max_tool_calls', 'Tool calls at most', 'whole'],
];
/** The typed fields as the hub reads them; null when a number is not one. */
export function moreFilter(typed: Record<string, string>): Record<string, string | number> | null {
  const out: Record<string, string | number> = {};
  for (const [name, , kind] of MORE) {
    const text = (typed[name] || '').trim();
    if (!text) continue;
    if (kind !== 'text' && !(kind === 'whole' ? /^\d{1,12}$/ : /^\d{1,9}(\.\d{1,6})?$/).test(text)) return null;
    out[name] = kind === 'text' ? text : Number(text);
  }
  return out;
}
const chatCount = (n: number) => `${n} chat${n === 1 ? '' : 's'}`;
const small = { fontSize: 'var(--n-fs-meta)' } as const;
const quiet = { ...small, color: 'var(--ink-2)' } as const;

/** A UUID also on a plain-http address, where `crypto.randomUUID` does not exist. */
export function requestId(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const b = globalThis.crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const hex = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export const restorePath = (setId: string) => `/sessions/deleted/${encodeURIComponent(setId)}/restore`;

function when(value: string | null): string {
  const at = value ? new Date(value) : null;
  return at && Number.isFinite(at.getTime()) ? showDate(at) : 'unknown';
}

type Props = {
  chosen: string[];            // the ticked chats that are visible now
  disabled: boolean;
  onOpen: (open: boolean) => void;       // a review or a rule form is on screen
  onChanged: () => void;                 // chats went or came back: the list is stale
};

export function SessionPrune({ chosen, disabled, onOpen, onChanged }: Props) {
  const [rule, setRule] = useState(false);
  const [days, setDays] = useState('90');
  const [source, setSource] = useState('');
  const [only, setOnly] = useState<'' | 'active' | 'archived'>('');
  const [visitors, setVisitors] = useState(false);
  const [telegram, setTelegram] = useState<'' | 'only' | 'hide'>('');
  const [more, setMore] = useState<Record<string, string>>({});
  const [erasing, setErasing] = useState('');     // the set whose erasing waits to be confirmed
  const [asked, setAsked] = useState<PruneSelection | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const [sent, setSent] = useState<{ request_id: string; chats: { session_id: string; revision: string }[] } | null>(null);
  const [lost, setLost] = useState(false);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [result, setResult] = useState<Pruned | null>(null);
  const [sets, setSets] = useState<DeletedSet[] | null>(null);
  const [back, setBack] = useState<Restored | null>(null);
  const [said, setSaid] = useState('');
  const running = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const open = rule || !!review || !!busy;
  useEffect(() => { onOpen(open); }, [open, onOpen]);

  const run = async (name: string, work: () => Promise<void>, failed: string) => {
    if (running.current) return;
    running.current = true;
    setBusy(name); setError(''); setSaid('');
    try { await work(); }
    catch (err: any) { if (mounted.current) setError(`${failed} · ${refusalReason(err, 'the hub did not answer')}`); }
    finally { running.current = false; if (mounted.current) setBusy(''); }
  };
  const close = () => { setRule(false); setReview(null); setAsked(null); setSent(null); setLost(false); setError(''); setNote(''); };
  const ask = (selection: PruneSelection, why = '') => run('review', async () => {
    setResult(null); setBack(null); setNote(why); setLost(false);
    const answer = await apiPost<Review>('/sessions/prune/review', selection, { admin: true });
    if (!mounted.current) return;
    if (!Array.isArray(answer?.chats) || !Array.isArray(answer?.skipped)) throw new Error('invalid review');
    setAsked(selection); setReview(answer); setRule(false);
    setSent({ request_id: requestId(), chats: answer.chats.map(({ session_id, revision }) => ({ session_id, revision })) });
  }, 'not reviewed');
  const remove = async () => {
    if (!sent?.chats.length || !asked) return;
    let changed: Changed | null = null;
    await run('delete', async () => {
      let answer: any;
      try {
        answer = await apiPost('/sessions/prune', { confirm: 'DELETE', ...sent },
          { admin: true, accept: (status) => status === 409 });
      } catch (err: any) {
        // Without a status there was no answer at all: the hub may be deleting right now.
        if (mounted.current && !err?.status) setLost(true);
        throw err;
      }
      if (!mounted.current) return;
      if (answer?.reason === 'changed') { changed = answer; return; }
      if (!Array.isArray(answer?.deleted) || !Array.isArray(answer?.failed)) throw new Error('invalid answer');
      setResult(answer); setReview(null); setLost(false); setNote(''); setSets(null);
      onChanged();
    }, 'not confirmed');
    if (!changed || !mounted.current) return;
    const { set_id, left } = changed as Changed;
    if (!set_id) { await ask(asked, 'A chat changed after the review, so nothing was deleted. This is the list as it is now.'); return; }
    // An earlier try of this request deleted something: the ticked ids may be gone, their other parts not.
    setSets(null); onChanged();
    const why = 'A chat changed after the review, so nothing more was deleted. What went before that is under "recently deleted".';
    if ('session_ids' in asked && !left.length) { close(); setResult(null); setError(why); return; }
    await ask('session_ids' in asked ? { session_ids: left } : asked, `${why} This is what is here now.`);
  };
  const archiveThem = () => run('archive', async () => {
    const chats = (review?.chats || []).filter((chat) => !chat.archived);
    const left: string[] = [];
    for (const chat of chats) {
      try { await apiPost(`/sessions/${encodeURIComponent(chat.session_id)}/archive`); }
      catch (err: any) {
        if (!err?.status) { if (mounted.current) onChanged(); throw err; }
        left.push(`${chat.title || chat.session_id} (${refusalReason(err, 'refused')})`);
      }
    }
    if (!mounted.current) return;
    close(); onChanged();
    setSaid(`Archived ${chatCount(chats.length - left.length)}. They are under archived, and nothing was deleted.`);
    if (left.length) setError(`not archived · ${left.join(', ')}`);
  }, 'not all archived');
  const erase = (setId: string) => run(`erase ${setId}`, async () => {
    const answer = await apiPost<{ pending: string }>(`/sessions/deleted/${encodeURIComponent(setId)}/purge`, {}, { admin: true });
    if (!mounted.current) return;
    if (!answer?.pending) throw new Error('invalid answer');
    setErasing('');
    setSaid(`Nothing is erased yet. Request ${answer.pending} waits in the Decision Inbox; when you accept it, this delete cannot be undone.`);
  }, 'not asked');
  const showSets = () => run('sets', async () => {
    const answer = await apiGet<{ sets: DeletedSet[] }>('/sessions/deleted', { admin: true });
    if (mounted.current) setSets(Array.isArray(answer?.sets) ? answer.sets : []);
  }, 'not listed');
  const undo = (setId: string) => run(setId, async () => {
    const answer = await apiPost<Restored>(restorePath(setId), {}, { admin: true });
    if (!mounted.current) return;
    if (!Array.isArray(answer?.restored) || !Array.isArray(answer?.failed)) throw new Error('invalid answer');
    setBack(answer); setResult(null);
    setSets((previous) => previous && previous.map((s) => s.set_id === setId && answer.ok ? { ...s, back: true } : s));
    onChanged();
  }, 'not undone');

  const dayCount = Number(days);
  const filter = moreFilter(more);
  const narrowed = !!filter && (Object.keys(filter).length > 0 || !!telegram);
  // Without another filter a rule needs its days; "every chat" is never one click away.
  const badDays = days === '' ? !narrowed && !source : !/^\d+$/.test(days) || dayCount < 1 || dayCount > 36500;
  const blocked = disabled || !!busy;
  const undoLine = (keep: number) => `Undo works until ${keep} newer delete${keep === 1 ? ' is' : 's are'} made.`;
  return <section aria-label="Delete several chats" style={{ marginBottom: 6, overflowWrap: 'anywhere' }}>
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
      <button className="tool-btn" disabled={blocked || !chosen.length} onClick={() => void ask({ session_ids: chosen })}>
        delete selected{chosen.length ? ` (${chosen.length})` : ''}…</button>
      <button className="tool-btn" disabled={blocked} onClick={() => void ask({ empty_only: true })}>delete empty chats…</button>
      <button className="tool-btn" disabled={blocked} aria-expanded={rule} onClick={() => { close(); setRule(!rule); }}>delete old chats…</button>
      <button className="tool-btn" disabled={!!busy} aria-expanded={!!sets} onClick={() => sets ? setSets(null) : void showSets()}>recently deleted…</button>
    </div>
    {rule && <div role="group" aria-label="Which old chats" style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginTop: 5 }}>
      <label style={small}>Not used for <input aria-label="Days without use" type="number" min="1" max="36500" value={days}
        aria-invalid={badDays} onChange={(event) => setDays(event.target.value)} style={{ width: '5em' }} /> days</label>
      <label style={small}>From <select aria-label="Source of old chats" value={source} onChange={(event) => setSource(event.target.value)}>
        <option value="">any source</option>
        {['native', 'hermes', 'claude', 'codex', 'nerva'].map((name) => <option key={name} value={name}>{name}</option>)}
      </select></label>
      <label style={small}>In <select aria-label="Where old chats are" value={only} onChange={(event) => setOnly(event.target.value as typeof only)}>
        <option value="">chats and archived</option><option value="active">chats</option><option value="archived">archived</option>
      </select></label>
      <label style={small}>Of <select aria-label="Whose old chats" value={visitors ? 'visitors' : ''} onChange={(event) => setVisitors(!!event.target.value)}>
        <option value="">yours</option><option value="visitors">visitors</option>
      </select></label>
      <label style={small}>Telegram <select aria-label="Telegram in old chats" value={telegram} onChange={(event) => setTelegram(event.target.value as typeof telegram)}>
        <option value="">with or without</option><option value="only">only with</option><option value="hide">only without</option>
      </select></label>
      <details style={{ ...small, flexBasis: '100%' }}>
        <summary>More filters</summary>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 4 }}>
          {MORE.map(([name, label, kind]) => <label key={name}>{label} <input aria-label={label} value={more[name] || ''} maxLength={256}
            inputMode={kind === 'text' ? 'text' : 'decimal'} onChange={(event) => setMore({ ...more, [name]: event.target.value })}
            style={{ width: kind === 'text' ? '10em' : '6em' }} /></label>)}
        </div>
        <div style={quiet}>Every filter given must hold. “At most” never takes a chat whose cost, tokens or tool calls are not all recorded, such as an imported one.</div>
      </details>
      <button className="tool-btn" disabled={blocked || badDays || !filter} onClick={() => void ask({ ...(days === '' ? {} : { older_than_days: dayCount }),
        ...(source ? { source } : {}), ...(only ? { archived: only } : {}), ...(telegram ? { telegram } : {}), ...(visitors ? { visitors: true as const } : {}), ...filter })}>review</button>
      <button className="tool-btn" onClick={close}>cancel</button>
    </div>}
    {(busy === 'review' || busy === 'delete' || busy === 'archive') && <div role="status" style={small}>{busy === 'review' ? 'Checking which chats…' : busy === 'archive' ? 'Archiving…' : 'Deleting…'}</div>}
    {review && busy !== 'review' && <div role="group" aria-label="Review before deleting" style={{ marginTop: 6, borderTop: '1px solid var(--panel-line)', paddingTop: 6 }}>
      {note && <div role="status" style={{ ...small, color: 'var(--amber)' }}>{note}</div>}
      <div style={{ fontSize: 'var(--n-fs-label)' }}>
        {review.chats.length ? `${chatCount(review.chats.length)} will be deleted` : 'No chat matches'}
        {review.more > 0 && ` · ${review.more} more match; delete these first, then look again`}
      </div>
      <ul style={{ ...small, maxHeight: 240, overflow: 'auto', margin: '4px 0', paddingLeft: 16 }}>
        {review.chats.map((chat) => <li key={chat.session_id} title={chat.session_id}>
          {chat.title || chat.session_id} · {chat.empty ? 'empty' : `${chat.turns} messages`} · last used {when(chat.last_activity)}
          {chat.sessions > 1 && ` · ${chat.sessions} parts`}{chat.archived && ' · archived'}{chat.scheduled && ' · has a schedule'}
          {chat.pinned && <strong style={{ color: 'var(--amber)' }}> · pinned</strong>}
        </li>)}
      </ul>
      {review.skipped.length > 0 && <div style={quiet}>
        Kept: {review.skipped.slice(0, 5).map((row) => `${row.title || row.session_id} (${whyLeft(row)})`).join(', ')}
        {review.skipped_total > 5 && ` and ${review.skipped_total - 5} more`}.
      </div>}
      {review.chats.length > 0 && <div style={quiet}>
        Each chat is backed up before it is deleted. {undoLine(review.undo.kept_until_newer_deletes)}
      </div>}
      {lost && <div role="alert" style={small}>The hub did not answer, so the chats may be deleted already. Trying again finishes the same delete and nothing else.</div>}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 5 }}>
        {review.chats.length > 0 && <button className="tool-btn" disabled={blocked} style={{ color: 'var(--red)' }} onClick={() => void remove()}>
          {lost ? 'try again' : `confirm: delete ${chatCount(review.chats.length)}`}</button>}
        {!lost && review.chats.some((chat) => !chat.archived) && <button className="tool-btn" disabled={blocked} onClick={() => void archiveThem()}>archive them instead</button>}
        <button className="tool-btn" disabled={!!busy} onClick={() => { if (lost) onChanged(); close(); }}>{review.chats.length ? 'keep them' : 'close'}</button>
      </div>
    </div>}
    {result && <div role="status" style={{ ...small, marginTop: 5 }}>
      Deleted {chatCount(result.deleted.length)}.
      {result.set_id && <> <button className="tool-btn" disabled={!!busy} onClick={() => void undo(result.set_id as string)}>undo</button>
        {' '}{undoLine(result.undo.kept_until_newer_deletes)}</>}
      {result.failed.map((row) => <div key={row.session_id} style={{ color: 'var(--red)' }}>{stopped(row)}</div>)}
      {result.failed.length > 0 && <button className="tool-btn" disabled={blocked} onClick={() => void remove()}>try the rest again</button>}
    </div>}
    {back && <div role="status" style={{ ...small, marginTop: 5 }}>
      {back.restored.length > 0 && `${chatCount(back.restored.length)} back in place.`}
      {back.restored.some((row) => row.recall === null) && ' Their long-term recall entries did not come back.'}
      {back.restored.some((row) => row.other_version) && ' A part that is open in a different version was left as it is.'}
      {back.failed.map((row) => <div key={row.session_id} style={{ color: 'var(--red)' }}>Not back: {row.session_id} ({whyLeft(row)})</div>)}
    </div>}
    {sets && <div role="group" aria-label="Recently deleted chats" style={{ ...small, marginTop: 5 }}>
      {!sets.length && 'No deleted chats are kept.'}
      {sets.map((set) => <div key={set.set_id} style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', padding: '2px 0' }}>
        <span>{when(set.deleted_at)} · {chatCount(set.conversations)}: {set.titles.join(', ')}{set.conversations > set.titles.length ? ' …' : ''}</span>
        {set.back ? <span style={quiet}>back already</span>
          : <button className="tool-btn" disabled={!!busy} aria-label={`bring back ${set.titles.join(', ') || set.set_id}`}
              onClick={() => void undo(set.set_id)}>{busy === set.set_id ? 'bringing back…' : 'bring back'}</button>}
        {!set.back && set.other_version && <span style={quiet}>a different version is open</span>}
        {!set.readable && <span style={{ color: 'var(--red)' }}>a copy cannot be read</span>}
        {erasing === set.set_id
          ? <><button className="tool-btn" disabled={!!busy} style={{ color: 'var(--red)' }} onClick={() => void erase(set.set_id)}>ask to erase the copies</button>
              <button className="tool-btn" disabled={!!busy} onClick={() => setErasing('')}>keep</button></>
          : <button className="tool-btn" disabled={!!busy} aria-label={`erase ${set.titles.join(', ') || set.set_id} for good`} onClick={() => setErasing(set.set_id)}>erase for good…</button>}
      </div>)}
    </div>}
    {said && <div role="status" style={{ ...small, marginTop: 5 }}>{said}</div>}
    {error && <div role="alert" style={{ ...small, color: 'var(--red)', marginTop: 4 }}>{error}</div>}
  </section>;
}
