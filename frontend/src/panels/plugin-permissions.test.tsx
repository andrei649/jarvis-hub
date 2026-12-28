// @ts-nocheck
import React from 'react';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PanelPage } from '../frame/PanelPage';
import { pageForRoute } from '../nav/routes';
import { PERMISSIONS_PATH, PluginPermissions } from './plugin-permissions';

const DIGEST = 'a'.repeat(64);
const row = (values) => ({ kind: 'shipped', version: '0.1.0', from: '', state: 'on', why: '', network: 'none', hosts: [], configured_hosts: [],
  data: 'local_only', agents: null, may: [], waits: [], all_waits: false, digest: DIGEST, turn_off: '', remove: '', name: values.id, ...values });
const news = row({ id: 'news', name: 'News', network: 'restricted', hosts: ['feeds.example'], data: 'processed', agents: ['all'],
  waits: [{ kind: 'host', value: 'tracker.example' }, { kind: 'agent', value: 'pepper' }] });
const mailer = row({ id: 'mailer', name: 'Mailer', state: 'review', data: 'transmitted', agents: [], waits: [{ kind: 'plugin', value: 'new' }], all_waits: true });
const boats = row({ kind: 'extension', id: 'boats', state: 'off', why: 'not_agreed', may: [{ id: 'tools', text: 'Add tools: boats.summarize', on: false }] });
const counter = row({ kind: 'ui', id: 'word-count', name: 'Word count', state: 'on' });
const listed = (plugins, more = {}) => ({ plugins, unread: [], gone: [], waiting: [], review_store: '', ...more });

function hub(answers) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, ''), method = init.method || 'GET';
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : null, admin: init.headers?.['X-Admin-Token'] });
    const found = answers[`${method} ${path}`];
    const [body, status = 200] = Array.isArray(found) ? found : [found ?? { detail: 'no such route in this test' }, found ? 200 : 404];
    return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body), clone() { return this; }, headers: new Headers() };
  });
  return calls;
}
const section = (name) => screen.findAllByRole('region', { name, hidden: true }).then((found) => found[0]);

beforeAll(async () => { await import('../gap'); }, 120_000);
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.user_token', 'test-user');
  localStorage.setItem('hud.admin_token', 'test-admin');
  vi.restoreAllMocks();
});

describe('What plugins may do', () => {
  it('stands on the page Build → Extensions and lists all three kinds', async () => {
    hub({ [`GET ${PERMISSIONS_PATH}`]: listed([boats, news, counter], { gone: ['old-thing'], unread: [{ kind: 'ui', reason: 'x', detail: 'it could not be read' }] }) });
    render(<PanelPage panelId="extensions" page={pageForRoute({ mode: 'console', panel: 'extensions' })} lang="en" attention={{}} navigate={() => {}} onFind={() => {}} />);
    expect(await screen.findByText('All plugins (3, 2 on)')).toBeTruthy();
    expect((await section('extension boats')).textContent).toContain('may not: Add tools: boats.summarize');
    expect((await section('extension boats')).textContent).toContain('you have not agreed');
    expect((await section('comes with Nerva news')).textContent).toContain('only these addresses: feeds.example; results leave this machine; used by every agent');
    expect(screen.getByText('old-thing')).toBeTruthy();
    expect(screen.getByText(/Not in this list: UI plugin/)).toBeTruthy();
  });

  it('says who may use one that nobody may use, which addresses are only yours, and what is no plugin', async () => {
    hub({ [`GET ${PERMISSIONS_PATH}`]: listed([mailer, row({ id: 'a2a', network: 'restricted', agents: ['all'] })]) });
    render(<PluginPermissions />);
    expect((await section('comes with Nerva mailer')).textContent).toContain('used by no agent');
    expect((await section('comes with Nerva a2a')).textContent).toContain('only addresses that you set up yourself; ');
    expect(screen.getByText(/The chat over Telegram, the model providers/)).toBeTruthy();
  });

  it('names what an update added, and allows exactly what was shown after a second press', async () => {
    const calls = hub({ [`GET ${PERMISSIONS_PATH}`]: listed([mailer, news]), [`POST ${PERMISSIONS_PATH}/news/review`]: { ok: true, enabled: true } });
    render(<PluginPermissions />);
    const found = await section('comes with Nerva news');
    expect(within(found).getByText('the address tracker.example')).toBeTruthy();
    expect(within(found).getByText('use by pepper')).toBeTruthy();
    expect(found.textContent).toContain('It goes on with the above');
    expect((await section('comes with Nerva mailer')).textContent).toContain('nothing of it runs');
    fireEvent.click(within(found).getByRole('button', { name: 'Allow what waits for News' }));
    expect(calls.some((call) => call.method === 'POST')).toBe(false);
    fireEvent.click(within(found).getByRole('button', { name: /confirm/i }));
    await waitFor(() => expect(calls).toContainEqual({ method: 'POST', path: `${PERMISSIONS_PATH}/news/review`, body: { digest: DIGEST }, admin: 'test-admin' }));
    expect(await screen.findByText('News may now do what is listed for it.')).toBeTruthy();
  });

  it('switches a shipped plugin and a UI plugin, leaves an extension to its own card, and says a refusal', async () => {
    const calls = hub({ [`GET ${PERMISSIONS_PATH}`]: listed([boats, counter, { ...news, waits: [] }]),
      'PUT /plugins/news/toggle': { enabled: false, persisted: true }, 'PATCH /api/ui-plugins/word-count': [{ detail: 'the store is busy' }, 503] });
    render(<PluginPermissions />);
    fireEvent.click(await screen.findByText('All plugins (3, 2 on)'));
    fireEvent.click(screen.getByRole('button', { name: 'Turn off News' }));
    expect(await screen.findByText('News is off, also after an update.')).toBeTruthy();
    expect(calls.some((call) => call.method === 'PUT' && call.admin === 'test-admin')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Turn off Word count' }));
    expect(await screen.findByText(/Refused: the store is busy/)).toBeTruthy();
    expect(within(await section('extension boats')).queryByRole('button')).toBeNull();
    fireEvent.change(screen.getByLabelText('Find a plugin or an address'), { target: { value: 'feeds' } });
    expect(screen.queryByRole('region', { name: 'extension boats' })).toBeNull();
  });
});
