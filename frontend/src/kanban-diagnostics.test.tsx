// H471 — a warning on the board shows the buttons the server offers, and a press sends exactly what was on the page.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { TaskDrawer } from './panels/kanban/drawer';
import { KanbanView } from './panels/kanban/KanbanView';
import type { Diagnostic } from './panels/kanban/types';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const PRESS = '/api/kanban/tasks/t_1/diagnostic-action?board=alpha';
const trouble = (state: string, assignee = 'jarvis'): Diagnostic => ({
  kind: 'repeated_failures', severity: 'error', title: 'Agent failure x2', detail: 'It stopped and waits for you.', count: 2, last_seen_at: 1, data: {}, state,
  actions: [
    { id: 'reassign', kind: 'reassign', label: 'Give it to another agent', does: 'run', needs: 'profile', choices: assignee === 'jarvis' ? ['howard', 'reviewer'] : ['jarvis'], enabled: true },
    { id: 'reclaim', kind: 'reclaim', label: 'Stop run #7 and take the card back', does: 'run', enabled: false, disabled_reason: 'Its claim can be released in 30 minutes.' },
    { id: 'open:runs', kind: 'cli_hint', label: 'Look at its attempts', does: 'open', tab: 'runs', enabled: true },
    { id: 'comment', kind: 'comment', label: 'Answer with a comment', does: 'open', tab: 'comments', enabled: true },
    { id: 'copy', kind: 'cli_hint', label: "Check this hub's setup", does: 'copy', payload: { command: 'nerva doctor' }, enabled: true },
    { id: 'correct', kind: 'correct', label: 'Correct the summary', does: 'run', needs: 'text', current: 'see t_dead', enabled: true },
    { id: 'unblock', kind: 'unblock', label: 'Let it try again', does: 'run', suggested: true, enabled: true },
  ],
});
let calls: Array<{ url: string; body: unknown }>;
let shown: Diagnostic[];
let answer: () => Response;
const detail = () => ({
  task: { id: 't_1', title: 'Build', status: 'blocked', assignee: 'jarvis', priority: 0, diagnostics: shown },
  comments: [], events: [{ id: 4, kind: 'blocked', payload: { reason: 'failed' }, created_at: 1 }], attachments: [], links: { parents: [], children: [] },
  runs: [{ id: 7, profile: 'jarvis', status: 'nerva_worker_failed', outcome: 'nerva_worker_failed', started_at: 1, ended_at: 2 }],
});
beforeEach(() => {
  calls = []; shown = [trouble('blocked.0.4')];
  answer = () => json({ ok: true, said: 'The card goes on.', status: 'ready' });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method || 'GET';
    if (method === 'POST' && url === PRESS) { calls.push({ url, body: JSON.parse(String(init?.body)) }); return answer(); }
    if (url === '/api/kanban/events/ticket') return json({ detail: 'no live events here' }, 503);
    if (method !== 'GET') { calls.push({ url: `${method} ${url}`, body: init?.body }); return json({ detail: 'unexpected write' }, 500); }
    if (url.startsWith('/api/kanban/tasks/t_1?')) return json(detail());
    if (url.startsWith('/api/kanban/boards')) return json({ boards: [{ slug: 'alpha', name: 'Alpha', counts: {}, total: 1 }], current: 'alpha' });
    if (url.startsWith('/api/kanban/board?')) return json({ columns: [{ name: 'blocked', tasks: [{ id: 't_1', title: 'Build', status: 'blocked' }] }], tenants: [], assignees: ['jarvis'], latest_event_id: 4, now: 1 });
    if (url.startsWith('/api/kanban/diagnostics?')) return json({ diagnostics: shown.length ? [{ task_id: 't_1', task_title: 'Build', diagnostics: shown }] : [], count: shown.length });
    if (url.startsWith('/api/kanban/profiles')) return json({ profiles: [], editable: false });
    if (url.startsWith('/api/kanban/projects')) return json({ projects: [] });
    if (url.startsWith('/api/kanban/stats?')) return json({ by_status: {}, by_assignee: {} });
    return json({ workers: [], count: 0 });
  }));
  vi.stubGlobal('WebSocket', class { close() { /* nothing live here */ } });
  localStorage.setItem('nerva.kanban.board', 'alpha');
});
afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals(); });
const open = () => render(<TaskDrawer slug="alpha" id="t_1" columns={['blocked', 'ready']} profiles={[]} onOpen={vi.fn()} onClose={vi.fn()} onChanged={vi.fn()} />);
const button = (name: string | RegExp) => screen.findByRole('button', { name }) as Promise<HTMLButtonElement>;

describe('the buttons of a warning', () => {
  it('sends the button and the card as it was shown, says what happened and shows the card as it is now', async () => {
    open();
    const go = await button('Let it try again');
    expect(within(go.closest('article')!).getAllByRole('button')[0]).toBe(go);          // what is suggested comes first
    answer = () => { shown = []; return json({ ok: true, said: 'The card goes on.', status: 'ready' }); };
    fireEvent.click(go);
    expect((await screen.findByText('The card goes on.')).getAttribute('role')).toBe('status');
    expect(calls).toEqual([{ url: PRESS, body: { diagnostic: 'repeated_failures', action: 'unblock', state: 'blocked.0.4' } }]);
    expect(screen.queryByRole('button', { name: 'Let it try again' })).toBeNull();
  });

  it('gives the card to nobody until an agent was chosen', async () => {
    open();
    fireEvent.click(await button('Give it to another agent'));
    const choice = await screen.findByRole('combobox', { name: 'Give it to another agent' });
    expect(within(choice).getAllByRole('option').map(o => o.textContent)).toEqual(['Choose an agent', 'howard', 'reviewer']);
    const send = within(choice.closest('form')!).getByRole('button', { name: 'Give it to another agent' }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    expect(calls).toEqual([]);
    fireEvent.change(choice, { target: { value: 'reviewer' } });
    fireEvent.click(send);
    await waitFor(() => expect(calls).toEqual([{ url: PRESS, body: { diagnostic: 'repeated_failures', action: 'reassign', state: 'blocked.0.4', profile: 'reviewer' } }]));
  });

  it('sends a text with the card it was written about, and keeps it when the card has changed', async () => {
    open();
    fireEvent.click(await button('Correct the summary'));
    const box = await screen.findByRole('textbox', { name: 'Correct the summary' }) as HTMLTextAreaElement;
    expect(box.value).toBe('see t_dead');
    fireEvent.change(box, { target: { value: 'nothing was split' } });
    answer = () => { shown = [trouble('blocked.0.9')]; return json({ detail: 'The card changed since you opened it, so nothing was done.' }, 409); };
    const send = () => fireEvent.click(within(box.closest('form')!).getByRole('button', { name: 'Correct the summary' }));
    send();
    expect((await screen.findByRole('alert')).textContent).toContain('The card changed since you opened it');
    expect((screen.getByRole('textbox', { name: 'Correct the summary' }) as HTMLTextAreaElement).value).toBe('nothing was split');
    expect(calls[0].body).toEqual({ diagnostic: 'repeated_failures', action: 'correct', state: 'blocked.0.4', text: 'nothing was split' });
    send();                                                       // still the older card: only opening the form again takes the new one
    await waitFor(() => expect(calls).toHaveLength(2));
    expect((calls[1].body as { state: string }).state).toBe('blocked.0.4');
  });

  it('shows a button that cannot work now as off, with the reason', async () => {
    open();
    expect((await button('Stop run #7 and take the card back · not possible now')).disabled).toBe(true);
    expect(screen.getByText(/can be released in 30 minutes/)).toBeTruthy();
  });

  it('takes no longer reason for the worker than the hub does, so that it never refuses another press', async () => {
    open();
    await button('Let it try again');
    expect((screen.getByLabelText('Worker action reason') as HTMLInputElement).maxLength).toBe(500);
  });

  it('opens the part of the card that a button names, without a write', async () => {
    open();
    fireEvent.click(await button('Answer with a comment'));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Comment' })));
    fireEvent.click(await button('Look at its attempts'));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Worker history' }).getAttribute('aria-selected')).toBe('true'));
    expect(calls).toEqual([]);
  });

  it('says that a command was copied only when it was', async () => {
    const writeText = vi.fn().mockRejectedValueOnce(new Error('denied')).mockResolvedValue(undefined);
    vi.stubGlobal('navigator', Object.assign(Object.create(window.navigator), { clipboard: { writeText } }));
    open();
    fireEvent.click(await button("Check this hub's setup"));
    expect(await screen.findByText('Could not copy. The command is: nerva doctor')).toBeTruthy();
    fireEvent.click(await button("Check this hub's setup"));
    expect(await screen.findByText('Command copied')).toBeTruthy();
  });

  it('has the same buttons in the list of the whole board', async () => {
    render(<KanbanView />);
    fireEvent.click(await button(/Stats & diagnostics · ⚠ 1/));
    const list = screen.getByRole('region', { name: 'Stats and diagnostics' });
    answer = () => { shown = []; return json({ ok: true, said: 'The card goes on.', status: 'ready' }); };
    fireEvent.click(within(list).getByRole('button', { name: 'Let it try again' }));
    expect(await screen.findByText('The card goes on.')).toBeTruthy();
    expect(calls).toEqual([{ url: PRESS, body: { diagnostic: 'repeated_failures', action: 'unblock', state: 'blocked.0.4' } }]);
    expect(await within(list).findByText('No active diagnostics')).toBeTruthy();

    shown = [trouble('blocked.0.9')];
    fireEvent.change(within(list).getByLabelText('Diagnostic severity'), { target: { value: 'error' } });
    fireEvent.click(await within(list).findByRole('button', { name: 'Answer with a comment' }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Comment' })));
  });
});
