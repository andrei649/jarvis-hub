/* H191 — the owner chooses the foot's readouts. A hidden one stays hidden, a problem is never hidden,
   and what the hub did not report is unknown, never 0. */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readStatusChrome } from '../api/status-chrome';
import { resetPolling } from '../signals/poll';
import { RunningFoot } from './RunningFoot';
import { noteOpenChat, parseNextJob } from './Readouts';
import { READOUTS, STORAGE_KEY, readChoices } from './readout-choices';
import { initialHubSnapshot } from './types';
import { stubHub, type HubAnswer } from './test-support';

const hub = (over: object = {}) => ({ ...initialHubSnapshot(), state: 'live', reason: undefined, serverUp: true, chrome: readStatusChrome({
  version: '1.4.0', gateway: { state: 'running', running: ['telegram'], running_count: 1, total: 2,
    trouble: [{ id: 'telegram', state: 'retrying', error: 'network', retry_in_s: 9 }] },
  sessions: { active: 2, window_s: 900, state: 'known' } }), ...over }) as any;
const TURN = { turnId: 1, agent: 'jarvis', askedAt: 1_000, startedAt: null, firstTokenAt: null };
const drawn = () => [...new Set([...document.querySelectorAll('footer [data-readout]')].map((el) => el.getAttribute('data-readout')))];
const readout = (id: string) => document.querySelector<HTMLElement>(`footer [data-readout="${id}"]`);
const pick = (id: string) => fireEvent.click(document.querySelector(`[data-readout-choice="${id}"]`)!);
const foot = (props: object = {}) => <RunningFoot hub={hub()} lang="en" demo={false} turns={[]} {...props} />;
let answers: Record<string, HubAnswer> = {};
let calls: ReturnType<typeof stubHub> = [];

beforeEach(() => {
  resetPolling(); localStorage.clear(); answers = {}; noteOpenChat(null, 0);
  calls = stubHub((_method, path) => answers[path] ?? { status: 404 }, vi.stubGlobal);
});
afterEach(() => { vi.useRealTimers(); resetPolling(); vi.unstubAllGlobals(); });

describe('choosing', () => {
  it('keeps each choice after a reload, tells other tabs, and goes back to the first choice', () => {
    const first = render(foot());
    expect(drawn()).toEqual(['agents', 'machine', 'channels', 'sessions', 'keys', 'version']);
    pick('machine'); pick('reply'); pick('interface');
    expect(drawn()).toEqual(['agents', 'channels', 'sessions', 'reply', 'interface', 'keys', 'version']);
    first.unmount();
    render(foot());
    expect(drawn()).toEqual(['agents', 'channels', 'sessions', 'reply', 'interface', 'keys', 'version']);
    act(() => { localStorage.setItem(STORAGE_KEY, '{"agents":false}'); window.dispatchEvent(new StorageEvent('storage', { key: STORAGE_KEY })); });
    expect(drawn()).toEqual(['machine', 'channels', 'sessions', 'keys', 'version']);
    fireEvent.click(screen.getByRole('button', { name: 'Readouts' }));
    fireEvent.click(screen.getByRole('button', { name: 'Back to the first choice' }));
    expect(drawn()).toEqual(['agents', 'machine', 'channels', 'sessions', 'keys', 'version']);
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it('never hides the version or a channel that lost its connection', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(Object.fromEntries(READOUTS.map((item) => [item.id, false]))));
    render(foot());
    expect(drawn()).toEqual(['version']);
    expect(document.querySelector('[data-chrome="channel-trouble"]')?.textContent).toContain('telegram: connection lost');
    expect(document.querySelector<HTMLInputElement>('[data-readout-choice="version"]')?.disabled).toBe(true);
  });

  it('draws one the owner asked for at every width, and drops what it does not know from the storage', () => {
    render(foot());
    expect(readout('keys')?.getAttribute('data-show-from')).toBe('xl');
    pick('keys'); pick('keys');
    expect(readout('keys')?.hasAttribute('data-show-from')).toBe(false);
    for (const raw of ['{', 'null', '[true]', '{"version":false,"nothing":true,"agents":"no"}']) expect(readChoices(raw)).toEqual({});
  });

  it('opens the list at the readout that was right-clicked, and its page', async () => {
    const navigate = vi.fn();
    render(foot({ navigate }));
    fireEvent.contextMenu(readout('sessions')!.firstElementChild!);
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector('[data-readout-choice="sessions"]')));
    expect(screen.getByRole('button', { name: 'Readouts' }).getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(screen.getByRole('link', { name: 'Open the page for Active sessions' }));
    expect(navigate).toHaveBeenCalledWith('/v2/console/sessions');
    // an open detail keeps the browser's menu, to copy a version from it
    expect(fireEvent.contextMenu(document.querySelector('.n-runfoot__ver .n-disclosure__panel')!)).toBe(true);
  });

  it('keeps a choice for the page when the browser refuses to store it', () => {
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full'); });
    render(foot());
    pick('machine');
    expect(readout('machine')).toBeNull();
    refuse.mockRestore();
    pick('machine');
    expect(readout('machine')).not.toBeNull();
  });
});

describe('following a reply', () => {
  it('counts the seconds and shows what the stream reports, asking the hub for nothing', () => {
    vi.useFakeTimers({ now: 13_000 });
    localStorage.setItem(STORAGE_KEY, '{"reply":true,"context":true,"agents":false}');
    const view = render(foot({ turns: [TURN], sessionId: 'a' }));
    expect(readout('reply')?.textContent).toBe('Reply12 s');
    expect(readout('context')?.textContent).toBe('Contextnot reported');
    calls.length = 0;
    const timers = vi.getTimerCount();
    act(() => { vi.advanceTimersByTime(2_000); });
    view.rerender(foot({ turns: [TURN], sessionId: 'a', outcome: { output: { tokens: 31, basis: 'visible_estimate' },
      tools: { proposed: 0, queued: 0, executed: 2, failures: 0, basis: 'observed' }, context_detail: { prompt_tokens: 1000, window_tokens: 8000 } } }));
    expect(readout('reply')?.textContent).toBe('Reply14 s~31 tokenstool calls: 2');
    expect(readout('context')?.textContent).toBe('Context13%1000 of 8000 tokens');
    expect(calls).toEqual([]);
    view.rerender(foot({ sessionId: 'a', outcome: null }));
    expect(readout('reply')?.textContent).toBe('Replynone running');
    expect(vi.getTimerCount()).toBe(timers - 1);               // its clock stopped with it
    view.rerender(foot({ turns: [{ ...TURN, turnId: 2, askedAt: 15_000 }], sessionId: 'a', outcome: null }));
    expect(readout('context')?.getAttribute('data-state')).toBe('before');
    expect(readout('context')?.textContent).toContain('at the reply before');
    view.rerender(foot({ sessionId: 'b', outcome: null }));      // another chat: its context is not known
    expect(readout('context')?.textContent).toBe('Contextnot reported');
  });

  it('counts the time in the chat from when this window opened it, also after the readout was hidden', () => {
    vi.useFakeTimers({ now: 200_000 });
    noteOpenChat('a', 20_000);
    localStorage.setItem(STORAGE_KEY, '{"chat-time":true}');
    render(foot({ sessionId: 'a' }));
    expect(readout('chat-time')?.textContent).toBe('This chat3 min');
    pick('chat-time');
    act(() => { vi.advanceTimersByTime(60_000); });
    pick('chat-time');
    expect(readout('chat-time')?.textContent).toBe('This chat4 min');
  });
});

describe('what waits on the hub', () => {
  const soon = new Date(Date.now() + 3_600_000).toISOString();
  const jobs = (scheduler: object) => ({ status: 200, body: { jobs: [{ id: 'a', name: 'Later' }, { id: 'b', name: 'Morning brief' }], scheduler } });

  it('names the next job the scheduler has, and says when it cannot', async () => {
    localStorage.setItem(STORAGE_KEY, '{"next-job":true}');
    answers['/api/jobs'] = jobs({ alive: true, next_runs: { a: new Date(Date.now() + 9e6).toISOString(), b: soon, gone: '2000-01-01T00:00:00Z' } });
    const view = render(foot());
    await waitFor(() => expect(readout('next-job')?.textContent).toContain('Morning brief'));
    view.unmount(); resetPolling();
    answers['/api/jobs'] = { status: 403, body: { detail: 'admin token required' } };
    render(foot());
    await waitFor(() => expect(readout('next-job')?.textContent).toMatch(/Refused/));
    expect(parseNextJob({ jobs: [], scheduler: { alive: false } })).toEqual({ alive: false, next: null });
    expect(() => parseNextJob({ jobs: [] })).toThrow();
  });

  it('says that receiving is off instead of counting webhooks that get nothing', async () => {
    localStorage.setItem(STORAGE_KEY, '{"webhooks":true}');
    answers['/api/webhooks'] = { status: 200, body: { webhooks: [{ enabled: true }, { enabled: false }] } };
    const view = render(foot());                                 // the setting was never written: 404
    await waitFor(() => expect(readout('webhooks')?.textContent).toBe('Webhooks1 of 2 on'));
    view.unmount(); resetPolling();
    answers['/api/admin/settings/webhooks'] = { status: 200, body: { webhooks: [{ key: 'receiver_enabled', value: false }] } };
    render(foot());
    await waitFor(() => expect(readout('webhooks')?.textContent).toBe('Webhooksreceiving is off'));
  });

  it('asks the hub for a readout only while it is shown', async () => {
    render(foot());
    await waitFor(() => expect(calls.length).toBeGreaterThan(0));
    expect(calls.map((call) => call.path)).not.toContain('/api/jobs');
    pick('next-job');
    await waitFor(() => expect(calls.map((call) => call.path)).toContain('/api/jobs'));
    expect(within(readout('next-job')!).getByText('Next job')).toBeTruthy();
  });
});
