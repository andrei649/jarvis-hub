// @ts-nocheck
import React from 'react';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PanelPage } from '../frame/PanelPage';
import { pageForRoute } from '../nav/routes';
import { ExtensionPackages, PACKAGES_PATH } from './extension-packages';

const COMMIT = 'a'.repeat(40);
const HASH = 'b'.repeat(64);
const DESCRIPTOR = { manifest_version: 1, id: 'boats', version: '1.2.0' };
const boats = {
  id: 'boats', version: '1.2.0', status: 'active', extension: true, package_hash: HASH, signed: true, active: false,
  consent: { consent: 'not_granted' }, waiting_card: null,
  provenance: { kind: 'git', url: 'https://github.com/acme/boats', commit: COMMIT, path: 'ext', ref: 'stable' },
};
const detail = {
  ...boats, descriptor: DESCRIPTOR, source_sha256: 'c'.repeat(64), callable_tools: [], callable_commands: [], needed_by: [],
  versions: [{ version: '1.1.0', package_hash: 'd'.repeat(64), status: 'retained' }, { version: '1.2.0', package_hash: HASH, status: 'active' }],
  declared: { tools: ['boats.summarize'], commands: ['boat_report'], events: [], channels: [], event_risks: [], capabilities: [
    { id: 'commands', title: 'Add commands', risk: 'Runs when you type it.', granted: false },
    { id: 'tools', title: 'Add tools', risk: 'The assistant can call it.', granted: false }] },
};
const pins = { declared_digest: '1'.repeat(64), descriptor_sha256: '2'.repeat(64), source_sha256: '3'.repeat(64), test_sha256: '4'.repeat(64) };
const review = {
  ok: true, url: 'https://github.com/acme/boats', path: 'ext', ref: 'stable', commit: COMMIT, extension: 'boats', version: '1.3.0', pins,
  provenance: `fetched by this hub from https://github.com/acme/boats at commit ${COMMIT}. This says where the code was served, not who wrote it`,
  screen: { capabilities: detail.declared.capabilities, tools: ['boats.summarize'], commands: [], events: [], channels: [], event_risks: [],
    state: 'not_granted', added_declarations: [], removed_declarations: [] },
  source: { text: 'def register():\n    return "<b>\\u202e"', hidden: 1, bytes: 40, sha256: pins.source_sha256 },
  test: { text: 'class BoatsTest: pass', hidden: 0, bytes: 21, sha256: pins.test_sha256 },
  checks: { ok: true, reason: '', detail: '' }, installed: { version: '1.2.0' },
};

function hub(answers) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, ''), method = init.method || 'GET';
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : null, admin: init.headers?.['X-Admin-Token'] });
    const found = answers[`${method} ${path}`] ?? (path.startsWith('/api/plugins/extension-sources') && method === 'GET' ? { notice: '', sources: [], results: [] } : undefined);
    const [body, status = 200] = Array.isArray(found) ? found : [found ?? { detail: 'no such route in this test' }, found ? 200 : 404];
    return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body), clone() { return this; }, headers: new Headers() };
  });
  return calls;
}
const sent = (calls, method, part) => calls.filter((call) => call.method === method && call.path.includes(part));

beforeAll(async () => { await import('../gap'); }, 120_000);
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.user_token', 'test-user');
  localStorage.setItem('hud.admin_token', 'test-admin');
  vi.restoreAllMocks();
});

describe('Installed extensions', () => {
  it('stands on the page Build → Extensions, above the inspection', async () => {
    hub({ [`GET ${PACKAGES_PATH}`]: { packages: [], leftovers: [] },
      'GET /api/plugins/extensions': { mode: 'inspection_only', reason: 'sdk_dispatch_unavailable', extensions: [] } });
    render(<PanelPage panelId="extensions" page={pageForRoute({ mode: 'console', panel: 'extensions' })} lang="en" attention={{}} navigate={() => {}} onFind={() => {}} />);
    expect(await screen.findByText('No extension is installed.')).toBeTruthy();
    expect(await screen.findByText(/No extensions reported in this inspection/)).toBeTruthy();
  });

  it('reads a Git address, shows its code, and asks for a card of exactly that', async () => {
    const calls = hub({ [`GET ${PACKAGES_PATH}`]: { packages: [], leftovers: [] }, [`POST ${PACKAGES_PATH}/git/preview`]: review,
      [`POST ${PACKAGES_PATH}/git/install`]: { ok: true, pending: 7 } });
    render(<ExtensionPackages />);
    await screen.findByText('No extension is installed.');
    fireEvent.change(screen.getByLabelText('https address of the repository, or owner/repo'), { target: { value: ' acme/boats ' } });
    fireEvent.change(screen.getByLabelText('folder in it (optional)'), { target: { value: 'ext' } });
    fireEvent.click(screen.getByRole('button', { name: 'read it' }));
    const seen = within(await screen.findByRole('region', { name: 'Review of the extension' }));
    expect(seen.getByText(/return "<b>\\u202e"/)).toBeTruthy();                // text, never markup
    expect(seen.getByText(/1 hidden characters/)).toBeTruthy();
    expect(seen.getByText(new RegExp(COMMIT))).toBeTruthy();
    expect(seen.getByText('The assistant can call it.', { exact: false })).toBeTruthy();
    expect(sent(calls, 'POST', 'install')).toEqual([]);
    fireEvent.click(seen.getByRole('button', { name: 'ask to install' }));
    expect(await screen.findByText(/Request 7 waits on the Decisions page/)).toBeTruthy();
    expect(sent(calls, 'POST', 'preview')[0].body).toEqual({ url: 'acme/boats', ref: '', path: 'ext' });
    expect(sent(calls, 'POST', 'install')[0]).toMatchObject({ admin: 'test-admin',
      body: { url: review.url, commit: COMMIT, path: 'ext', ref: 'stable', pins } });
    expect(screen.queryByRole('region', { name: 'Review of the extension' })).toBeNull();
  });

  it('does not offer to ask for what cannot be installed, and repeats why', async () => {
    hub({ [`GET ${PACKAGES_PATH}`]: { packages: [], leftovers: [] },
      [`POST ${PACKAGES_PATH}/git/preview`]: { ...review, checks: { ok: false, reason: 'source_rejected', detail: 'implementation imports os' } } });
    render(<ExtensionPackages />);
    fireEvent.change(await screen.findByLabelText('https address of the repository, or owner/repo'), { target: { value: 'acme/boats' } });
    fireEvent.click(screen.getByRole('button', { name: 'read it' }));
    expect((await screen.findByRole('alert')).textContent).toContain('implementation imports os');
    expect(screen.getByRole('button', { name: 'ask to install' }).disabled).toBe(true);
  });

  it('shows asked against granted, agrees to a part, activates that package and updates it from its address', async () => {
    let state = detail;
    const calls = hub({ [`GET ${PACKAGES_PATH}`]: { packages: [boats], leftovers: [] }, get [`GET ${PACKAGES_PATH}/boats`]() { return state; },
      'POST /api/plugins/extensions/consent': { ok: true }, 'POST /api/plugins/extensions/activate': { ok: true },
      [`POST ${PACKAGES_PATH}/git/preview`]: review, [`POST ${PACKAGES_PATH}/git/install`]: { ok: true, pending: 8 } });
    render(<ExtensionPackages />);
    fireEvent.click(await screen.findByRole('button', { name: 'Show boats' }));
    const row = within(await screen.findByRole('region', { name: 'Installed extension boats' }));
    expect(await row.findByText(/Signed by this hub/)).toBeTruthy();
    expect(row.getByText(/1\.1\.0/)).toBeTruthy();
    expect(row.getByRole('button', { name: 'activate' }).disabled).toBe(true);
    fireEvent.click(row.getByRole('checkbox', { name: /Add commands/ }));
    state = { ...detail, consent: { consent: 'granted' }, declared: { ...detail.declared, capabilities: detail.declared.capabilities.map((one) => ({ ...one, granted: one.id === 'tools' })) } };
    fireEvent.click(row.getByRole('button', { name: 'agree to what is ticked' }));
    await waitFor(() => expect(row.getByRole('button', { name: 'activate' }).disabled).toBe(false));
    expect(sent(calls, 'POST', '/consent')[0].body).toEqual({ manifest: DESCRIPTOR, revoke: false, capabilities: ['tools'] });
    fireEvent.click(row.getByRole('button', { name: 'activate' }));
    expect(await screen.findByText('boats is active.')).toBeTruthy();
    expect(sent(calls, 'POST', '/activate')[0].body).toEqual({ manifest: DESCRIPTOR, package_hash: HASH });
    fireEvent.click(row.getByRole('button', { name: 'Look for a newer version of boats' }));
    fireEvent.click(await screen.findByRole('button', { name: 'ask to install' }));
    await screen.findByText(/Request 8 waits/);
    expect(sent(calls, 'POST', 'preview')[0].body).toEqual({ url: 'https://github.com/acme/boats', ref: 'stable', path: 'ext' });
    expect(sent(calls, 'POST', 'git/install')[0].body.updates).toBe('1.2.0');
  });

  it('removes one after a second click, clears what is left of another, and says what refused', async () => {
    const calls = hub({ [`GET ${PACKAGES_PATH}`]: { packages: [boats], leftovers: [{ id: 'tides', consent: true, restart: false }] },
      [`DELETE ${PACKAGES_PATH}/boats?package_hash=${HASH}`]: [{ ok: false, reason: 'needed_by_another', detail: 'tides needs boats; remove that first' }, 409],
      [`DELETE ${PACKAGES_PATH}/tides`]: { ok: true, versions: [], channels: [] } });
    render(<ExtensionPackages />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove boats' }));
    expect(sent(calls, 'DELETE', '')).toEqual([]);
    const row = within(screen.getByRole('region', { name: 'Installed extension boats' }));
    fireEvent.click(row.getAllByRole('button').find((one) => /remove/i.test(one.textContent)));
    expect(await screen.findByText(/tides needs boats; remove that first/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Clear what is left of tides' }));
    expect(await screen.findByText(/Removed tides/)).toBeTruthy();
    expect(sent(calls, 'DELETE', '').map((call) => call.path)).toEqual([`${PACKAGES_PATH}/boats?package_hash=${HASH}`, `${PACKAGES_PATH}/tides`]);
  });

  it('goes back to a version that Nerva kept, by both hashes, and names the publisher', async () => {
    const PUBLISHER = '9'.repeat(64);
    let state = { ...detail, provenance: { kind: 'pack', publisher: PUBLISHER }, observer: { failed: 3, dropped: 1, reason: 'extension_failed' } };
    const calls = hub({ [`GET ${PACKAGES_PATH}`]: { packages: [boats], leftovers: [] }, get [`GET ${PACKAGES_PATH}/boats`]() { return state; },
      [`POST ${PACKAGES_PATH}/boats/rollback`]: { ok: true, restored: 'boats', version: '1.1.0', from_version: '1.2.0', consent: 'changed' } });
    render(<ExtensionPackages />);
    fireEvent.click(await screen.findByRole('button', { name: 'Show boats' }));
    const row = within(await screen.findByRole('region', { name: 'Installed extension boats' }));
    expect(await row.findByText(PUBLISHER)).toBeTruthy();
    expect(row.queryByText(/does not check who wrote it/)).toBeNull();
    expect(row.getByText(/failed on 3 events, and 1 were left out/)).toBeTruthy();
    fireEvent.click(row.getByRole('button', { name: 'Go back to boats 1.1.0' }));
    expect(sent(calls, 'POST', 'rollback')).toEqual([]);
    state = { ...detail, version: '1.1.0' };
    fireEvent.click(row.getAllByRole('button').find((one) => /go back to 1\.1\.0/i.test(one.textContent)));
    expect(await screen.findByText(/boats 1\.1\.0 is installed again.*agree first/)).toBeTruthy();
    expect(sent(calls, 'POST', 'rollback')[0]).toMatchObject({ admin: 'test-admin', body: { package_hash: HASH, to: 'd'.repeat(64) } });
  });

  it('says why nothing can be listed when acquisition is off', async () => {
    hub({ [`GET ${PACKAGES_PATH}`]: [{ ok: false, reason: 'acquisition_disabled', detail: 'installed packages are switched off (acquisition.enabled)' }, 409] });
    render(<ExtensionPackages />);
    expect((await screen.findByRole('alert')).textContent).toContain('switched off (acquisition.enabled)');
    expect(screen.queryByText('No extension is installed.')).toBeNull();
  });

  it('finds one in an approved source, reads it at the approved commit and asks for it out of that source', async () => {
    const SOURCES = '/api/plugins/extension-sources';
    const offer = { source: 'sea', id: 'boats', version: '1.3.0', url: 'https://github.com/acme/sea', commit: COMMIT, path: 'ext', tools: ['boats.summarize'], commands: [], events: [] };
    const sea = { name: 'sea', url: offer.url, path: '', commit: COMMIT, approved: true, waiting_card: 9, extensions: 1, refused: [{ path: 'ext/bad', reason: 'invalid_extension_id' }] };
    const installed = { ...boats, provenance: { kind: 'catalog', source: 'sea', entry: 'boats', url: offer.url, commit: 'e'.repeat(40), path: 'ext' } };
    const calls = hub({ [`GET ${PACKAGES_PATH}`]: { packages: [installed], leftovers: [] }, [`GET ${SOURCES}`]: { sources: [sea], results: [offer] },
      [`GET ${SOURCES}?q=boat`]: { sources: [sea], results: [offer] }, [`GET ${SOURCES}?q=boats&source=sea&limit=100`]: { sources: [sea], results: [offer] },
      [`POST ${PACKAGES_PATH}/git/preview`]: { ...review, source_name: 'sea', ref: '' }, [`POST ${PACKAGES_PATH}/git/install`]: { ok: true, pending: 11 },
      [`POST ${SOURCES}/sea/refresh`]: [{ ok: false, reason: 'source_waits', detail: 'request 9 about sea waits for you already' }, 409],
      [`POST ${SOURCES}`]: { ok: true, changed: true, pending: 12, source: 'hills', commit: COMMIT, extensions: [{ id: 'winds', version: '1.0.0' }] } });
    render(<ExtensionPackages />);
    const part = within(await screen.findByRole('region', { name: 'Sources of extensions' }));
    expect(await part.findByText(/Indexed is not audited/)).toBeTruthy();
    expect(part.getByText(/ext\/bad \(invalid_extension_id\)/)).toBeTruthy();
    fireEvent.change(part.getByLabelText('Search your sources'), { target: { value: ' boat ' } });
    fireEvent.click(part.getByRole('button', { name: 'search' }));
    await waitFor(() => expect(sent(calls, 'GET', '?q=boat')).toHaveLength(1));
    await waitFor(() => expect(part.getByRole('button', { name: 'Read boats from sea' }).disabled).toBe(false));
    fireEvent.click(part.getByRole('button', { name: 'Read boats from sea' }));
    fireEvent.click(await screen.findByRole('button', { name: 'ask to install' }));
    await screen.findByText(/Request 11 waits/);
    expect(sent(calls, 'POST', 'preview')[0].body).toEqual({ url: offer.url, ref: COMMIT, path: 'ext', source: 'sea' });
    expect(sent(calls, 'POST', 'git/install')[0].body).toMatchObject({ source: 'sea', updates: '1.2.0', pins });
    // The update of one that came from a source reads the source, not the branch of the address.
    fireEvent.click(screen.getByRole('button', { name: 'Look for a newer version of boats' }));
    await waitFor(() => expect(sent(calls, 'POST', 'preview')).toHaveLength(2));
    expect(sent(calls, 'POST', 'preview')[1].body.ref).toBe(COMMIT);
    await screen.findByRole('button', { name: 'ask to install' });
    fireEvent.click(part.getByRole('button', { name: 'Look for a newer commit of sea' }));
    expect(await part.findByText(/request 9 about sea waits for you already/)).toBeTruthy();
    fireEvent.change(part.getByLabelText('Source: address of the repository'), { target: { value: 'acme/hills' } });
    fireEvent.click(part.getByRole('button', { name: 'ask to add it' }));
    expect(await part.findByText(/Request 12 waits on the Decisions page\. hills holds: winds 1\.0\.0/)).toBeTruthy();
    expect(sent(calls, 'POST', SOURCES).at(-1).body).toEqual({ url: 'acme/hills', ref: '', path: '', name: '' });
  });
});
