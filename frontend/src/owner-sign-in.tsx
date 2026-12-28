/* H509 — the owner signs in to a networked Nerva from a browser.

   Shown only on a networked origin (a LAN name or address, a tunnel), never on loopback,
   where a fresh box already trusts a direct browser. The screen appears when the hub
   says this browser holds no owner session and the hub has an owner credential to sign
   in with, or when a request answers 401. The owner secret goes to the hub once and is
   never stored by the page; the hub answers with an HttpOnly cookie the page cannot read.
   A guest with a user token can still use that token instead (kept in this browser, as
   before). An owner token kept in this browser (the headers admin tools use) that the hub
   accepts keeps the page open too: owner screens work with it, and a corner control opens
   the sign-in screen for the rest (H162). While signed in, a small corner control offers
   sign-out and sign-out everywhere.

   Another device does not need the owner secret (H159): it takes a one-time code that a
   signed-in browser shows (panels/device-sign-in.tsx, also behind the corner control), or
   the owner's account at the identity provider the hub was given.

   On loopback, a hub that asks for a user token and refused the one this page had (or got none)
   is asked again here: the first question was a browser prompt, and that comes once. */
import React, { useEffect, useState } from 'react';
import { useRomanian } from './page-lang';
import {
  dismissSignIn, isNetworkedOrigin, loadOwnerSession, onOwnerSession, ownerSession, signIn, signInWanted,
  outsideProvider, requireSignIn, signInAtProvider, signOut, signOutEverywhere, type OwnerSession,
} from './api/owner-session';
import {
  getAdminToken, getToken, onTokenWanted, ownerTokenWorks, setToken, tokenRefused, tokenWanted,
} from './api/client';
import { DeviceSignIn } from './panels/device-sign-in';
import { LABEL } from './theme/type';

/** `tokenWorks`: the hub accepts the owner token kept here; null while it is being asked. */
function needsSignIn(s: OwnerSession | null, wanted: boolean, tokenWorks: boolean | null): boolean {
  if (!s || s.signed_in) return false;
  if (getToken()) return false;               // a guest token is in use; the hub judges it
  if (tokenWorks === null) return false;
  return wanted || (!tokenWorks && s.sign_in_available === true);
}

/* Where the hub would refuse the owner secret, the screen says why and what to change, asks
   for no secret, and offers the guest token when the hub has one. Over plain HTTP from another
   device that is so unless the owner opted in (JARVIS_ALLOW_INSECURE_SIGNIN): a browser sends
   the cookie to every port of the host. Each text names every setting its fix needs: a name
   that is not in JARVIS_ALLOWED_HOSTS is refused before any page is served. */
const NO_SIGN_IN: Record<string, string> = {
  https_required: 'Owner sign-in from another device needs HTTPS: over plain HTTP your browser would send the session to every service on this machine. Use the hub over HTTPS (a new name for it also goes in JARVIS_ALLOWED_HOSTS), or ask the owner to allow it (JARVIS_ALLOW_INSECURE_SIGNIN=1).',
  origin_mismatch: 'A proxy in front of the hub changes the address you opened, so the hub cannot tell that this page is its own. Make the proxy pass the original Host header and, over HTTPS, X-Forwarded-Proto. List the proxy in JARVIS_TRUSTED_PROXIES and the name you open in JARVIS_ALLOWED_HOSTS, then restart the hub.',
  no_owner_credential: 'No owner secret works on this hub, so nobody can sign in as the owner from another device: none was set up, or the last one expired or was revoked. On the machine it runs on, run scripts/token_recover.py rotate admin. A hub that never had one also takes JARVIS_ADMIN_TOKEN and a restart.',
};

function UserTokenAsk() {
  const [wanted, setWanted] = useState<boolean>(tokenWanted());
  const [token, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => onTokenWanted(setWanted), []);
  if (!wanted) return null;
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const typed = token.trim();
    if (!typed || busy) return;
    setBusy(true); setError('');
    const refused = await tokenRefused(typed);
    setBusy(false); setTyped('');
    if (refused) { setError('The hub refused this token. Check it and enter it again.'); return; }
    setToken(typed);
    window.location.reload();
  };
  return (
    <form data-testid="user-token-ask" onSubmit={(e) => { void submit(e); }}
      style={{ ...LABEL, position: 'fixed', left: 12, bottom: 12, zIndex: 900, display: 'flex', flexWrap: 'wrap', gap: 6,
        alignItems: 'center', maxWidth: 'calc(100vw - 24px)', padding: 8, background: 'var(--surface)',
        border: '1px solid var(--panel-line)', borderRadius: 4, fontSize: 'var(--n-fs-meta)' }}>
      <label htmlFor="user-token">This Nerva asks for its user token</label>
      <input id="user-token" type="password" autoComplete="off" value={token} onChange={(e) => setTyped(e.target.value)} />
      <button className="tool-btn" type="submit" disabled={busy || !token.trim()}>{busy ? 'CHECKING…' : 'USE TOKEN'}</button>
      {error && <span role="alert" style={{ color: 'var(--red)' }}>{error}</span>}
    </form>
  );
}

export function OwnerSignIn() {
  const networked = isNetworkedOrigin();
  const [session, setSession] = useState<OwnerSession | null>(ownerSession());
  const [wanted, setWanted] = useState<boolean>(signInWanted());
  const [tokenWorks, setTokenWorks] = useState<boolean | null>(getAdminToken() ? null : false);
  const [secret, setSecret] = useState('');
  const [way, setWay] = useState<'secret' | 'code' | 'guest'>('secret');
  const [outside, setOutside] = useState<{ name: string } | null>(null);
  const [unlisted, setUnlisted] = useState(false);   // the hub did not say if there is a provider
  const [asks, setAsks] = useState(0);
  const [rereading, setRereading] = useState(false);
  const guest = way === 'guest';
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [menu, setMenu] = useState(false);

  useEffect(() => {
    if (!networked) return undefined;
    let shown = true;
    const askToken = () => void ownerTokenWorks().then((works) => { if (shown) setTokenWorks(works); });
    const off = onOwnerSession((s, w) => { setSession(s); setWanted(w); askToken(); });
    void loadOwnerSession();
    askToken();
    return () => { shown = false; off(); };
  }, [networked]);

  useRomanian();   // drawn beside the pages: it follows their language by itself
  const asking = networked && needsSignIn(session, wanted, tokenWorks) && !session?.reason;
  useEffect(() => {
    if (!asking) return undefined;
    let shown = true;
    setUnlisted(false);
    outsideProvider().then((found) => { if (shown) setOutside(found); }, () => { if (shown) setUnlisted(true); });
    return () => { shown = false; };
  }, [asking, asks]);

  if (!networked) return <UserTokenAsk />;

  if (session?.signed_in) {
    return (
      <div data-testid="owner-session-chip" style={{ ...LABEL, position: 'fixed', left: 12, bottom: 12, zIndex: 900,
        fontSize: 'var(--n-fs-meta)' }}>
        {menu ? (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, maxWidth: 'calc(100vw - 24px)', padding: 8,
            background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4 }}>
            <DeviceSignIn />
            <button className="tool-btn" type="button" onClick={() => { void signOut(); setMenu(false); }}>SIGN OUT</button>
            <button className="tool-btn" type="button"
              onClick={() => { void signOutEverywhere(); setMenu(false); }}>SIGN OUT EVERYWHERE</button>
            <button className="tool-btn" type="button" aria-label="close" onClick={() => setMenu(false)}><span aria-hidden="true">×</span></button>
          </div>
        ) : (
          <button className="tool-btn" type="button" onClick={() => setMenu(true)}>OWNER · SIGNED IN</button>
        )}
      </div>
    );
  }

  const keepsToken = tokenWorks === true && !getToken();
  const unread = session?.unread === true;
  const askSession = () => { setRereading(true); void loadOwnerSession(true).then(() => setRereading(false)); };
  if (!needsSignIn(session, wanted, tokenWorks)) {
    if (unread && !keepsToken && !getToken()) {
      return (
        <div role="alert" data-testid="owner-session-unread" style={{ ...LABEL, position: 'fixed', left: 12, bottom: 12, zIndex: 900,
          display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', maxWidth: 'calc(100vw - 24px)', padding: 8,
          background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4, fontSize: 'var(--n-fs-meta)' }}>
          <span>The hub did not say whether you are signed in.</span>
          <button className="tool-btn" type="button" disabled={rereading} onClick={askSession}>{rereading ? 'ASKING…' : 'TRY AGAIN'}</button>
        </div>
      );
    }
    return !keepsToken ? null : (
      <button className="tool-btn" type="button" data-testid="owner-token-chip" onClick={() => requireSignIn()}
        style={{ ...LABEL, position: 'fixed', left: 12, bottom: 12, zIndex: 900, fontSize: 'var(--n-fs-meta)' }}>
        OWNER TOKEN · SIGN IN
      </button>
    );
  }
  const guestToken = session?.guest_token_available !== false;
  const refusal = guest ? undefined : NO_SIGN_IN[session?.reason || ''];
  const refused = refusal && (guestToken ? `${refusal} You can still use a guest token.` : refusal);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!secret.trim() || busy) return;
    setBusy(true); setError('');
    if (guest) {
      setToken(secret.trim());
      setSecret('');
      window.location.reload();
      return;
    }
    const result = await signIn(secret.trim(), way === 'code' ? 'code' : 'secret');
    setBusy(false);
    setSecret('');
    if (!('message' in result)) { window.location.reload(); return; }
    setError(result.message);
  };

  const choose = (next: 'secret' | 'code' | 'guest') => { setWay(next); setError(''); setSecret(''); };
  const atProvider = async () => {
    setBusy(true); setError('');
    const problem = await signInAtProvider();
    if (problem) { setBusy(false); setError(problem); }
  };
  const link = { background: 'none', border: 0, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', cursor: 'pointer',
    textDecoration: 'underline' } as const;
  const asked = { secret: 'Owner secret', code: 'One-time code', guest: 'Guest token' }[way];

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="owner-sign-in-title" data-testid="owner-sign-in"
      style={{ position: 'fixed', inset: 0, zIndex: 1000, display: 'grid', placeItems: 'center',
        background: 'var(--n-scrim)', backdropFilter: 'blur(6px)', padding: 16 }}>
      <form onSubmit={submit} style={{ width: 'min(380px, 100%)', display: 'grid', gap: 12, padding: 22,
        background: 'var(--surface)', border: '1px solid var(--panel-line)',
        borderRadius: 'var(--radius, 6px)', color: 'var(--ink)' }}>
        <div id="owner-sign-in-title" style={{ ...LABEL, fontSize: 'var(--n-fs-label)',
          color: 'var(--accent-light)' }}>
          {guest ? 'USE A GUEST TOKEN' : 'SIGN IN TO NERVA'}
        </div>
        <div style={{ fontSize: 'var(--n-fs-label)', lineHeight: 1.45, color: 'var(--ink-2)' }}>
          {refused || (guest
            ? 'Paste the user token the owner gave you. It is kept in this browser only.'
            : way === 'code'
              ? 'Where you are already signed in, choose “Sign in another device”. Enter the code it shows. It works once, for five minutes.'
              : 'This hub is reached over the network. Enter the owner secret (the admin token) to open a session in this browser.')}
        </div>
        {refused ? null : <input key={way} type={way === 'code' ? 'text' : 'password'} autoFocus value={secret}
          autoComplete={way === 'code' ? 'one-time-code' : 'current-password'} autoCapitalize={way === 'code' ? 'characters' : 'none'}
          spellCheck={false} aria-label={asked} placeholder={way === 'code' ? 'XXXXX-XXXXX' : asked.toLowerCase()}
          onChange={(e) => setSecret(e.target.value)}
          style={{ padding: '9px 10px', background: 'var(--void-2)', color: 'inherit',
            border: '1px solid var(--panel-line)', borderRadius: 4, fontFamily: 'var(--font-mono)' }} />}
        {error ? <div role="alert" style={{ fontSize: 'var(--n-fs-label)', color: 'var(--red)' }}>{error}</div> : null}
        {unread ? <div role="alert" style={{ fontSize: 'var(--n-fs-label)', color: 'var(--ink-2)' }}>
          The hub did not say whether you are signed in. <button type="button" disabled={rereading} onClick={askSession} style={link}>{rereading ? 'Asking…' : 'Ask it again'}</button></div> : null}
        {unlisted && !refused && !guest ? <div role="alert" style={{ fontSize: 'var(--n-fs-label)', color: 'var(--ink-2)' }}>
          The hub did not say whether you can sign in with another account. <button type="button" onClick={() => setAsks(asks + 1)} style={link}>Try again</button></div> : null}
        {refused ? null : <button className="tool-btn" type="submit" disabled={busy || !secret.trim()}
          style={{ justifyContent: 'center' }}>{busy ? 'SIGNING IN…' : guest ? 'USE TOKEN' : 'SIGN IN'}</button>}
        {outside && !refused && !guest ? <button className="tool-btn" type="button" disabled={busy}
          style={{ justifyContent: 'center' }} onClick={() => { void atProvider(); }}>{`Sign in with ${outside.name}`}</button> : null}
        {way !== 'secret' ? <button type="button" onClick={() => choose('secret')} style={link}>
          {guest ? 'Sign in as the owner instead' : 'Use the owner secret instead'}</button>
          : refused ? null : <button type="button" onClick={() => choose('code')} style={link}>I have a one-time code</button>}
        {guestToken && !guest ? <button type="button" onClick={() => choose('guest')} style={link}>I have a guest token</button> : null}
        {keepsToken ? <button type="button" onClick={() => dismissSignIn()} style={link}>Keep using the owner token</button> : null}
      </form>
    </div>
  );
}

export default OwnerSignIn;
