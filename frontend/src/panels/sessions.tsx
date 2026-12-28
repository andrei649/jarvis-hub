/* H441 — getting back into a conversation. Resume switches the hub to a past session
   and now answers with a recap the hub rendered from the stored turns, with no model
   call: the last exchanges, each turn on one line, and the tools a reply used
   collapsed to a count ("[3 tool calls: terminal_run, web_search]"). Before this the
   resume button posted and showed nothing; the owner had to open the chat and re-read
   the raw turns. Text only: a turn is rendered as text, never as markup.
   H262 — pin a chat, on both tabs: a pinned chat is never auto-archived and never deleted
   by retention; the row says so with a badge (hover: when it was pinned).
   H440 — a row is a session nobody continued yet: the newest part of a continued chat
   (each branch, if it was continued more than once) or a plain chat. The hub leaves the
   earlier parts out and says how many other sessions the conversation has
   (`continuations`); the row shows that count. Rename sets the owner's own title, which
   the automatic titles never replace. Archive, unarchive and pin act on the whole
   conversation (the hub stamps every member), in both views. Delete removes the row's
   session; for a continued chat the confirm button offers the whole conversation
   (`lineage=true`) and says how many other sessions go with it.
   Third review: a session that was continued and then used again is a row too, under its
   own title, with an "earlier part" badge (the hub marks it `earlier_part`): its later
   turns are in no continuation. And a whole-conversation delete that stops part way says
   what it did delete (the hub's refusal carries `deleted` and `backups`) and reloads the
   list — it used to read "not deleted" over a list that still showed the deleted rows.
   H141 — tick chats and delete them together, or by a rule (SessionPrune), with an undo; and
   the list follows what other windows, channels and processes do: it reads its first page
   again every few seconds while nothing on it is being used, and redraws only on a change. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { counted } from '../romanian/words';
import { SessionFigures } from './session-figures';
import { apiDelete, apiDownload, apiGet, apiPatch, apiPost, apiPut } from '../api/client';
// The panel keeps its last answer in a `note` state, so the kit's note style is noteS here.
import { Card, Row, State, arr, asLive, mono, note as noteS, refusalReason } from '../panel-kit';
import { LABEL, MONO } from '../theme/type';
import { HermesReview } from './HermesReview';
import { SessionOverview } from './SessionOverview';
import { SessionPrune } from './SessionPrune';
import { SessionRestore } from './SessionRestore';
import { SessionBranch, type BranchReceipt } from './session-branch';
import { SessionCheckouts } from './session-checkouts';
import { listWorkshopBoards } from '../workshop-studio/api';
import { show, showStamp } from '../clock';

export const RESUME_PATH = '/sessions/resume';
/** H218 — archive, bring back, or delete a conversation for good (backup first, admin). */
export const archivePath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/archive`;
export const unarchivePath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/unarchive`;
/** H440: `lineage` says the whole conversation — a continued chat is never deleted without it. */
export const deletePath = (sid: string, lineage = false) =>
  `/sessions/${encodeURIComponent(sid)}?confirm=DELETE${lineage ? '&lineage=true' : ''}`;
/** H262 — pin a conversation (kept out of archiving and retention), or take the pin off. */
export const closePath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/close`;
export const pinPath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/pin`;
export const unpinPath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/unpin`;
/** H440 — the owner's own title for a conversation. */
export const titlePath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/title`;
/** H440 — the session a resume of this row opens: the newest member of its lineage. */
export function resumeTarget(s: any): string {
  const sid = s?.session_id || s?.id || (typeof s === 'string' ? s : '');
  return typeof s?.resume_id === 'string' && s.resume_id ? s.resume_id : sid;
}

const SPEAKER_NAMES: Record<string, string> = { house_guest: 'user token', guest: 'guest', system: 'automatic', unknown: 'unidentified' };

/** H435: who is recorded in a conversation besides the owner, as `guest via widget`; empty when nobody is.
    `unidentified` is the hub's own microphone: whoever is in the room can speak into it. */
export function spokenBy(speakers: unknown): string {
  return (Array.isArray(speakers) ? speakers : [])
    .filter(row => typeof row?.surface === 'string' && typeof SPEAKER_NAMES[row?.speaker] === 'string')
    .map(row => `${SPEAKER_NAMES[row.speaker]} via ${row.surface}`).join(', ');
}

/** "[3 tool calls: a, b]" — the count of calls, then the distinct names. */
export function toolLine(entry: any): string {
  const n = Number(entry?.tool_calls) || 0;
  if (!n) return '';
  const names = Array.isArray(entry?.tools) ? entry.tools.map(String) : [];
  return `[${n} tool call${n === 1 ? '' : 's'}${names.length ? `: ${names.join(', ')}` : ''}]`;
}

export function RecapView({ recap, session }: { recap: any; session: string }) {
  const exchanges = Array.isArray(recap?.exchanges) ? recap.exchanges : [];
  const total = Number(recap?.total) || exchanges.length;
  return <div data-testid="session-recap" style={{ marginTop: 8, borderTop: '1px solid var(--panel-line)', paddingTop: 6 }}>
    <div style={{ ...MONO, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>
      RESUMED {session} · {exchanges.length < total ? `LAST ${exchanges.length} OF ${total} EXCHANGES` : `${total} EXCHANGE${total === 1 ? '' : 'S'}`}
    </div>
    {exchanges.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>This conversation has no turns yet.</div>}
    {exchanges.map((ex: any[], i: number) => <div key={i} data-testid="recap-exchange" style={{ padding: '3px 0' }}>
      {(Array.isArray(ex) ? ex : []).map((t: any, j: number) => (
        <div key={j} style={{ fontSize: 'var(--n-fs-meta)', lineHeight: 1.45, color: t.role === 'user' ? 'var(--amber)' : 'var(--ink)' }}>
          <span aria-hidden="true">{t.role === 'user' ? '● ' : '◆ '}</span>
          {/* 'you' is a word; an agent is named by its id. */}
          <span style={{ ...(t.role === 'user' ? noteS : mono), fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{t.role === 'user' ? 'you' : (t.agent || 'nerva')}: </span>
          {String(t.text ?? '')}
          {toolLine(t) && <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}> {toolLine(t)}</span>}
        </div>
      ))}
    </div>)}
  </div>;
}


function searchableSessionFields(session: any): string[] {
  if (typeof session === 'string') return [session];
  if (!session || typeof session !== 'object' || Array.isArray(session)) return [];
  return [session.title, session.summary, session.id, session.session_id, session.agent_id, session.resume_id]
    .filter((value): value is string => typeof value === 'string');
}

type DateFilter = 'all' | '7' | '30' | 'unknown';

/** Accept ISO calendar dates/timestamps only; Date.parse alone normalizes impossible dates. */
function sessionStartedAt(session: any): number | null {
  const value = session?.started_at;
  if (typeof value !== 'string') return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,9})?(?:Z|[+-](\d{2}):(\d{2}))?)?$/.exec(value);
  if (!match) return null;
  const [, year, month, day, hour, minute, second, offsetHour, offsetMinute] = match;
  const y = Number(year), m = Number(month), d = Number(day);
  const days = [31, y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (m < 1 || m > 12 || d < 1 || d > days[m - 1]
    || Number(hour || 0) > 23 || Number(minute || 0) > 59 || Number(second || 0) > 59
    || Number(offsetHour || 0) > 23 || Number(offsetMinute || 0) > 59) return null;
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? timestamp : null;
}

function sessionAgent(session: any): string | null {
  return typeof session?.agent_id === 'string' && session.agent_id.length > 0 ? session.agent_id : null;
}

function sessionDateGroup(session: any): string {
  const timestamp = sessionStartedAt(session);
  return timestamp === null ? 'Unknown date' : show(timestamp, {
    year: 'numeric', month: 'long', day: 'numeric',
  });
}

const SESSION_PAGE_SIZE = 20;
/** H141 — how often the open list reads itself again; slower when each row costs a history read. */
export const REFRESH_MS = 5000;
export const REFRESH_DETAILS_MS = 30000;

const validId = (id: unknown): id is string => typeof id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(id);

type ReadState = 'read' | 'unread' | 'unmarked' | 'empty' | 'unknown';
const READ_STATES: ReadState[] = ['read', 'unread', 'unmarked', 'empty', 'unknown'];
const readRevision = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const readStatusKey = 'hud.sessions.read-state';

/** D45 — Telegram chats: only these, or all but these. The hub filters, so this reaches older pages. */
type TelegramFilter = '' | 'only' | 'hide';

function sessionPagePath(archived: boolean, cursor?: string, projectId = '', activity = false, readState = false,
  telegram: TelegramFilter = '', visitors = false): string {
  const params = new URLSearchParams({ archived: String(archived), limit: String(SESSION_PAGE_SIZE) });
  if (cursor !== undefined) params.set('cursor', cursor);
  if (projectId) params.set('project_id', projectId);
  if (activity) params.set('activity', 'true');
  if (readState) params.set('read_state', 'true');
  if (telegram) params.set('telegram', telegram);
  if (visitors) params.set('visitors', 'true');
  return `/sessions/page?${params.toString()}`;
}

function legacySessionPath(archived: boolean, visitors: boolean): string {
  const query = [archived && 'archived=true', visitors && 'visitors=true'].filter(Boolean).join('&');
  return query ? `/sessions?${query}` : '/sessions';
}

const SOURCES = ['native', 'hermes', 'claude', 'codex', 'nerva', 'unknown'];

function validSessionPage(value: any, projectId = '', activity = false, readState = false,
  telegram: TelegramFilter = ''): value is { sessions: any[]; next_cursor: string | null } {
  return !!value && typeof value === 'object' && Array.isArray(value.sessions)
    && (!projectId || value.project_id === projectId)
    && (!telegram || value.telegram === telegram)
    && value.sessions.length <= SESSION_PAGE_SIZE && value.sessions.every((row: any) => {
      if (!row || typeof row !== 'object' || Array.isArray(row)) return false;
      const id = row.session_id ?? row.id;
      return validId(id) && (!projectId || row.project_id === projectId)
        && (!activity || (SOURCES.includes(row.source)
          && (row.tool_calls === null || (Number.isSafeInteger(row.tool_calls) && row.tool_calls >= 0))))
        && (!telegram || row.delivery_channel === (telegram === 'only' ? 'telegram' : 'unknown'))
        && (!readState || READ_STATES.includes(row.read_state));
    })
    && (value.next_cursor === null || (typeof value.next_cursor === 'string'
      && value.next_cursor.length > 0 && value.next_cursor.length <= (projectId ? 768 : 512)));
}

function sessionIdentity(session: any): string {
  if (typeof session === 'string') return session;
  const id = session?.session_id || session?.id;
  return typeof id === 'string' ? id : '';
}

function uniqueSessions(rows: any[]): any[] {
  const seen = new Set<string>();
  return rows.filter((row) => {
    const id = sessionIdentity(row);
    if (!id) return true;
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

function appendUniqueSessions(current: any[], incoming: any[]): any[] {
  const seen = new Set(current.map(sessionIdentity).filter(Boolean));
  const additions = incoming.filter((row) => {
    const id = sessionIdentity(row);
    if (!id) return true;
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
  return additions.length ? [...current, ...additions] : current;
}

type RetainedTranscript = {
  schema_version: 1; session_id: string; scope: 'retained_current_history'; redacted: true;
  turn_count: number;
  turns: { turn?: number; role: 'user' | 'assistant'; content: string; agent_id: string | null; timestamp: string;
    /** H678: the reply to this message was cut off, with the words that are kept. */
    interrupted_reply?: { text?: unknown } }[];
  earlier_turns?: number; next_turn?: number;   // H640: one page of a long conversation
  read_state?: ReadState; read_revision?: string | null;
};

function validTranscript(value: any, sid: string): value is RetainedTranscript {
  return value?.schema_version === 1 && value.session_id === sid
    && value.scope === 'retained_current_history' && value.redacted === true
    && Array.isArray(value.turns) && value.turns.length <= 100
    && [value.earlier_turns, value.next_turn].every(at => at === undefined || (Number.isSafeInteger(at) && at > 0))
    && value.turn_count === value.turns.length
    && value.turns.every((turn: any) => turn && (turn.role === 'user' || turn.role === 'assistant')
      && typeof turn.content === 'string' && turn.content.length <= 2 * 1024 * 1024
      && (turn.agent_id === null || typeof turn.agent_id === 'string') && typeof turn.timestamp === 'string')
    && JSON.stringify(value).length <= 2 * 1024 * 1024;
}

const TRANSCRIPT_REFUSALS = new Set(['owner_required', 'admin_required', 'source_busy',
  'session_busy', 'session_not_found', 'not_found', 'transcript_unavailable',
  'transcript_too_large', 'redaction_failed']);
function transcriptRefusal(error: any): string {
  const code = error?.body?.error;
  return typeof code === 'string' && TRANSCRIPT_REFUSALS.has(code) ? code : 'unavailable';
}

const transcriptPath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/transcript`;
/** H640 — where the page before this one starts, or null when it is the first. */
const earlierPage = (data: RetainedTranscript): number | null =>
  data.earlier_turns && Number.isSafeInteger(data.turns[0]?.turn) ? Math.max(0, data.turns[0].turn! - 100) : null;
const readStatePath = (sid: string) => `/sessions/${encodeURIComponent(sid)}/read-state`;

/** H440 third review — what a refused delete did before it stopped: the hub's refusal of a
    whole-conversation delete carries the sessions already deleted and their backups.
    '' when nothing was deleted. */
export function partDeleted(err: any): string {
  const gone = arr(err?.body, 'deleted').filter(Boolean);
  if (!gone.length) return '';
  const backups = arr(err?.body, 'backups').filter(Boolean).length;
  return `stopped part way · ${refusalReason(err, 'refused')} · ${counted(gone.length, 'session')} deleted`
    + ` (${counted(backups, 'backup')} written) · the rest of the conversation is still here`;
}

const ENDED: Record<string, string> = { answers: 'answer', tasks: 'background task', sub_agents: 'sub-agent', programs: 'program',
  recurring: 'recurring instruction', code_sessions: 'code session' };
/** What closing a conversation ended, in words. */
export function endedWords(ended: any): string {
  return Object.entries(ended || {}).filter(([, count]) => Number(count) > 0)
    .map(([what, count]) => counted(Number(count), ENDED[what] || what)).join(', ');
}

export function SessionsPanel() {
  const [figures, setFigures] = useState('');
  const [archived, setArchived] = useState(false);
  /** H435: website visitors', webhooks' and other people's MCP conversations, apart from the owner's. */
  const [visitors, setVisitors] = useState(false);
  const [projectFilter, setProjectFilter] = useState('');
  const [telegramFilter, setTelegramFilter] = useState<TelegramFilter>('');
  const [projects, setProjects] = useState<{id: string; title: string}[] | null>(null);
  const [projectsLoading, setProjectsLoading] = useState(false);
  const [projectsError, setProjectsError] = useState('');
  const [list, setList] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [olderError, setOlderError] = useState('');
  const [paginationUnavailable, setPaginationUnavailable] = useState(false);
  const [query, setQuery] = useState('');
  const [agentFilter, setAgentFilter] = useState('all');
  const [dateFilter, setDateFilter] = useState<DateFilter>('all');
  const [showActivity, setShowActivity] = useState(false);
  const [activityUnavailable, setActivityUnavailable] = useState(false);
  const activityReady = showActivity && !activityUnavailable;
  const [showReadStatus, setShowReadStatus] = useState(() => {
    try { return localStorage.getItem(readStatusKey) === 'true'; } catch { return false; }
  });
  const [readStatusUnavailable, setReadStatusUnavailable] = useState(false);
  const readStatusReady = showReadStatus && !readStatusUnavailable;
  const [readFilter, setReadFilter] = useState('all');
  const [sourceFilter, setSourceFilter] = useState('all');
  const [noTools, setNoTools] = useState(false);
  const [minTools, setMinTools] = useState('');
  const [maxTools, setMaxTools] = useState('');
  const [resumed, setResumed] = useState<any>(null);   // { session, recap }
  const [branchReceipt, setBranchReceipt] = useState<BranchReceipt | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [confirming, setConfirming] = useState('');   // the session a delete waits to be confirmed for
  const [renaming, setRenaming] = useState<{ sid: string; title: string } | null>(null);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());   // H141: chats picked for a delete
  const [pruning, setPruning] = useState(false);
  const [preview, setPreview] = useState<{ sid: string; loading: boolean; data: RetainedTranscript | null;
    error: string; downloading: boolean; marking: boolean; stale: boolean; note: string; from?: number } | null>(null);
  const previewGeneration = useRef(0);
  const clearPreview = useCallback(() => { ++previewGeneration.current; setPreview(null); }, []);
  const requestGeneration = useRef(0);
  const mutationGeneration = useRef(0);
  const scopeGeneration = useRef(0);
  const pageRequest = useRef(0);
  const pageBusy = useRef(false);
  const loadedOlder = useRef(false);
  const seenCursors = useRef(new Set<string>());
  const mounted = useRef(false);
  const projectsRequest = useRef(0);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; ++previewGeneration.current; ++requestGeneration.current; ++pageRequest.current; ++projectsRequest.current; };
  }, []);

  const loadInitialPage = useCallback(async (preserveReview = false) => {
    if (preserveReview && showReadStatus) {
      ++previewGeneration.current;
      setPreview(previous => previous && ({ ...previous, loading: false, downloading: false, marking: false,
        stale: true, note: 'Refresh preview before marking.' }));
    }
    else clearPreview();
    const request = ++requestGeneration.current;
    const current = () => mounted.current && requestGeneration.current === request;
    setLoading(true);
    setListError('');
    setOlderError('');
    setNextCursor(null);
    setLoadingOlder(false);
    ++pageRequest.current;
    pageBusy.current = false;
    seenCursors.current.clear();
    loadedOlder.current = false;
    setPaginationUnavailable(false);
    setActivityUnavailable(false);
    setReadStatusUnavailable(false);
    try {
      const result: any = await apiGet(sessionPagePath(archived, undefined, projectFilter, showActivity, showReadStatus, telegramFilter, visitors), { admin: true });
      if (!current()) return;
      if (telegramFilter && Array.isArray((result as any)?.sessions) && !('telegram' in (result as any)))
        throw new Error('This hub cannot filter Telegram chats. Update it, or choose All channels.');
      if (!validSessionPage(result, projectFilter, false, false, telegramFilter)) throw new Error('The hub returned an invalid session page');
      // Older hubs ignore the optional query and still support ordinary pagination.
      const missing = showActivity && result.sessions.length > 0
        && result.sessions.every(row => !('source' in row) && !('tool_calls' in row));
      if (showActivity && !missing && !validSessionPage(result, projectFilter, true))
        throw new Error('The hub returned an invalid session page');
      const missingRead = showReadStatus && result.sessions.length > 0 && result.sessions.every(row => !('read_state' in row));
      if (showReadStatus && !missingRead && !validSessionPage(result, projectFilter, false, true))
        throw new Error('The hub returned an invalid read status page');
      setActivityUnavailable(missing);
      setReadStatusUnavailable(missingRead);
      setList(uniqueSessions(result.sessions));
      if (result.next_cursor !== null) seenCursors.current.add(result.next_cursor);
      setNextCursor(result.next_cursor);
    } catch (error: any) {
      if (!current()) return;
      if (projectFilter || telegramFilter || (error?.status !== 401 && error?.status !== 403 && error?.status !== 404 && error?.status !== 405)) {
        setListError(error?.message || 'Failed to load sessions');
        return;
      }
      try {
        const legacy: any = await apiGet(legacySessionPath(archived, visitors));
        if (!current()) return;
        if (!Array.isArray(legacy?.sessions)) throw new Error('The hub returned an invalid session list');
        setList(uniqueSessions(legacy.sessions));
        setNextCursor(null);
        setPaginationUnavailable(true);
        setActivityUnavailable(showActivity);
        setReadStatusUnavailable(showReadStatus);
      } catch (fallbackError: any) {
        if (current()) setListError(fallbackError?.message || 'Failed to load sessions');
      }
    } finally {
      if (current()) setLoading(false);
    }
  }, [archived, visitors, projectFilter, telegramFilter, showActivity, showReadStatus, clearPreview]);

  useEffect(() => {
    void loadInitialPage();
    return () => { ++requestGeneration.current; ++pageRequest.current; pageBusy.current = false; };
  }, [loadInitialPage]);

  const reload = useCallback((preserveReview = false) => {
    ++pageRequest.current;
    pageBusy.current = false;
    void loadInitialPage(preserveReview);
  }, [loadInitialPage]);

  useEffect(() => {
    if (!showReadStatus) return;
    const refresh = () => { if (!document.hidden && !preview && !loadedOlder.current) reload(true); };
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [showReadStatus, preview, reload]);

  // H141: what other processes did shows up by itself. Only while the first page is all
  // there is, nothing is open or picked, and the tab is visible; one request at a time,
  // and an answer that something here overtook is dropped.
  const idle = !loading && !busy && !listError && !paginationUnavailable && !preview && !confirming && !renaming
    && !pruning && ticked.size === 0;
  useEffect(() => {
    if (!idle) return;
    let asking = false; let stopped = false;
    const refresh = async () => {
      if (asking || document.hidden || loadedOlder.current || pageBusy.current) return;
      asking = true;
      const generation = requestGeneration.current;
      try {
        const result: any = await apiGet(sessionPagePath(archived, undefined, projectFilter, activityReady, readStatusReady, telegramFilter), { admin: true });
        if (stopped || !mounted.current || generation !== requestGeneration.current || loadedOlder.current || pageBusy.current
          || !validSessionPage(result, projectFilter, activityReady, readStatusReady, telegramFilter)) return;
        const rows = uniqueSessions(result.sessions);
        setList((previous) => JSON.stringify(previous) === JSON.stringify(rows) ? previous : rows);
        seenCursors.current = new Set(result.next_cursor === null ? [] : [result.next_cursor]);
        setNextCursor(result.next_cursor);
      } catch { /* the list on screen stays; the next turn asks again */ } finally { asking = false; }
    };
    const timer = setInterval(() => void refresh(), activityReady || readStatusReady ? REFRESH_DETAILS_MS : REFRESH_MS);
    return () => { stopped = true; clearInterval(timer); };
  }, [idle, archived, projectFilter, telegramFilter, activityReady, readStatusReady]);

  const invalidateListRequests = () => {
    ++requestGeneration.current;
    ++pageRequest.current;
    pageBusy.current = false;
    setLoading(false);
    setLoadingOlder(false);
    setNextCursor(null);
    setOlderError('');
    seenCursors.current.clear();
  };

  const beginMutation = () => {
    clearPreview();
    invalidateListRequests();
    const mutation = ++mutationGeneration.current;
    const scope = scopeGeneration.current;
    return () => mounted.current && mutationGeneration.current === mutation && scopeGeneration.current === scope;
  };

  const loadOlder = useCallback(async () => {
    const cursor = nextCursor;
    if (!cursor || loading || pageBusy.current) return;
    const generation = requestGeneration.current;
    const page = ++pageRequest.current;
    pageBusy.current = true;
    const current = () => mounted.current && requestGeneration.current === generation
      && pageRequest.current === page;
    setLoadingOlder(true);
    setOlderError('');
    try {
      const result: any = await apiGet(sessionPagePath(archived, cursor, projectFilter, activityReady, readStatusReady, telegramFilter, visitors), { admin: true });
      if (!current()) return;
      const missingRead = readStatusReady && Array.isArray(result?.sessions) && result.sessions.length > 0
        && result.sessions.every((row: any) => row && typeof row === 'object' && !('read_state' in row));
      if (!validSessionPage(result, projectFilter, activityReady, readStatusReady && !missingRead, telegramFilter)
        || (result.next_cursor !== null && seenCursors.current.has(result.next_cursor))) {
        throw new Error('The hub returned an invalid session page cursor');
      }
      if (missingRead) { setReadStatusUnavailable(true); setReadFilter('all'); }
      setList((previous) => appendUniqueSessions(previous, result.sessions));
      loadedOlder.current = true;
      if (result.next_cursor !== null) seenCursors.current.add(result.next_cursor);
      setNextCursor(result.next_cursor);
    } catch (error: any) {
      if (current()) setOlderError(error?.message || 'Failed to load older sessions');
    } finally {
      if (current()) {
        pageBusy.current = false;
        setLoadingOlder(false);
      }
    }
  }, [archived, visitors, projectFilter, telegramFilter, activityReady, readStatusReady, loading, nextCursor]);

  const openPreview = async (sid: string, from?: number) => {
    const generation = ++previewGeneration.current;
    const current = () => mounted.current && previewGeneration.current === generation;
    setPreview({ sid, loading: true, data: null, error: '', downloading: false, marking: false, stale: false, note: '' });
    try {
      const withState = readStatusReady && from === undefined;
      const query = from !== undefined ? `?from_turn=${from}` : withState ? '?read_state=true' : '';
      const result = await apiGet(`${transcriptPath(sid)}${query}`, { admin: true });
      if (!current()) return;
      if (!validTranscript(result, sid)) throw new Error('Invalid retained conversation response');
      const hasReadState = READ_STATES.includes(result.read_state)
        && (['read', 'unread', 'unmarked'].includes(result.read_state)
          ? readRevision(result.read_revision) : result.read_revision === null);
      if (withState && !hasReadState) setReadStatusUnavailable(true);
      if (withState && hasReadState) {
        setList(previous => previous.map(row => sessionIdentity(row) === sid ? { ...row, read_state: result.read_state } : row));
      }
      setPreview({ sid, loading: false, data: result, error: '', downloading: false, marking: false, stale: false, note: '', from });
    } catch (error: any) {
      if (current()) setPreview({ sid, loading: false, data: null, downloading: false, marking: false, stale: false, note: '',
        error: `Could not preview retained conversation · ${transcriptRefusal(error)}` });
    }
  };
  const downloadTranscript = async (sid: string, portable = false) => {
    const generation = ++previewGeneration.current;
    const current = () => mounted.current && previewGeneration.current === generation;
    setPreview((previous) => previous && ({ ...previous, loading: false, downloading: true, error: '', note: '' }));
    try {
      const page = !portable && preview?.sid === sid && preview.from !== undefined ? `&from_turn=${preview.from}` : '';
      const result = await apiDownload(`${transcriptPath(sid)}?download=true${portable ? '&transfer=true' : page}`,
        `session-${sid.replace(/[^A-Za-z0-9_-]/g, '_')}-${portable ? 'portable' : 'transcript'}.json`, { admin: true });
      if (current()) setPreview((previous) => previous && ({ ...previous, downloading: false,
        note: `${portable ? 'Portable chat' : 'Retained conversation'} JSON ${result === 'streamed' ? 'saved' : 'download requested'}` }));
    } catch (error: any) {
      if (!current()) return;
      const reason = error?.message === 'stream_unavailable'
        ? 'Use a browser with file saving support, or sign in with an owner session instead of a header token.'
        : error?.name === 'AbortError' ? 'File save cancelled' : transcriptRefusal(error);
      setPreview((previous) => previous && ({ ...previous, downloading: false, data: null, note: '',
        error: `Could not download ${portable ? 'portable chat' : 'retained conversation'} · ${reason}` }));
    }
  };

  const markRead = async (sid: string, read: boolean) => {
    const revision = preview?.sid === sid && !preview.stale && !preview.marking && !preview.downloading
      ? preview.data?.read_revision : null;
    if (!readStatusReady || !readRevision(revision)) return;
    const generation = previewGeneration.current;
    const current = () => mounted.current && previewGeneration.current === generation;
    setPreview(previous => previous && ({ ...previous, marking: true, error: '', note: '' }));
    try {
      const result: any = await apiPut(readStatePath(sid), { revision, read }, { admin: true, conflictIsExpected: true });
      if (!current()) return;
      if (result?.session_id !== sid || result?.read_state !== (read ? 'read' : 'unread') || !readRevision(result?.read_revision))
        throw new Error('Invalid read status response');
      setList(previous => previous.map(row => sessionIdentity(row) === sid ? { ...row, read_state: result.read_state } : row));
      if (read && readFilter === 'unread') {
        clearPreview();
        setNote(`Marked ${sid} read. It is hidden by the unread filter.`);
        return;
      }
      setPreview(previous => previous && ({ ...previous, marking: false,
        data: previous.data && { ...previous.data, read_state: result.read_state, read_revision: result.read_revision },
        note: `Marked ${read ? 'read' : 'unread'}.` }));
    } catch (error: any) {
      if (!current()) return;
      const stale = error?.status === 409;
      setPreview(previous => previous && ({ ...previous, marking: false, stale: stale || previous.stale,
        error: stale ? '' : 'Could not change read status.',
        note: stale ? 'Refresh preview before marking.' : '' }));
    }
  };

  const normalizedQuery = query.trim().toLowerCase();
  const agentOptions = [...new Set(list.map(sessionAgent).filter((agent): agent is string => agent !== null))];
  // Retain a selected agent if a same-scope refresh removes its last loaded row.
  if (agentFilter.startsWith('agent:') && !agentOptions.includes(agentFilter.slice(6))) agentOptions.push(agentFilter.slice(6));
  const invalidRange = activityReady && minTools !== '' && maxTools !== '' && Number(minTools) > Number(maxTools);
  const filtersActive = agentFilter !== 'all' || dateFilter !== 'all' || !!projectFilter || !!telegramFilter
    || (activityReady && (sourceFilter !== 'all' || noTools || minTools !== '' || maxTools !== ''))
    || (readStatusReady && readFilter !== 'all');
  const now = Date.now();
  const visibleSessions = list.filter((session) => {
    if (normalizedQuery && !searchableSessionFields(session).some((value) => value.toLowerCase().includes(normalizedQuery))) return false;
    if (readStatusReady && readFilter !== 'all' && session.read_state !== readFilter
      && preview?.sid !== sessionIdentity(session)) return false;
    const agent = sessionAgent(session);
    if (agentFilter === 'unassigned' ? agent !== null : agentFilter !== 'all' && agent !== agentFilter.slice(6)) return false;
    if (activityReady) {
      if (sourceFilter !== 'all' && session.source !== sourceFilter) return false;
      if (noTools && session.tool_calls !== 0) return false;
      if ((minTools !== '' || maxTools !== '') && (session.tool_calls === null
        || (minTools !== '' && session.tool_calls < Number(minTools))
        || (maxTools !== '' && session.tool_calls > Number(maxTools)))) return false;
    }
    const started = sessionStartedAt(session);
    return dateFilter === 'all' || (dateFilter === 'unknown' ? started === null
      : started !== null && started <= now && started >= now - Number(dateFilter) * 24 * 60 * 60 * 1000);
  });
  // Only what is on screen can be deleted: a ticked row that a filter hides does not count.
  const loadedIds = visibleSessions.map(sessionIdentity).filter(validId);
  const chosen = loadedIds.filter((sid) => ticked.has(sid));
  const tick = (sid: string, on: boolean) => setTicked((previous) => {
    const next = new Set(previous);
    if (on) next.add(sid); else next.delete(sid);
    return next;
  });
  const clearFilterContext = () => {
    clearPreview();
    setConfirming('');
    setRenaming(null);
  };
  const resetFilters = () => {
    if (projectFilter || telegramFilter) { flip(archived, '', ''); return; }
    clearFilterContext();
    setAgentFilter('all');
    setDateFilter('all');
    setSourceFilter('all'); setNoTools(false); setMinTools(''); setMaxTools('');
    setReadFilter('all');
  };
  const changeSearch = (value: string) => {
    clearPreview();
    setQuery(value);
    setConfirming('');
    setRenaming(null);
  };
  const changeActivity = () => {
    clearFilterContext();
    invalidateListRequests();
    setList([]);
    setListError('');
    setPaginationUnavailable(false);
    setActivityUnavailable(false);
    setSourceFilter('all'); setNoTools(false); setMinTools(''); setMaxTools('');
    setShowActivity(!showActivity);
  };
  const changeReadStatus = () => {
    clearFilterContext();
    invalidateListRequests();
    setList([]); setListError(''); setPaginationUnavailable(false);
    setReadStatusUnavailable(false); setReadFilter('all');
    const next = !showReadStatus;
    try { localStorage.setItem(readStatusKey, String(next)); } catch { /* preference is optional */ }
    setShowReadStatus(next);
  };
  const setToolBound = (value: string, setBound: (value: string) => void) => {
    if (value !== '' && (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value)))) return;
    clearFilterContext();
    setNoTools(false);
    setBound(value);
  };
  const resume = (sid: string) => {
    const current = beginMutation();
    setBusy(sid); setError(''); setNote('');
    apiPost(RESUME_PATH, { session_id: sid }, { admin: true })
      .then((r: any) => {
        if (!current()) return;
        const sessionId = r?.session || sid;
        setResumed({ session: sessionId, recap: r?.recap || null });
        setBusy('');
        reload();
        window.dispatchEvent(new CustomEvent('nerva:session-selected', {
          detail: { sessionId, sessionInstance: r?.session_instance, turns: Array.isArray(r?.turns) ? r.turns : [] },
        }));
      })
      .catch((err) => { if (current()) { setResumed(null); setError(`not resumed · ${refusalReason(err, 'refused')}`); } })
      .finally(() => { if (current()) setBusy(''); });
  };
  /* `partly`: what a refusal says when the action was done in part (then the list is stale). */
  const act = (sid: string, run: () => Promise<any>, done: (r: any) => string, verb: string,
    partly?: (err: any) => string) => {
    const current = beginMutation();
    setBusy(sid); setError(''); setNote(''); setConfirming('');
    run()
      .then((r) => {
        if (!current()) return;
        setNote(done(r));
        setBusy('');
        reload();
      })
      .catch((err) => {
        if (!current()) return;
        const part = partly ? partly(err) : '';
        setError(part || `not ${verb} · ${refusalReason(err, 'refused')}`);
        if (part) { setBusy(''); reload(); }
      })
      .finally(() => { if (current()) setBusy(''); });
  };
  const archive = (sid: string) => act(sid, () => apiPost(archivePath(sid)), () => `archived ${sid}`, 'archived');
  const close = (sid: string) => act(sid, () => apiPost(closePath(sid), {}, { admin: true }),
    (r) => `closed ${sid} · ${endedWords(r?.ended) ? `ended ${endedWords(r.ended)}` : 'nothing of it was running'} · it is under archived`, 'closed',
    (err) => (endedWords(err?.body?.ended) ? `not closed · ${refusalReason(err, 'refused')} · ended ${endedWords(err.body.ended)}` : ''));
  const stopReply = (sid: string) => act(sid, () => apiPost('/chat/interrupt', { session_id: sid }, { admin: true }),
    (r) => (r?.interrupted > 0 ? `stopped the reply in ${sid}` : `no reply is being written in ${sid}`), 'stopped');
  const unarchive = (sid: string) => act(sid, () => apiPost(unarchivePath(sid)), () => `back in the list: ${sid}`, 'unarchived');
  const remove = (sid: string, more = 0) => act(sid, () => apiDelete(deletePath(sid, more > 0), { admin: true }),
    (r) => (more > 0
      ? `deleted the whole conversation · ${counted(r?.deleted?.length ?? more + 1, 'session')} · ${counted(arr(r, 'backups').filter(Boolean).length, 'backup')}`
      : `deleted ${sid}${r?.backup ? ` · backup at ${r.backup}` : ''}`), 'deleted', partDeleted);
  const pin = (sid: string) => act(sid, () => apiPost(pinPath(sid)),
    () => `pinned ${sid} · never archived or deleted by retention`, 'pinned');
  const unpin = (sid: string) => act(sid, () => apiPost(unpinPath(sid)), () => `unpinned ${sid}`, 'unpinned');
  const rename = () => {
    if (!renaming) return;
    const { sid } = renaming;
    const title = renaming.title.trim();
    if (!title) return;
    const current = beginMutation();
    setBusy(sid); setError(''); setNote('');
    apiPatch(titlePath(sid), { title })
      .then((r: any) => {
        if (!current()) return;
        setRenaming(null); setNote(`renamed ${sid} · ${r?.title || title}`); setBusy(''); reload();
      })
      .catch((err) => { if (current()) setError(`not renamed · ${refusalReason(err, 'refused')}`); })
      .finally(() => { if (current()) setBusy(''); });
  };
  const confirmingMore = Number(list.find((s: any) => (s?.session_id || s?.id) === confirming)?.continuations) || 0;
  const flip = (next: boolean, nextProject = projectFilter, nextTelegram = telegramFilter, nextVisitors = visitors) => {
    if (next === archived && nextProject === projectFilter && nextTelegram === telegramFilter && nextVisitors === visitors) return;
    clearPreview();
    ++scopeGeneration.current;
    ++mutationGeneration.current;
    ++requestGeneration.current;
    ++pageRequest.current;
    pageBusy.current = false;
    setLoadingOlder(false);
    setLoading(false);
    setBusy('');
    setList([]);
    setListError('');
    setNextCursor(null);
    setOlderError('');
    setPaginationUnavailable(false);
    setActivityUnavailable(false);
    seenCursors.current.clear();
    setArchived(next);
    setVisitors(nextVisitors);
    setProjectFilter(nextProject);
    setTelegramFilter(nextTelegram);
    setQuery('');
    setAgentFilter('all');
    setDateFilter('all');
    setSourceFilter('all'); setNoTools(false); setMinTools(''); setMaxTools('');
    setReadFilter('all');
    setConfirming('');
    setNote('');
    setError('');
    setResumed(null);
    setBranchReceipt(null);
    setRenaming(null);
    setTicked(new Set());
  };
  const loadProjects = async () => {
    const request = ++projectsRequest.current;
    setProjectsLoading(true); setProjectsError('');
    try {
      const result = await listWorkshopBoards();
      if (!mounted.current || request !== projectsRequest.current) return;
      if (!result.ok || !Array.isArray(result.boards)) throw Error();
      const ids = new Set<string>();
      setProjects(result.boards.filter(board => {
        if (!validId(board?.id) || typeof board.title !== 'string' || !board.title.trim() || ids.has(board.id)) return false;
        ids.add(board.id);
        return true;
      }).map(board => ({id: board.id, title: board.title})));
    } catch {
      if (mounted.current && request === projectsRequest.current) setProjectsError('Could not load Workshop projects');
    } finally {
      if (mounted.current && request === projectsRequest.current) setProjectsLoading(false);
    }
  };
  const afterRestore = (result: { archived: boolean }) => {
    if (result.archived !== archived || projectFilter || telegramFilter || visitors) flip(result.archived, '', '', false);
    else {
      clearPreview();
      setQuery(''); setAgentFilter('all'); setDateFilter('all');
      setSourceFilter('all'); setNoTools(false); setMinTools(''); setMaxTools('');
      reload();
    }
  };
  return <Card title={archived ? 'ARCHIVED CHATS' : 'SESSIONS'} live={asLive(!loading && !listError)} sub={list.length} onReload={() => reload(showReadStatus)}>
    <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
      <div role="tablist" aria-label="sessions view" style={{ display: 'flex', gap: 6 }}>
        <button role="tab" aria-selected={!archived} className="tool-btn" onClick={() => flip(false)}>chats</button>
        <button role="tab" aria-selected={archived} className="tool-btn" onClick={() => flip(true)}>archived</button>
      </div>
      <button className="tool-btn" aria-pressed={visitors} onClick={() => flip(archived, projectFilter, telegramFilter, !visitors)}>visitors</button>
    </div>
    {visitors && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 5 }}>
      Conversations of website visitors, webhooks and MCP clients that are not yours. Each is put away after 7 idle days, under archived.
    </div>}
    <SessionRestore onImported={afterRestore} />
    {!paginationUnavailable && <SessionPrune chosen={chosen} disabled={!!busy || loading} onOpen={setPruning}
      onChanged={() => { clearPreview(); setTicked(new Set()); reload(); }} />}
    {!paginationUnavailable && <SessionOverview />}
    <HermesReview />
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 6 }}>
      <button className="tool-btn" disabled={projectsLoading} onClick={() => void loadProjects()}>Choose Workshop project</button>
      {projectFilter && <span style={{ fontSize: 'var(--n-fs-meta)' }}>Project filter · {projectFilter}</span>}
      {projects && <label style={{ fontSize: 'var(--n-fs-meta)', maxWidth: '100%', minWidth: 0 }}>Project <select aria-label="Filter sessions by project" style={{ maxWidth: '100%' }}
        value={projectFilter} onChange={event => flip(archived, event.target.value)}>
        <option value="">All projects</option>
        {projects.map(board => <option key={board.id} value={board.id}>{board.title} ({board.id})</option>)}
        {projectFilter && !projects.some(board => board.id === projectFilter) &&
          <option value={projectFilter}>Missing Workshop board ({projectFilter})</option>}
      </select></label>}
      {projectsError && <span role="alert">{projectsError}</span>}
      <label style={{ fontSize: 'var(--n-fs-meta)' }}>Channel <select aria-label="Filter sessions by Telegram" value={telegramFilter}
        onChange={event => flip(archived, projectFilter, event.target.value as TelegramFilter)}>
        <option value="">All channels</option>
        <option value="only">Only Telegram</option>
        <option value="hide">Hide Telegram</option>
      </select></label>
    </div>
    {telegramFilter && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 5 }}>
      Telegram chats are the ones that hold a message sent from Telegram. A chat shared with the desktop or continued there before Nerva recorded this can be missing from them.
    </div>}
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 4 }}>
      <input aria-label="Search loaded recent sessions" type="search" maxLength={256}
        placeholder="Search loaded recent sessions" value={query}
        onChange={(event) => changeSearch(event.target.value)}
        style={{ flex: 1, minWidth: 0, fontSize: 'var(--n-fs-label)', background: 'transparent', color: 'var(--ink)',
          border: '1px solid var(--panel-line)', borderRadius: 3, padding: '5px 7px' }} />
      {query.length > 0 && <button className="tool-btn" aria-label="Clear session search"
        onClick={() => changeSearch('')}>clear</button>}
    </div>
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 5 }}>
      Searches the recent sessions loaded here, not message text.
    </div>
    <label style={{ display: 'block', fontSize: 'var(--n-fs-meta)', marginBottom: 5 }}>
      <input type="checkbox" aria-label="Show source and tool counts" checked={showActivity} onChange={changeActivity} /> Show source and tool counts
    </label>
    {showActivity && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 5 }}>
      Reads saved chat histories. Counts cover recorded tool calls in retained assistant messages, not a session’s lifetime. Text-only imports may show no recorded calls even if tools were used.
    </div>}
    {activityUnavailable && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 5 }}>
      Source and tool counts are unavailable on this account or hub.
    </div>}
    <label style={{ display: 'block', fontSize: 'var(--n-fs-meta)', marginBottom: 5 }}>
      <input type="checkbox" aria-label="Show read status" checked={showReadStatus} onChange={changeReadStatus} /> Show read status
    </label>
    {readStatusUnavailable && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 5 }}>
      Read status is unavailable on this account or hub.
    </div>}
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 5 }}>
      <label style={{ fontSize: 'var(--n-fs-meta)' }}>Agent <select aria-label="Filter loaded sessions by agent" value={agentFilter}
        onChange={(event) => { clearFilterContext(); setAgentFilter(event.target.value); }}>
        <option value="all">All agents</option>
        <option value="unassigned">Unassigned</option>
        {agentOptions.map((agent) => <option key={agent} value={`agent:${agent}`}>{agent}</option>)}
      </select></label>
      <label style={{ fontSize: 'var(--n-fs-meta)' }}>Date <select aria-label="Filter loaded sessions by date" value={dateFilter}
        onChange={(event) => { clearFilterContext(); setDateFilter(event.target.value as DateFilter); }}>
        <option value="all">All dates</option>
        <option value="7">Last 7 days</option>
        <option value="30">Last 30 days</option>
        <option value="unknown">Unknown date</option>
      </select></label>
      {activityReady && <>
        <label style={{ fontSize: 'var(--n-fs-meta)' }}>Source <select aria-label="Filter loaded sessions by source" value={sourceFilter}
          onChange={event => { clearFilterContext(); setSourceFilter(event.target.value); }}>
          <option value="all">All sources</option>
          {SOURCES.map(source => <option key={source} value={source}>{source}</option>)}
        </select></label>
        <label style={{ fontSize: 'var(--n-fs-meta)' }}><input type="checkbox" aria-label="Only sessions with no recorded calls"
          checked={noTools} onChange={event => { clearFilterContext(); setNoTools(event.target.checked); setMinTools(''); setMaxTools(''); }} /> No recorded calls</label>
        <label style={{ fontSize: 'var(--n-fs-meta)' }}>Min tools <input aria-label="Minimum tool calls" type="number" min="0" step="1"
          aria-invalid={invalidRange} value={minTools} onChange={event => setToolBound(event.target.value, setMinTools)}
          style={{ width: '5em', maxWidth: '100%' }} /></label>
        <label style={{ fontSize: 'var(--n-fs-meta)' }}>Max tools <input aria-label="Maximum tool calls" type="number" min="0" step="1"
          aria-invalid={invalidRange} value={maxTools} onChange={event => setToolBound(event.target.value, setMaxTools)}
          style={{ width: '5em', maxWidth: '100%' }} /></label>
      </>}
      {readStatusReady && <label style={{ fontSize: 'var(--n-fs-meta)' }}>Read status <select aria-label="Filter loaded sessions by read status"
        value={readFilter} onChange={event => { clearFilterContext(); setReadFilter(event.target.value); }}>
        <option value="all">All read statuses</option>
        <option value="unread">Unread</option>
      </select></label>}
      {filtersActive && <button className="tool-btn" aria-label="Reset filters for sessions" onClick={resetFilters}>reset filters</button>}
    </div>
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 5 }}>
      Filters apply to all pages loaded here. Project and channel filtering also reach older saved pages. Dates use your local calendar and recent ranges exclude future dates. Tool filters skip unknown counts.
    </div>
    <State e={listError || null} loading={loading} n={list.length} />
    {preview && !list.some(row => sessionIdentity(row) === preview.sid) && !loading && <div role="status">
      The open review is no longer in the loaded page. Reopen it from the list before marking.
      <button className="tool-btn" aria-label="close retained conversation" onClick={clearPreview}>close</button>
    </div>}
    {invalidRange && <div role="alert">The minimum cannot exceed the maximum.</div>}
    {!invalidRange && !loading && !listError && list.length > 0 && (normalizedQuery || filtersActive) && visibleSessions.length === 0 &&
      <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
        {filtersActive ? 'No loaded sessions match these filters' : 'No recent sessions match this search'}
      </div>}
    {!paginationUnavailable && loadedIds.length > 0 && <label style={{ display: 'block', fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
      <input type="checkbox" aria-label="Select all chats shown" checked={chosen.length === loadedIds.length}
        onChange={(event) => setTicked(new Set(event.target.checked ? loadedIds : []))} /> Select all shown
    </label>}
    {visibleSessions.map((s: any, i: number) => {
      const sid = s?.session_id || s?.id || (typeof s === 'string' ? s : '');
      const pinned = typeof s?.pinned_at === 'string' && s.pinned_at !== '';
      const more = Number(s?.continuations) || 0;
      const group = sessionDateGroup(s);
      const groupStart = i === 0 || group !== sessionDateGroup(visibleSessions[i - 1]);
      const separator = groupStart && <div data-testid="session-date-group" role="heading" aria-level={3}
        style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 10, marginBottom: 3 }}>{group}</div>;
      if (renaming?.sid === sid) return <React.Fragment key={sid || i}>{separator}<Row>
        <input aria-label={`title for ${sid}`} value={renaming.title} maxLength={100} autoFocus
          onChange={(ev) => setRenaming({ sid, title: ev.target.value })}
          onKeyDown={(ev) => { if (ev.key === 'Enter') rename(); if (ev.key === 'Escape') setRenaming(null); }}
          style={{ flex: 1, minWidth: 0, fontSize: 'var(--n-fs-label)', background: 'transparent', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 3, padding: '2px 5px' }} />
        <button className="tool-btn" disabled={!!busy || !renaming.title.trim()} aria-label={`save title for ${sid}`} onClick={rename}>
          {busy === sid ? 'saving…' : 'save'}
        </button>
        <button className="tool-btn" disabled={!!busy} aria-label="cancel rename" onClick={() => setRenaming(null)}>cancel</button>
      </Row></React.Fragment>;
      return <React.Fragment key={sid || i}>{separator}
      <div className="n-row" style={{ flexWrap: 'wrap', overflowWrap: 'anywhere' }}>
        {!paginationUnavailable && validId(sid) && <input type="checkbox" aria-label={`select ${sid}`} checked={ticked.has(sid)}
          onChange={(event) => tick(sid, event.target.checked)} />}
        {/* H413: the session's title (its first words, then the local model's name); the id stays visible. */}
        {s?.title
          ? <span style={{ fontSize: 'var(--n-fs-label)', color: 'var(--ink)' }} title={sid}>{s.title}
              <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginLeft: 6 }}>{sid.slice(0, 8)}</span></span>
          : <span style={{ ...mono, color: 'var(--accent-light)' }}>{sid}</span>}
        {pinned && <span data-testid="pinned-badge" title={`pinned ${showStamp(s.pinned_at)}`}
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--amber)' }}>pinned</span>}
        {validId(s?.project_id) && <button className="tool-btn" data-testid="project-badge" aria-label={`Filter sessions by project ${s.project_id}`}
          onClick={() => flip(archived, s.project_id)}
          title={`filed under project ${s.project_id}`}
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>project · {s.project_id}</button>}
        {s?.delivery_channel === 'telegram' && <span data-testid="telegram-badge" title="holds a message sent from Telegram"
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>telegram</span>}
        {archived && (s?.archived_reason === 'auto_idle' || s?.archived_reason === 'imported' || s?.archived_reason === 'manual') && <span data-testid="archive-origin-badge"
          title={`archive origin: ${s.archived_reason}`}
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>{s.archived_reason === 'auto_idle' ? 'auto-idle' : s.archived_reason}</span>}
        {/* D13: the process a live chat is held by; the footer's runtime details say who started it. */}
        {Number.isSafeInteger(s?.holder?.pid) && s.holder.pid > 0 && <span data-testid="holder-badge"
          title={`${s.holder.answering === true ? 'a turn is running' : 'a chat is open'} on this session in the hub process ${s.holder.pid}`}
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>{s.holder.answering === true ? 'answering' : 'open'} · process {s.holder.pid}</span>}
        {more > 0 && <span data-testid="lineage-badge"
          title={`${counted(more, 'other session')} in this conversation (earlier parts, other branches)`}
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>+{more}</span>}
        {s?.earlier_part === true && <span data-testid="earlier-part-badge"
          title="an earlier part of this conversation, used again after it was continued — its later turns are only here"
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>earlier part · in use</span>}
        {readStatusReady && <span aria-label={`Read status: ${s.read_state}`} title={`Read status: ${s.read_state}`}
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: s.read_state === 'unread' ? 'var(--amber)' : 'var(--ink-2)' }}>
          <span aria-hidden="true">● </span>{s.read_state}
        </span>}
        {spokenBy(s?.speakers) && <span data-testid="speakers-badge" title="who has spoken in this conversation besides the owner; 'unidentified' is a speaker the hub cannot place, such as its microphone"
          style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--amber)' }}>{spokenBy(s.speakers)}</span>}
        {activityReady && <>
          <span data-testid="session-source" style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{s.source}</span>
          <span data-testid="session-tool-count" style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            {s.tool_calls === null ? 'Unknown recorded calls' : s.tool_calls === 0 ? 'No recorded calls'
              : `${s.tool_calls} recorded call${s.tool_calls === 1 ? '' : 's'}`}
          </span>
        </>}
        <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{s?.turns ?? s?.count ?? ''}</span>
        {sid && <button className="tool-btn" disabled={!!busy} aria-label={`preview retained conversation ${sid}`}
          aria-expanded={preview?.sid === sid} onClick={() => void openPreview(sid)}>preview</button>}
        {sid && <button className="tool-btn" aria-label={`usage of ${sid}`} aria-expanded={figures === sid}
          onClick={() => setFigures(figures === sid ? '' : sid)}>usage</button>}
        {sid && <button className="tool-btn" disabled={!!busy} aria-label={`rename ${sid}`}
          onClick={() => { clearPreview(); setError(''); setNote(''); setRenaming({ sid, title: String(s?.title || '') }); }}>rename</button>}
        {sid && (pinned
          ? <button className="tool-btn" disabled={!!busy} aria-label={`unpin ${sid}`} onClick={() => unpin(sid)}>unpin</button>
          : <button className="tool-btn" disabled={!!busy} aria-label={`pin ${sid}`} onClick={() => pin(sid)}>pin</button>)}
        {sid && !archived && <>
          <button className="tool-btn" disabled={!!busy} aria-label={`resume ${sid}`} onClick={() => resume(resumeTarget(s))}>
            {busy === resumeTarget(s) ? 'resuming…' : 'resume'}
          </button>
          {s?.holder?.answering === true && <button className="tool-btn" disabled={!!busy} aria-label={`stop the reply in ${sid}`}
            title="stops the reply that is being written there, also when another device started it" onClick={() => stopReply(sid)}>stop reply</button>}
          <button className="tool-btn" disabled={!!busy} aria-label={`archive ${sid}`} onClick={() => archive(sid)}>archive</button>
          <button className="tool-btn" disabled={!!busy} aria-label={`close ${sid}`}
            title="ends what this conversation still runs, then puts it under archived; nothing is deleted" onClick={() => close(sid)}>close</button>
        </>}
        {sid && archived && <>
          <button className="tool-btn" disabled={!!busy} aria-label={`resume ${sid}`} onClick={() => resume(resumeTarget(s))}>resume</button>
          <button className="tool-btn" disabled={!!busy} aria-label={`unarchive ${sid}`} onClick={() => unarchive(sid)}>unarchive</button>
          {confirming === sid
            ? <button className="tool-btn" disabled={!!busy} aria-label={`confirm delete ${sid}`} style={{ color: 'var(--red)' }}
                onClick={() => remove(sid, more)}>{more > 0 ? `confirm: delete the whole conversation (${counted(more + 1, 'session')})` : 'confirm: delete for good'}</button>
            : <button className="tool-btn" disabled={!!busy} aria-label={`delete ${sid} permanently`}
                onClick={() => setConfirming(sid)}>delete permanently</button>}
        </>}
      </div>
      {sid && figures === sid && <SessionFigures key={sid} session={sid} />}
      {preview?.sid === sid && <section aria-label={`retained conversation ${sid}`}
        style={{ padding: 8, overflowWrap: 'anywhere', borderBottom: '1px solid var(--panel-line)' }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ ...noteS }}>Retained conversation · {sid}</span>
          <button className="tool-btn" aria-label={`close retained conversation ${sid}`} onClick={clearPreview}>close</button>
          <button className="tool-btn" disabled={preview.downloading} aria-label={`download retained conversation JSON ${sid}`}
            onClick={() => void downloadTranscript(sid)}>{preview.downloading ? 'saving…' : 'download JSON'}</button>
          <button className="tool-btn" disabled={preview.downloading} aria-label={`download portable chat JSON ${sid}`}
            onClick={() => void downloadTranscript(sid, true)}>{preview.downloading ? 'saving…' : 'download portable JSON'}</button>
        </div>
        <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          Nerva checks retained user and assistant text for secrets before export.
          Compacted archives, tool results, media and system messages stay out of the file.
          The portable export holds readable private text. Store it somewhere private.
        </p>
        {preview.loading && <div role="status">Loading retained conversation…</div>}
        {preview.error && <div role="alert" style={{ color: 'var(--red)', fontSize: 'var(--n-fs-meta)' }}>{preview.error}</div>}
        {preview.note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)' }}>{preview.note}</div>}
        {preview.stale && <button className="tool-btn" aria-label={`refresh preview ${sid}`}
          onClick={() => void openPreview(sid)}>refresh preview</button>}
        {preview.data && readStatusReady && readRevision(preview.data.read_revision) &&
          ['read', 'unread', 'unmarked'].includes(preview.data.read_state || '') && <div style={{ display: 'flex', gap: 6 }}>
            <button className="tool-btn" aria-label={`mark ${sid} as read`} disabled={preview.stale || preview.marking || preview.downloading || preview.data.read_state === 'read'}
              onClick={() => void markRead(sid, true)}>mark read</button>
            <button className="tool-btn" aria-label={`mark ${sid} as unread`} disabled={preview.stale || preview.marking || preview.downloading || preview.data.read_state === 'unread'}
              onClick={() => void markRead(sid, false)}>mark unread</button>
          </div>}
        {preview.data && <>
          <div style={{ fontSize: 'var(--n-fs-meta)' }}>{counted(preview.data.turn_count, 'retained text turn')} · redacted</div>
          {(earlierPage(preview.data) !== null || preview.data.next_turn !== undefined) && <div
            style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 'var(--n-fs-meta)' }}>
            {earlierPage(preview.data) !== null && <>
              <span>{counted(preview.data.earlier_turns!, 'earlier message')} not shown</span>
              <button className="tool-btn" aria-label={`earlier messages of ${sid}`}
                onClick={() => void openPreview(sid, earlierPage(preview.data!)!)}>earlier</button></>}
            {preview.data.next_turn !== undefined && <button className="tool-btn" aria-label={`later messages of ${sid}`}
              onClick={() => void openPreview(sid, preview.data!.next_turn)}>later</button>}
            <span>Download JSON saves the messages shown here; a portable file holds only the newest messages. For every message, run <code>nerva sessions transcript {sid} --all</code>.</span>
          </div>}
          {preview.data.turn_count === 0 && <div style={{ fontSize: 'var(--n-fs-meta)' }}>No retained text turns.</div>}
          <div style={{ maxHeight: 320, overflow: 'auto', overflowWrap: 'anywhere' }}>
            {preview.data.turns.map((turn, index) => <div key={index} style={{ paddingTop: 8 }}>
              <div style={{ ...mono, color: 'var(--ink-2)' }}>{turn.role}{turn.agent_id ? ` · ${turn.agent_id}` : ''}{turn.timestamp ? ` · ${showStamp(turn.timestamp)}` : ''}</div>
              <div style={{ whiteSpace: 'pre-wrap', fontSize: 'var(--n-fs-label)' }}>{turn.content}</div>
              {turn.interrupted_reply && <div style={{ whiteSpace: 'pre-wrap', fontSize: 'var(--n-fs-meta)' }}>
                {typeof turn.interrupted_reply.text === 'string' && turn.interrupted_reply.text
                  ? `The reply was cut off after: ${turn.interrupted_reply.text}` : 'The reply was cut off. None of its text is saved.'}</div>}
            </div>)}
          </div>
        </>}
        <SessionCheckouts key={sid} sid={sid} />
        {preview.data && <SessionBranch sid={sid}
          onBranch={(receipt) => { setBranchReceipt(receipt); reload(); }}
          onMove={(result) => { setNote(`Moved ${result.moved} session${result.moved === 1 ? '' : 's'} to ${result.project_id ?? 'unfiled'}.`); reload(); }} />}
      </section>}
      </React.Fragment>;
    })}
    {paginationUnavailable && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 5 }}>
      Showing the latest 20 sessions. Loading older sessions is unavailable on this account or hub.
    </div>}
    {olderError && <div role="alert" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 4 }}>
      Could not load older sessions · {olderError}
    </div>}
    {nextCursor && !paginationUnavailable && <div style={{ marginTop: 6 }}>
      <button className="tool-btn" disabled={loading || loadingOlder} onClick={loadOlder}
        aria-label={olderError ? 'Retry loading older sessions' : 'Load older sessions'}>
        {loadingOlder ? 'loading older sessions…' : olderError ? 'retry older sessions' : 'load older sessions'}
      </button>
    </div>}
    {archived && confirming && <div role="note" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
      A backup is written first; then the conversation, its checkpoints and its checklist are gone from the hub
      {confirmingMore > 0 ? ` — all ${confirmingMore + 1} sessions of it, earlier parts and other branches included, each with its own backup.` : '.'}</div>}
    {error && <div role="alert" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 4 }}>{error}</div>}
    {note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{note}</div>}
    {branchReceipt && <div role="status" data-testid="session-branch-receipt" style={{ fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere', marginTop: 4 }}>
      {branchReceipt.existing ? 'Existing' : 'Created'} independent branch {branchReceipt.session_id} from {branchReceipt.source_session_id}
      {' '}through message {branchReceipt.through_turn} · {branchReceipt.turn_count} text turns · project at creation {branchReceipt.project_id ?? 'unfiled'}.
      <button className="tool-btn" disabled={!!busy} aria-label={`resume new branch ${branchReceipt.session_id}`}
        onClick={() => resume(branchReceipt.session_id)}>resume new chat</button>
    </div>}
    {resumed && (resumed.recap
      ? <RecapView recap={resumed.recap} session={resumed.session} />
      : <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>resumed {resumed.session}</div>)}
  </Card>;
}
