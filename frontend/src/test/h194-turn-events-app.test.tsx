/* H194 — the transcript shows what a reply did, in order, while it is written and when the chat is
   opened again; an approval is decided in its place there; and a message can be edited or answered
   again, in a copy, so the first version stays. The whole page against a small hub. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { mergeTurnEvent, savedTurnEvents, type TurnEvent } from '../home/talk/turn-events';
import { TurnEvents } from '../home/talk/TurnEvents';
import { composerSend, openComposerMenu } from '../home/talk/test-support';
import { DOCKET_FEED_PATH } from '../docket/types';
import { refreshPolled, resetPolling } from '../signals/poll';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const ONE = '1'.repeat(16), TWO = '2'.repeat(16), THREE = '3'.repeat(16);
const TASK = { id: 41, agent: 'jarvis', kind: 'toolrpc.file_write', title: 'Write the note', payload: {}, risk_tier: 2, status: 'blocked',
  created_at: '2026-12-27T10:00:00+00:00', reversible: true, tier_name: 'REVERSIBLE', reversibility: 'reversible' };
const steps = (status = 'blocked') => [
  { seq: 1, kind: 'thought', text: 'I should look at the note <b>first</b>.' },
  { seq: 2, kind: 'tool', tool: 'file_read', state: 'done' },
  { seq: 3, kind: 'thought', text: 'It is old.' },
  { seq: 4, kind: 'tool', tool: 'file_write', state: 'waiting' },
  { seq: 5, kind: 'approval', task_id: 41, action: 'toolrpc.file_write', title: 'Write the note', reversible: true, status },
];

/** A hub with one saved chat; what a test changes in it, and what the page asked of it. */
const hub = { waiting: true, feed: null as any, sent: [] as { path: string; body: any }[], frames: [] as object[], revise: null as any };
const asked = (path: string) => hub.sent.filter(call => call.path === path).map(call => call.body);
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(() => {
  resetPolling();
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1');
  localStorage.setItem('hud.admin_token', 'owner');
  sessionStorage.setItem('nerva.chat.session_id', 'first');
  history.replaceState(null, '', '/v2/chat');
  Object.assign(hub, { waiting: true, feed: null, sent: [], frames: [], revise: null });
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const path = String(input).split('?')[0];
    if (init?.method === 'POST') hub.sent.push({ path, body: init.body ? JSON.parse(String(init.body)) : null });
    if (path === '/chat/stream') {
      return new Response(hub.frames.map(frame => `data: ${JSON.stringify(frame)}\n\n`).join(''), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path === '/autonomy/tasks') return json(hub.feed ?? { tasks: hub.waiting ? [TASK] : [], total: 1 });
    if (path === '/autonomy/tasks/41/decision') { hub.waiting = false; return json({ ok: true, status: 'rejected' }); }
    if (path === `/sessions/first/turns/${TWO}/events`) return json({ events: steps('rejected') });
    if (path === `/sessions/first/turns/${THREE}/events`) return json({ events: [{ ...steps(hub.waiting ? 'blocked' : 'rejected')[4], seq: 1 }] });
    if (path === '/sessions/first/revise') return hub.revise ?? json({ session_id: 'copy', session_instance: 'copy-1', text: 'question two, better' }, 201);
    if (path === '/sessions/copy/view') return json({ session: 'copy', session_instance: 'copy-1', turns: saved().slice(0, 2) });
    if (path === '/memory' || path === '/sessions/first/view') return json({ session: 'first', session_instance: 'first-1', turns: saved() });
    return json({});
  }));
});
afterEach(() => { cleanup(); resetPolling(); vi.unstubAllGlobals(); });

const saved = () => [
  { role: 'user', content: 'question one', exchange: ONE }, { role: 'assistant', agent_id: 'jarvis', content: 'answer one', exchange: ONE },
  { role: 'user', content: 'question two', exchange: TWO },
  { role: 'assistant', agent_id: 'jarvis', content: 'answer two', exchange: TWO, events: steps(hub.waiting ? 'blocked' : 'rejected') },
];
const rows = (root: ParentNode = document) => Array.from(root.querySelectorAll<HTMLElement>('[data-turn-event]'));
const turnOf = (text: string) => screen.getByText(text).closest<HTMLElement>('[data-turn]')!;
const more = (turn: HTMLElement, name: string) => within(openComposerMenu('more', turn)).getByRole('button', { name });
async function send(text: string) {
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: text } });
  fireEvent.click(composerSend());
}

it('lists a saved reply\'s thoughts, tools and approvals in order, and decides the approval in its place', async () => {
  render(<App />);
  await screen.findByText('answer two');
  const turn = turnOf('answer two');
  expect(turn.querySelector('.n-tevents > summary')?.textContent).toBe('What this reply did, in order: 2 thoughts · 2 tool calls · 1 approval');
  expect(rows(turn).map(row => row.dataset.turnEvent)).toEqual(['thought', 'tool', 'thought', 'tool', 'approval']);
  expect(rows(turn)[1].textContent).toBe('file_readdone');
  expect(rows(turn)[3].textContent).toBe('file_writewaits for your decision');
  expect(rows(turn)[0].querySelector('b')).toBeNull();                       // text, never markup
  expect(rows(turn)[0].textContent).toContain('not part of the answer');

  // The docket's own entry, with its words and its hand, and no second copy of its page address.
  const card = await waitFor(() => { const found = turn.querySelector<HTMLElement>('[data-approval-card="41"]'); expect(found).toBeTruthy(); return found!; });
  expect(card.textContent).toContain('Write the note');
  expect(card.querySelector('[id^="docket-entry-"]')).toBeNull();
  fireEvent.click(within(card).getByRole('button', { name: 'Open: Write the note' }));
  // The signature asks for the same typed word here as on the docket.
  const sign = card.querySelector<HTMLButtonElement>('.n-signline__sign')!;
  expect(sign.disabled).toBe(true);
  fireEvent.click(sign);
  expect(asked('/autonomy/tasks/41/decision')).toEqual([]);
  fireEvent.click(await within(card).findByRole('button', { name: /^Reject/ }));
  await waitFor(() => expect(asked('/autonomy/tasks/41/decision')).toHaveLength(1));
  expect(asked('/autonomy/tasks/41/decision')[0].action).toBe('reject');
  await waitFor(() => expect(rows(turnOf('answer two'))[4].textContent).toContain('Rejected; it did not run'));
  expect(turnOf('answer two').querySelector('[data-approval-card]')).toBeNull();
});

it('draws the steps while the reply is written, each in its place and once', async () => {
  hub.waiting = false;
  let finish = () => {};
  const stream = new ReadableStream({ start(controller) {
    const say = (frame: object) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(frame)}\n\n`));
    say({ type: 'start', agent: 'jarvis' });
    say({ type: 'turn_event', event: { seq: 1, kind: 'thought', text: 'Look first.' } });
    say({ type: 'turn_event', event: { seq: 2, kind: 'tool', tool: 'file_read', state: 'running' } });
    say({ type: 'turn_event', event: { seq: 2, kind: 'tool', tool: 'file_read', state: 'done' } });
    finish = () => { say({ type: 'end', agent: 'jarvis', text: 'answer three', session_id: 'first', session_instance: 'first-1', exchange: THREE }); controller.close(); };
  } });
  const plain = globalThis.fetch as any;
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const answer = await plain(input, init);
    return String(input).split('?')[0] === '/chat/stream' ? new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } }) : answer;
  }));
  render(<App />);
  await screen.findByText('answer two');
  await send('question three');
  const live = await waitFor(() => { const found = document.querySelector<HTMLElement>('[data-turn-events="live"]'); expect(rows(found!)).toHaveLength(2); return found!; });
  await waitFor(() => expect(rows(live).map(row => row.textContent)).toEqual([expect.stringContaining('Look first.'), 'file_readdone']));
  expect(asked('/chat/stream')[0].turn_events).toBe(true);
  finish();
  await screen.findByText('answer three');
  expect(rows(turnOf('answer three'))).toHaveLength(0);                       // folded, nothing waits
  fireEvent.click(turnOf('answer three').querySelector('.n-tevents > summary')!);
  await waitFor(() => expect(rows(turnOf('answer three'))).toHaveLength(2));
  expect(more(turnOf('answer three'), 'Answer again')).toBeTruthy();          // the end named it
});

it('starts a request afresh when the one drawn in its place was decided elsewhere', async () => {
  const before = { ...TASK, id: 40, title: 'Write another note' };
  hub.feed = { tasks: [before, TASK], groups: [{ id: 'g', leader_id: 40, member_ids: [40, 41], count: 2, snapshot: 's'.repeat(32) }] };
  render(<App />);
  await screen.findByText('answer two');
  const card = () => turnOf('answer two').querySelector<HTMLElement>('[data-approval-card="41"]')!;
  await waitFor(() => expect(card()?.textContent).toContain('Write another note'));
  fireEvent.click(within(card()).getByRole('button', { name: 'Open: Write another note' }));
  const phrase = card().querySelector<HTMLElement>('[data-phrase]')!.dataset.phrase!;
  fireEvent.change(card().querySelector('.n-signline__input')!, { target: { value: phrase } });
  expect(card().querySelector<HTMLButtonElement>('.n-signline__sign')!.disabled).toBe(false);
  hub.feed = { tasks: [TASK] };                                              // 40 was decided on another screen
  await act(async () => { await refreshPolled(DOCKET_FEED_PATH, { admin: true }); });
  expect(card().textContent).toContain('Write the note');
  // What was typed for the other request signs nothing here.
  expect(card().querySelector('.n-signline__sign:not([disabled])')).toBeNull();
  expect(card().querySelector<HTMLInputElement>('.n-signline__input')?.value ?? '').toBe('');
});

it('draws a request that a reply asks for after the docket was last read, without waiting for its next reading', async () => {
  hub.waiting = false;
  let more = (_frame: object) => {};
  const stream = new ReadableStream({ start(controller) {
    more = frame => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(frame)}\n\n`));
    more({ type: 'start', agent: 'jarvis' });
  } });
  const plain = globalThis.fetch as any;
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const answer = await plain(input, init);
    return String(input).split('?')[0] === '/chat/stream' ? new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } }) : answer;
  }));
  render(<App />);
  await screen.findByText('answer two');
  await act(async () => { await refreshPolled(DOCKET_FEED_PATH, { admin: true }); });    // nothing waits yet
  await send('question three');
  await waitFor(() => expect(asked('/chat/stream')).toHaveLength(1));
  hub.waiting = true;
  await act(async () => { more({ type: 'turn_event', event: { seq: 1, kind: 'approval', task_id: 41 } }); });
  await waitFor(() => expect(document.querySelector('[data-turn-events="live"] [data-approval-card="41"]')).toBeTruthy());
  // It is decided there too, and then says so, also when it was read as waiting before.
  await act(async () => { more({ type: 'end', agent: 'jarvis', text: 'answer three', session_id: 'first', session_instance: 'first-1', exchange: THREE }); });
  const card = await waitFor(() => { const found = turnOf('answer three').querySelector<HTMLElement>('[data-approval-card="41"]'); expect(found).toBeTruthy(); return found!; });
  fireEvent.click(within(card).getByRole('button', { name: 'Open: Write the note' }));
  fireEvent.click(await within(card).findByRole('button', { name: /^Reject/ }));
  await waitFor(() => expect(rows(turnOf('answer three'))[0].textContent).toContain('Rejected; it did not run'));
});

it('says of a picture that was cancelled that it was cancelled, not that it was rejected or done', () => {
  const view = render(<TurnEvents events={savedTurnEvents(steps('cancelled'))} place={{ session: 'first', exchange: TWO }} lang="en" live={false} />);
  const list = view.container.querySelector('details')!;
  list.open = true;
  fireEvent(list, new Event('toggle'));
  expect(view.container.querySelector('[data-approval-state="cancelled"]')?.textContent).toBe('Cancelled by you; no picture was kept');
  expect(screen.queryByRole('button', { name: 'Check again' })).toBeNull();        // that is final
});

it('sends an edited message in a copy that ends before it, and says where the first version is', async () => {
  hub.frames = [{ type: 'end', agent: 'jarvis', text: 'a better answer', session_id: 'copy', session_instance: 'copy-1', exchange: THREE }];
  render(<App />);
  await screen.findByText('answer two');
  fireEvent.click(within(turnOf('question two')).getByRole('button', { name: 'Edit and send again' }));
  const panel = document.querySelector<HTMLElement>('[data-revise="edit"]')!;
  const field = within(panel).getByRole<HTMLTextAreaElement>('textbox', { name: 'New words for this message' });
  expect(field.value).toBe('question two');
  expect(panel.textContent).toContain('This conversation stays saved as it is');
  expect(panel.textContent).toContain('What they did stays done');            // its reply used tools
  fireEvent.change(field, { target: { value: '/new' } });
  expect(within(panel).getByRole<HTMLButtonElement>('button', { name: 'Send' }).disabled).toBe(true);
  fireEvent.change(field, { target: { value: 'question two, better' } });
  fireEvent.click(within(panel).getByRole('button', { name: 'Send' }));
  await screen.findByText('a better answer');
  expect(asked('/sessions/first/revise')).toEqual([{ exchange: TWO, expected_session_instance: 'first-1', text: 'question two, better' }]);
  expect(asked('/chat/stream')).toEqual([expect.objectContaining({ message: 'question two, better', session_id: 'copy', expected_session_instance: 'copy-1' })]);
  expect(screen.getByText('answer one')).toBeTruthy();
  expect(screen.queryByText('answer two')).toBeNull();
  expect(screen.getByText(/type \/open first to see it/)).toBeTruthy();
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('copy');
});

it('answers a message again without new words, and leaves everything as it was when the hub refuses', async () => {
  hub.revise = json({ error: 'attachment', detail: 'That message came with a file that is not kept with it.' }, 409);
  render(<App />);
  await screen.findByText('answer two');
  fireEvent.click(more(turnOf('answer one'), 'Answer again'));
  const panel = document.querySelector<HTMLElement>('[data-revise="again"]')!;
  expect(within(panel).queryByRole('textbox')).toBeNull();
  expect(panel.textContent).not.toContain('What they did stays done');
  fireEvent.click(within(panel).getByRole('button', { name: 'Answer again' }));
  expect((await within(panel).findByRole('alert')).textContent).toBe('That message came with a file that is not kept with it.');
  expect(asked('/sessions/first/revise')).toEqual([{ exchange: ONE, expected_session_instance: 'first-1' }]);
  expect(asked('/chat/stream')).toEqual([]);
  expect(screen.getByText('answer two')).toBeTruthy();
});

it('offers neither to a guest', async () => {
  localStorage.removeItem('hud.admin_token');
  localStorage.setItem('hud.user_token', 'guest');
  render(<App />);
  await screen.findByText('answer two');
  expect(within(turnOf('question two')).queryByRole('button', { name: 'Edit and send again' })).toBeNull();
  expect(within(openComposerMenu('more', turnOf('answer two'))).queryByRole('button', { name: 'Answer again' })).toBeNull();
});

it('takes a row in once by its number, wherever it arrives, and nothing that is not one', () => {
  let list: readonly TurnEvent[] = [];
  for (const row of [steps()[1], steps()[0], { ...steps()[1], state: 'failed', reason: 'tool_error' }, null, 'x', { seq: 0, kind: 'tool' },
    { seq: 9, kind: 'tool', tool: 'x', state: 'odd' }, { seq: 9, kind: 'approval', task_id: '41' }]) list = mergeTurnEvent(list, row);
  expect(list.map(row => [row.seq, row.kind, 'state' in row ? row.state : null])).toEqual([[1, 'thought', null], [2, 'tool', 'failed']]);
  expect(savedTurnEvents({})).toEqual([]);
});
