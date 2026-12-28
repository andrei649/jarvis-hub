import { appUrl } from '../base-path';
import { savedChatWire, wireFetch } from './chat-wire';
import { backupSaveWorker, saveBackup, saveBackupWithTicket } from './backup-save';
import { pageOriginHeaders } from './page-origin';
import { csrfToken, isNetworkedOrigin, loadOwnerSession, ownerSession, requireSignIn } from './owner-session';
import { repeats, secretsIn } from './repeats';
/* HUD v2 · API client — same-origin fetch with an optional user token and graceful
   errors. The guarded endpoints (/api/agents, /dashboard, /tasks, /ticker) are
   localhost-exempt, so the single-user local case needs no token; on a loopback origin a
   401 prompts once for X-User-Token and retries (mirrors v1 auth.js). A token the hub
   refuses is dropped, and a control on the page (owner-sign-in.tsx) takes another. On a networked
   origin (H509) the owner signs in instead: the hub keeps an HttpOnly session cookie,
   every write carries the session's X-CSRF-Token, and a 401 opens the sign-in screen. */

const TOKEN_KEY = 'hud.user_token';
const ADMIN_KEY = 'hud.admin_token';
/** Fired when this page takes or drops its user token: what it could not read before, it may now. */
export const TOKEN_CHANGED = 'hud:token-changed';

export function getToken(): string {
  try { return localStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; }
}
export function setToken(v: string): void {
  try { v ? localStorage.setItem(TOKEN_KEY, v) : localStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
  if (v) wantToken(false);
  window.dispatchEvent(new Event(TOKEN_CHANGED));
}

/* On a loopback page: the hub asks for a user token and this page has none that it takes. */
let _tokenWanted = false;
const _tokenSubs = new Set<(wanted: boolean) => void>();
export function tokenWanted(): boolean { return _tokenWanted; }
export function onTokenWanted(fn: (wanted: boolean) => void): () => void {
  _tokenSubs.add(fn);
  return () => { _tokenSubs.delete(fn); };
}
function wantToken(wanted: boolean): void {
  if (_tokenWanted === wanted) return;
  _tokenWanted = wanted;
  _tokenSubs.forEach((fn) => fn(wanted));
}

let _checking: { token: string; refused: Promise<boolean> } | null = null;
/** Whether the hub refuses this user token ('' for none) where one is enough. A 401 alone does not say
    so: an owner's route answers it to a good user token too. Many reads that fail at once ask once. */
export function tokenRefused(token: string): Promise<boolean> {
  if (_checking?.token === token) return _checking.refused;
  const headers: Record<string, string> = { Accept: 'application/json', ...pageOriginHeaders() };
  if (token) headers['X-User-Token'] = token;
  const refused = fetch(appUrl('/api/agents'), { headers, credentials: 'same-origin', cache: 'no-store' })
    .then((r) => r.status === 401, () => false);
  const mine = _checking = { token, refused };
  void refused.then(() => { if (_checking === mine) _checking = null; });
  return refused;
}
export function getAdminToken(): string {
  try { return localStorage.getItem(ADMIN_KEY) || ''; } catch { return ''; }
}

const WRITES = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

let _tokenCheck: { token: string; works: Promise<boolean>; answered: boolean } | null = null;
let _refusedToken = '';   // the kept owner token the hub last refused

/** Whether the hub accepts the owner token kept in this browser. Asked once per page and
 *  token, and `again` when an owner request that carried it was refused. Always false on
 *  loopback, where there is no sign-in screen to decide about. */
export function ownerTokenWorks(again = false): Promise<boolean> {
  const token = getAdminToken();
  if (!token || !isNetworkedOrigin()) return Promise.resolve(false);
  if (_tokenCheck?.token !== token || (again && _tokenCheck.answered && _refusedToken !== token)) {
    const check = { token, answered: false, works: Promise.resolve(false) };
    check.works = fetch(appUrl('/autonomy/mode'), { credentials: 'same-origin', cache: 'no-store',
      headers: { Accept: 'application/json', ...pageOriginHeaders(), 'X-Admin-Token': token } })
      .then((res) => {
        const refused = res.status === 401 || res.status === 403;
        // A busy or failing hub has not judged the token: ask again next time.
        if (!res.ok && !refused) throw new Error(`token not judged: ${res.status}`);
        check.answered = true;
        _refusedToken = refused ? token : '';
        return res.ok;
      })
      .catch(() => { if (_tokenCheck === check) _tokenCheck = null; return false; });
    _tokenCheck = check;
  }
  return _tokenCheck.works;
}

function buildHeaders(admin?: boolean, method = 'GET'): Record<string, string> {
  const h: Record<string, string> = { Accept: 'application/json', ...pageOriginHeaders() };
  const u = getToken();
  if (u) h['X-User-Token'] = u;
  // The hub reads no session beside a header token, so one it refused gives way to the session.
  if (admin) { const a = getAdminToken(); if (a && !(a === _refusedToken && csrfToken())) h['X-Admin-Token'] = a; }
  // H509: a cookie-authenticated write must echo the session's CSRF token. Sent only
  // when no header credential rides along (a header request is judged on its own). An
  // owner route never reads a guest token, so one kept here does not replace the session.
  if (WRITES.has(method) && !h['X-Admin-Token'] && (admin || !h['X-User-Token'])) {
    const c = csrfToken();
    if (c) h['X-CSRF-Token'] = c;
  }
  if (WRITES.has(method)) Object.assign(h, editedProfileHeader());
  return h;
}

/* H203 — the profile the page says an edit applies to (frame/SettingsScope.tsx). Every write
   names it, and the hub refuses the write when it runs another profile (_deps.py). While the
   page is still reading the name, a write waits for it. */
let _editedProfile = '';
let _profileReading: Promise<unknown> | null = null;
export function setEditedProfile(name: string): void { _editedProfile = name; }
export function editedProfileHeader(): Record<string, string> {
  return _editedProfile ? { 'X-Nerva-Profile': _editedProfile } : {};
}
export function readingEditedProfile(reading: Promise<unknown>): void {
  if (_editedProfile) return;
  const done = () => { if (_profileReading === reading) _profileReading = null; };
  _profileReading = reading;
  void reading.then(done, done);
}
/** What a write waits for: null, and so no wait, once the profile is known or cannot be read. */
export function profileReading(method: string): Promise<unknown> | null {
  return WRITES.has(method) && _profileReading ? _profileReading.catch(() => {}) : null;
}
/** The emergency stop typed in the conversation. */
const STOP_TURN = /^\s*\/(?:nerva\s+)?(?:pause|stop|estop)(?!\S)/i;
/** A stop neither waits nor names a profile: it stops the hub that answers. */
const isStop = (path: string, body: unknown): boolean => path === '/api/ops/estop/engage' || path === '/chat/interrupt'
  || (path === '/chat/stream' && STOP_TURN.test(String((body as { message?: unknown } | undefined)?.message ?? '')))
  || (path === '/api/security/kill-switch' && (body as { engage?: unknown } | undefined)?.engage === true);

/** On a networked origin, the session's CSRF token is learned before the first write. */
function needsOwnerSession(method: string): boolean {
  return WRITES.has(method) && isNetworkedOrigin() && !ownerSession();
}

/** Explicit one-attempt transport for proposals whose response can be lost.
 * It shares the HUD's header credentials, but never prompts, follows redirects,
 * or retries a mutation. Callers bound and validate the response body. */
export function apiFetchOnce(path: string, opts: {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'; body?: unknown; admin?: boolean; signal?: AbortSignal; accept?: string;
  /** Extra headers of this call; they never replace the hub's own credential headers. */
  headers?: Record<string, string>;
} = {}): Promise<Response> {
  if (!path.startsWith('/') || path.startsWith('//') || path.includes('\\') || /[\u0000-\u0020\u007f]/.test(path)) {
    return Promise.reject(new Error('same-origin path required'));
  }
  const stop = isStop(path, opts.body);
  const reading = stop ? null : profileReading(opts.method || 'GET');
  if (reading) return reading.then(() => apiFetchOnce(path, opts));
  const headers = { ...opts.headers, ...buildHeaders(opts.admin, opts.method || 'GET') };
  if (stop) delete headers['X-Nerva-Profile'];
  headers.Accept = opts.accept || 'application/json';
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  const sent = fetch(appUrl(path), { method: opts.method || 'GET', headers, signal: opts.signal,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    redirect: 'error', credentials: 'same-origin', cache: 'no-store' });
  if (!WRITES.has(opts.method || 'GET')) return sent;
  // The caller words its own refusals; a full disk is said for it, because none of them can tell.
  return Promise.resolve(sent).then((res) => {
    if (res && !res.ok && storageFull(res)) {
      reportActionFailure(opts.method!, path, res.status, `${opts.method} ${path} -> ${res.status}`, { reason: 'storage_full' });
    }
    return res;
  });
}

/** One-attempt, same-origin Office preview. The raw file carries no local name or path. */
export async function apiPostOfficePreview(file: File, kind: 'docx' | 'xlsx' | 'pptx', signal: AbortSignal, offset = 0): Promise<Response> {
  if (needsOwnerSession('POST')) await loadOwnerSession();
  const headers = buildHeaders(false, 'POST');
  headers['Content-Type'] = 'application/octet-stream';
  return fetch(appUrl(`/api/canvas/office-preview?kind=${kind}${offset ? `&offset=${offset}` : ''}`), {
    method: 'POST', headers, body: file, signal, redirect: 'error',
    credentials: 'same-origin', cache: 'no-store',
  });
}

/** One-attempt Blender inspection: raw bytes only, with the same owner write protections. */
export async function apiPostBlenderPreview(file: File, signal: AbortSignal): Promise<Response> {
  if (needsOwnerSession('POST')) await loadOwnerSession();
  const headers = buildHeaders(true, 'POST');
  headers['Content-Type'] = 'application/octet-stream';
  return fetch(appUrl('/api/canvas/blender-preview'), {
    method: 'POST', headers, body: file, signal, redirect: 'error',
    credentials: 'same-origin', cache: 'no-store',
  });
}

/** One file the owner attaches to a question, as raw bytes (H522). */
export async function apiPostChatFile(path: string, file: File, signal: AbortSignal): Promise<Response> {
  if (needsOwnerSession('POST')) await loadOwnerSession();
  await profileReading('POST');
  const headers = buildHeaders(true, 'POST');
  headers['Content-Type'] = 'application/octet-stream';
  return fetch(appUrl(path), { method: 'POST', headers, body: file, signal, redirect: 'error',
    credentials: 'same-origin', cache: 'no-store' });
}

let _prompted = false;

type ReadOptions = { admin?: boolean; cache?: RequestCache; redirect?: RequestRedirect; timeoutMs?: number; headers?: Record<string, string> };

/** A read is given up after this long, the end of its answer included, and the page shows its error instead
    of loading for ever. A write has no limit of its own: it may be done already, and a worried owner would
    send it again. `timeoutMs: 0` asks for no limit. */
export const READ_LIMIT_MS = 30_000;
/** Reads the hub may honestly work on for longer: it asks other programs, goes through a whole log or packs a file. */
const SLOW_READ = /^\/api\/(?:[a-z-]+\/)*(?:doctor|export)\b|^\/api\/security\/audit\/verify\b|^\/api\/models\/local\b|[?&]include_models=true\b/;
const SLOW_READ_LIMIT_MS = 180_000;
export const readLimit = (path: string): number => (SLOW_READ.test(path) ? SLOW_READ_LIMIT_MS : READ_LIMIT_MS);

async function request(
  method: string,
  path: string,
  body?: unknown,
  opts: ReadOptions & { signal?: AbortSignal; _retried?: boolean; _asked?: () => void } = {},
): Promise<Response> {
  // Awaited only when needed: on loopback the fetch still starts synchronously.
  const stop = isStop(path, body);
  const reading = stop ? null : profileReading(method);
  if (reading) await reading;
  if (needsOwnerSession(method)) await loadOwnerSession();
  const mergedHeaders: Record<string, string> = { ...buildHeaders(opts.admin, method), ...(opts.headers || {}) };
  if (stop) delete mergedHeaders['X-Nerva-Profile'];
  let timerId: ReturnType<typeof setTimeout> | undefined;
  let signal = opts.signal;
  if (opts.timeoutMs && opts.timeoutMs > 0) {
    const ctrl = new AbortController();
    if (opts.signal) {
      if (opts.signal.aborted) ctrl.abort(opts.signal.reason);
      else opts.signal.addEventListener('abort', () => ctrl.abort(opts.signal?.reason), { once: true });
    }
    timerId = setTimeout(() => ctrl.abort(new DOMException('Request timed out', 'TimeoutError')), opts.timeoutMs);
    signal = ctrl.signal;
  }
  const init: RequestInit = { method, headers: mergedHeaders, signal, credentials: 'same-origin',
    cache: opts.cache, redirect: opts.redirect };
  if (body instanceof Blob) {
    mergedHeaders['Content-Type'] = 'application/octet-stream';
    init.body = body;
  } else if (body !== undefined) {
    mergedHeaders['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(appUrl(path), init);
  } catch (error) {
    // No answer at all, and the caller did not give up itself: a caller's empty catch would hide it (H210).
    if (WRITES.has(method) && !opts.signal?.aborted) {
      reportActionFailure(method, path, 0, `${method} ${path} -> no answer`, { reason: signal?.aborted ? 'timeout' : 'unreachable' });
    }
    throw error;
  } finally {
    if (timerId !== undefined) clearTimeout(timerId);
  }
  if (isNetworkedOrigin() && typeof window !== 'undefined') {
    // H509: a stale CSRF token (the session was re-opened in another tab) is re-read once.
    if (res.status === 403 && WRITES.has(method) && !opts._retried && csrfToken()) {
      let detail = '';
      try { detail = String((await res.clone().json())?.detail || ''); } catch { /* not JSON */ }
      if (detail.startsWith('csrf')) {
        await loadOwnerSession(true);
        return request(method, path, body, { ...opts, _retried: true });
      }
    }
    if (res.status === 401) {
      const sent = !!mergedHeaders['X-Admin-Token'];
      // A guest token from an earlier day hides the owner's session: one that the hub refuses goes.
      const guest = mergedHeaders['X-User-Token'];
      if (!sent && guest && guest === getToken() && !opts._retried && (await loadOwnerSession()).signed_in
        && await tokenRefused(guest)) {
        if (getToken() === guest) setToken('');
        return request(method, path, body, { ...opts, _retried: true });
      }
      const works = await ownerTokenWorks(sent);
      if (sent && !works && !opts._retried && (await loadOwnerSession()).signed_in)
        return request(method, path, body, { ...opts, _retried: true });
      if (!works && !getToken()) requireSignIn();
    }
    return res;
  }
  if (res.status === 401 && typeof window !== 'undefined') {
    const sent = mergedHeaders['X-User-Token'] || '';
    // The owner's route, or a token that is still good elsewhere: another user token would not open it.
    if (getToken() === sent && (sent || opts.admin) && !(await tokenRefused(sent))) return res;
    if (sent && getToken() === sent) setToken('');
    let tok = getToken();
    if (!tok && !sent && !_prompted) {
      _prompted = true;
      tok = window.prompt('This Nerva instance is network-exposed. Enter your X-User-Token:') || '';
      if (tok) setToken(tok);
      opts._asked?.();
    }
    if (tok && tok !== sent && !opts._retried) return request(method, path, body, { ...opts, _retried: true });
    if (!tok) wantToken(true);
  }
  return res;
}

/* ── Failed-mutation sink (2026-07-27 QA, finding F-02) ───────────────────────
   The HUD swallows rejections in 27 places (`.catch(() => {})` in gap.tsx, app.tsx,
   modes.tsx, voice.ts) plus inline catches on direct apiPost/apiPut/apiDelete calls.
   The run pressed HALT ALL, the kernel answered 403 "kernel denied", the catch ate it
   and the card kept reading "ARMED · operational" — an operator told the emergency stop
   was fine when it had been refused.

   Patching call sites cannot fix this class: a new one is one `.catch(() => {})` away.
   So the failure is recorded HERE, where it is created, before it is thrown — every
   downstream swallow still leaves a trace, and the Console renders it (see
   ActionFailureBanner in gap.tsx). GETs are deliberately NOT recorded: panels already
   surface those via <State e={e}/>, and polling failures would drown the signal.        */

/** `status` 0: the hub gave no answer, so nobody knows whether the change was made. */
export type ActionFailure = { method: string; path: string; status: number; message: string; at: number;
  reason?: 'storage_full' | 'unreachable' | 'timeout';
  /** The hub's own short words about it, when its answer had any. */
  said?: string };

const MAX_FAILURES = 20;
const _failures: ActionFailure[] = [];
const _failureSubs = new Set<(f: ActionFailure[]) => void>();

export function actionFailures(): ActionFailure[] { return _failures.slice(); }

export function onActionFailure(fn: (f: ActionFailure[]) => void): () => void {
  _failureSubs.add(fn);
  return () => { _failureSubs.delete(fn); };
}

export function clearActionFailures(): void {
  _failures.length = 0;
  _failureSubs.forEach((fn) => fn(actionFailures()));
}

function reportActionFailure(method: string, path: string, status: number, message: string,
  more: Pick<ActionFailure, 'reason' | 'said'> = {}): void {
  // Pressing the same button again while the hub is away is one thing to know, not five.
  const same = status === 0 ? _failures.findIndex((f) => f.status === 0 && f.method === method && f.path === path) : -1;
  if (same >= 0) _failures.splice(same, 1);
  _failures.unshift({ method, path, status, message, at: Date.now(), ...more });
  if (_failures.length > MAX_FAILURES) _failures.length = MAX_FAILURES;
  _failureSubs.forEach((fn) => { try { fn(actionFailures()); } catch { /* a bad subscriber must not eat the report */ } });
}

async function answered(method: string, path: string, sent: Promise<Response>): Promise<Response> {
  try { return await sent; } catch (error) {
    reportActionFailure(method, path, 0, `${method} ${path} -> no answer`, { reason: 'unreachable' });
    throw error;
  }
}

/** H210: a write a panel sends with its own `fetch` (a file, a Workspace call) is recorded like every
 *  other one when it fails. The caller still reads the answer. */
export async function namedWrite(method: string, path: string, sent: Promise<Response>): Promise<Response> {
  const res = await answered(method, path, sent);
  if (!res.ok) {
    let body: unknown;
    try { body = await res.clone().json(); } catch { /* not JSON */ }
    recordRefusal(method, path, res, body);
  }
  return res;
}

/** Record a mutation failure, then rethrow so existing callers behave unchanged.

   The refusal BODY rides along on the thrown error (`err.body`) because the routes
   answer with a machine-readable `reason` and, until now, no call site could reach it:
   the throw happened before anyone read the response. A caller left guessing writes a
   plausible-looking cause of its own — exactly the fabrication this HUD exists to
   remove. `message` and `status` are untouched, so existing callers are unaffected;
   a non-JSON or empty error body simply leaves `body` undefined. */
async function failMutation(method: string, path: string, res: Response, sent?: unknown): Promise<never> {
  let body: unknown;
  try { body = await res.json(); } catch { /* non-JSON, empty, or already-consumed body */ }
  return failWithBody(method, path, res, body, sent);
}

/** H210: the hub checked its disk after this write failed (agents/core/storage_failure.py). */
const storageFull = (res: Response): boolean => res.headers?.get?.('X-Nerva-Storage-Full') === '1';

/** The answer's own sentence or code. Never a list: a validation answer can quote what was sent, and
    never one that repeats a secret from the request (*sent*): the failures are kept and shown. */
function saidIn(body: unknown, sent: unknown): string | undefined {
  if (!body || typeof body !== 'object') return undefined;
  const fields = body as Record<string, unknown>;
  const words = ['message', 'detail', 'error', 'reason'].map((key) => fields[key]).find((value) => typeof value === 'string' && value.trim());
  if (typeof words !== 'string' || secretsIn(sent).some((secret) => repeats(words, secret))) return undefined;
  return words.trim().slice(0, 300);
}

function recordRefusal(method: string, path: string, res: Response, body: unknown, sent?: unknown): string {
  const message = `${method} ${path} -> ${res.status}`;
  const said = saidIn(body, sent);
  reportActionFailure(method, path, res.status, message, { ...(storageFull(res) && { reason: 'storage_full' as const }), ...(said && { said }) });
  return message;
}

function failWithBody(method: string, path: string, res: Response, body: unknown, sent?: unknown): never {
  throw Object.assign(new Error(recordRefusal(method, path, res, body, sent)), { status: res.status, body });
}

/** A refusal the caller names as its expected answer. ToolRPC queues a gated tool's
    owner-approval task and answers 422 `approval_required` with its task id: that is the
    task being created, not a failed action, and the Console banner must not call it one
    (review of #1321). Every other refusal is still recorded and thrown. */
export type AcceptRefusal = (status: number, body: unknown) => boolean;

export async function apiGet<T = unknown>(path: string, opts?: ReadOptions): Promise<T> {
  const limit = opts?.timeoutMs ?? readLimit(path);
  const read = async (signal?: AbortSignal, asked?: () => void): Promise<T> => {
    const res = await request('GET', path, undefined, { ...opts, timeoutMs: undefined, ...(signal && { signal, _asked: asked }) });
    if (!res.ok) {
      // The refusal body rides along (`err.body`), as it does for a mutation: a caller can
      // tell the hub's own answer from a proxy's. A non-JSON body leaves it undefined.
      let body: unknown;
      try { body = await res.json(); } catch { /* non-JSON, empty, or already-consumed body */ }
      throw Object.assign(new Error(`GET ${path} -> ${res.status}`), { status: res.status, body });
    }
    return res.json() as Promise<T>;
  };
  if (!(limit > 0)) return read();
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let giveUp!: (reason: unknown) => void;
  const late = new Promise<never>((_, reject) => { giveUp = reject; });
  const start = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const reason = new DOMException('Request timed out', 'TimeoutError');
      giveUp(reason);
      ctrl.abort(reason);
    }, limit);
  };
  start();
  // The time the owner takes to answer the prompt is not the hub's.
  try { return await Promise.race([read(ctrl.signal, start), late]); }
  finally { clearTimeout(timer); }
}

/** A file's bytes (G21 file browser download). Same credentials as apiGet, no prompt retry. */
export async function apiGetBlob(path: string, opts?: { admin?: boolean }): Promise<Blob> {
  return (await apiGetFile(path, opts)).blob();
}

/** The same answer unread, for a file that goes straight to disk (H184, native-files.ts). */
export async function apiGetFile(path: string, opts?: { admin?: boolean }): Promise<Response> {
  const headers = buildHeaders(opts?.admin);
  headers.Accept = 'application/octet-stream';
  // A file may take long to arrive; that the hub starts to answer may not.
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(new DOMException('Request timed out', 'TimeoutError')), readLimit(path));
  let res: Response;
  try {
    res = await fetch(appUrl(path), { method: 'GET', headers, credentials: 'same-origin', cache: 'no-store', signal: ctrl.signal });
  } finally { clearTimeout(timer); }
  if (!res.ok) {
    let body: unknown;
    try { body = await res.json(); } catch { /* non-JSON */ }
    throw Object.assign(new Error(`GET ${path} -> ${res.status}`), { status: res.status, body });
  }
  return res;
}

/** Same guarded write path as apiPost, for the Canvas Office export's binary response. */
export async function apiExportOffice(body: { format: 'docx'; text: string } | { format: 'xlsx'; rows: string[][]; formulas?: boolean } | { format: 'pptx'; text: string }): Promise<Blob> {
  const res = await request('POST', '/api/canvas/export', body);
  if (!res.ok) await failMutation('POST', '/api/canvas/export', res);
  const expected = body.format === 'docx'
    ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    : body.format === 'pptx'
      ? 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
      : 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
  if (res.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase() !== expected) {
    throw new Error('unexpected Office export response');
  }
  return res.blob();
}

/** Send the reviewed source to this hub once and receive an edited copy. */
export async function apiEditOffice(body: { kind: 'docx' | 'xlsx' | 'pptx'; source_base64: string; target: string;
  replacement: string; sheet?: string; formula_mode?: boolean }, signal: AbortSignal): Promise<Blob> {
  if (body.source_base64.length > Math.ceil(8 * 1024 * 1024 / 3) * 4 || !body.source_base64
    || body.replacement.length > 8192 || !body.target ||
    (body.kind === 'docx' ? body.target.length > 2048 || body.sheet !== undefined
      : body.kind === 'pptx' ? body.target.length > 2048 || (body.sheet !== undefined && (!body.sheet || body.sheet.length > 200))
        : !/^[A-Z]+[1-9][0-9]*$/.test(body.target) || body.target.length > 2048 || !body.sheet || body.sheet.length > 31))
    throw new Error('invalid Office edit request');
  if (needsOwnerSession('POST')) await loadOwnerSession();
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  const expected = body.kind === 'docx'
    ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    : body.kind === 'pptx'
      ? 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
      : 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
  const res = await apiFetchOnce('/api/canvas/office-edit', { method: 'POST', body, signal, accept: expected });
  if (!res.ok) {
    let refusal: unknown;
    try { refusal = await res.json(); } catch { /* malformed refusal */ }
    throw Object.assign(new Error('Office edit refused'), { status: res.status, body: refusal });
  }
  if (res.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase() !== expected)
    throw new Error('unexpected Office edit response');
  const limit = 16 * 1024 * 1024;
  if (Number(res.headers.get('Content-Length')) > limit || !res.body) throw new Error('invalid Office edit response');
  const reader = res.body.getReader();
  const chunks: ArrayBuffer[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) throw new Error('invalid Office edit response');
      const copy = new ArrayBuffer(value.byteLength);
      new Uint8Array(copy).set(value);
      chunks.push(copy);
    }
  } catch (error) { await reader.cancel(); throw error; }
  if (!size) throw new Error('invalid Office edit response');
  return new Blob(chunks, { type: expected });
}

/** Export owner-reviewed OBJ as a native Blender project, without storing the source. */
export async function apiExportBlender(source: string): Promise<Blob> {
  if (needsOwnerSession('POST')) await loadOwnerSession();
  const headers = buildHeaders(true, 'POST');
  headers.Accept = 'application/x-blender';
  headers['Content-Type'] = 'text/plain; charset=utf-8';
  const res = await answered('POST', '/api/canvas/blender-export', fetch(appUrl('/api/canvas/blender-export'), {
    method: 'POST', headers, body: source, credentials: 'same-origin',
    cache: 'no-store', redirect: 'error',
  }));
  if (!res.ok) await failMutation('POST', '/api/canvas/blender-export', res);
  if (res.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase() !== 'application/x-blender'
      || !/^attachment;\s*filename="?[\w .-]+\.blend"?$/i.test(res.headers.get('Content-Disposition') || '')) {
    throw new Error('unexpected Blender export response');
  }
  const blob = await res.blob();
  if (!blob.size || blob.size > 64 * 1024 * 1024) throw new Error('invalid Blender project');
  const header = new Uint8Array(await blob.slice(0, 17).arrayBuffer());
  const headerText = new TextDecoder('ascii').decode(header);
  const native = /^BLENDER[_-][vV][0-9]{3}$/.test(headerText.slice(0, 12))
    || /^BLENDER[0-9]{2}-[0-9]{2}[vV][0-9]{4}$/.test(headerText);
  const zstd = header.length >= 4 && header[0] === 0x28 && header[1] === 0xb5 && header[2] === 0x2f && header[3] === 0xfd;
  if (!native && !zstd) throw new Error('invalid Blender project');
  return blob;
}

/** H162 review m4 — a large download that never sits whole in the page's memory.
 *  - No header credential (the owner's cookie session, or loopback): an anchor to the
 *    same-origin URL; the browser streams it straight to disk with the cookie.
 *  - A header token: the File System Access API, piping the response body to the file.
 *  - A backup without a picker: the HUD worker hands the stream to the browser. With no
 *    worker either (plain HTTP on a network address, blocked browser storage, a first load) or
 *    one that cannot take the stream, a one-use ticket lets the browser fetch the archive.
 *    Then the page learns only of a refusal: `requested`, and `onRefused` if one comes later. */
export async function apiDownload(path: string, filename: string, opts?: { admin?: boolean; onRefused?: (error: Error) => void }): Promise<'navigated' | 'streamed' | 'requested'> {
  const headers = buildHeaders(opts?.admin);
  const backup = path.startsWith('/api/admin/backup/download?');
  // The backup route is the owner's: a guest token kept here signs nothing for it.
  const needsHeader = !!(headers['X-Admin-Token'] || (!backup && headers['X-User-Token']));
  // Over plain HTTP from the network a browser does not say where a link's request comes from,
  // so the hub cannot count the session cookie for it.
  if (backup && !needsHeader && globalThis.isSecureContext === false && isNetworkedOrigin())
    return downloadWithTicket(path, opts?.onRefused);
  if (!needsHeader) {
    const a = document.createElement('a');
    a.href = appUrl(path); a.download = filename; a.rel = 'noopener';
    document.body.appendChild(a); a.click(); a.remove();
    return 'navigated';
  }
  const picker = (globalThis as any).showSaveFilePicker;
  const worker = typeof picker !== 'function' && backup
    ? backupSaveWorker() : null;
  if (typeof picker !== 'function' && !worker) {
    if (backup) return downloadWithTicket(path, opts?.onRefused);
    throw Object.assign(new Error('stream_unavailable'), { status: 0, body: { error: 'this browser cannot stream a download sent with a token: sign in as the owner (session)' } });
  }
  const handle = worker ? null : await picker({ suggestedName: filename });
  headers.Accept = 'application/octet-stream';
  const res = await fetch(appUrl(path), { method: 'GET', headers, credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
  if (!res.ok || !res.body) {
    let body: unknown;
    try { body = await res.json(); } catch { /* non-JSON */ }
    throw Object.assign(new Error(`GET ${path} -> ${res.status}`), { status: res.status, body });
  }
  if (backup && (res.status !== 200 || res.headers.get('Content-Type')?.split(';')[0] !== 'application/octet-stream')) {
    await res.body.cancel();
    throw Object.assign(new Error('invalid_backup'), {body:{error:'Expected a complete backup archive'}});
  }
  if (worker) {
    try { await saveBackup(worker, res, filename); } catch { return downloadWithTicket(path, opts?.onRefused); }
    return 'navigated';
  }
  const writable = await handle.createWritable();
  await res.body.pipeTo(writable);
  return 'streamed';
}

/** H162 — the header stays on this request; the browser's own download carries the ticket. */
async function downloadWithTicket(path: string, onRefused?: (error: Error) => void): Promise<'requested'> {
  const name = new URLSearchParams(path.slice(path.indexOf('?'))).get('name');
  const { ticket } = await apiPost<{ ticket: string }>('/api/admin/backup/download-ticket', { name }, { admin: true });
  await saveBackupWithTicket(ticket, onRefused);
  return 'requested';
}

/** A raw-body PUT (G21 file browser upload): the bytes as sent, never JSON-encoded. */
export async function apiPutBytes<T = unknown>(path: string, data: Blob, opts?: { admin?: boolean; accept?: AcceptRefusal }): Promise<T> {
  const { accept, ...sent } = opts || {};
  const res = await request('PUT', path, data, sent);
  if (!res.ok) {
    let refusal: unknown;
    try { refusal = await res.json(); } catch { /* non-JSON, empty, or already-consumed body */ }
    if (accept?.(res.status, refusal)) return refusal as T;
    failWithBody('PUT', path, res, refusal);
  }
  return res.json() as Promise<T>;
}

/** One owner POST of a zip file, as it is. */
export async function apiPostZip<T = unknown>(path: string, data: Blob): Promise<T> {
  await profileReading('POST');
  if (needsOwnerSession('POST')) await loadOwnerSession();
  const headers = buildHeaders(true, 'POST');
  headers['Content-Type'] = 'application/zip';
  const res = await answered('POST', path, fetch(appUrl(path), { method: 'POST', headers, body: data, credentials: 'same-origin', cache: 'no-store', redirect: 'error' }));
  if (!res.ok) await failMutation('POST', path, res);
  return res.json() as Promise<T>;
}

export async function apiPost<T = unknown>(path: string, body?: unknown,
  opts?: { admin?: boolean; accept?: AcceptRefusal; timeoutMs?: number; idempotencyKey?: string; signal?: AbortSignal }): Promise<T> {
  const reqOpts = (opts?.admin !== undefined || opts?.timeoutMs !== undefined || opts?.idempotencyKey !== undefined || opts?.signal)
    ? { admin: opts?.admin, timeoutMs: opts?.timeoutMs, ...(opts?.signal && { signal: opts.signal }),
        headers: opts?.idempotencyKey ? { 'Idempotency-Key': opts.idempotencyKey } : undefined }
    : undefined;
  const res = await request('POST', path, body, reqOpts);
  if (!res.ok) {
    if (!opts?.accept) await failMutation('POST', path, res, body);
    let refusal: unknown;
    try { refusal = await res.json(); } catch { /* non-JSON, empty, or already-consumed body */ }
    if (opts?.accept?.(res.status, refusal)) return refusal as T;
    failWithBody('POST', path, res, refusal, body);
  }
  return res.json() as Promise<T>;
}

export async function postStream(
  path: string,
  body: unknown,
  onEvent: (evt: any) => void,
  opts: { admin?: boolean; signal?: AbortSignal; headers?: Record<string, string> } = {},
): Promise<void> {
  const res = await request('POST', path, body, opts);
  if (!res.ok) await failMutation('POST', path, res, body);
  return readLegacyStream(res, path, onEvent);
}

/** Read a server-sent event stream that answers GET, once: it never prompts for a key, and the
    caller decides whether to connect again. Resolves when the hub ends the stream. */
export async function apiFollow(path: string, onEvent: (evt: any) => void,
  opts: { admin?: boolean; signal?: AbortSignal } = {}): Promise<void> {
  const res = await apiFetchOnce(path, { ...opts, accept: 'text/event-stream' });
  if (!res.ok) throw Object.assign(new Error(`GET ${path} -> ${res.status}`), { status: res.status });
  return readLegacyStream(res, path, onEvent);
}

async function readLegacyStream(res: Response, path: string, onEvent: (evt: any) => void): Promise<void> {
  if (!res.body) throw Object.assign(new Error(`stream ${path} -> ${res.status}`), { status: res.status });
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  const flush = (line: string) => {
    const s = line.trim();
    if (!s.startsWith('data:')) return;
    try { onEvent(JSON.parse(s.slice(s.indexOf(':') + 1).trim())); } catch { /* ignore */ }
  };
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (value) buf += dec.decode(value, { stream: true });
      if (done) break;
      const parts = buf.split('\n');
      buf = parts.pop() || '';
      for (const p of parts) flush(p);
    }
  } catch (err) {
    // Aborting the signal rejects the in-flight read; close the reader and
    // rethrow so the caller can tell a user stop (AbortError) from a failure.
    try { await reader.cancel(); } catch { /* already closed */ }
    throw err;
  }
  if (buf) flush(buf);
}

/** Why a kept reply can no longer be continued in this page. */
export type ReconnectEnd = 'moved' | 'restarted' | 'unavailable' | 'timeout';

/** A chat turn sends its prompt once and keeps only its relay secret in this call. With `attach`
 * it sends no prompt at all: it continues a reply this page did not start, from its first word. */
export async function postReconnectStream(path: string, body: unknown, onEvent: (evt: any) => void,
  opts: { turnId: string; admin?: boolean; signal?: AbortSignal; isCurrent: () => boolean;
    /** While waiting for the hub, `retry` tries again at once ("Reconnect now"). */
    onReconnectStateChange?: (active: boolean, retry?: () => void) => void;
    /** H678: keep the words of a reply that is cut off, or not; without it the hub decides. */
    savePartial?: boolean;
    /** The conversation, so a page that fell too far behind can ask for the reply from its start. */
    session?: string | null; instance?: string | null;
    /** `after`: when to attach. Until then the hub alone keeps the reply. */
    attach?: { take?: boolean; after?: Promise<unknown> };
    /** The hub has the turn, and keeps it this many seconds if this page goes away. */
    onKept?: (seconds: number) => void;
    /** True once this page handed its reply to another window: the hub must keep the turn. */
    handedOver?: () => boolean }): Promise<void> {
  if (!/^[a-f0-9]{32}$/.test(opts.turnId) || !globalThis.crypto?.getRandomValues)
    throw new Error('secure chat reconnection unavailable');
  const secret = Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, '0')).join('');
  const headers = { 'X-Nerva-Turn-Id': opts.turnId, 'X-Nerva-Reconnect': secret };
  const stop = isStop(path, body);
  let cursor = 0;
  let complete = false;
  let accepted = false;
  let sendUncertain = false;
  let unrecoverable = false;
  let hubSpoke = false;   // its sign of life on the connection being read
  let fromStart = !!opts.attach;
  const overWire = savedChatWire();
  let run = '';
  let windowMs = 10_000;   // what a hub that names no window keeps
  const current = () => {
    if (opts.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    if (!opts.isCurrent()) throw new Error('chat identity changed during reconnection');
  };
  const send = async (target: string, payload?: unknown, cursorHeader?: number, timeoutMs?: number): Promise<Response> => {
    current();
    const reading = stop ? null : profileReading('POST');
    if (reading) await reading;
    if (needsOwnerSession('POST')) await loadOwnerSession();
    current();
    const requestHeaders: Record<string, string> = { ...buildHeaders(opts.admin, 'POST'), ...headers,
      Accept: 'text/event-stream', ...(cursorHeader === undefined ? {} : { 'Last-Event-ID': String(cursorHeader) }) };
    if (stop) delete requestHeaders['X-Nerva-Profile'];
    if (payload !== undefined) requestHeaders['Content-Type'] = 'application/json';
    if (target === path && opts.savePartial !== undefined) requestHeaders['X-Nerva-Save-Partial'] = opts.savePartial ? 'auto' : '0';
    const timeout = timeoutMs ? new AbortController() : null;
    const signal = timeout ? opts.signal ? AbortSignal.any([opts.signal, timeout.signal]) : timeout.signal : opts.signal;
    const timer = timeout ? setTimeout(() => timeout.abort(), timeoutMs) : undefined;
    try {
      const init: RequestInit = { method: 'POST', headers: requestHeaders,
        ...(payload !== undefined ? { body: JSON.stringify(payload) } : {}), signal,
        redirect: 'error', credentials: 'same-origin', cache: 'no-store' };
      const response = overWire && (target === '/chat/stream' || target === '/chat/stream/resume')
        ? await wireFetch(target, init) : await fetch(appUrl(target), init);
      if (response.status === 401 && isNetworkedOrigin() && !getToken() && typeof window !== 'undefined') requireSignIn();
      return response;
    } finally { if (timer !== undefined) clearTimeout(timer); }
  };
  const canAttach = () => !!opts.session && !!opts.instance;
  const attach = (timeoutMs?: number) => send('/chat/stream/attach', { session_id: opts.session,
    expected_session_instance: opts.instance, ...(opts.attach?.take ? { take: true } : {}) }, undefined, timeoutMs);
  const discard = () => {
    if (!opts.isCurrent()) return;
    const timeout = new AbortController();
    setTimeout(() => timeout.abort(), 1000);
    const requestHeaders = { ...buildHeaders(opts.admin, 'POST'), ...headers };
    void fetch(appUrl('/chat/stream/discard'), { method: 'POST', headers: requestHeaders,
      signal: timeout.signal, redirect: 'error', credentials: 'same-origin', cache: 'no-store' }).catch(() => {});
  };
  const accept = (response: Response) => {
    accepted = true;
    run = response.headers.get('X-Nerva-Hub-Run') || run;
    const header = response.headers.get('X-Nerva-Reconnect-Window');
    const seconds = Number(header);
    if (header !== null && Number.isFinite(seconds) && seconds >= 0) windowMs = Math.min(seconds, 3600) * 1000;
    opts.onKept?.(windowMs / 1000);
  };
  /** The hub's refusal, with what it means for the owner. */
  const refuse = async (target: string, response: Response): Promise<never> => {
    try { return await failMutation('POST', target, response); }
    catch (error: any) {
      const code = error?.body?.error;
      const reconnectEnd: ReconnectEnd | undefined = code === 'stream_moved' || code === 'stream_attached' ? 'moved'
        : response.status !== 404 && response.status !== 409 ? undefined
          : response.status === 404 && run && typeof error?.body?.run === 'string' && error.body.run !== run ? 'restarted' : 'unavailable';
      throw Object.assign(error, { reconnectEnd });
    }
  };
  const readOrdered = async (res: Response) => {
    if (!res.body) throw new Error('chat stream missing body');
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let lines: string[] = [];
    let broken = false;
    const deliver = () => {
      if (!lines.length) return;
      const eventLines = lines;
      lines = [];
      if (eventLines.every(line => line.startsWith(':'))) { hubSpoke = true; return; }
      const fields = eventLines.filter(line => !line.startsWith(':'));
      if (fields.length !== 2 || !fields[0].startsWith('id:') || !fields[1].startsWith('data:'))
        throw new Error('invalid chat stream event');
      const idText = fields[0].slice(3).trim();
      if (!/^(0|[1-9][0-9]*)$/.test(idText)) throw new Error('invalid chat stream event id');
      const id = Number(idText);
      const event = JSON.parse(fields[1].slice(5).trim());
      if (!Number.isSafeInteger(id) || (event?.type === 'replay' ? id < cursor : fromStart || id !== cursor + 1))
        throw new Error('chat stream event gap');
      current();
      if (event?.type === 'replay') {
        // The hub folded the start of the reply into one event: whatever was drawn is drawn again.
        onEvent({ type: 'replay', shortened: event.shortened === true });
        for (const folded of Array.isArray(event.events) ? event.events : []) onEvent(folded);
        fromStart = false;
      } else onEvent(event);
      cursor = id;
      if (event?.type === 'end' || event?.type === 'session_replaced') complete = true;
    };
    try {
      while (!complete) {
        current();
        let timer!: ReturnType<typeof setTimeout>;
        let abortRead!: () => void;
        const idle = new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(Object.assign(new Error('chat stream idle'), { transport: true })), 7000);
          abortRead = () => reject(new DOMException('Aborted', 'AbortError'));
          opts.signal?.addEventListener('abort', abortRead, { once: true });
        });
        const { done, value } = await Promise.race([reader.read(), idle])
          .catch(() => { current(); throw Object.assign(new Error('chat stream disconnected'), { transport: true }); })
          .finally(() => { clearTimeout(timer); opts.signal?.removeEventListener('abort', abortRead); });
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let lineEnd: number;
        while ((lineEnd = buffer.indexOf('\n')) >= 0) {
          const line = buffer.slice(0, lineEnd).replace(/\r$/, '');
          buffer = buffer.slice(lineEnd + 1);
          if (line) lines.push(line); else deliver();
          if (complete) break;
        }
      }
    } catch (error) { broken = true; throw error; }
    finally {
      if (opts.signal?.aborted || broken) void reader.cancel().catch(() => {});
      else if (complete) {
        // Let the response end by itself, so the connection is kept for the next request.
        const giveUp = setTimeout(() => void reader.cancel().catch(() => {}), 2000);
        void (async () => { while (!(await reader.read()).done); })().catch(() => {}).finally(() => clearTimeout(giveUp));
      }
    }
  };
  try {
    let initial: Response | undefined;
    if (opts.attach?.after) {
      const aborted = new Promise<void>(resolve => {
        if (opts.signal?.aborted) resolve(); else opts.signal?.addEventListener('abort', () => resolve(), { once: true });
      });
      await Promise.race([opts.attach.after, aborted]);
      current();
    }
    try { initial = opts.attach ? await attach() : await send(path, body); }
    catch (error) { sendUncertain = true; current(); /* The send may have reached the hub; only resume it. */ }
    // A gateway can lose the response after forwarding the prompt. Only look up that turn.
    const gatewayLostReply = initial?.status === 502 || initial?.status === 504;
    if (gatewayLostReply) {
      sendUncertain = true;
      void initial?.body?.cancel().catch(() => {});
    } else if (initial) {
      if (!initial.ok) { if (opts.attach) await refuse('/chat/stream/attach', initial); else await failMutation('POST', path, initial); }
      if (initial.headers.get('X-Nerva-Reconnect') !== '1') {
        if (opts.attach) throw new Error('chat attach not accepted');
        return readLegacyStream(initial, path, onEvent);
      }
      accept(initial);
      try { await readOrdered(initial); }
      catch (error) { if (!(error as { transport?: boolean })?.transport) throw error; current(); }
    }
    if (complete) return;
    let wake = () => {};
    const retryNow = () => wake();
    opts.onReconnectStateChange?.(true, retryNow);
    let deadline = Date.now() + windowMs;
    let backoff = 250;
    const waitToResume = async (retryAfter?: string | null) => {
      current();
      const requested = !retryAfter ? 0 : /^\d+$/.test(retryAfter)
        ? Number(retryAfter) * 1000 : Date.parse(retryAfter) - Date.now();
      const delay = Math.min(deadline - Date.now(), Math.max(backoff, requested || 0));
      backoff = Math.min(backoff * 2, windowMs > 10_000 ? 5000 : 1000);
      await new Promise<void>(resolve => {
        const visible = () => { if (document.visibilityState === 'visible') done(); };
        const done = () => {
          clearTimeout(timer);
          wake = () => {};
          opts.signal?.removeEventListener('abort', done);
          if (typeof window !== 'undefined') {
            window.removeEventListener('online', done);
            document.removeEventListener('visibilitychange', visible);
          }
          resolve();
        };
        const timer = setTimeout(done, delay);
        wake = done;
        opts.signal?.addEventListener('abort', done, {once:true});
        if (typeof window !== 'undefined') {
          window.addEventListener('online', done);
          document.addEventListener('visibilitychange', visible);
        }
      });
      current();
    };
    if (gatewayLostReply && initial?.headers.has('Retry-After')) await waitToResume(initial.headers.get('Retry-After'));
    // A sleeping computer can wake up past the deadline: the hub is always asked once more.
    for (let last = false; !complete && !last;) {
      current();
      last = Date.now() >= deadline;
      const target = fromStart ? '/chat/stream/attach' : '/chat/stream/resume';
      const timeoutMs = Math.min(windowMs > 10_000 ? 5000 : 2000, Math.max(1000, deadline - Date.now()));
      let response: Response;
      try { response = fromStart ? await attach(timeoutMs) : await send(target, undefined, cursor, timeoutMs); }
      catch { if (!last) await waitToResume(); else current(); continue; }
      if ([502, 503, 504].includes(response.status)) {
        void response.body?.cancel().catch(() => {});
        if (!last) await waitToResume(response.headers.get('Retry-After'));
        continue;
      }
      if (response.status === 409 && !fromStart && canAttach()) {
        // This page fell behind what the hub keeps word for word: ask for the reply from its start.
        const refusal = await response.clone().json().catch(() => null) as { error?: string } | null;
        if (refusal?.error === 'stream_unavailable') { fromStart = true; last = false; continue; }
      }
      if (!response.ok) await refuse(target, response);
      if (response.headers.get('X-Nerva-Reconnect') !== '1') throw new Error('chat resume not accepted');
      accept(response);
      opts.onReconnectStateChange?.(false);
      const before = cursor;
      hubSpoke = false;
      try { await readOrdered(response); }
      catch (error) { if (!(error as { transport?: boolean })?.transport) throw error; current(); }
      if (!complete) {
        opts.onReconnectStateChange?.(true, retryNow);
        // A later break gets its own window once this connection worked. A long tool or an open
        // question sends no event for its whole length, so the hub's sign of life counts too.
        if (cursor > before || hubSpoke) {
          deadline = Date.now() + windowMs;
          last = false;
        }
        if (cursor > before) backoff = 250;
        else if (!last) await waitToResume();
      }
    }
    if (!complete) throw Object.assign(new Error('chat stream incomplete after reconnection'),
      { reconnectExpired: true, reconnectEnd: 'timeout' as ReconnectEnd });
  } catch (error) {
    unrecoverable = (error as { reconnectEnd?: ReconnectEnd })?.reconnectEnd !== 'moved';
    if ((accepted || sendUncertain) && !opts.signal?.aborted && error instanceof Error)
      Object.assign(error, { reconnectUncertain: true, neverAccepted: !accepted && (error as { reconnectEnd?: ReconnectEnd }).reconnectEnd === 'timeout' });
    throw error;
  } finally {
    opts.onReconnectStateChange?.(false);
    if (!opts.handedOver?.() && (accepted || sendUncertain) && (complete || opts.signal?.aborted || unrecoverable)) discard();
  }
}

export async function apiPut<T = unknown>(path: string, body?: unknown, opts?: { admin?: boolean; conflictIsExpected?: boolean; accept?: AcceptRefusal; timeoutMs?: number }): Promise<T> {
  const res = await request('PUT', path, body, opts);
  if (res.status === 409 && opts?.conflictIsExpected) {
    // The refusal body says whether this is a changed revision or a question for the owner.
    const refusal = await res.json().catch(() => undefined);
    throw Object.assign(new Error('Revision changed'), {status:409, body: refusal});
  }
  if (!res.ok) {
    const refusal: unknown = await res.json().catch(() => undefined);
    if (opts?.accept?.(res.status, refusal)) return refusal as T;
    failWithBody('PUT', path, res, refusal, body);
  }
  return res.json() as Promise<T>;
}
/* PATCH is the repo's first partial-update verb (DRA-53, `/api/notes/blocks/{id}`):
   a block edit sends only the fields that changed, and a PUT would imply the caller
   is replacing the whole block. Same failure accounting as the other mutators. */
export async function apiPatch<T = unknown>(path: string, body?: unknown, opts?: { admin?: boolean; timeoutMs?: number }): Promise<T> {
  const res = await request('PATCH', path, body, opts);
  if (!res.ok) await failMutation('PATCH', path, res, body);
  return res.json() as Promise<T>;
}
export async function apiDelete<T = unknown>(path: string, opts?: { admin?: boolean; timeoutMs?: number }): Promise<T> {
  const res = await request('DELETE', path, undefined, opts);
  if (!res.ok) await failMutation('DELETE', path, res);
  return res.json() as Promise<T>;
}
/** Revisioned owner deletes carry their expected CAS value in a JSON body. */
export async function apiDeleteBody<T = unknown>(path: string, body: unknown, opts?: { admin?: boolean }): Promise<T> {
  const res = await request('DELETE', path, body, opts);
  if (!res.ok) await failMutation('DELETE', path, res, body);
  return res.json() as Promise<T>;
}
