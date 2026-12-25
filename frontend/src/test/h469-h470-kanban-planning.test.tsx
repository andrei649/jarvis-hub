/** H469, H470 — on the board: plan a card and see what became of it, let the hub plan by itself, make a
    swarm and follow it. The answers are the ones of the routes; nothing here decides them. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { KanbanView } from '../panels/kanban/KanbanView';
import { TaskDrawer } from '../panels/kanban/drawer';

type Sent = { method: string; url: string; body: Record<string, unknown> };
let sent: Sent[];
let answers: Record<string, unknown>;
let refusal: string | null;

const settings = { default_assignee: null, orchestrator_profile: null, auto_decompose: false, auto_promote_children: true,
  resolved_default_assignee: null, resolved_orchestrator_profile: null, planning: { used: 3, daily: 40, per_pass: 2 } };
const profile = (name: string, description: string) => ({ name, is_default: false, description, description_auto: false });
const card = (task: Record<string, unknown>) => ({ task: { id: 't_1', title: 'Garage sale', ...task }, comments: [], events: [],
  attachments: [], links: { parents: [], children: [] }, runs: [] });
const swarm = { root: 't_1', goal: 'Compare', state: 'blocked', waits_for_you: ['t_3'], answer: null,
  cards: [{ id: 't_2', step: 'worker', title: 'Read A', status: 'done', assignee: 'vision' },
    { id: 't_3', step: 'verifier', title: 'Verify: Compare', status: 'blocked', assignee: 'athena' },
    { id: 't_4', step: 'synthesizer', title: 'Answer: Compare', status: 'todo', assignee: 'jarvis' }],
  blackboard: { 'price A': { value: 89, by: 'vision' }, note: { value: 'cheap', by: 'veronica' } } };

beforeEach(() => {
  localStorage.clear(); sent = []; refusal = null;
  answers = {
    'GET /api/kanban/boards': { current: 'default', boards: [{ slug: 'default', name: 'Default' }] },
    'GET /api/kanban/board?board=default': { columns: [{ name: 'triage', tasks: [{ id: 't_9', title: 'An idea', status: 'triage' }] }], assignees: [], tenants: [], latest_event_id: 1, now: 1 },
    'GET /api/kanban/profiles': { profiles: [profile('vision', 'Deep Research'), profile('athena', 'Strategist'), profile('jarvis', '')], editable: false },
    'GET /api/kanban/orchestration': settings, 'GET /api/kanban/config': { dispatch_enabled: true },
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method || 'GET';
    const answer = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
    if (method !== 'GET' && !url.endsWith('/ticket')) {
      sent.push({ method, url, body: typeof init?.body === 'string' && init.body ? JSON.parse(init.body) : {} });
      if (refusal) return answer({ detail: refusal }, 400);
    }
    return `${method} ${url}` in answers ? answer(answers[`${method} ${url}`]) : answer({ detail: 'not part of this test' }, 503);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const drawer = async () => {
  const onOpen = vi.fn();
  render(<TaskDrawer slug="default" id="t_1" columns={['ready']} profiles={[]} onOpen={onOpen} onClose={vi.fn()} onChanged={vi.fn()} />);
  const page = within(await screen.findByRole('dialog', { name: 'Task details' }));
  await page.findByRole('button', { name: 'Decompose' });
  return { page, onOpen };
};

it('says what became of a card that was decomposed, and why nothing did', async () => {
  answers['GET /api/kanban/tasks/t_1?board=default'] = card({ status: 'triage' });
  const { page } = await drawer();
  const press = () => fireEvent.click(page.getByRole('button', { name: 'Decompose' }));
  answers['POST /api/kanban/tasks/t_1/decompose?board=default'] = { ok: true, children: ['t_2', 't_3'], held: true };
  press();
  expect(await page.findByText('Split into 2 cards; this one waits for them. Read them, then unblock them to let them start.')).toBeTruthy();
  answers['POST /api/kanban/tasks/t_1/decompose?board=default'] = { ok: true, children: [], held: false };
  press();
  expect(await page.findByText('One piece of work, so it was written out and not split.')).toBeTruthy();
  refusal = "Nothing was changed: today's 40 planning requests are used up.";
  press();
  expect((await page.findByRole('alert')).textContent).toContain('40 planning requests are used up');
});

it('lets the owner turn on planning by the hub, read new cards first, and see what is left of the day', async () => {
  render(<KanbanView />);
  await screen.findByText('An idea');
  answers['GET /api/kanban/orchestration'] = { ...settings, planning: { used: 7, daily: 40, per_pass: 2 } };
  fireEvent.click(screen.getByRole('button', { name: 'Orchestration' }));
  const panel = within(screen.getByRole('region', { name: 'Orchestration settings' }));
  expect(await panel.findByText('Planning requests to the local model today: 7 of 40.'), 'as it is now').toBeTruthy();
  expect(panel.getByText(/plans up to 2 of the oldest Triage cards/)).toBeTruthy();
  const auto = panel.getByLabelText('Auto decompose') as HTMLInputElement;
  expect(auto.checked).toBe(false);
  answers['PUT /api/kanban/orchestration'] = { ...settings, auto_decompose: true };
  fireEvent.click(auto);
  await waitFor(() => expect(auto.checked).toBe(true));
  const first = panel.getByLabelText('Let me read new cards first') as HTMLInputElement;
  answers['PUT /api/kanban/orchestration'] = { ...settings, auto_decompose: true, auto_promote_children: false };
  fireEvent.click(first);
  await waitFor(() => expect(first.checked).toBe(true));
  expect(sent.map(one => one.body)).toEqual([{ auto_decompose: true }, { auto_promote_children: false }]);
});

it('makes a swarm, keeps what was typed when it is refused, and opens its first card', async () => {
  render(<KanbanView />);
  await screen.findByText('An idea');
  fireEvent.click(screen.getByRole('button', { name: 'New swarm' }));
  const form = within(screen.getByRole('dialog', { name: 'New swarm' }));
  const put = (name: string, value: string) => fireEvent.change(form.getByLabelText(name), { target: { value } });
  await waitFor(() => expect(within(form.getByLabelText('Agent of worker 1')).getByRole('option', { name: 'vision · Deep Research' })).toBeTruthy());
  put('Goal', 'Compare');
  put('Agent of worker 1', 'vision'); put('Task of worker 1', 'Read A');
  fireEvent.click(form.getByRole('button', { name: 'Remove worker 2' }));
  expect(form.queryByRole('button', { name: /Remove worker/ }), 'one worker stays').toBeNull();
  expect(within(form.getByLabelText(/^Verifier/)).queryByRole('option', { name: /vision/ }), 'nobody checks their own work').toBeNull();
  put('Verifier (not one of the workers)', 'athena'); put('Synthesizer', 'jarvis');
  refusal = 'the board is locked';
  const create = () => fireEvent.submit(form.getByRole('button', { name: 'Create swarm' }).closest('form')!);
  create();
  expect((await form.findByRole('alert')).textContent).toContain('the board is locked');
  refusal = null;
  answers['POST /api/kanban/swarm?board=default'] = { ok: true, swarm: { ...swarm, created: true } };
  answers['GET /api/kanban/tasks/t_1?board=default'] = card({ status: 'done', workflow_template_id: 'swarm:t_1' });
  create();
  expect(await screen.findByRole('dialog', { name: 'Task details' })).toBeTruthy();
  expect(screen.queryByRole('dialog', { name: 'New swarm' })).toBeNull();
  const [refused, made] = sent;
  expect(made.body).toEqual({ goal: 'Compare', workers: [{ profile: 'vision', title: 'Read A' }], verifier: 'athena',
    synthesizer: 'jarvis', idempotency_key: expect.stringMatching(/^hud-/) });
  expect(refused.body.idempotency_key, 'the same plan sent again is the same swarm').toBe(made.body.idempotency_key);
});

it('shows on each card of a swarm where the whole swarm stands', async () => {
  answers['GET /api/kanban/tasks/t_1?board=default'] = card({ status: 'done', workflow_template_id: 'swarm:t_1' });
  answers['GET /api/kanban/swarm/t_1?board=default'] = { swarm };
  const { page, onOpen } = await drawer();
  const section = within(await page.findByRole('region', { name: 'Swarm' }));
  expect(await section.findByRole('heading', { name: 'Swarm · Waits for you' })).toBeTruthy();
  expect(section.getByText(/Verifier · athena · Blocked/)).toBeTruthy();
  expect(section.getByText(/vision: 89/)).toBeTruthy();
  expect(section.getByText(/veronica: cheap/)).toBeTruthy();
  fireEvent.click(section.getByRole('button', { name: 'Verify: Compare' }));
  expect(onOpen).toHaveBeenCalledWith('t_3');
});
