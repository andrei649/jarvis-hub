/* H246 — the attached browsers on the Browser broker page: named, with what runs or waits in each,
   and the owner's take over, hand back, stop and detach. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClock, setClockLanguage, setOwnerZone } from '../clock';
import { stringProblems } from '../frame/strings';
import { ATTACHED_STRINGS, browserState, type AttachedBrowser } from './attached-browsers';
import { BrowserBrokerPanel } from './browser-broker';

const WORK: AttachedBrowser = {
  session_id: 'bctl_work', label: 'work', live: true, detached: false, runs_plans: true,
  current_url: 'https://shop.example', takeover_active: false, takeover_expires_at: null,
  plan: { task_id: 12, step: 2, steps: 4, state: 'running' },
};
let sessions: AttachedBrowser[];
let sent: [string, string, unknown][];
let refuse: string;

beforeEach(() => {
  sessions = [{ ...WORK }];
  sent = [];
  refuse = '';
  setOwnerZone('Etc/UTC');
  setClockLanguage('en');
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    if (method !== 'GET') sent.push([method, url, body]);
    if (method !== 'GET' && refuse) return new Response(JSON.stringify({ error: 'refused', detail: refuse }), { status: 409 });
    if (url.endsWith('/takeover')) sessions = [{ ...sessions[0], takeover_active: true, takeover_expires_at: 1_790_000_000 }];
    if (url.endsWith('/handback')) sessions = [{ ...sessions[0], takeover_active: false }];
    if (url.endsWith('/plan/stop')) sessions = [{ ...sessions[0], plan: null }];
    if (method === 'DELETE') sessions = [{ ...sessions[0], detached: true, live: false }];
    return new Response(JSON.stringify({ ok: true, principal_id: 'owner', sessions, artifacts: [], recent_commands: [] }),
      { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); resetClock(); document.documentElement.lang = 'en'; });

describe('attached browsers', () => {
  it('shows what runs in a browser, and the owner takes it over, hands it back, stops the plan and detaches', async () => {
    render(<BrowserBrokerPanel />);
    const row = await screen.findByRole('group', { name: 'work' });
    expect(within(row).getByRole('status').textContent).toBe('plan #12 runs: step 2 of 4');
    expect(row.textContent).toContain('https://shop.example');

    fireEvent.click(within(row).getByRole('button', { name: 'Take over work' }));
    await waitFor(() => expect(within(row).getByRole('status').textContent).toMatch(/^plan #12 waits for you at step 2 of 4, until .*\d/));
    fireEvent.change(within(row).getByRole('textbox', { name: 'Note for the agent (optional)' }), { target: { value: ' signed in ' } });
    fireEvent.click(within(row).getByRole('button', { name: 'Hand back work' }));
    fireEvent.click(await within(row).findByRole('button', { name: 'Stop the plan in work' }));
    await waitFor(() => expect(within(row).getByRole('status').textContent).toBe('ready'));
    fireEvent.click(within(row).getByRole('button', { name: 'Detach work' }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'work' })).toBeNull());
    const base = '/api/browser/broker/sessions/bctl_work';
    expect(sent.map(([method, url, body]) => [method, url.replace(/^https?:\/\/[^/]+/, ''), body])).toEqual([
      ['POST', `${base}/takeover`, { ttl_s: 600 }], ['POST', `${base}/handback`, { note: 'signed in' }],
      ['POST', `${base}/plan/stop`, {}], ['DELETE', base, null]]);
  });

  it('says how to attach one, offers no raw steps for an attached one, and shows why something was refused', async () => {
    render(<BrowserBrokerPanel />);
    await screen.findByRole('group', { name: 'work' });
    expect(screen.getByText('nerva browser attach --name work')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'dispatch step' })).toBeNull();
    refuse = 'remote browser controller lease expired';
    fireEvent.click(screen.getByRole('button', { name: 'Take over work' }));
    expect((await screen.findByRole('alert')).textContent).toContain('lease expired');
  });

  it('speaks both languages completely', () => {
    expect(stringProblems(ATTACHED_STRINGS)).toEqual([]);
    expect(browserState({ ...WORK, live: false }, 'ro')).toBe('nu răspunde');
    expect(browserState({ ...WORK, plan: null, takeover_active: true, takeover_expires_at: 1_790_000_000 }, 'en')).toMatch(/^you have it until .*\d/);
  });
});
