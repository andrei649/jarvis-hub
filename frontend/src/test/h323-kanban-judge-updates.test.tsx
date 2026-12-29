/** H323 — a goal card is made on the page, handed in to its judge or accepted by hand, and its updates
    say where they go and how the last one ended. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { NewTaskDialog } from '../panels/kanban/board';
import { TaskDrawer } from '../panels/kanban/drawer';

let card: Record<string, unknown>;
let homes: Record<string, unknown>;
let sent: Array<{ method: string; url: string; body: Record<string, unknown> }>;

beforeEach(() => {
  localStorage.clear();
  card = { id: 't_1', title: 'Monthly report', status: 'ready', assignee: 'jarvis', goal_mode: true, goal_verdict: null };
  homes = { channels: [{ platform: 'telegram', configured: true, subscribed: false }], subscribed: [], updates: [] };
  sent = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method || 'GET';
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) : {};
    const answer = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
    if (method !== 'GET') sent.push({ method, url, body });
    if (method === 'POST' && url.startsWith('/api/kanban/tasks?')) return answer({ task: { ...card, status: 'ready' } });
    if (method === 'PATCH') {
      if (body.accept_unjudged) { card = { ...card, status: 'done' }; return answer({ task: card }); }
      card = { ...card, goal_verdict: { passed: false, judged: true, reason: 'The totals are missing.', at: 1 } };
      return answer({ detail: 'The judge does not agree that the card is finished' }, 409);
    }
    if (method === 'POST' && url.includes('/home-subscribe/telegram')) {
      homes = { ...homes, subscribed: ['telegram'], updates: [{ to: 'home', state: 'unknown' }] };
      return answer({ ok: true });
    }
    if (url.startsWith('/api/kanban/home-channels')) return answer(homes);
    if (url.startsWith('/api/kanban/tasks/t_1')) return answer({ task: card, comments: [], links: { parents: [], children: [] }, runs: [],
      events: [{ id: 1, kind: 'goal_judged', payload: { passed: false, judged: false, reason: 'no model' }, created_at: 1 }] });
    return answer({ detail: 'not here' }, 503);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const drawer = async () => {
  render(<TaskDrawer slug="default" id="t_1" columns={['ready', 'done']} profiles={[]} onOpen={vi.fn()} onClose={vi.fn()} onChanged={vi.fn()} />);
  return within(await screen.findByRole('dialog', { name: 'Task details' }));
};

it('makes a goal card with its limit', async () => {
  render(<NewTaskDialog target="ready" slug="default" profiles={[]} orchestration={null} parents={[]} onClose={vi.fn()} onCreated={vi.fn()} />);
  fireEvent.change(screen.getByRole('textbox', { name: /Title/ }), { target: { value: 'Monthly report' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /Goal mode/ }));
  fireEvent.change(screen.getByRole('spinbutton', { name: /Turns and refused/ }), { target: { value: '5' } });
  fireEvent.click(screen.getByRole('button', { name: /Create/ }));
  await waitFor(() => expect(sent[0]?.body).toMatchObject({ title: 'Monthly report', goal_mode: true, goal_max_turns: 5 }));
});

it('shows why the judge refused, and lets the owner accept the card without it', async () => {
  const page = await drawer();
  expect(await page.findByText('Nothing was handed in yet')).toBeTruthy();
  fireEvent.click(page.getByRole('tab', { name: 'Activity' }));
  expect(page.getByText(/Nobody could judge it · no model/)).toBeTruthy();
  const judge = page.getByRole('button', { name: 'Hand in to the judge' }) as HTMLButtonElement;
  expect(judge.disabled).toBe(true);
  fireEvent.change(page.getByLabelText('What was done'), { target: { value: 'All of it' } });
  fireEvent.click(judge);
  expect(await page.findByText('The totals are missing.')).toBeTruthy();
  expect(page.getByRole('alert').textContent).toContain('does not agree');
  expect(sent[0].body).toEqual({ status: 'done', summary: 'All of it' });
  fireEvent.click(page.getByRole('button', { name: 'Accept without the judge' }));
  await waitFor(() => expect(page.queryByRole('button', { name: 'Accept without the judge' })).toBeNull());
  expect(sent[1].body).toEqual({ status: 'done', summary: 'All of it', accept_unjudged: true });
});

it('lets the owner accept a card that the judge left in triage, and offers no judge there', async () => {
  card = { ...card, status: 'triage', goal_verdict: { passed: false, judged: false, reason: 'no model', at: 1 } };
  const page = await drawer();
  fireEvent.click(await page.findByRole('button', { name: 'Accept without the judge' }));
  await waitFor(() => expect(sent[0]?.body).toEqual({ status: 'done', accept_unjudged: true }));
  expect(page.queryByRole('button', { name: 'Hand in to the judge' })).toBeNull();
});

it('subscribes the chat and says when an update may not have arrived, or cannot be sent', async () => {
  const page = await drawer();
  fireEvent.click(await page.findByRole('button', { name: 'Subscribe channel' }));
  expect(await page.findByText('Subscribed: telegram')).toBeTruthy();
  expect(page.getByText('The last update may not have arrived; it is not sent again')).toBeTruthy();
  cleanup();
  homes = { channels: [{ platform: 'telegram', configured: false, reason: 'no owner chat is configured (autonomy.owner_chat_id)' }], subscribed: [], updates: [] };
  expect(await (await drawer()).findByText(/Updates cannot be sent now: no owner chat is configured/)).toBeTruthy();
});

it('names a conversation that is woken by the card, and why it has not been told yet (H472)', async () => {
  homes = { channels: [{ platform: 'telegram', configured: true }], subscribed: ['chat s_desk (wakes it)'],
    updates: [{ to: 'session:s_desk', mode: 'notify+wake', state: 'held', reason: 'plan mode is on' }] };
  const page = await drawer();
  expect(await page.findByText('Subscribed: chat s_desk (wakes it)')).toBeTruthy();
  expect(page.getByText('A chat that asked about this card is not told yet: plan mode is on')).toBeTruthy();
});
