// @ts-nocheck
/* One sign-in from the row of an account (H188): the browser is sent to the address the hub gives,
   the row says how it went, and an address the browser could not open is pasted back. */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AccountRows } from './accounts';

const HERE = { url: 'http://127.0.0.1:8099/api/oauth/start?ticket=t', id: 'f1', binding: 'bind', returns_here: true, provider: 'Google', expires_in: 600 };
const off = { connected: false, state: 'not_connected', configured: true, needs: [], label: 'Gmail', sign_in: null };

function hub(gmail, connect = { status: 200, body: HERE }, back = { status: 200, body: { ok: true } }) {
  const state = { gmail }; const calls = [];
  global.fetch = vi.fn(async (input, init = {}) => {
    const url = String(input);
    if (init.method === 'POST') calls.push({ url, body: JSON.parse(init.body), admin: init.headers['X-Admin-Token'] });
    const { status, body } = url === '/api/oauth/status' ? { status: 200, body: { ...state } }
      : url === '/api/oauth/gmail/connect' ? connect : url === '/api/oauth/callback' ? back
        : { status: 200, body: { authenticated: false } };
    return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) };
  });
  return { state, calls };
}
const changed = vi.fn();
const show = async () => {
  render(<ul><AccountRows q="gmail" onChanged={changed} /></ul>);
  return screen.findByRole('listitem', { name: 'Gmail' });
};
afterEach(() => { changed.mockClear(); vi.useRealTimers(); vi.restoreAllMocks(); localStorage.clear(); });

describe('connecting an account', () => {
  it('opens the address of the hub in the browser and says by itself that it is signed in', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    localStorage.setItem('hud.admin_token', 'owner');
    const { state, calls } = hub(off);
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const row = await show();
    expect(calls).toEqual([]);                                     // reading the page begins nothing
    state.gmail = { ...off, sign_in: { id: 'f1', state: 'waiting', said: '' } };
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Gmail' }));
    await waitFor(() => expect(open).toHaveBeenCalledWith(HERE.url, '_blank', 'noopener'));
    expect(calls).toEqual([{ url: '/api/oauth/gmail/connect', body: {}, admin: 'owner' }]);
    expect(within(row).getByRole('link', { name: 'open the page' }).getAttribute('href')).toBe(HERE.url);
    state.gmail = { ...off, connected: true, state: 'connected', sign_in: { id: 'f1', state: 'connected', said: 'Gmail and Google Calendar' } };
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    expect(await within(row).findByText('Signed in: Gmail and Google Calendar.')).toBeTruthy();
    expect(within(row).queryByRole('button', { name: 'connect Gmail' })).toBeNull();
    expect(within(row).queryByRole('link', { name: 'open the page' })).toBeNull();
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it('stops waiting when nobody finishes it, also on a hub that was restarted', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    hub(off);
    vi.spyOn(window, 'open').mockReturnValue(null);
    const row = await show();
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Gmail' }));
    await within(row).findByRole('link', { name: 'open the page' });
    await act(async () => { await vi.advanceTimersByTimeAsync(604000); });
    expect(await within(row).findByText(/not finished in time/)).toBeTruthy();
    const reads = global.fetch.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
    expect(global.fetch.mock.calls.length).toBe(reads);
  });

  it('hands over the address a browser on another computer ended on', async () => {
    const { calls } = hub(off, { status: 200, body: { ...HERE, url: 'https://accounts.google.com/x', returns_here: false } });
    vi.spyOn(window, 'open').mockReturnValue(null);
    const row = await show();
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Gmail' }));
    const field = await within(row).findByLabelText(/Your browser is not on the hub's computer/);
    fireEvent.change(field, { target: { value: 'http://127.0.0.1:8099/api/oauth/callback?code=c%2F1' } });
    fireEvent.click(within(row).getByRole('button', { name: 'finish' }));
    expect(await within(row).findByText(/paste the whole address/)).toBeTruthy();
    expect(calls).toHaveLength(1);
    fireEvent.change(field, { target: { value: ' http://127.0.0.1:8099/api/oauth/callback?code=c%2F1&state=google%3Agmail%3As ' } });
    fireEvent.click(within(row).getByRole('button', { name: 'finish' }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1]).toMatchObject({ url: '/api/oauth/callback', body: { code: 'c/1', state: 'google:gmail:s', error: '', binding: 'bind' } });
  });

  it.each([
    [{ status: 409, body: { error: 'The emergency stop is on: resume first, then connect.' } }, 'The emergency stop is on'],
    [{ status: 200, body: { ...HERE, url: 'javascript:alert(1)' } }, 'no address that can be opened'],
    [{ status: 200, body: { ...HERE, url: 'http://evil.test/api/oauth/start' } }, 'no address that can be opened'],
  ])('opens nothing and says why for %j', async (connect, why) => {
    hub(off, connect);
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const row = await show();
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Gmail' }));
    expect((await within(row).findByRole('status')).textContent).toContain(why);
    expect(open).not.toHaveBeenCalled();
    expect(within(row).queryByRole('link', { name: 'open the page' })).toBeNull();
  });

  it.each([['revoked', 'ended by the provider', 'withdrawn there'], ['expired', 'expired', 'cannot be renewed']])(
    'does not call a sign-in that is %s connected, and offers both ways out', async (ended, tag, why) => {
      hub({ ...off, state: ended });
      const row = await show();
      expect(await within(row).findByText(tag)).toBeTruthy();
      expect(row.textContent).toContain(why);
      expect(within(row).getByRole('button', { name: 'connect Gmail' })).toBeTruthy();
      expect(within(row).getByRole('button', { name: 'disconnect Gmail' })).toBeTruthy();
    });
});
