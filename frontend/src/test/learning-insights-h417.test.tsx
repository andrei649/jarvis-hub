// @ts-nocheck
/* H417 — the Usage page shows what the hub measured, and a skill is learned with the owner's own
   edits: a draft fills the form, the owner changes it, and what waits for review can be changed
   again before it is approved. */
import React from 'react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConsolePanel, PendingSkillsPanel } from '../gap';
import { TeachProcedureDialog } from '../teach-procedure-dialog';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
});
let routes, calls;
const reply = (status, body) => ({ ok: status < 300, status, headers: new Headers(), json: async () => body, clone() { return this; } });
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.admin_token', 'owner');
  routes = {}; calls = [];
  global.fetch = vi.fn(async (url, init) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, ''), method = init?.method || 'GET';
    const body = init?.body ? JSON.parse(init.body) : undefined;
    calls.push({ method, path, body, signal: init?.signal });
    const route = routes[`${method} ${path}`] || routes[`${method} ${path.split('?')[0]}`];
    return route ? route(body) : reply(200, {});
  });
});
afterEach(() => { vi.restoreAllMocks(); });
const sent = (path) => calls.filter((c) => c.method === 'POST' && c.path === path).map((c) => c.body);

const day = (name, tokens) => ({ provider_usage_calls: tokens ? 1 : 0, estimated_calls: 0, usage_source_unknown_calls: 0, legacy_usd: 0,
  tokens_recorded: !!tokens, tokens_by_place: { local: tokens, cloud: 0, unknown: 0 }, day: name, calls: tokens ? 1 : 0, input_tokens: tokens, output_tokens: 0, cost_usd: 0, unpriced_calls: 0, unmeasured_calls: 0, recorded: !!tokens, messages: 0 });
const FOUND = {
  days: 30, from: '2026-11-25', to: '2026-12-24', missing: [],
  usage: { calls: 12, input_tokens: 5000, output_tokens: 900, cost_usd: 0.25, unpriced_calls: 2, unmeasured_calls: 0,
    provider_usage_calls: 12, estimated_calls: 0, usage_source_unknown_calls: 0, legacy_usd: 0, recorded_days: 2, days_without_tokens: 0 },
  by_day: [day('2026-12-23', 1000), day('2026-12-24', 4900)],
  by_model: [{ route: 'local', model: 'qwen3.6:27b', locality: 'local', calls: 10, input_tokens: 4000, output_tokens: 800, cost_usd: 0, unpriced_calls: 0,
    provider_usage_calls: 10, estimated_calls: 0, usage_source_unknown_calls: 0 }],
  chats: { chats: 3, messages: 40, replies: 20, unread: 1, skipped: 0, complete: false },
  tools: { calls: 9, different: 2, replies_with_tools: 6, complete: false, top: [{ tool: 'file_read', calls: 7, chats: 2 }, { tool: 'terminal_run', calls: 2, chats: 1 }],
    one_after_another: [{ first: 'file_read', then: 'terminal_run', times: 2 }] },
  activity: { by_hour: Array.from({ length: 24 }, (_, h) => (h === 21 ? 15 : h === 9 ? 5 : 0)), by_weekday: [5, 15, 0, 0, 0, 0, 0], active_days: 4, timezone: 'Europe/Bucharest' },
  agents: [{ agent_id: 'pepper', runs: 100, ok_rate: 0.97, avg_latency_ms: 2400, complete: false }],
  skills: [{ skill: 'Water plants', uses: 3, views: 9, last_used_at: '2026-12-20T10:00:00+00:00' }],
  learned: { facts: 1, memory: 2, user: 1, skill: 1, total: 5, undated: 2 },
};

it('shows measured tokens, cost, tool patterns, activity and learning on the Usage page, for the chosen period', async () => {
  routes['GET /api/analytics/insights'] = () => reply(200, FOUND);
  render(<ConsolePanel panelId="usage" />);
  const models = await screen.findByRole('region', { name: 'Models and cost' });
  expect(models.textContent).toContain('5,000 in · 900 out');
  expect(models.textContent).toContain('$0.25');
  expect(models.textContent).toContain('2 calls ran on a model without a known price');
  expect(within(models).getByRole('img', { name: 'Tokens by day. Most: 2026-12-24, 4,900 tokens.' })).toBeTruthy();
  const tools = screen.getByRole('region', { name: 'Chats and tools' }).textContent;
  expect(tools).toContain('at least 3 chats with 40 messages');
  expect(tools).toContain('1 saved chats were not read');
  expect(tools).toContain('file_read7 calls in 2 chats');
  expect(tools).toContain('file_read, then terminal_run: 2 times');
  const activity = screen.getByRole('region', { name: 'Activity' });
  expect(within(activity).getByRole('img', { name: 'Messages by hour. Most: 21:00, 15 messages.' })).toBeTruthy();
  expect(activity.textContent).toContain('Times are Europe/Bucharest');
  expect(screen.getByRole('region', { name: 'Agents' }).textContent).toContain('at least 100 runs · 97% without an error · 2.4 s');
  expect(screen.getByRole('region', { name: 'Skills used' }).textContent).toContain('3 uses · 9 views');
  expect(screen.getByRole('region', { name: 'Learned' }).textContent).toContain('4 facts and 1 skill in this period. 2 more have no known time.');
  fireEvent.change(screen.getByLabelText('period'), { target: { value: '7' } });
  await waitFor(() => expect(calls.some((c) => c.path === '/api/analytics/insights?days=7')).toBe(true));
  expect(calls.filter((c) => c.path.startsWith('/api/analytics/insights')).every((c) => c.method === 'GET')).toBe(true);
});

it('names a store that was not read and shows no zero for it', async () => {
  routes['GET /api/analytics/insights'] = () => reply(200, { ...FOUND, usage: null, by_model: null, by_day: null, agents: null, missing: ['usage', 'agents'] });
  render(<ConsolePanel panelId="usage" />);
  expect((await screen.findByText(/^Not read: the cost ledger, the run history\./)).getAttribute('role')).toBe('alert');
  expect(screen.queryByRole('region', { name: 'Models and cost' })).toBeNull();
  expect(screen.queryByText(/\$0\.00/)).toBeNull();
});

const DRAFT = { agent: 'jarvis', kind: 'procedure', description: 'Use when a service is slow', steps: ['Read the log', 'Compare it'],
  advice: ['No step checks the result.'], standard: ['The last step checks the result.'], own_words: false, left_out: 2 };
function teach(props = {}) {
  const opener = document.body.appendChild(document.createElement('button'));
  return render(<TeachProcedureDialog message={{ text: '' }} agent="jarvis" opener={opener} onClose={() => {}} {...props} />);
}

it('drafts from the words and the conversation, and proposes only what the owner left in the form', async () => {
  routes['POST /api/skills/procedures/draft'] = () => reply(200, DRAFT);
  routes['POST /api/skills/procedures'] = () => reply(202, { ok: true, pending: true, skill: 'Slow' });
  teach({ sessionId: 's1' });
  expect(calls).toEqual([]);
  fireEvent.change(screen.getByLabelText('What should it learn?'), { target: { value: 'why it is slow' } });
  fireEvent.click(screen.getByRole('button', { name: 'Draft it for me' }));
  await waitFor(() => expect(screen.getByLabelText('When is this skill useful?').value).toBe(DRAFT.description));
  expect(sent('/api/skills/procedures/draft')).toEqual([{ agent: 'jarvis', topic: 'why it is slow', kind: 'procedure', session_id: 's1' }]);
  expect(sent('/api/skills/procedures')).toEqual([]);
  for (const words of ['No step checks the result.', 'The last step checks the result.', /text that is not yours/, /2 message\(s\) were not used/]) expect(screen.getByText(words)).toBeTruthy();
  const steps = screen.getByLabelText(/^Steps from/);
  expect(steps.value).toBe('Read the log\nCompare it');
  fireEvent.change(steps, { target: { value: 'Ask which service\nCompare it\nCheck it answers' } });
  fireEvent.click(screen.getByRole('button', { name: 'Teach skill' }));
  await screen.findByText(/is pending owner review/);
  expect(sent('/api/skills/procedures')[0]).toMatchObject({ description: DRAFT.description, steps: ['Ask which service', 'Compare it', 'Check it answers'] });
});

it('keeps the owner’s own text when no draft comes, and says why', async () => {
  routes['POST /api/skills/procedures/draft'] = () => reply(503, { reason: 'no_local_model', error: 'A draft needs a local model, and none answered.' });
  teach();
  expect(screen.queryByLabelText('Also use this conversation')).toBeNull();
  expect(screen.getByRole('button', { name: 'Draft it for me' }).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText(/^Steps from/), { target: { value: 'My own step' } });
  fireEvent.change(screen.getByLabelText('What should it learn?'), { target: { value: 'x' } });
  fireEvent.click(screen.getByRole('button', { name: 'Replace the text below with a draft' }));
  expect(await screen.findByText('A draft needs a local model, and none answered.')).toBeTruthy();
  expect(screen.getByLabelText(/^Steps from/).value).toBe('My own step');
});

it('a draft that is still being written when the form is sent does not replace what was sent', async () => {
  let finish;
  routes['POST /api/skills/procedures/draft'] = () => new Promise((resolve) => { finish = () => resolve(reply(200, DRAFT)); });
  routes['POST /api/skills/procedures'] = () => reply(503, {});
  teach();
  fireEvent.change(screen.getByLabelText('What should it learn?'), { target: { value: 'x' } });
  fireEvent.click(screen.getByRole('button', { name: 'Draft it for me' }));
  fireEvent.change(screen.getByLabelText('When is this skill useful?'), { target: { value: 'Mine' } });
  fireEvent.change(screen.getByLabelText(/^Steps from/), { target: { value: 'My step' } });
  fireEvent.click(screen.getByRole('button', { name: 'Teach skill' }));
  await screen.findByRole('button', { name: 'Retry same request' });
  await act(async () => { finish(); });
  expect(screen.getByLabelText(/^Steps from/).value).toBe('My step');
});

it('a pending skill is edited before approval, and its old text cannot be approved meanwhile', async () => {
  const print = (c) => 'sha256:' + c.repeat(64);
  let now = { fingerprint: print('a'), words: { description: 'Use when slow', steps: ['Read the log'] }, files: [{ path: 'SKILL.md', text: '1. Read the log' }] };
  routes['GET /api/skills/pending'] = () => reply(200, { pending: [{ name: 'Slow', agents: ['jarvis'] }] });
  routes['GET /api/skills/pending/Slow'] = () => reply(200, now);
  routes['POST /api/skills/Slow/approve'] = () => reply(200, { approved: true });
  let stale = true;
  routes['POST /api/skills/pending/Slow/edit'] = (body) => {
    if (stale) { stale = false; return reply(409, { reason: 'reviewed_source_changed', error: 'The skill changed after you opened it. Read it again.' }); }
    now = { fingerprint: print('b'), words: body, files: [{ path: 'SKILL.md', text: `1. ${body.steps[0]}` }] };
    return reply(200, { ok: true, fingerprint: print('b'), advice: ['No step checks the result.'] });
  };
  render(<PendingSkillsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'Review' }));
  const approve = screen.getByRole('button', { name: 'Approve' });
  await waitFor(() => expect(approve.disabled).toBe(false));
  fireEvent.click(screen.getByRole('button', { name: 'edit Slow' }));
  await waitFor(() => expect(approve.disabled).toBe(true));
  const save = screen.getByRole('button', { name: 'save my text' });
  expect(save.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('steps, one on each line, without numbers'), { target: { value: 'Ask which service' } });
  fireEvent.click(save);
  expect(await screen.findByText(/^not saved · The skill changed after you opened it/)).toBeTruthy();
  expect(screen.getByLabelText('steps, one on each line, without numbers').value).toBe('Ask which service');
  fireEvent.click(screen.getByRole('button', { name: 'save my text' }));
  await screen.findByText('1. Ask which service');
  expect(screen.getByText('No step checks the result.')).toBeTruthy();
  expect(sent('/api/skills/pending/Slow/edit')[1]).toEqual({ description: 'Use when slow', steps: ['Ask which service'], expected_fingerprint: print('a') });
  await waitFor(() => expect(approve.disabled).toBe(false));
  fireEvent.click(approve);
  await waitFor(() => expect(sent('/api/skills/Slow/approve')).toEqual([{ expected_fingerprint: print('b') }]));
});

it('offers no edit for a pending skill with code', async () => {
  routes['GET /api/skills/pending'] = () => reply(200, { pending: [{ name: 'Coded' }] });
  routes['GET /api/skills/pending/Coded'] = () => reply(200, { fingerprint: 'sha256:' + 'a'.repeat(64), words: null, files: [{ path: 'main.py', text: 'print(1)' }] });
  render(<PendingSkillsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'Review' }));
  await screen.findByText('print(1)');
  expect(screen.queryByRole('button', { name: 'edit Coded' })).toBeNull();
});
