// @ts-nocheck
/* H509 — the owner signs in to a networked Nerva from a browser.

   Pinned from the owner's side: on a networked origin a hub with no session shows the
   sign-in screen, a correct secret opens the session and every later write carries the
   session's X-CSRF-Token (never with a header token), a wrong secret is said plainly,
   sign-out reaches the hub; and on loopback nothing changes — no screen, no extra
   request. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const ok = (payload, status = 200, headers = {}) => ({
  ok: status < 400, status, json: async () => payload, headers: { get: (k) => headers[k] ?? null },
  clone() { return this; },
});

let realLocation;
function setHost(hostname) {
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...realLocation, hostname, reload: vi.fn() },
  });
}

async function fresh() {
  vi.resetModules();
  const session = await import('../api/owner-session');
  const client = await import('../api/client');
  const ui = await import('../owner-sign-in');
  return { session, client, ui };
}

beforeEach(() => { realLocation = window.location; localStorage.clear(); });
afterEach(() => { Object.defineProperty(window, 'location', { configurable: true, value: realLocation }); });

describe('owner browser sign-in (H509)', () => {
  it('shows the sign-in screen on a networked origin with no session, then signs in', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation((url, init) => {
      const u = String(url);
      if (u.endsWith('/api/auth/session')) return Promise.resolve(ok({ signed_in: false, sign_in_available: true }));
      if (u.endsWith('/api/auth/login')) return Promise.resolve(ok({ signed_in: true, csrf: 'csrf-1', expires_at: 1 }));
      return Promise.resolve(ok({}));
    });
    global.fetch = fetchMock;
    const { ui } = await fresh();
    render(<ui.OwnerSignIn />);
    const input = await screen.findByLabelText('Owner secret');
    fireEvent.change(input, { target: { value: 'the-owner-secret' } });
    fireEvent.click(screen.getByText('SIGN IN'));
    await waitFor(() => expect(window.location.reload).toHaveBeenCalled());
    const login = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/api/auth/login'));
    expect(login[1].method).toBe('POST');
    expect(JSON.parse(login[1].body)).toEqual({ secret: 'the-owner-secret' });
    expect(login[1].credentials).toBe('same-origin');
    expect(localStorage.length).toBe(0);           // the secret is never stored
  });

  it('says plainly when the secret is wrong', async () => {
    setHost('192.168.1.20');
    global.fetch = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/login')
      ? Promise.resolve(ok({ error: 'invalid_secret' }, 401))
      : Promise.resolve(ok({ signed_in: false, sign_in_available: true })));
    const { ui } = await fresh();
    render(<ui.OwnerSignIn />);
    fireEvent.change(await screen.findByLabelText('Owner secret'), { target: { value: 'nope' } });
    fireEvent.click(screen.getByText('SIGN IN'));
    expect((await screen.findByRole('alert')).textContent).toContain("not this hub's owner secret");
  });

  it('cookie writes carry the CSRF token; header-token writes do not', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'csrf-xyz' }))
      : Promise.resolve(ok({ ok: true })));
    global.fetch = fetchMock;
    const { client } = await fresh();
    await client.apiPost('/api/notes', { a: 1 });
    const write = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/api/notes'));
    expect(write[1].headers['X-CSRF-Token']).toBe('csrf-xyz');
    client.setToken('guest-token');
    await client.apiPost('/api/notes', { a: 2 });
    const second = fetchMock.mock.calls.filter(([u]) => String(u).endsWith('/api/notes'))[1];
    expect(second[1].headers['X-CSRF-Token']).toBeUndefined();
    expect(second[1].headers['X-User-Token']).toBe('guest-token');
  });

  it('a file upload and an owner write carry the session, a kept guest token or not (H162)', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'csrf-put' }))
      : Promise.resolve(ok({ ok: true })));
    global.fetch = fetchMock;
    const { client } = await fresh();
    await client.apiPutBytes('/api/admin/backup/upload', new Blob(['x']), { admin: true });
    client.setToken('guest-token');
    await client.apiPost('/api/admin/backup', {}, { admin: true });
    const sent = (part) => fetchMock.mock.calls.find(([u]) => String(u).endsWith(part))[1].headers['X-CSRF-Token'];
    expect(sent('/api/admin/backup/upload')).toBe('csrf-put');
    expect(sent('/api/admin/backup')).toBe('csrf-put');
  });

  it('saves a backup with a ticket where a link cannot use the session: plain HTTP from the network (H162)', async () => {
    const fetchMock = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'csrf-lan' })) : Promise.resolve(ok({ ticket: 'one-use' })));
    global.fetch = fetchMock;
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {});
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const save = async (secure) => {
      vi.stubGlobal('isSecureContext', secure);
      const { client } = await fresh();
      vi.useFakeTimers();
      const saved = client.apiDownload('/api/admin/backup/download?name=a.tar.gz', 'a.tar.gz', { admin: true });
      await vi.advanceTimersByTimeAsync(3000);
      vi.useRealTimers();
      return saved;
    };
    try {
      setHost('nerva.lan');
      expect(await save(false)).toBe('requested');
      expect([submit.mock.calls.length, click.mock.calls.length]).toEqual([1, 0]);
      const asked = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/download-ticket'));
      expect(JSON.parse(asked[1].body)).toEqual({ name: 'a.tar.gz' });
      expect(asked[1].headers['X-CSRF-Token']).toBe('csrf-lan');
      expect(await save(true)).toBe('navigated');
      expect([submit.mock.calls.length, click.mock.calls.length]).toEqual([1, 1]);
    } finally { vi.useRealTimers(); vi.unstubAllGlobals(); submit.mockRestore(); click.mockRestore(); }
  });

  it('an upload with a stale CSRF value re-reads the session and is sent once more (H162)', async () => {
    setHost('nerva.lan');
    let csrf = 'first-tab';
    const fetchMock = vi.fn().mockImplementation((url, init) => {
      if (String(url).endsWith('/api/auth/session')) return Promise.resolve(ok({ signed_in: true, csrf }));
      return Promise.resolve(init.headers['X-CSRF-Token'] === 'second-tab' ? ok({ name: 'a.tar.gz.enc' }, 201)
        : ok({ detail: 'csrf token missing or wrong' }, 403));
    });
    global.fetch = fetchMock;
    const { session, client } = await fresh();
    await session.loadOwnerSession();
    csrf = 'second-tab';                       // another tab signed in again
    const file = new Blob(['x']);
    expect(await client.apiPutBytes('/api/admin/backup/upload', file, { admin: true })).toEqual({ name: 'a.tar.gz.enc' });
    const puts = () => fetchMock.mock.calls.filter(([, i]) => i.method === 'PUT').map(([, i]) => i);
    expect(puts()).toHaveLength(2);
    expect(puts()[1].body).toBe(file);
    expect(puts()[1].headers['Content-Type']).toBe('application/octet-stream');
    csrf = 'never-right';
    await session.loadOwnerSession(true);
    await expect(client.apiPutBytes('/api/admin/backup/upload', file, { admin: true })).rejects.toMatchObject({ status: 403 });
    expect(puts()).toHaveLength(4);            // one retry, not a loop
  });

  it('a networked page states its address on reads; a loopback page sends nothing new (H162)', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(ok({ signed_in: false })));
    global.fetch = fetchMock;
    const read = async () => {
      const { session, client } = await fresh();
      fetchMock.mockClear();
      await session.loadOwnerSession();
      await client.apiGet('/api/admin/backup', { admin: true });
      return fetchMock.mock.calls.map(([, i]) => i.headers['X-Nerva-Page-Origin']);
    };
    expect(await read()).toEqual([realLocation.origin, realLocation.origin]);
    setHost('localhost');
    expect(await read()).toEqual([undefined, undefined]);
  });

  /* The hub: `valid` owner tokens open owner routes, an open session opens everything. */
  function hubWith({ valid = [], signedIn = false, available = true }) {
    const state = { valid, signedIn };
    const fetchMock = vi.fn().mockImplementation((url, init = {}) => {
      const u = String(url), h = init.headers || {};
      if (u.endsWith('/api/auth/session')) return Promise.resolve(ok(state.signedIn
        ? { signed_in: true, csrf: 'c' } : { signed_in: false, sign_in_available: available }));
      const token = h['X-Admin-Token'];
      const admitted = token ? state.valid.includes(token) : state.signedIn;
      return Promise.resolve(admitted ? ok({ backups: [] }) : ok({ detail: 'admin token required' }, 401));
    });
    global.fetch = fetchMock;
    return { state, fetchMock };
  }

  it('an owner token the hub accepts keeps the page open, and sign-in one click away (H162)', async () => {
    setHost('nerva.lan');
    localStorage.setItem('hud.admin_token', 'good');
    hubWith({ valid: ['good'] });
    const { client, ui } = await fresh();
    render(<ui.OwnerSignIn />);
    const offer = await screen.findByText('OWNER TOKEN · SIGN IN');
    await expect(client.apiGet('/api/agents')).rejects.toMatchObject({ status: 401 });   // a guest read, no header
    await client.apiGet('/api/admin/backup', { admin: true });
    expect(screen.queryByTestId('owner-sign-in')).toBeNull();
    fireEvent.click(offer);
    expect(await screen.findByLabelText('Owner secret')).toBeTruthy();
    fireEvent.click(screen.getByText('Keep using the owner token'));
    await waitFor(() => expect(screen.queryByTestId('owner-sign-in')).toBeNull());
  });

  it('an owner token the hub refuses, at once or later, still brings the sign-in screen (H162)', async () => {
    setHost('nerva.lan');
    localStorage.setItem('hud.admin_token', 'old');
    hubWith({ valid: [] });
    const first = await fresh();
    const { unmount } = render(<first.ui.OwnerSignIn />);
    expect(await screen.findByLabelText('Owner secret')).toBeTruthy();
    unmount();
    const { state } = hubWith({ valid: ['old'] });
    const second = await fresh();
    render(<second.ui.OwnerSignIn />);
    await screen.findByText('OWNER TOKEN · SIGN IN');
    state.valid = [];                          // revoked while the page is open
    await expect(second.client.apiGet('/api/admin/backup', { admin: true })).rejects.toMatchObject({ status: 401 });
    expect(await screen.findByLabelText('Owner secret')).toBeTruthy();
  });

  it('a busy hub has not judged the owner token: it is asked again (H162)', async () => {
    setHost('nerva.lan');
    localStorage.setItem('hud.admin_token', 'good');
    hubWith({ valid: ['good'] });
    const answer = (global.fetch as any).getMockImplementation();
    const busy = { status: 429 };
    (global.fetch as any).mockImplementation((u: any, i: any) => busy.status && String(u).endsWith('/autonomy/mode')
      ? Promise.resolve(ok({ detail: 'busy' }, busy.status)) : answer(u, i));
    const { client } = await fresh();
    expect(await client.ownerTokenWorks()).toBe(false);
    busy.status = 503;
    expect(await client.ownerTokenWorks()).toBe(false);
    busy.status = 0;
    expect(await client.ownerTokenWorks()).toBe(true);
  });

  it('a refused owner token left in the browser does not hide the session (H162)', async () => {
    setHost('nerva.lan');
    localStorage.setItem('hud.admin_token', 'old');
    const { fetchMock } = hubWith({ valid: [], signedIn: true });
    const { client } = await fresh();
    const read = () => client.apiGet('/api/admin/backup', { admin: true });
    expect(await Promise.all([read(), read(), read()])).toEqual([{ backups: [] }, { backups: [] }, { backups: [] }]);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).endsWith('/autonomy/mode'))).toHaveLength(1);
    await client.apiPost('/api/admin/backup', {}, { admin: true });
    const write = fetchMock.mock.calls.filter(([, i]) => i.method === 'POST');
    expect(write).toHaveLength(1);
    expect(write[0][1].headers).toMatchObject({ 'X-CSRF-Token': 'c' });
    expect(write[0][1].headers['X-Admin-Token']).toBeUndefined();
  });

  it('a refused guest token left in the browser goes, and the read is made with the owner session', async () => {
    setHost('nerva.lan');
    localStorage.setItem('hud.user_token', 'last-year');
    const fetchMock = vi.fn().mockImplementation((url, init) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'c' }))
      : Promise.resolve(init.headers['X-User-Token'] ? ok({ detail: 'user token required' }, 401) : ok({ notes: [1] })));
    global.fetch = fetchMock;
    const { client } = await fresh();
    expect(await client.apiGet('/api/notes')).toEqual({ notes: [1] });
    expect(client.getToken()).toBe('');
    // With no session there is nothing better to send: the token stays and the refusal is told.
    localStorage.setItem('hud.user_token', 'last-year');
    const answer = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((url, init) => String(url).endsWith('/api/auth/session') ? Promise.resolve(ok({ signed_in: false })) : answer(url, init));
    const second = await fresh();
    await expect(second.client.apiGet('/api/notes')).rejects.toMatchObject({ status: 401 });
    expect(second.client.getToken()).toBe('last-year');
  });

  it('uses the stream session for a one-attempt interrupt without retrying its POST', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'csrf-stop' }))
      : String(url).endsWith('/chat/stream') ? Promise.resolve(new Response(''))
      : Promise.resolve(ok({ detail: 'csrf_stale' }, 403)));
    global.fetch = fetchMock;
    const { client } = await fresh();
    await client.postStream('/chat/stream', { message: 'test' }, () => {});
    const response = await client.apiFetchOnce('/chat/interrupt', { method: 'POST', body: { turn_id: 'exact-id' } });
    expect(response.status).toBe(403);
    const posts = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/chat/interrupt'));
    expect(posts).toHaveLength(1);
    expect(posts[0][1].headers['X-CSRF-Token']).toBe('csrf-stop');
    expect(JSON.parse(posts[0][1].body)).toEqual({ turn_id: 'exact-id' });
  });

  it('a networked 401 opens the sign-in screen instead of a token prompt', async () => {
    setHost('nerva.lan');
    window.prompt = vi.fn();
    global.fetch = vi.fn().mockResolvedValue(ok({ detail: 'admin token required' }, 401));
    const { client, session } = await fresh();
    await expect(client.apiGet('/api/admin/status')).rejects.toThrow();
    expect(window.prompt).not.toHaveBeenCalled();
    expect(session.signInWanted()).toBe(true);
  });

  it('signed in: the corner control signs out and signs out everywhere', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'c-1', sign_in_available: true }))
      : Promise.resolve(ok({ signed_in: false })));
    global.fetch = fetchMock;
    const { ui } = await fresh();
    render(<ui.OwnerSignIn />);
    fireEvent.click(await screen.findByText('OWNER · SIGNED IN'));
    fireEvent.click(screen.getByText('SIGN OUT EVERYWHERE'));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/api/auth/logout-all'))).toBe(true));
    const all = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/api/auth/logout-all'));
    expect(all[1].headers['X-CSRF-Token']).toBe('c-1');
    expect(await screen.findByLabelText('Owner secret')).toBeTruthy();
  });

  it('sign out reaches the hub', async () => {
    setHost('nerva.lan');
    const fetchMock = vi.fn().mockImplementation((url) => String(url).endsWith('/api/auth/session')
      ? Promise.resolve(ok({ signed_in: true, csrf: 'c-2', sign_in_available: true }))
      : Promise.resolve(ok({ signed_in: false })));
    global.fetch = fetchMock;
    const { ui } = await fresh();
    render(<ui.OwnerSignIn />);
    fireEvent.click(await screen.findByText('OWNER · SIGNED IN'));
    fireEvent.click(screen.getByText('SIGN OUT'));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/api/auth/logout'))).toBe(true));
  });

  it('over plain HTTP the screen explains that owner sign-in needs HTTPS', async () => {
    setHost('192.168.1.20');
    global.fetch = vi.fn().mockResolvedValue(
      ok({ signed_in: false, sign_in_available: false, reason: 'https_required' }));
    const { ui, session } = await fresh();
    session.requireSignIn();
    render(<ui.OwnerSignIn />);
    expect((await screen.findByText(/needs HTTPS/)).textContent).toContain('JARVIS_ALLOW_INSECURE_SIGNIN');
    // The hub would refuse the owner secret here, so the screen does not ask for it.
    expect(screen.queryByLabelText('Owner secret')).toBeNull();
    expect(screen.queryByText('SIGN IN')).toBeNull();
    fireEvent.click(screen.getByText('I have a guest token'));
    expect(screen.getByLabelText('Guest token')).toBeTruthy();
  });

  it('a proxy that changes the address is named instead of a form that would fail', async () => {
    setHost('192.168.1.20');
    global.fetch = vi.fn().mockResolvedValue(ok({ signed_in: false, sign_in_available: false,
      capabilities: { password: false, token: true, session: false }, reason: 'origin_mismatch' }));
    const { ui, session } = await fresh();
    session.requireSignIn();
    render(<ui.OwnerSignIn />);
    const said = (await screen.findByText(/original Host header/)).textContent;
    // Without the last one the hub answers 400 to every page once the proxy passes the name on.
    for (const step of ['X-Forwarded-Proto', 'JARVIS_TRUSTED_PROXIES', 'JARVIS_ALLOWED_HOSTS']) expect(said).toContain(step);
    expect(screen.queryByLabelText('Owner secret')).toBeNull();
  });

  it('a hub where no owner secret works says so and offers only what works', async () => {
    setHost('nerva.lan');
    const answer = { signed_in: false, sign_in_available: false, reason: 'no_owner_credential',
      capabilities: { password: false, token: true, session: false }, guest_token_available: true };
    global.fetch = vi.fn().mockResolvedValue(ok(answer));
    const { ui, session } = await fresh();
    session.requireSignIn();
    render(<ui.OwnerSignIn />);
    expect((await screen.findByText(/No owner secret works/)).textContent).toMatch(/expired.*token_recover\.py rotate admin.*JARVIS_ADMIN_TOKEN/);
    expect(screen.queryByLabelText('Owner secret')).toBeNull();
    fireEvent.click(screen.getByText('I have a guest token'));
    expect(screen.getByLabelText('Guest token')).toBeTruthy();
  });

  it.each(['https_required', 'origin_mismatch', undefined])(
    'offers no guest token where the hub accepts none (%s)', async (reason) => {
      setHost('192.168.1.20');
      global.fetch = vi.fn().mockResolvedValue(ok({ signed_in: false, sign_in_available: !reason, reason,
        guest_token_available: false }));
      const { ui, session } = await fresh();
      session.requireSignIn();
      const { container } = render(<ui.OwnerSignIn />);
      await screen.findByTestId('owner-sign-in');
      expect(container.textContent).not.toMatch(/guest token/i);
    });

  it('states the page address on reads from every networked page, never on loopback', async () => {
    const sent = async (hostname, protocol, origin) => {
      setHost(hostname);
      Object.assign(window.location, { protocol, origin });
      const fetchMock = vi.fn().mockResolvedValue(ok({ signed_in: false }));
      global.fetch = fetchMock;
      const { client, session } = await fresh();
      await session.loadOwnerSession();
      await client.apiGet('/api/notes');
      const { downloadAttachment } = await import('../panels/kanban/api');
      await downloadAttachment('main', 1).catch(() => undefined);   // the mock has no blob
      return fetchMock.mock.calls.map(([, init]) => init.headers['X-Nerva-Page-Origin']);
    };
    const lan = 'http://192.168.1.20:8080';
    expect(await sent('192.168.1.20', 'http:', lan)).toEqual([lan, lan, lan]);
    const tls = 'https://nerva.lan';
    expect(await sent('nerva.lan', 'https:', tls)).toEqual([tls, tls, tls]);
    expect(await sent('localhost', 'http:', 'http://localhost:8080')).toEqual([undefined, undefined, undefined]);
  });

  it('a cookie-signed-in owner counts as the owner for admin-only controls', async () => {
    setHost('nerva.lan');
    global.fetch = vi.fn().mockResolvedValue(ok({ signed_in: true, csrf: 'c' }));
    const { session } = await fresh();
    expect(session.ownerSignedIn()).toBe(false);
    await session.loadOwnerSession();
    expect(session.ownerSignedIn()).toBe(true);
  });

  it('loopback is unchanged: no screen and no session request', async () => {
    setHost('localhost');
    const fetchMock = vi.fn().mockResolvedValue(ok({ ok: true }));
    global.fetch = fetchMock;
    const { ui, client } = await fresh();
    const { container } = render(<ui.OwnerSignIn />);
    expect(container.innerHTML).toBe('');
    await client.apiPost('/api/notes', {});
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toEqual([expect.stringMatching(/\/api\/notes$/)]);
    expect(fetchMock.mock.calls[0][1].headers['X-CSRF-Token']).toBeUndefined();
  });
});
