/** H037, H075 — a card is parked until a date from its page, on the owner's clock, and a board is
    paused and let go on from its menu. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { resetClock, setOwnerZone } from '../clock';
import { BoardSwitcher } from '../panels/kanban/board-switcher';
import { KanbanView } from '../panels/kanban/KanbanView';

class QuietSocket { onmessage = null; onclose = null; close() {} }
const WAKES = Date.UTC(2027, 5, 1, 6, 0) / 1000;                 // 09:00 in Bucharest

let card: Record<string, unknown>;
let paused: boolean;
let sent: Array<{ method: string; url: string; body: Record<string, unknown> }>;

beforeEach(() => {
  localStorage.clear();
  setOwnerZone('Europe/Bucharest');
  card = { id: 't_1', title: 'Cut the boards', status: 'ready', assignee: 'jarvis', wake_at: null };
  paused = false; sent = [];
  vi.stubGlobal('WebSocket', QuietSocket);
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method || 'GET';
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) : {};
    const answer = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
    if (method === 'PATCH') sent.push({ method, url, body });
    if (method === 'PATCH' && url.startsWith('/api/kanban/tasks/t_1')) {
      card = { ...card, status: body.status, wake_at: body.wake_at ? WAKES : null };
      return answer({ task: card });
    }
    if (method === 'PATCH' && url === '/api/kanban/boards/default') { paused = body.dispatch_paused; return answer({ board: { slug: 'default', dispatch_paused: paused } }); }
    if (url.startsWith('/api/kanban/dispatch')) return answer({ ok: false, status: 'refused', reason: 'board_paused', queued: [] });
    if (url === '/api/kanban/boards') return answer({ boards: [{ slug: 'default', name: 'Default', dispatch_paused: paused }], current: 'default' });
    if (url.startsWith('/api/kanban/board?')) return answer({
      columns: ['ready', 'scheduled'].map(name => ({ name, tasks: card.status === name ? [card] : [] })), latest_event_id: 1, dispatch_paused: paused });
    if (url.startsWith('/api/kanban/tasks/t_1')) return answer({ task: card, comments: [], links: { parents: [], children: [] }, runs: [],
      events: [{ id: 1, kind: 'deadline_woken', payload: { status: 'todo' }, created_at: 1 },
        { id: 2, kind: 'start_held', payload: { reason: 'unassigned', detail: 'Nobody has this card.' }, created_at: 2 }] });
    return answer({ detail: 'not here' }, 503);
  }));
});
afterEach(() => { cleanup(); resetClock(); vi.unstubAllGlobals(); });

it('parks a card until a date the owner picks, shows it and lets the card go on', async () => {
  render(<KanbanView />);
  fireEvent.click(await screen.findByText('Cut the boards'));
  const drawer = await screen.findByRole('dialog', { name: 'Task details' });
  const date = await within(drawer).findByLabelText('Goes on by itself');
  fireEvent.click(within(drawer).getByRole('tab', { name: 'Activity' }));
  expect(within(drawer).getByText(/Its date came → todo/)).toBeTruthy();
  expect(within(drawer).getByText('Its date came, but it is not started. Nobody has this card.')).toBeTruthy();   // H581
  fireEvent.change(date, { target: { value: '2027-06-01T09:00' } });
  fireEvent.click(within(drawer).getByRole('button', { name: 'Park until then' }));
  await waitFor(() => expect(within(drawer).getByText(/Waits until .*09:00|Waits until .*9:00/)).toBeTruthy());
  expect(sent[0]).toEqual({ method: 'PATCH', url: '/api/kanban/tasks/t_1?board=default', body: { status: 'scheduled', wake_at: '2027-06-01T09:00' } });
  expect(within(screen.getByTestId('lane-scheduled')).getByText(/Waits until/)).toBeTruthy();
  expect(within(drawer).getByRole('button', { name: 'Change the date' })).toBeTruthy();
  fireEvent.click(within(drawer).getByRole('button', { name: 'Let it go on now' }));
  await waitFor(() => expect(sent[sent.length - 1]?.body).toEqual({ status: 'ready' }));
});

it('pauses a board from its menu, says so on the page, and resumes it', async () => {
  render(<KanbanView />);
  await screen.findByText('Cut the boards');
  const menu = () => fireEvent.click(screen.getByRole('button', { name: 'More board actions' }));
  menu();
  fireEvent.click(screen.getByRole('button', { name: 'Pause dispatch' }));
  expect((await screen.findByRole('note')).textContent).toContain('not even a card you approved');
  expect(sent[sent.length - 1]).toEqual({ method: 'PATCH', url: '/api/kanban/boards/default', body: { dispatch_paused: true } });
  menu();
  fireEvent.click(screen.getByRole('button', { name: 'Resume dispatch' }));
  await waitFor(() => expect(screen.queryByRole('note')).toBeNull());
  expect(sent[sent.length - 1]?.body).toEqual({ dispatch_paused: false });
});

it('offers what the board list says about a paused board until the board itself has loaded', () => {
  const boards = [{ slug: 'alpha', total: 3, dispatch_paused: true }, { slug: 'broken', total: null, dispatch_paused: null }];
  const switcher = (current: string, paused?: boolean) =>
    <BoardSwitcher boards={boards} current={current} projects={[]} paused={paused} onSwitch={vi.fn()} onRefresh={async () => {}} onError={vi.fn()} />;
  const { rerender } = render(switcher('alpha'));
  expect([...(screen.getByLabelText('Board') as HTMLSelectElement).options].map(o => o.textContent)).toEqual(['alpha · 3', 'broken · cannot be read']);
  fireEvent.click(screen.getByRole('button', { name: 'More board actions' }));
  expect(screen.getByRole('button', { name: 'Resume dispatch' })).toBeTruthy();
  rerender(switcher('alpha', false));                              // the board is read more often than the list
  expect(screen.getByRole('button', { name: 'Pause dispatch' })).toBeTruthy();
  rerender(switcher('broken'));
  expect(screen.getByRole('button', { name: 'Pause dispatch' })).toBeTruthy();
});
