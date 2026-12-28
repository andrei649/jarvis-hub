import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ChatBackground, type BackgroundItem } from '../chat-background';

const current: BackgroundItem = { session_id: 'current', session_instance: 'one', title: 'Current chat', task: null, notice: null };
const other: BackgroundItem = { session_id: 'other', session_instance: 'two', title: 'Other chat', task: {
  revision: 'task-1', status: 'running', agent: 'jarvis', updated_at: 1700000000, reason: '' },
  notice: { revision: 'notice-1', count: 2, updated_at: 1700000000, kind: 'reply' } };
const list = (items = [other]) => ({ items, more: false, current, scheduler_running: true });
const agents = [{ id: 'jarvis', name: 'Jarvis', rosterSource: 'api' }, { id: 'athena', name: 'Athena', rosterSource: 'api' }];

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('shows other replies, opens their exact instance without changing this window, and preserves the main draft', async () => {
  sessionStorage.setItem('nerva.chat.window', JSON.stringify({ id: 'current', instance: 'one' }));
  sessionStorage.setItem('nerva.chat.recipient', 'keep recipient');
  const copied = new Map<string, string>([['draft', 'keep draft']]);
  const child = { opener: window, sessionStorage: { clear: () => copied.clear(), setItem: (key: string, value: string) => copied.set(key, value) },
    location: { replace: vi.fn() }, close: vi.fn() };
  vi.stubGlobal('open', vi.fn(() => child));
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(list())));
  const refresh = vi.fn();
  render(<><textarea aria-label="Main draft" defaultValue="Keep my draft" />
    <ChatBackground lang="en" sessionId="current" instance="one" agents={agents} turnActive refreshSaved={refresh} /></>);
  const trigger = await screen.findByRole('button', { name: 'Background work: 2 new results, 1 active task' });
  expect(screen.getByRole('status')).toHaveProperty('textContent', 'Background work: 2 new results, 1 active task');
  fireEvent.click(trigger);
  const dialog = screen.getByRole('dialog', { name: 'Background work' });
  expect(within(dialog).getByText(/New reply \(2\)/)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Open conversation' }));
  expect(copied.get('nerva.chat.window')).toBe(JSON.stringify({ id: 'other', instance: 'two' }));
  expect(copied.has('nerva.chat.recipient')).toBe(false);
  expect(sessionStorage.getItem('nerva.chat.window')).toBe(JSON.stringify({ id: 'current', instance: 'one' }));
  expect(sessionStorage.getItem('nerva.chat.recipient')).toBe('keep recipient');
  expect(screen.getByRole('textbox', { name: 'Main draft' })).toHaveProperty('value', 'Keep my draft');
  expect(refresh).not.toHaveBeenCalled();
});

it('starts, cancels and dismisses with exact revisions and never repeats a refused write', async () => {
  const posts: Record<string, unknown>[] = [];
  let state = list([other]);
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method !== 'POST') return Response.json(state);
    const body = JSON.parse(String(init.body)); posts.push(body);
    if (body.action === 'start') {
      state = { ...state, current: { ...current, task: { revision: 'new-task', status: 'queued', agent: 'jarvis', updated_at: 1700000001, reason: '' } } };
      return Response.json(state.current);
    }
    if (body.action === 'cancel') return Response.json({ error: 'stale_revision' }, { status: 409 });
    state = list([{ ...other, notice: null }]);
    return Response.json(state.items[0]);
  });
  vi.stubGlobal('fetch', fetcher);
  render(<ChatBackground lang="en" sessionId="current" instance="one" agents={agents} turnActive />);
  fireEvent.click(await screen.findByRole('button', { name: 'Background work: 2 new results, 1 active task' }));
  const dialog = screen.getByRole('dialog', { name: 'Background work' });
  fireEvent.change(within(dialog).getByRole('textbox', { name: 'Background instruction' }), { target: { value: 'Review my notes' } });
  expect(within(dialog).queryByRole('option', { name: 'Athena' })).toBeNull();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start background task' }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toEqual({ action: 'start', expected_session_instance: 'one', revision: null, prompt: 'Review my notes', agent: 'jarvis' });
  fireEvent.click(within(dialog).getAllByRole('button', { name: 'Cancel background task' })[1]);
  await waitFor(() => expect(posts).toHaveLength(2));
  expect(posts[1]).toEqual({ action: 'cancel', expected_session_instance: 'two', revision: 'task-1' });
  await within(dialog).findByText(/changed elsewhere/);
  expect(within(dialog).getAllByRole('button', { name: 'Cancel background task' })[1].hasAttribute('disabled')).toBe(true);
  expect(posts).toHaveLength(2);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Refresh background work' }));
  await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Dismiss notice' }).hasAttribute('disabled')).toBe(false));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Dismiss notice' }));
  await waitFor(() => expect(posts).toHaveLength(3));
  expect(posts[2]).toEqual({ action: 'dismiss', expected_session_instance: 'two', revision: 'notice-1' });
});

it('ignores a delayed read after a conversation or principal change', async () => {
  const pending: ((response: Response) => void)[] = [];
  const fetcher = vi.fn(async () => new Promise<Response>(resolve => { pending.push(resolve); }));
  vi.stubGlobal('fetch', fetcher);
  const view = render(<ChatBackground lang="en" sessionId="old" instance="old-instance" agents={agents} turnActive={false} />);
  await waitFor(() => expect(pending.length).toBe(1));
  view.rerender(<ChatBackground lang="en" sessionId="new" instance="new-instance" agents={agents} turnActive={false} />);
  await waitFor(() => expect(fetcher.mock.calls.length).toBe(2));
  pending[0](Response.json(list([{ ...other, title: 'Old private reply' }])));
  expect(screen.queryByText('Old private reply')).toBeNull();
  localStorage.setItem('hud.admin_token', 'new principal');
  fireEvent(window, new Event('storage'));
  await waitFor(() => expect(fetcher.mock.calls.length).toBe(3));
  pending[1](Response.json(list([{ ...other, title: 'Previous principal reply' }])));
  fireEvent.click(screen.getByRole('button', { name: /Background work/ }));
  await waitFor(() => expect(fetcher.mock.calls.length).toBe(4));
  pending[2](Response.json(list([{ ...other, title: 'Outdated reply' }])));
  pending[3](Response.json(list([{ ...other, title: 'New principal reply' }])));
  await within(screen.getByRole('dialog', { name: 'Background work' })).findByText('New principal reply');
  expect(screen.queryByText('Old private reply')).toBeNull();
  expect(screen.queryByText('Previous principal reply')).toBeNull();
  expect(screen.queryByText('Outdated reply')).toBeNull();
});

it('keeps new edits and actions available when a pending start belongs to the previous chat', async () => {
  let finish!: (response: Response) => void;
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => init?.method === 'POST'
    ? new Promise<Response>(resolve => { finish = resolve; })
    : Response.json({ ...list([]), current: path.includes('session_id=other') ? { ...current, session_id: 'other', session_instance: 'two' } : current }));
  vi.stubGlobal('fetch', fetcher);
  const view = render(<ChatBackground lang="en" sessionId="current" instance="one" agents={agents} turnActive={false} />);
  fireEvent.click(await screen.findByRole('button', { name: /Background work:/ }));
  const dialog = screen.getByRole('dialog', { name: 'Background work' });
  await within(dialog).findByRole('button', { name: 'Start background task' });
  const instruction = within(dialog).getByRole('textbox', { name: 'Background instruction' });
  fireEvent.change(instruction, { target: { value: 'Old instruction' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start background task' }));
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  view.rerender(<ChatBackground lang="en" sessionId="other" instance="two" agents={agents} turnActive={false} />);
  await within(dialog).findByText('No background work or new replies.');
  const replacement = within(dialog).getByRole('textbox', { name: 'Background instruction' });
  expect(replacement).toHaveProperty('value', '');
  fireEvent.change(replacement, { target: { value: 'New instruction' } });
  expect(within(dialog).getByRole('button', { name: 'Start background task' }).hasAttribute('disabled')).toBe(false);
  finish(Response.json(current));
  await waitFor(() => expect(replacement).toHaveProperty('value', 'New instruction'));
});

it('includes the selected current task outside a truncated page and hides stale titles after access expires', async () => {
  let denied = false;
  const active = { ...current, task: { revision: 'r1', status: 'running' as const, agent: 'jarvis', updated_at: 1700000000, reason: '' } };
  vi.stubGlobal('fetch', vi.fn(async () => denied ? Response.json({ error: 'forbidden' }, { status: 403 })
    : Response.json({ ...list([other]), current: active, more: true })));
  render(<ChatBackground lang="en" sessionId="current" instance="one" agents={agents} turnActive />);
  const trigger = await screen.findByRole('button', { name: 'Background work: 2 new results, 2 active tasks, more elsewhere' });
  expect(trigger.style.maxWidth).toBe('100%');
  fireEvent.click(trigger);
  const dialog = screen.getByRole('dialog', { name: 'Background work' });
  expect(within(dialog).getAllByRole('button', { name: 'Cancel background task' })).toHaveLength(2);
  denied = true;
  fireEvent.click(within(dialog).getByRole('button', { name: 'Refresh background work' }));
  await waitFor(() => expect(screen.queryByText('Other chat')).toBeNull());
  expect(screen.queryByText('Current chat')).toBeNull();
});

it('opens a saved reply in Romanian and returns to the composer without dismissing it', async () => {
  const task = { ...other, session_id: 'current', session_instance: 'one' };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ...list([task]), current: task })));
  const refresh = vi.fn();
  render(<ChatBackground lang="ro" sessionId="current" instance="one" agents={agents} turnActive={false} refreshSaved={refresh} />);
  fireEvent.click(screen.getByRole('button', { name: /^Activitate în fundal/ }));
  const dialog = await screen.findByRole('dialog');
  await within(dialog).findByText(/în curs/);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Actualizează mesajele salvate' }));
  expect(refresh).toHaveBeenCalledOnce();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('button', { name: /2 rezultate noi/ })).toBeTruthy();
});

it('announces a new result separately when an active task finishes', async () => {
  let state = list([{ ...other, notice: null }]);
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(state)));
  render(<ChatBackground lang="en" sessionId="current" instance="one" agents={agents} turnActive={false} />);
  await screen.findByRole('button', { name: 'Background work: 0 new results, 1 active task' });
  state = list([{ ...other, task: { ...other.task!, status: 'done' }, notice: { ...other.notice!, count: 1 } }]);
  fireEvent.click(screen.getByRole('button', { name: /Background work:/ }));
  await screen.findByRole('button', { name: 'Background work: 1 new result, 0 active tasks' });
  expect(screen.getByRole('status')).toHaveProperty('textContent', 'Background work: 1 new result, 0 active tasks');
});
