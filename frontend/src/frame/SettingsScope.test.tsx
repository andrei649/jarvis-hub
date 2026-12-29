/* H203 — the profile a settings edit applies to, shown before the edit and named to the hub. */
import React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiFetchOnce, apiPost, apiPut, apiPutBytes, clearActionFailures, postReconnectStream, postStream, setToken } from '../api/client';
import { ALL_PAGES, PAGES } from '../nav/areas';
import { parseHudRoute, useHudRoute } from '../hud-routing';
import { pageForRoute, pathOf } from '../nav/routes';
import { resetPolling } from '../signals/poll';
import { Frame } from './Frame';
import { forgetScope } from './SettingsScope';
import { initialHubSnapshot } from './types';

const HOUSE = 'http://nerva-' + 'b'.repeat(32) + '.localhost:8124';
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
type Call = { call: string; profile: string | null };

/** A hub that answers the scope question with *scope* (a promise: when it settles). */
function hub(scope: unknown, status = 200) {
  const calls: Call[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ call: `${init?.method || 'GET'} ${url}`, profile: new Headers(init?.headers).get('X-Nerva-Profile') });
    if (String(url).includes('/api/profile-scope')) return reply(await scope, status);
    if (String(url).includes('/api/admin/local-profiles')) {
      return reply({ active: 'demo', truncated: false, profiles: [{ name: 'house', origin: HOUSE }, { name: 'lab', origin: 'http://evil.example' }] });
    }
    return reply({ updated: 1 });
  }));
  return calls;
}
const DEMO = { profile: 'demo', scope: 'named', others: true, profiles: ['default', 'demo', 'house'] };

/** The real frame around a page with one control. */
function open(path: string, more: { lang?: 'en' | 'ro'; demo?: boolean } = {}) {
  history.replaceState(null, '', path);
  const route = parseHudRoute(path);
  const nothing = () => {};
  const props = { route, page: pageForRoute(route), hub: initialHubSnapshot(), lang: 'en', setLang: nothing, scheme: 'light', schemePreference: 'light',
    setScheme: nothing, theme: { schemes: ['light', 'dark'] }, navigation: { navigate: nothing }, onFind: nothing, onGlance: nothing, ...more } as any;
  return render(<Frame {...props}><button>save</button></Frame>);
}
const strip = () => document.querySelector('.n-scope');
const above = (el: Element, control: Element) => !!(el.compareDocumentPosition(control) & Node.DOCUMENT_POSITION_FOLLOWING);

beforeEach(() => { resetPolling(); localStorage.clear(); forgetScope(); });
afterEach(() => { resetPolling(); forgetScope(); clearActionFailures(); vi.unstubAllGlobals(); localStorage.clear(); });

describe('Applies to', () => {
  it('names the profile in the page title, and so in a bookmark of it, only where there are several', async () => {
    function Titled() { useHudRoute(); return null; }
    hub({ ...DEMO, others: false });
    let page = open('/v2/memory');
    render(<Titled />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await waitFor(() => expect(document.title).toBe('Memory · Nerva'));
    page.unmount(); forgetScope();
    hub(DEMO);
    page = open('/v2/memory');
    await waitFor(() => expect(document.title).toBe('Memory · Nerva · demo'));
    page.unmount();
  });

  it('names the profile above the running head and the controls of every page', async () => {
    hub(DEMO);
    for (const entry of [...PAGES, ALL_PAGES]) {
      const path = pathOf(entry.ref);
      if (pageForRoute(parseHudRoute(path)).kind === 'glance') continue;     // without the frame: ledger-app.test.tsx
      const page = open(path);
      await waitFor(() => expect(strip()?.getAttribute('aria-label'), path).toBe('Applies to: demo'));
      const shown = strip()!;
      expect(above(shown, document.querySelector('[data-frame="runhead"]')!), path).toBe(true);     // the approval mode is there
      expect(above(shown, screen.getByText('save')), path).toBe(true);
      page.unmount();
    }
  }, 60_000);

  it('says it is reading before any control can be used, and a write made then waits for the name', async () => {
    let answer: (scope: unknown) => void = () => {};
    const calls = hub(new Promise((resolve) => { answer = resolve; }));
    open('/v2/console/settings');
    expect(strip()?.textContent).toBe('Applies to: reading which profile this is…');
    expect(above(strip()!, screen.getByRole('button', { name: 'save' }))).toBe(true);
    const saved = Promise.all([apiPut('/api/admin/settings/llm', { values: {} }, { admin: true }),
      apiPutBytes('/api/workspace-files/x', new Blob(['x']))]);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(calls.filter((c) => c.call.startsWith('PUT'))).toEqual([]);
    answer(DEMO);
    await saved;
    expect(calls.filter((c) => c.call.startsWith('PUT')).map((c) => c.profile)).toEqual(['demo', 'demo']);
  });

  it('never holds the emergency stop back or ties it to a profile, while a release is an edit', async () => {
    let answer: (scope: unknown) => void = () => {};
    const calls = hub(new Promise((resolve) => { answer = resolve; }));
    open('/v2/console/settings');
    await apiPost('/api/security/kill-switch', { engage: true, scope: 'global' }, { admin: true });
    await apiPost('/api/ops/estop/engage', {}, { admin: true });
    answer(DEMO);
    await screen.findByRole('group', { name: 'Applies to: demo' });
    await apiPost('/api/security/kill-switch', { engage: true, scope: 'global' }, { admin: true });
    await apiPost('/api/security/kill-switch', { engage: false, scope: 'global' }, { admin: true });
    expect(calls.filter((c) => c.call.startsWith('POST')).map((c) => c.profile)).toEqual([null, null, null, 'demo']);
  });

  it('a write is sent, without a name, when the profile cannot be read', async () => {
    const calls = hub({ detail: 'broken' }, 500);
    open('/v2/console/settings', { lang: 'ro' });
    await apiPut('/api/admin/settings/llm', { values: {} }, { admin: true });
    expect(calls.filter((c) => c.call.startsWith('PUT'))).toEqual([{ call: 'PUT /api/admin/settings/llm', profile: null }]);
    await waitFor(() => expect(strip()?.textContent).toContain('Se aplică la: nu s-a putut citi'));
  });

  it('links to the same page of a running profile and never to an address the hub did not verify', async () => {
    hub({ ...DEMO, profiles: ['default', 'demo', 'house', 'lab'] });
    open('/v2/console/settings');
    const shown = await screen.findByRole('group', { name: 'Applies to: demo' });
    const link = await within(shown).findByRole('link', { name: 'house' });
    expect(link.getAttribute('href')).toBe(`${HOUSE}/v2/console/settings`);
    expect(within(shown).getAllByRole('link')).toHaveLength(1);
    expect(within(shown).getByText('lab')).toBeTruthy();
  });

  it('is hidden while there is one profile, and the next load does not flash', async () => {
    hub({ profile: 'default', scope: 'default', others: false, profiles: ['default'] });
    const first = open('/v2/console/settings');
    await waitFor(() => expect(strip()).toBeNull());
    first.unmount();
    forgetScope();
    const calls = hub(new Promise(() => {}));
    open('/v2/console/settings');
    expect(calls.some((c) => c.call.includes('profile-scope'))).toBe(true);
    expect(strip()).toBeNull();
  });

  it('names the running profile when only the others are unreadable', async () => {
    hub({ profile: 'demo', scope: 'named', others: null, profiles: null });
    open('/v2/console/settings');
    expect((await screen.findByRole('group', { name: 'Applies to: demo' })).textContent).toContain('could not be listed');
  });

  it('says on the update page what is shared, and is not drawn in demo', async () => {
    const calls = hub(DEMO);
    open('/v2/console/kill-switch', { demo: true }).unmount();
    expect(calls.filter((c) => c.call.includes('profile-scope'))).toEqual([]);
    open('/v2/console/kill-switch').unmount();                 // the kill switch is this profile's: no such note
    open('/v2/console/restart-update');
    expect((await screen.findByRole('group', { name: 'Applies to: demo' })).textContent).toContain('An update changes the program for every profile');
  });

  it('does not say that other profiles stay unchanged on the screen that changes them', async () => {
    hub(DEMO);
    open('/v2/console/profiles');
    const shown = await screen.findByRole('group', { name: 'Applies to: demo' });
    expect(shown.textContent).toContain('changes go to the profile you choose below');
    expect(shown.textContent).not.toContain('Not changed here');
  });

  it('hides the line from whoever is not the owner while there is one profile, and names it once there are more', async () => {
    const calls = hub({ profile: 'default', scope: 'default', others: false });
    const one = open('/v2/console/settings');
    expect(strip()).not.toBeNull();                             // reading, until the hub answered
    await waitFor(() => expect(strip()).toBeNull());
    expect(calls.filter((c) => c.call.includes('profile-scope'))).toHaveLength(1);
    one.unmount();
    forgetScope();
    hub({ profile: 'demo', scope: 'named', others: true });     // the names of the others are the owner's
    open('/v2/console/settings');
    const shown = await screen.findByRole('group', { name: 'Applies to: demo' });
    expect(shown.textContent).toBe('Applies to demo');
  });

  it('draws no line on a page that is not signed in, and asks again once it has a token', async () => {
    const calls = hub({ detail: 'user token required' }, 401);
    open('/v2/console/settings');
    await waitFor(() => expect(strip()).toBeNull());
    expect(calls.filter((c) => c.call.includes('profile-scope'))).toHaveLength(1);
    const after = hub(DEMO);
    act(() => setToken('synthetic'));
    const saved = apiPut('/api/preferences/appearance', {});    // sent right after the prompt for the token
    await screen.findByRole('group', { name: 'Applies to: demo' });
    await saved;
    expect(after.filter((c) => c.call.startsWith('PUT')).map((c) => c.profile)).toEqual(['demo']);
  });

  it('a turn waits for the name and carries it, except one that stops everything', async () => {
    let answer: (scope: unknown) => void = () => {};
    const calls = hub(new Promise((resolve) => { answer = resolve; }));
    open('/v2/chat');
    const turn = { turnId: 'a'.repeat(32), isCurrent: () => true };
    const posts = () => calls.filter((c) => c.call.startsWith('POST')).map((c) => [c.call.slice(5), c.profile]);
    for (const message of ['/stop', ' /nerva pause now']) {
      await postStream('/chat/stream', { message }, () => {});
      await postReconnectStream('/chat/stream', { message }, () => {}, turn).catch(() => {});
    }
    await apiFetchOnce('/chat/interrupt', { method: 'POST', body: { turn_id: 'x' } });
    expect(posts()).toEqual([...Array(4).fill(['/chat/stream', null]), ['/chat/interrupt', null]]);
    calls.length = 0;
    const turns = [postStream('/chat/stream', { message: '/approvals auto' }, () => {}),
      postReconnectStream('/chat/stream', { message: '/stopwatch 5' }, () => {}, turn).catch(() => {})];
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(posts()).toEqual([]);
    answer(DEMO);
    await Promise.all(turns);
    expect(posts()).toEqual([['/chat/stream', 'demo'], ['/chat/stream', 'demo']]);
  });

  it('sends the shown profile with every write and with no read', async () => {
    const calls = hub(DEMO);
    open('/v2/console/settings');
    await screen.findByRole('group', { name: 'Applies to: demo' });
    calls.length = 0;
    const paths = ['/api/admin/settings/undo', '/autonomy/mode', '/autonomy/policy', '/api/models/local/switch', '/api/memory/switch',
      '/api/skills/switch', '/api/jobs'];
    for (const path of paths) await apiPost(path, {}, { admin: true });
    await apiPut('/api/admin/channels/telegram/config', {}, { admin: true });
    const writes = calls.filter((c) => !c.call.startsWith('GET'));
    expect(writes).toHaveLength(paths.length + 1);
    expect(writes.every((c) => c.profile === 'demo')).toBe(true);
    expect(calls.filter((c) => c.call.startsWith('GET') && c.profile !== null)).toEqual([]);
  });
});
