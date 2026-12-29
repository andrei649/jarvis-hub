// @ts-nocheck
/* H159 — another device signs in with a one-time code or an identity provider, and the page
   never puts the owner token where it can stay behind. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const json = (body, status = 200) => Response.json(body, { status });
let realLocation, calls;

function hub(answers) {
  calls = [];
  global.fetch = vi.fn(async (url, init) => {
    const path = String(url);
    calls.push([path, init]);
    const answer = answers[path];
    return typeof answer === 'function' ? answer(init) : answer ? json(answer) : json({});
  });
}
const sent = (path) => calls.filter(([p]) => p === path).map(([, init]) => init);

async function page() {
  vi.resetModules();
  const { OwnerSignIn } = await import('../owner-sign-in');
  render(<OwnerSignIn />);
}

beforeEach(() => {
  realLocation = window.location;
  localStorage.clear();
  Object.defineProperty(window, 'location', { configurable: true,
    value: { ...realLocation, hostname: 'nerva.lan', origin: 'https://nerva.lan', reload: vi.fn(), assign: vi.fn() } });
});
afterEach(() => {
  cleanup(); vi.restoreAllMocks();
  Object.defineProperty(window, 'location', { configurable: true, value: realLocation });
});

const signedOut = { signed_in: false, sign_in_available: true, guest_token_available: false };

describe('signing in another device (H159)', () => {
  it('signs in with the one-time code and keeps nothing', async () => {
    hub({ '/api/auth/session': signedOut, '/api/auth/login': { signed_in: true, csrf: 'c', expires_at: 1 } });
    await page();
    fireEvent.click(await screen.findByText('I have a one-time code'));
    fireEvent.change(screen.getByLabelText('One-time code'), { target: { value: ' ab12c-de34f ' } });
    fireEvent.click(screen.getByText('SIGN IN'));
    await waitFor(() => expect(window.location.reload).toHaveBeenCalled());
    expect(JSON.parse(sent('/api/auth/login')[0].body)).toEqual({ code: 'ab12c-de34f' });
    expect(localStorage.length).toBe(0);
  });

  it('says why a code was refused, in the hub’s words', async () => {
    hub({ '/api/auth/session': signedOut,
      '/api/auth/login': () => json({ error: 'invalid_code', message: 'that code is wrong; ask for a new one' }, 401) });
    await page();
    fireEvent.click(await screen.findByText('I have a one-time code'));
    fireEvent.change(screen.getByLabelText('One-time code'), { target: { value: 'AAAAA-AAAAA' } });
    fireEvent.click(screen.getByText('SIGN IN'));
    expect((await screen.findByRole('alert')).textContent).toBe('that code is wrong; ask for a new one');
  });

  it('offers the identity provider the hub names and leaves for its page', async () => {
    hub({ '/api/auth/session': signedOut, '/api/auth/providers': { providers: [{ id: 'password' }, { id: 'oidc', name: 'Home login' }] },
      '/api/auth/oidc/start': { url: 'https://idp.example/authorize?state=s' } });
    await page();
    fireEvent.click(await screen.findByText('Sign in with Home login'));
    await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith('https://idp.example/authorize?state=s'));
    expect(sent('/api/auth/oidc/start')[0].method).toBe('POST');
  });

  it('shows why the provider cannot be used and never follows another kind of address', async () => {
    hub({ '/api/auth/session': signedOut, '/api/auth/providers': { providers: [{ id: 'oidc', name: 'Home login' }] },
      '/api/auth/oidc/start': () => json({ message: 'The identity provider could not be reached.' }, 502) });
    await page();
    fireEvent.click(await screen.findByText('Sign in with Home login'));
    expect((await screen.findByRole('alert')).textContent).toContain('could not be reached');
    hub({ '/api/auth/oidc/start': { url: 'javascript:alert(1)' } });
    fireEvent.click(screen.getByText('Sign in with Home login'));
    await waitFor(() => expect(sent('/api/auth/oidc/start')).toHaveLength(1));
    expect(window.location.assign).not.toHaveBeenCalled();
  });

  it('offers neither where the hub takes no sign-in', async () => {
    hub({ '/api/auth/session': { signed_in: false, sign_in_available: false, reason: 'https_required' },
      '/api/auth/providers': { providers: [{ id: 'oidc', name: 'Home login' }] } });
    await page();
    const { requireSignIn } = await import('../api/owner-session');
    act(() => requireSignIn());
    await screen.findByTestId('owner-sign-in');
    expect(screen.queryByText('I have a one-time code')).toBeNull();
    expect(sent('/api/auth/providers')).toHaveLength(0);
  });

  it('shows the signed-in owner a code, and forgets it when its time is over', async () => {
    hub({ '/api/auth/session': { signed_in: true, csrf: 'c-1', sign_in_available: true },
      '/api/auth/code': { code: 'ABCDE-FGHJK', expires_in: 300 } });
    await page();
    fireEvent.click(await screen.findByText('OWNER · SIGNED IN'));
    const timers = vi.spyOn(globalThis, 'setTimeout');
    fireEvent.click(screen.getByText('SIGN IN ANOTHER DEVICE'));
    expect((await screen.findByLabelText('One-time code')).textContent).toBe('ABCDE-FGHJK');
    expect(sent('/api/auth/code')[0].headers['X-CSRF-Token']).toBe('c-1');
    const over = () => timers.mock.calls.find(([, delay]) => delay === 300_000)?.[0];
    await waitFor(() => expect(over()).toBeTruthy());
    act(() => over()());
    expect(screen.queryByLabelText('One-time code')).toBeNull();
    expect(localStorage.length).toBe(0);
  });
});
