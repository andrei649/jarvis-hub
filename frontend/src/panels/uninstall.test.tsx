// @ts-nocheck
/* H174 — the uninstall on the Restart and update page: nothing is offered before the hub has
   listed what exists, each path is on the page before the owner can ask, asking takes the typed
   name, and what is sent is the list that was shown. */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SystemUpdatePanel } from './system-update';
import { UninstallPanel, UninstallRequest, UNINSTALL_PATH, size } from './uninstall';

const VENV = { path: '/home/ana/nerva/.venv', what: 'program', kind: 'dir', files: 9120, bytes: 812_400_000 };
const plan = (mode, more = {}) => ({ mode, list_id: 'a'.repeat(16), phrase: 'nerva', can_run: true, refused: [],
  removes: [VENV, { path: '/home/ana/.cache/com.jarvis.hub', what: 'desktop_files', files: 3, bytes: 900 }],
  keeps: [{ path: '/home/ana/nerva', what: 'code' }, { path: '/usr/bin/jarvis-hub-desktop', what: 'package_manager', hint: 'sudo apt remove jarvis-hub' }], ...more });
const MODES = {
  desktop_app: plan('desktop_app', { can_run: false, removes: [], refused: [{ code: 'nothing_installed', detail: 'none of this is installed here' }] }),
  software: plan('software'),
  software_and_data: plan('software_and_data', { phrase: 'my-data', list_id: 'b'.repeat(16),
    removes: [VENV, { path: '/home/ana/my-data', what: 'data', files: 40, bytes: 2_000_000 }],
    data: { erased: [{ name: 'notes.json', files: 1, bytes: 12 }], kept: [{ name: 'settings.db', files: 1, bytes: 99 }], chat_copies: 2, old_copies: 1 } }),
};

function hub(answer = () => ({ status: 202, body: { status: 'pending_approval', task_id: 7, receipt: '/home/ana/nerva-uninstall-1.txt' } })) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const sent = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method: init.method || 'GET', body: sent });
    const got = sent ? answer(sent) : { status: 200, body: { modes: MODES } };
    return { ok: got.status < 400, status: got.status, json: async () => got.body };
  });
  return calls;
}
const open = async (choice) => {
  render(<UninstallPanel />);
  fireEvent.click(screen.getByRole('button', { name: 'show what would be removed' }));
  fireEvent.click(await screen.findByRole('radio', { name: choice }));
  return screen.getByRole('region', { name: 'what would be removed' });
};

beforeEach(() => { localStorage.clear(); document.documentElement.lang = 'en'; vi.restoreAllMocks(); });

describe('uninstall from the app', () => {
  it('is on the Restart and update page and asks the hub nothing until the owner looks', async () => {
    const calls = hub();
    const update = { version: '1.0.0', install: 'git', restart: 'self', branch: 'main', commit: 'abc', upstream: null, behind: 0, ahead: 0,
      fetched_seconds_ago: 1, dirty: false, can_apply: true, apply_refused: [], manual_steps: '' };
    const listed = global.fetch;
    global.fetch = vi.fn(async (url, init) => (String(url) === '/api/admin/ops/update'
      ? { ok: true, status: 200, json: async () => update } : String(url).includes('/stream')
        ? { ok: false, status: 404, json: async () => ({}) } : listed(url, init)));
    render(<SystemUpdatePanel />);
    await screen.findByRole('button', { name: 'show what would be removed' });
    expect(calls).toEqual([]);
    expect(screen.queryByRole('radio')).toBeNull();
  });

  it('shows every path that goes and stays, then sends exactly that list once the name is typed', async () => {
    const calls = hub();
    const shown = await open(/keep my data/);
    const goes = within(within(shown).getByRole('list', { name: 'Goes' })).getAllByRole('listitem').map((li) => li.textContent);
    expect(goes).toHaveLength(2);
    expect(goes[0]).toBe('/home/ana/nerva/.venv · the installed program: Python and its packages · files: 9120, 812.4 MB');
    expect(within(shown).getByRole('list', { name: 'Stays' }).textContent).toContain('sudo apt remove jarvis-hub');
    fireEvent.click(within(shown).getByRole('button', { name: 'ask to uninstall…' }));
    const go = within(shown).getByRole('button', { name: /make the approval card|confirm/i });
    const box = within(shown).getByRole('textbox');
    fireEvent.change(box, { target: { value: 'Nerva' } });
    expect(go.disabled).toBe(true);
    fireEvent.change(box, { target: { value: 'nerva' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(calls.filter((c) => c.method === 'POST')).toEqual([]);
    fireEvent.click(go);
    const said = await screen.findByText(/approval card #7 waits/);
    expect(said.textContent).toContain('Nothing is removed before you accept it');
    expect(said.textContent).toContain('/home/ana/nerva-uninstall-1.txt');
    expect(calls.filter((c) => c.method === 'POST')).toEqual([{ url: UNINSTALL_PATH, method: 'POST',
      body: { mode: 'software', typed: 'nerva', list_id: 'a'.repeat(16) } }]);
  });

  it('lists what is erased and kept inside the data folder', async () => {
    hub();
    const shown = await open(/erase my data/);
    expect(within(shown).getByLabelText('Erased in the data folder (1)').textContent).toContain('notes.json');
    expect(within(shown).getByLabelText('Kept in the data folder (1)').textContent).toContain('settings.db');
    expect(shown.textContent).toContain('Copies of deleted chats that go too: 2');
    expect(shown.textContent).toContain('Older safety copies that go too: 1');
    expect(screen.getByText(/One encrypted safety copy is made first/)).toBeTruthy();
  });

  it('promises no safety copy where none is kept', async () => {
    const kept = MODES.software_and_data.data;
    MODES.software_and_data.data = { ...kept, copy_stays: false };
    try {
      hub();
      await open(/erase my data/);
      expect(screen.getByText(/no safety copy is left, because NERVA_FORGET_ARCHIVE_KEEP is 0/)).toBeTruthy();
      expect(screen.queryByText(/One encrypted safety copy is made first/)).toBeNull();
    } finally { MODES.software_and_data.data = kept; }
  });

  it('offers no button where the hub refuses, and says why; a list that changed is loaded again', async () => {
    hub();
    const none = await open(/only the desktop app/);
    expect(within(none).getByRole('alert').textContent).toContain('none of this is installed here');
    expect(within(none).queryByRole('button')).toBeNull();
    cleanup();
    const calls = hub(() => ({ status: 409, body: { error: 'changed', detail: 'look at it again' } }));
    const shown = await open(/keep my data/);
    fireEvent.click(within(shown).getByRole('button', { name: 'ask to uninstall…' }));
    fireEvent.change(within(shown).getByRole('textbox'), { target: { value: 'nerva' } });
    fireEvent.click(within(shown).getByRole('button', { name: /make the approval card|confirm/i }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'GET')).toHaveLength(2));
  });

  it('the card in the inbox lists all of it, in the page’s language, and warns when it says nothing', () => {
    render(<UninstallRequest task={{ payload: { removes: ['/n/.venv (program)', '<b>x</b>'], keeps: ['/n (code)'], receipt: '/r.txt', preview: { effect: 'Nerva stops for good' } } }} />);
    expect(screen.getByRole('list', { name: 'Goes' }).textContent).toBe('/n/.venv (program)<b>x</b>');
    expect(screen.getByRole('list', { name: 'Stays' }).textContent).toBe('/n (code)');
    cleanup();
    document.documentElement.lang = 'ro';
    render(<UninstallRequest task={{ payload: {} }} />);
    expect(screen.getByRole('alert').textContent).toContain('Nu o aproba');
  });

  it('writes sizes a person can read', () => {
    expect([0, 999, 1000, 812_400_000, 5e12].map(size)).toEqual(['0 B', '999 B', '1.0 kB', '812.4 MB', '5000.0 GB']);
  });
});
