import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost, apiPut } from '../api/client';
import { showStamp } from '../clock';

type Project = { id: string; title: string };
type Review = { session_id: string; revision: string; source: string; project_id: string | null;
  projects: Project[]; members: { session_id: string; project_id: string | null }[];
  turns: { turn: number; role: 'user' | 'assistant'; content: string; agent_id: string | null; timestamp: string;
    images?: number; tools?: number }[];
  earlier_turns?: number; next_turn?: number; incomplete?: boolean;
  branch_from: null | { session_id: string; through_turn: number; source: string } };
export type BranchReceipt = { session_id: string; session_instance?: string; source_session_id: string; through_turn: number;
  project_id: string | null; turn_count: number; existing: boolean };

const id = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(value);
const projectId = (value: unknown): value is string | null => value === null || id(value);
const revision = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const source = (value: unknown) => ['native', 'nerva', 'hermes', 'codex', 'claude'].includes(String(value));

export function validBranchReview(value: any, sid: string): value is Review {
  if (!value || value.session_id !== sid || !revision(value.revision) || !source(value.source)
    || !projectId(value.project_id) || !Array.isArray(value.projects) || !Array.isArray(value.members)
    || !Array.isArray(value.turns) || value.turns.length > 100
    || JSON.stringify(value).length > 2 * 1024 * 1024) return false;
  const projectIds = new Set<string>();
  if (!value.projects.every((p: any) => {
    if (!id(p?.id) || typeof p.title !== 'string' || !p.title.trim() || projectIds.has(p.id)) return false;
    projectIds.add(p.id); return true;
  })) return false;
  const memberIds = new Set<string>();
  if (!value.members.length || !value.members.every((m: any) => {
    if (!id(m?.session_id) || !projectId(m.project_id) || memberIds.has(m.session_id)) return false;
    memberIds.add(m.session_id); return true;
  }) || !memberIds.has(sid)) return false;
  let last = -1;
  if (!value.turns.every((t: any) => {
    if (!Number.isSafeInteger(t?.turn) || t.turn < 0 || t.turn <= last || !['user', 'assistant'].includes(t.role)
      || typeof t.content !== 'string' || t.content.length > 2 * 1024 * 1024
      || (t.agent_id !== null && typeof t.agent_id !== 'string') || typeof t.timestamp !== 'string') return false;
    last = t.turn; return true;
  })) return false;
  if (![value.earlier_turns, value.next_turn].every(n => n === undefined || (Number.isSafeInteger(n) && n > 0))) return false;
  return value.branch_from === null || (id(value.branch_from?.session_id)
    && Number.isSafeInteger(value.branch_from.through_turn) && value.branch_from.through_turn >= 0
    && source(value.branch_from.source));
}

function validReceipt(value: any, sid: string, turn: number, project: string | null, count: number | null | undefined): value is BranchReceipt {
  return id(value?.session_id) && value.session_id !== sid && value.source_session_id === sid
    && value.through_turn === turn && value.project_id === project
    && Number.isSafeInteger(value.turn_count) && value.turn_count > 0 && value.turn_count <= turn + 1
    && (count === null ? value.existing === true : count === undefined || value.turn_count === count) && typeof value.existing === 'boolean';
}

type BranchRequest = { revision: string; through_turn: number; project_id: string | null; request_id: string };
const pendingKey = (sid: string) => `nerva.branch.pending.${sid}`;
function savedRequest(sid: string): BranchRequest | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(pendingKey(sid)) || 'null');
    return revision(value?.revision) && Number.isSafeInteger(value?.through_turn) && value.through_turn >= 0
      && projectId(value?.project_id) && typeof value.request_id === 'string'
      && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.request_id) ? value : null;
  } catch { return null; }
}

const REFUSALS = new Set(['owner_required', 'admin_required', 'session_not_found', 'source_busy',
  'session_busy', 'invalid_history', 'transcript_too_large', 'branch_unavailable',
  'review_changed', 'project_missing', 'invalid_turn']);
const reason = (error: any) => REFUSALS.has(error?.body?.error) ? error.body.error : 'unavailable';

export function SessionBranch({ sid, instance, onBranch, onMove }: { sid: string; instance?: string;
  onBranch: (receipt: BranchReceipt) => void; onMove?: (result: { session_id: string; project_id: string | null; moved: number }) => void }) {
  const [review, setReview] = useState<Review | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [turn, setTurn] = useState<number | null>(null);
  const [branchProject, setBranchProject] = useState<string | null>(null);
  const [moveProject, setMoveProject] = useState<string | null>(null);
  const [pending, setPending] = useState<BranchRequest | null>(() => savedRequest(sid));
  const [confirmMove, setConfirmMove] = useState(false);
  const generation = useRef(0);
  useEffect(() => () => { ++generation.current; }, []);
  const path = `/sessions/${encodeURIComponent(sid)}/branch`;
  // The newest messages, or the page that starts at message `from`. The revision covers the whole chat.
  const load = async (from?: number) => {
    const request = ++generation.current;
    setLoading(true); setReview(null); setConfirmMove(false); setError('');
    try {
      const query = new URLSearchParams();
      if (instance) query.set('expected_session_instance', instance);
      if (from !== undefined) query.set('from_turn', String(from));
      const result = await apiGet(query.size ? `${path}?${query}` : path, { admin: true });
      if (request !== generation.current) return;
      if (!validBranchReview(result, sid)) throw Error('invalid review');
      const saved = savedRequest(sid) || pending;
      setPending(saved);
      setReview(result); setTurn(saved?.through_turn ?? (result.turns.length ? result.turns[result.turns.length - 1].turn : null));
      if (from !== undefined && !saved) return;          // another page of the same review keeps the choices
      setBranchProject(saved ? saved.project_id : (result.projects.some(p => p.id === result.project_id) ? result.project_id : null));
      setMoveProject(result.project_id);
    } catch (e: any) {
      if (request === generation.current) setError(`Could not review this chat · ${e?.message === 'invalid review' ? 'invalid response' : reason(e)}`);
    } finally { if (request === generation.current) setLoading(false); }
  };
  useEffect(() => { if (instance) void load(); }, [sid, instance]);
  const branch = async () => {
    if (!review || (turn === null && !pending) || busy) return;
    const body = pending || { revision: review.revision, through_turn: turn, project_id: branchProject,
      request_id: crypto.randomUUID() };
    setPending(body); setBusy(true); setError('');
    try { sessionStorage.setItem(pendingKey(sid), JSON.stringify(body)); } catch { /* Retry remains available while this panel is open. */ }
    const request = generation.current;
    // A request kept from before can end with a message that is not on this page.
    const at = review.turns.findIndex(t => t.turn === body.through_turn);
    const count = review.revision !== body.revision ? null : at < 0 ? undefined : (review.earlier_turns ?? 0) + at + 1;
    try {
      const result = await apiPost(path, body, { admin: true });
      if (request !== generation.current) return;
      if (!validReceipt(result, sid, body.through_turn, body.project_id, count)
        || (instance && !id(result.session_instance))) throw Error('invalid receipt');
      setPending(null); try { sessionStorage.removeItem(pendingKey(sid)); } catch { /* Storage may be disabled. */ }
      onBranch(result);
    } catch (e: any) {
      if (request !== generation.current) return;
      if (e?.status === 422 || (e?.status === 409 && ['review_changed', 'project_missing'].includes(e?.body?.error))) {
        setPending(null);
        try { sessionStorage.removeItem(pendingKey(sid)); } catch { /* Storage may be disabled. */ }
        setReview(null);
        setError('The chat or project selection changed. Review it again before copying.');
      } else setError(`Branch result is uncertain (${e?.message === 'invalid receipt' ? 'invalid receipt' : reason(e)}). Retry the same request to avoid a duplicate.`);
    } finally { if (request === generation.current) setBusy(false); }
  };
  const move = async () => {
    if (!onMove || !review || busy || !confirmMove || !review.members.some(m => m.project_id !== moveProject)
      || (moveProject !== null && !review.projects.some(p => p.id === moveProject))) return;
    const request = generation.current;
    setBusy(true); setError('');
    try {
      const result: any = await apiPut(`/sessions/${encodeURIComponent(sid)}/project`,
        { revision: review.revision, project_id: moveProject }, { admin: true });
      if (request !== generation.current) return;
      if (result?.session_id !== sid || result?.project_id !== moveProject
        || !Number.isSafeInteger(result?.moved) || result.moved !== review.members.length)
        throw Error('invalid receipt');
      onMove(result);
    } catch (e: any) {
      if (request !== generation.current) return;
      setReview(null); setConfirmMove(false);
      setError(e?.status === 409 ? 'The chat changed. Review its placement again.'
        : `Move result is uncertain (${e?.message === 'invalid receipt' ? 'invalid receipt' : reason(e)}). Review current placement before another move.`);
    } finally { if (request === generation.current) setBusy(false); }
  };
  return <section aria-label={`Branch and project controls ${sid}`} style={{ marginTop: 10, borderTop: '1px solid var(--panel-line)', paddingTop: 8 }}>
    <button className="tool-btn" aria-label={`review branch and project ${sid}`} disabled={loading || busy || (!!pending && !!review)} onClick={() => void load()}>
      {loading ? 'reviewing…' : review ? 'refresh branch review' : 'branch or move to project'}
    </button>
    {error && <div role="alert">{error}</div>}
    {review && <>
      <p>Owner-only review of {review.source === 'native' ? 'this chat' : `history from ${review.source}`}, with secrets masked. A branch is an independent copy of the whole conversation through the selected message, as it is stored: its unmasked text, times, agents, and the records of tools, images and model use. Later messages, the pictures themselves, permissions, approvals and jobs are not copied.{review.source === 'native' ? '' : ' Imported history keeps its origin and limits.'} The original chat is unchanged.</p>
      {review.branch_from && <p>Already branched from {review.branch_from.session_id} through message {review.branch_from.through_turn}.</p>}
      {pending && pending.revision !== review.revision && <p>The review changed. Retry to check the original request through message {pending.through_turn}. Its receipt shows the project at creation.</p>}
      {review.project_id !== null && !review.projects.some(p => p.id === review.project_id) &&
        <p>Current project {review.project_id} is missing. Choose a listed project or unfiled for the new chat; detach or move the original separately.</p>}
      {review.turns.length === 0 && !pending ? <p>No reviewed text messages to branch.</p> : <>
        <fieldset disabled={busy || !!pending} style={{ maxHeight: 300, overflow: 'auto', minWidth: 0 }}>
          <legend>Copy through message</legend>
          {!!review.earlier_turns && <p>{review.earlier_turns} earlier message{review.earlier_turns === 1 ? ' is' : 's are'} not on this page. A branch copies {review.earlier_turns === 1 ? 'it' : 'them'} too. <button type="button" className="tool-btn"
            disabled={loading} onClick={() => void load(Math.max(0, review.turns[0].turn - 100))}>show earlier messages</button></p>}
          {review.incomplete && <p>Some of the oldest messages of this chat are no longer kept, so a branch cannot hold them.</p>}
          {review.turns.map(t => <div key={t.turn} style={{ overflowWrap: 'anywhere', padding: '4px 0' }}>
            <label><input type="radio" name={`branch-turn-${sid}`} checked={turn === t.turn} onChange={() => setTurn(t.turn)}
              aria-label={`Copy through message ${t.turn}`} /> Message {t.turn} · {t.role}{t.agent_id ? ` · ${t.agent_id}` : ''}{t.timestamp ? ` · ${showStamp(t.timestamp)}` : ''}{t.images ? ` · ${t.images} image${t.images === 1 ? '' : 's'}` : ''}{t.tools ? ` · ${t.tools} tool call${t.tools === 1 ? '' : 's'}` : ''}</label>
            <span style={{ display: 'block', whiteSpace: 'pre-wrap', paddingLeft: 20 }}>{t.content}</span>
          </div>)}
          {!!review.next_turn && <button type="button" className="tool-btn" disabled={loading}
            onClick={() => void load(review.next_turn)}>show later messages</button>}
        </fieldset>
        <label>New chat project <select aria-label={`Project for branch ${sid}`} value={branchProject ?? ''} style={{ maxWidth: '100%' }}
          disabled={busy || !!pending} onChange={e => setBranchProject(e.target.value || null)}>
          <option value="">Unfiled</option>{review.projects.map(p => <option key={p.id} value={p.id}>{p.title} ({p.id})</option>)}
          {pending?.project_id && !review.projects.some(p => p.id === pending.project_id) &&
            <option value={pending.project_id}>Original target ({pending.project_id})</option>}
        </select></label>
        <button className="tool-btn" style={{ maxWidth: '100%', whiteSpace: 'normal', textAlign: 'left' }}
          disabled={busy || (turn === null && !pending)} onClick={() => void branch()}>
          {busy ? 'saving…' : pending ? 'retry same branch request' : `create independent branch through message ${turn}`}
        </button>
      </>}
      {onMove && <div style={{ borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8 }}>
        <p>Move or detach the original and its {review.members.length - 1} related part{review.members.length === 2 ? '' : 's'}. This preserves history but changes project placement and may affect offline import undo.</p>
        <div style={{ overflowWrap: 'anywhere' }}>Affected: {review.members.map(m => `${m.session_id} (${m.project_id ?? 'unfiled'})`).join(', ')}</div>
        <label>Original chat project <select aria-label={`Project for original ${sid}`} value={moveProject ?? ''} style={{ maxWidth: '100%' }}
          disabled={busy || !!pending} onChange={e => { setMoveProject(e.target.value || null); setConfirmMove(false); }}>
          <option value="">Unfiled (detach)</option>{review.projects.map(p => <option key={p.id} value={p.id}>{p.title} ({p.id})</option>)}
          {review.project_id !== null && !review.projects.some(p => p.id === review.project_id) &&
            <option value={review.project_id} disabled>Missing project ({review.project_id})</option>}
        </select></label>
        {review.members.some(m => m.project_id !== moveProject) &&
          (moveProject === null || review.projects.some(p => p.id === moveProject)) && <>
          <label style={{ display: 'block' }}><input type="checkbox" checked={confirmMove} disabled={busy || !!pending}
            onChange={e => setConfirmMove(e.target.checked)} /> Confirm moving {review.members.length} reviewed part{review.members.length === 1 ? '' : 's'} to {moveProject ?? 'unfiled'}</label>
          <button className="tool-btn" style={{ maxWidth: '100%', whiteSpace: 'normal', textAlign: 'left' }}
            disabled={busy || !!pending || !confirmMove} onClick={() => void move()}>
            {moveProject === null ? 'detach original and related parts' : 'move original and related parts'}
          </button>
        </>}
      </div>}
    </>}
  </section>;
}
