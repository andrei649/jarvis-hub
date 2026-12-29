import { appUrl } from '../base-path';
import { isNetworkedOrigin, pageOriginHeaders } from './page-origin';
import { inTime } from './read-limit';
/* Owner browser sign-in for a networked Nerva (H509). The hub keeps the session in an
   HttpOnly cookie the page never sees; what the page holds is the session's CSRF token,
   in memory only, which it echoes in X-CSRF-Token on every write. On a loopback origin
   none of this runs: a fresh box trusts a direct loopback browser exactly as before. */

export { isNetworkedOrigin };

/** What this browser can do from where it is, as the hub decides it: open a session with
    the owner secret, use a session, or authenticate with a header token (the owner's or a
    guest's). */
export type Capabilities = { password: boolean; token: boolean; session: boolean };

export type OwnerSession = {
  signed_in: boolean;
  csrf?: string;
  expires_at?: number;
  idle_expires_at?: number;
  sign_in_available?: boolean;
  capabilities?: Capabilities;
  /** A guest token works on the hub now, so one can be used here whatever `reason` says. */
  guest_token_available?: boolean;
  /** Why `sign_in_available` is false: the error a sign-in from here would meet. */
  reason?: 'origin_mismatch' | 'no_owner_credential' | 'https_required';
  /** The hub did not answer, so whether this browser is signed in is not known. The next need asks again. */
  unread?: true;
};

let _session: OwnerSession | null = null;
let _loading: Promise<OwnerSession> | null = null;
const _subs = new Set<(s: OwnerSession | null, wanted: boolean) => void>();
let _wanted = false;

/** What the hub last said of this browser's session; null while it has not said it. */
export function ownerSession(): OwnerSession | null { return _session?.unread ? null : _session; }
export function csrfToken(): string { return _session?.signed_in ? _session.csrf || '' : ''; }
export function signInWanted(): boolean { return _wanted; }
/** True while this browser holds an owner session (a cookie-signed-in owner). */
export function ownerSignedIn(): boolean { return !!_session?.signed_in; }

function publish(): void {
  _subs.forEach((fn) => { try { fn(_session, _wanted); } catch { /* a bad subscriber must not break auth */ } });
}

export function onOwnerSession(fn: (s: OwnerSession | null, wanted: boolean) => void): () => void {
  _subs.add(fn);
  return () => { _subs.delete(fn); };
}

/** Ask the shell to show the sign-in screen (a networked request answered 401). */
export function requireSignIn(): void {
  if (!_wanted) { _wanted = true; publish(); }
}

/** Close the sign-in screen: this browser goes on with the owner token it keeps. */
export function dismissSignIn(): void {
  if (_wanted) { _wanted = false; publish(); }
}

/** Read the session from the hub (once; `force` re-reads, e.g. after a CSRF refusal). */
export function loadOwnerSession(force = false): Promise<OwnerSession> {
  if (_loading && !force) return _loading;
  const mine: Promise<OwnerSession> = inTime(async (signal) => {
    const res = await fetch(appUrl('/api/auth/session'), {
      headers: { Accept: 'application/json', ...pageOriginHeaders() }, credentials: 'same-origin', cache: 'no-store', signal,
    });
    return res.ok ? await res.json() as OwnerSession : { signed_in: false };
  }).then((body) => {
    // A sign-in or a newer read came between: that one knows better.
    if (_loading && _loading !== mine) return _loading;
    _session = body;
    publish();
    return body;
  }).catch(() => {
    // A sign-in or a later read answered meanwhile: this one has nothing to say any more.
    if (_loading !== mine) return _session || { signed_in: false };
    _loading = null;
    _session = { signed_in: false, unread: true };
    publish();
    return _session;
  });
  _loading = mine;
  return mine;
}

export type SignInResult = { ok: true } | { ok: false; status: number; message: string; retryAfter?: number };

/** Exchange the owner secret, or a one-time code (H159), for the session cookie. Neither is stored. */
export async function signIn(entered: string, as: 'secret' | 'code' = 'secret'): Promise<SignInResult> {
  let res: Response;
  try {
    res = await fetch(appUrl('/api/auth/login'), {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ [as]: entered }),
    });
  } catch {
    return { ok: false, status: 0, message: 'The hub could not be reached.' };
  }
  let body: any = {};
  try { body = await res.json(); } catch { /* non-JSON answer */ }
  if (res.ok && body?.signed_in) {
    _session = { signed_in: true, csrf: body.csrf, expires_at: body.expires_at, sign_in_available: true,
      guest_token_available: _session?.guest_token_available };
    _loading = Promise.resolve(_session);
    _wanted = false;
    publish();
    return { ok: true };
  }
  const retryAfter = Number(res.headers.get('Retry-After')) || body?.retry_after_seconds || undefined;
  const message = res.status === 401 && as === 'secret' ? "That is not this hub's owner secret."
    : res.status === 429 ? `Too many failed attempts. Try again in ${Math.max(1, Math.ceil((retryAfter || 60) / 60))} min.`
    : (typeof body?.message === 'string' && body.message) || `Sign-in failed (${res.status}).`;
  return { ok: false, status: res.status, message, retryAfter };
}

/** The identity provider the owner may sign in with from here, or null (H159). Rejects when the hub does not say. */
export function outsideProvider(): Promise<{ name: string } | null> {
  return inTime(async (signal) => {
    const res = await fetch(appUrl('/api/auth/providers'), { credentials: 'same-origin', cache: 'no-store', signal,
      headers: { Accept: 'application/json', ...pageOriginHeaders() } });
    const listed = res.ok ? (await res.json())?.providers : null;
    const row = Array.isArray(listed) ? listed.find((p) => p?.id === 'oidc') : null;
    return row ? { name: String(row.name || 'identity provider') } : null;
  });
}

/** Leave for the provider's own page. It sends the browser back to the hub, which opens the session. */
export async function signInAtProvider(): Promise<string> {
  try {
    const res = await fetch(appUrl('/api/auth/oidc/start'), { method: 'POST', credentials: 'same-origin', cache: 'no-store',
      redirect: 'error', headers: { Accept: 'application/json' } });
    const body = await res.json();
    if (res.ok && /^https?:\/\//.test(String(body?.url))) { window.location.assign(body.url); return ''; }
    return String(body?.message || `Sign-in failed (${res.status}).`);
  } catch { return 'The hub could not be reached.'; }
}

async function post(path: string, csrf?: string): Promise<boolean> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (csrf) headers['X-CSRF-Token'] = csrf;
  try {
    const res = await fetch(appUrl(path), { method: 'POST', credentials: 'same-origin',
      cache: 'no-store', redirect: 'error', headers });
    return res.ok;
  } catch { return false; }
}

/** What is left after a sign-out: this browser could sign in, so it still can. */
function signedOut(): OwnerSession {
  return { signed_in: false, sign_in_available: true, guest_token_available: _session?.guest_token_available };
}

/** End this browser's session (the hub revokes it and expires the cookie). */
export async function signOut(): Promise<boolean> {
  const ok = await post('/api/auth/logout');
  _session = signedOut();
  _loading = Promise.resolve(_session);
  _wanted = true;
  publish();
  return ok;
}

/** End every owner browser session, on every device. */
export async function signOutEverywhere(): Promise<boolean> {
  const ok = await post('/api/auth/logout-all', csrfToken());
  if (ok) {
    _session = signedOut();
    _loading = Promise.resolve(_session);
    _wanted = true;
    publish();
  }
  return ok;
}

/** Test seam: forget everything this module learned. */
export function _resetOwnerSessionForTests(): void {
  _session = null; _loading = null; _wanted = false; _subs.clear();
}
