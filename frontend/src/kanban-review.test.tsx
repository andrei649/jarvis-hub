/** H167, H468 — the owner reviews a card on the board: sends it back with what has to change, accepts it,
    hands one in, or takes it from the worker that is on it. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { KanbanView } from './panels/kanban/KanbanView';
import { TaskDrawer } from './panels/kanban/drawer';

type Sent = { method: string; url: string; body: Record<string, unknown> };
let sent: Sent[];
let detail: Record<string, unknown>;
let answers: Record<string, unknown>;
let refusal: string | null;

const handedIn = (id: number, run: number, summary: string) => ({ id, kind: 'review_requested', run_id: run, created_at: id,
  payload: { summary, implementer: 'jarvis', reviewer: 'ultron' } });
const card = (task: Record<string, unknown>, more: Record<string, unknown> = {}) => ({
  task: { id: 't_1', title: 'Monthly report', assignee: 'ultron', ...task }, comments: [], events: [], attachments: [],
  links: { parents: [], children: [] }, runs: [], ...more });

beforeEach(() => {
  localStorage.clear();
  sent = []; answers = {}; refusal = null;
  detail = card({ status: 'review' }, {
    events: [handedIn(4, 1, 'First draft'), handedIn(9, 3, 'Second draft')],
    runs: [{ id: 1, status: 'review', summary: 'First draft' }, { id: 3, status: 'review', summary: 'Second draft, all of it' }] });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method || 'GET';
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) : {};
    const answer = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
    if (method !== 'GET' && !url.endsWith('/ticket')) sent.push({ method, url, body });
    if (method === 'POST' && url === '/api/kanban/tasks/t_1/review?board=default') {
      if (refusal) return answer({ detail: refusal }, 409);
      return answer({ ok: true, task: { id: 't_1', title: 'Monthly report', status: 'ready', assignee: 'jarvis' }, ...answers });
    }
    if (method === 'GET' && url.startsWith('/api/kanban/tasks/t_1')) return answer(detail);
    return url in answers ? answer(answers[url]) : answer({ detail: 'not part of this test' }, 503);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const drawer = async () => {
  render(<TaskDrawer slug="default" id="t_1" columns={['ready', 'review', 'done']} onOpen={vi.fn()} onClose={vi.fn()} onChanged={vi.fn()}
    profiles={[{ name: 'jarvis', is_default: false, description: '', description_auto: false }, { name: 'ultron', is_default: false, description: '', description_auto: false }]} />);
  const page = within(await screen.findByRole('dialog', { name: 'Task details' }));
  await page.findByRole('heading', { name: 'Review' });
  return page;
};
const button = (page: ReturnType<typeof within>, name: string) => page.getByRole('button', { name }) as HTMLButtonElement;

it('sends a card back only with what has to change, about the hand-in that is on the page', async () => {
  const page = await drawer();
  expect(page.getByText('Handed in by jarvis · reviewer: ultron')).toBeTruthy();
  expect(within(page.getByRole('heading', { name: 'Review' }).parentElement!).getByText('Second draft, all of it')).toBeTruthy();
  expect(button(page, 'Request changes').disabled).toBe(true);
  fireEvent.change(page.getByLabelText('What has to change'), { target: { value: '  Add the totals ' } });
  expect(button(page, 'Accept as done').disabled, 'what was written is not lost by accepting').toBe(true);
  refusal = 'The card was handed in again since you opened it. Refresh it and read the new result first.';
  fireEvent.click(button(page, 'Request changes'));
  expect(await page.findByText(/handed in again since you opened it/)).toBeTruthy();
  expect((page.getByLabelText('What has to change') as HTMLTextAreaElement).value).toBe('  Add the totals ');
  refusal = null;
  fireEvent.click(button(page, 'Request changes'));
  expect(await page.findByText('Sent back to jarvis. It starts again only after you approve it.')).toBeTruthy();
  expect(sent.map(call => call.body)).toEqual(Array(2).fill({ action: 'request_changes', reason: 'Add the totals', reviewed_event: 9 }));
});

it('accepts a result, and says that its folder stays', async () => {
  answers = { workspace_kept: '/work/report' };
  const page = await drawer();
  expect(page.getByText(/when nobody is named, the agent the card is assigned to/)).toBeTruthy();
  fireEvent.click(button(page, 'Accept as done'));
  expect(await page.findByText('Accepted. The card is done. Its folder is left as it is: /work/report')).toBeTruthy();
  expect(sent[0].body).toEqual({ action: 'accept', reviewed_event: 9 });
});

it('leaves a goal card to its judge, and still lets the owner send it back', async () => {
  detail = card({ status: 'review', goal_mode: true });
  const page = await drawer();
  expect(page.queryByRole('button', { name: 'Accept as done' })).toBeNull();
  expect(button(page, 'Hand in to the judge')).toBeTruthy();
  fireEvent.click(button(page, 'Reopen without a comment'));
  await waitFor(() => expect(sent[0]?.body).toEqual({ action: 'reopen' }));
});

it('hands a ready card in to a named reviewer', async () => {
  detail = card({ status: 'ready' });
  const page = await drawer();
  expect(page.getByRole('option', { name: 'Nobody named' }), 'the agent of the card is proposed then').toBeTruthy();
  fireEvent.change(page.getByLabelText('What was done, for the reviewer'), { target: { value: 'Built it' } });
  fireEvent.change(page.getByLabelText('Reviewer'), { target: { value: 'ultron' } });
  fireEvent.click(button(page, 'Send to review'));
  await waitFor(() => expect(sent[0]?.body).toEqual({ action: 'request_review', summary: 'Built it', reviewer: 'ultron' }));
});

it('says who gets a card that comes back when nobody is chosen', async () => {
  detail = card({ status: 'ready', assignee: 'jarvis' }, { events: [handedIn(4, 1, 'First draft'), { id: 5, kind: 'review_reopened', payload: null, created_at: 5 }] });
  const page = await drawer();
  const choice = page.getByLabelText('Reviewer') as HTMLSelectElement;
  expect(choice.selectedOptions[0].textContent).toBe('ultron');
  expect([...choice.options].map(option => option.textContent)).toEqual(['ultron', 'jarvis']);
  fireEvent.click(button(page, 'Send to review'));
  await waitFor(() => expect(sent[0]?.body).toEqual({ action: 'request_review' }));
});

it('takes a card from its worker only with a reason, and from the run that is on the page', async () => {
  detail = card({ status: 'running', current_run_id: 7 }, { events: [{ id: 1, kind: 'claimed', run_id: 7, payload: {}, created_at: 1 }],
    runs: [{ id: 7, status: 'running', ended_at: null }] });
  answers = { ended_run_id: 7 };
  const page = await drawer();
  expect(button(page, 'Stop the worker and review').disabled).toBe(true);
  fireEvent.change(page.getByLabelText('Why you take it from the worker'), { target: { value: 'I need it now' } });
  fireEvent.click(button(page, 'Stop the worker and review'));
  expect(await page.findByText(/Run #7 was ended and the card is in review/)).toBeTruthy();
  expect(sent[0].body).toEqual({ action: 'request_review', force: true, expected_run_id: 7, reason: 'I need it now' });
});

it('offers no verdict while a reviewer is at work, and shows who forced a review and why', async () => {
  detail = card({ status: 'running', current_run_id: 8 }, { runs: [{ id: 8, status: 'running', ended_at: null }], events: [
    { id: 1, kind: 'review_forced', run_id: 7, payload: { by: 'owner', worker: 'jarvis', run_id: 7, reason: 'I need it now' }, created_at: 1 },
    { id: 2, kind: 'claimed', run_id: 8, payload: { source_status: 'review' }, created_at: 2 }] });
  const page = await drawer();
  expect(page.getByText(/A reviewer is at work on this card/)).toBeTruthy();
  expect(page.queryByRole('button', { name: 'Stop the worker and review' })).toBeNull();
  fireEvent.click(page.getByRole('tab', { name: 'Activity' }));
  expect(page.getByText(/Taken from jarvis \(run #7\) for review by owner · I need it now/)).toBeTruthy();
});

const boardAnswers = (orchestration: Record<string, unknown>, dispatchEnabled: boolean) => ({
  '/api/kanban/boards': { current: 'default', boards: [{ slug: 'default', name: 'Default' }] },
  '/api/kanban/board?board=default': { columns: [{ name: 'triage', tasks: [] }, { name: 'ready', tasks: [{ id: 't_9', title: 'Nobody has it', status: 'ready' }] }],
    assignees: [], tenants: [], latest_event_id: 1, now: 1 },
  '/api/kanban/profiles': { profiles: [{ name: 'jarvis', is_default: false, description: '' }], editable: false },
  '/api/kanban/orchestration': orchestration, '/api/kanban/config': { dispatch_enabled: dispatchEnabled },
});

it('chooses the default assignee on the board, and uses it for a new card only', async () => {
  answers = boardAnswers({ default_assignee: null, orchestrator_profile: null, auto_decompose: false, resolved_default_assignee: null, resolved_orchestrator_profile: null }, true);
  render(<KanbanView />);
  await screen.findByText('Nobody has it');
  fireEvent.click(screen.getByRole('button', { name: 'Orchestration' }));
  const chosen = screen.getByLabelText('Default assignee') as HTMLSelectElement;
  await waitFor(() => expect(chosen.disabled).toBe(false));
  answers['/api/kanban/orchestration'] = { default_assignee: 'jarvis', resolved_default_assignee: 'jarvis', orchestrator_profile: null, resolved_orchestrator_profile: null, auto_decompose: false };
  fireEvent.change(chosen, { target: { value: 'jarvis' } });
  await waitFor(() => expect(sent[0]).toEqual({ method: 'PUT', url: '/api/kanban/orchestration', body: { default_assignee: 'jarvis' } }));
  expect(await screen.findByText('Default assignee: jarvis')).toBeTruthy();
  expect(screen.getByText("won't run"), 'a card that is there already is still nobody’s').toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'New task' }));
  expect(within(screen.getByRole('dialog', { name: 'New task' })).getByRole('option', { name: 'Default: jarvis' })).toBeTruthy();
});

it('says which switches of Settings are off', async () => {
  answers = boardAnswers({}, false);
  render(<KanbanView />);
  expect(await screen.findByText(/llm\.kanban_dispatch/)).toBeTruthy();
  cleanup();
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Kanban is disabled (llm.kanban)' }), { status: 503, headers: { 'Content-Type': 'application/json' } })));
  render(<KanbanView />);
  expect(await screen.findByText(/The board is switched off/)).toBeTruthy();
});
