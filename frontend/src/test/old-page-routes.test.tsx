// @ts-nocheck
/* What only the first page of Nerva (HUD v1) could show or do is on the current pages. Each test
   opens the page a person opens and looks at what the hub is asked; only `fetch` is a double. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConsolePanel, DecisionInboxPanel } from '../gap';
import { InteropMode } from '../modes2';
import { MemoryFacts } from '../panels/memory-facts';
import { hydrateInterop } from '../api/live';
import { V2 } from '../ui';

let answers; let asked;
beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'the-owner');
  asked = []; answers = {};
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const method = init.method || 'GET';
    asked.push({ method, path, body: init.body ? JSON.parse(init.body) : undefined, admin: !!init.headers?.['X-Admin-Token'] });
    const found = answers[`${method} ${path.split('?')[0]}`] ?? [200, {}];
    const [status, body] = typeof found === 'function' ? found(path) : found;
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
  });
});
afterEach(() => { cleanup(); localStorage.clear(); vi.restoreAllMocks(); });

const sent = (method) => asked.filter((one) => one.method === method).map(({ path, body }) => [path, body]);
/** jsdom opens a <details> on a click, and says so with `toggle` like a browser. */
const open = async (words) => fireEvent.click(await screen.findByText(words, { selector: 'summary' }));

describe('requests that are one request asked again', () => {
  const card = (ref) => ({ ref, source: 'action', tool: 'mail.send', agent: 'friday', title: `card ${ref}`, tier: 2, scope: [], response: null });
  const group = { id: 'g/1', leader_id: 'a', count: 2, member_ids: ['a', 'b'], snapshot: 'seen-1' };
  const inbox = (more = {}) => { answers['GET /autonomy/approvals'] = [200, { tool_cards: [card('a'), card('b'), card('c')], answered: [], tool_card_groups: [group], ...more }]; };

  it('are denied together, with the reason and exactly the cards the owner saw', async () => {
    inbox();
    answers['POST /api/actions/groups/g%2F1/reject'] = [200, { ok: true, actions: [{ id: 'a' }, { id: 'b' }] }];
    render(<DecisionInboxPanel />);
    const all = await screen.findByRole('button', { name: 'deny all 2 alike' });
    expect(screen.getAllByRole('button', { name: /alike/ })).toHaveLength(1);
    fireEvent.change(screen.getByLabelText('reason for a'), { target: { value: ' asked twice ' } });
    fireEvent.click(all);
    expect(await screen.findByText('2 requests denied')).toBeTruthy();
    expect(sent('POST')).toEqual([['/api/actions/groups/g%2F1/reject', { snapshot: 'seen-1', member_ids: ['a', 'b'], reason: 'asked twice' }]]);
    expect(asked.find((one) => one.method === 'POST').admin).toBe(true);
  });

  it('says that none was denied when they changed meanwhile', async () => {
    inbox();
    answers['POST /api/actions/groups/g%2F1/reject'] = [409, { error: 'approval group changed' }];
    render(<DecisionInboxPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'deny all 2 alike' }));
    expect(await screen.findByText(/none denied · these requests changed meanwhile/)).toBeTruthy();
    expect(screen.queryByText(/requests denied/)).toBeNull();
  });

  it('offers it never for a group with a card that is not in the list', async () => {
    inbox({ tool_card_groups: [{ ...group, member_ids: ['a', 'elsewhere'] }] });
    render(<DecisionInboxPanel />);
    await screen.findByText('card a');
    expect(screen.queryByRole('button', { name: /alike/ })).toBeNull();
  });
});

describe('Memory', () => {
  it('ranks every item by how much it is used, and goes back to the forgotten ones', async () => {
    answers['GET /api/memory/decay/candidates'] = [200, { candidates: [{ id: 'old', label: 'an old note', activation: -1 }] }];
    answers['GET /api/memory/decay/ranking'] = [200, { ranking: Array.from({ length: 20 }, (_, i) => ({ id: `m${i}`, label: `note ${i}`, activation: 5 - i })) }];
    render(<ConsolePanel panelId="memory-hygiene" />);
    await screen.findByText('an old note');
    fireEvent.click(screen.getByRole('button', { name: 'every item, most used first' }));
    expect(await screen.findByText('note 19')).toBeTruthy();
    expect(screen.queryByText('an old note')).toBeNull();
    expect(asked.some((one) => one.path === '/api/memory/decay/ranking?limit=100')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'every item, most used first' }));
    expect(await screen.findByText('an old note')).toBeTruthy();
  });

  it('says when it shows a part of the forgotten ones only', async () => {
    answers['GET /api/memory/decay/candidates'] = [200, { candidates: Array.from({ length: 30 }, (_, i) => ({ id: `m${i}`, label: `note ${i}`, activation: 0 })) }];
    render(<ConsolePanel panelId="memory-hygiene" />);
    expect(await screen.findByText('12 of 30 shown.')).toBeTruthy();
  });

  it('lists the names found in the messages, once asked, and finds one', async () => {
    answers['GET /api/memory/entities'] = [200, { entities: [{ name: 'Acme SRL', type: 'organization', mentions: 7, last_seen: 1790000000 }], stats: { entities: 81 } }];
    render(<ConsolePanel panelId="kg" />);
    await screen.findByText('Names in your messages');
    expect(asked.some((one) => one.path.startsWith('/api/memory/entities'))).toBe(false);
    await open('Names in your messages');
    expect(await screen.findByText('Acme SRL')).toBeTruthy();
    expect(screen.getByText('1 of 81 names shown, the most often used first.')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Find a name'), { target: { value: 'a&b' } });
    fireEvent.click(screen.getByRole('button', { name: 'find' }));
    await waitFor(() => expect(asked.at(-1).path).toBe('/api/memory/entities?limit=50&q=a%26b'));
  });

  const state = async (said) => {
    answers['GET /api/kg/facts/as-of'] = [200, { facts: [] }];
    answers['GET /api/kg/facts/proposals'] = [200, { proposals: [] }];
    answers['POST /api/kg/facts'] = [200, said];
    render(<MemoryFacts />);
    await open('Add a fact');
    for (const [field, value] of [['Who or what', ' Dana '], ['Relation', 'Works at'], ['What is true', 'Acme']])
      fireEvent.change(screen.getByLabelText(field), { target: { value } });
    fireEvent.click(screen.getByRole('button', { name: 'Add fact' }));
  };
  it('takes a fact in the owner’s words and says what it replaced', async () => {
    await state({ ok: true, fact: { id: 1 }, closed: [{ id: 0 }] });
    expect(await screen.findByText('Added. It replaces what was true before.')).toBeTruthy();
    expect(sent('POST')).toEqual([['/api/kg/facts', { subject: 'Dana', predicate: 'works_at', object: 'Acme' }]]);
  });
  it('does not say that a fact was added while it waits for approval', async () => {
    await state({ ok: true, pending: true, applied: false, proposal_id: 'p1' });
    expect(await screen.findByText(/It waits for your approval in Long-term memory/)).toBeTruthy();
    expect(screen.queryByText(/^Added/)).toBeNull();
  });
});

describe('Trust', () => {
  const stopped = { 'GET /api/security/kill-switch': [200, { global: false, any_halted: true, halted_count: 1 }] };
  it('says who is stopped, since when and why', async () => {
    answers = { ...stopped, 'GET /api/security/kill-switch/details': [200, { global: false, halted: { friday: { scope: 'friday', reason: 'sent twice', at: 1790000000 } } }] };
    render(<ConsolePanel panelId="kill-switch" />);
    expect((await screen.findByText('friday')).parentElement.textContent).toMatch(/friday · sent twice · since .*2026/);
    expect(asked.find((one) => one.path.endsWith('/details')).admin).toBe(true);
  });
  it('says that it was not read, and does not ask while nobody is stopped', async () => {
    answers = { ...stopped, 'GET /api/security/kill-switch/details': [401, { error: 'admin only' }] };
    const { unmount } = render(<ConsolePanel panelId="kill-switch" />);
    expect(await screen.findByText(/Who is stopped, and why, was not read/)).toBeTruthy();
    unmount(); asked = [];
    answers = { 'GET /api/security/kill-switch': [200, { global: false, any_halted: false, halted_count: 0 }] };
    render(<ConsolePanel panelId="kill-switch" />);
    await screen.findByText('ARMED · operational');
    expect(asked.some((one) => one.path.endsWith('/details'))).toBe(false);
  });

  it('counts what the guardrails did, and never shows as zero what was not counted', async () => {
    answers['GET /api/security/posture'] = [200, { guardrails: { mode: 'BLOCK' } }];
    answers['GET /security/status'] = [200, { guardrails: { available: true, scans: 1200, findings: 9, warn_count: 4, redact_count: 3, block_count: 2 },
      scanners: { pii: { patterns: 6, findings: null } }, ssrf: { blocked_requests: 5 } }];
    render(<ConsolePanel panelId="posture" />);
    const part = await screen.findByRole('region', { name: 'Since the hub started' });
    expect(part.textContent).toContain('1,200 texts scanned since the hub started: 9 findings, 4 warned about, 3 masked, 2 blocked');
    expect(part.textContent).toContain('6 patterns · found: not measured');
    expect(part.textContent).toContain('5 web addresses refused');
  });
  it('says that nothing is scanned when the guardrails do not run', async () => {
    answers['GET /api/security/posture'] = [200, { guardrails: { mode: null } }];
    answers['GET /security/status'] = [200, { guardrails: { enabled: false, available: false }, scanners: {}, ssrf: {} }];
    render(<ConsolePanel panelId="posture" />);
    expect(await screen.findByText('The guardrails are not running, so nothing is scanned.')).toBeTruthy();
  });
});

describe('Usage and cost', () => {
  const insights = [200, { days: 30, from: 'a', to: 'b', missing: [], monitoring: { status: 'ok', records: [] } }];
  const turn = { id: 't/1', ts: 1790000000, text_preview: 'what is the weather', agents: ['friday'], total_ms: 2100, ok: true };
  const openTurns = async () => { answers['GET /api/analytics/insights'] = insights; render(<ConsolePanel panelId="usage" />); await open('Recent turns'); };

  it('lists the recent turns, and opens one with how long each step took', async () => {
    answers['GET /api/traces'] = [200, { traces: [turn] }];
    answers['GET /api/traces/t%2F1'] = [200, { ...turn, intent: 'keyword_match', route: 'friday', channel: 'web', model: 'qwen', tokens_in: 12, tokens_out: 30, timings: { classify: 40, route: 5, synthesize: 1900 } }];
    await openTurns();
    fireEvent.click(await screen.findByText('what is the weather'));
    expect((await screen.findByText('writing the answer')).parentElement.textContent).toContain('1.9 s');
    // The hub writes a fixed 5 ms for `route`; choosing the agent is what it measures as `classify`.
    expect(screen.getByText('choosing the agent').parentElement.textContent).toContain('0.04 s');
    expect(screen.queryByText('0.01 s')).toBeNull();
    expect(screen.getByText('agent chosen by').parentElement.textContent).toContain('keyword_match');
    expect(screen.getByText('tokens in / out').parentElement.textContent).toContain('12 / 30');
    expect(screen.queryByText('reading sources')).toBeNull();
  });

  it('erases them only after the word is typed, and reads the list again', async () => {
    answers['GET /api/traces'] = () => [200, { traces: sent('POST').length ? [] : [turn] }];
    answers['POST /api/traces/clear'] = [200, { ok: true }];
    await openTurns();
    await screen.findByText('what is the weather');
    fireEvent.click(screen.getByRole('button', { name: 'erase the record of all turns' }));
    expect(screen.getByRole('button', { name: /confirm/ }).disabled).toBe(true);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'ERASE' } });
    fireEvent.click(screen.getByRole('button', { name: /confirm/ }));
    expect(await screen.findByText('Erased.')).toBeTruthy();
    await waitFor(() => expect(screen.queryByText('what is the weather')).toBeNull());
    expect(sent('POST')).toEqual([['/api/traces/clear', {}]]);
  });

  it('says why they could not be erased', async () => {
    answers['GET /api/traces'] = [200, { traces: [turn] }];
    answers['POST /api/traces/clear'] = [500, { ok: false, error: 'the kept traces could not be erased' }];
    await openTurns();
    fireEvent.click(await screen.findByRole('button', { name: 'erase the record of all turns' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'ERASE' } });
    fireEvent.click(screen.getByRole('button', { name: /confirm/ }));
    expect(await screen.findByText('Not erased: the kept traces could not be erased')).toBeTruthy();
    expect(screen.getByText('what is the weather')).toBeTruthy();
  });
});

it('Learning says how many answers its suggestions rest on, and what went wrong', async () => {
  answers['GET /learning'] = [200, { stats: { total_interactions: 200, successful: 199 }, optimizations: { friday: '- Common errors: timeout (4x)', bruce: null }, promotion_suggestions: [] }];
  render(<ConsolePanel panelId="learning" />);
  expect(await screen.findByText('200 answers counted, 99% without an error.')).toBeTruthy();
  expect(screen.getByText('- Common errors: timeout (4x)')).toBeTruthy();
  expect(screen.queryByText(/bruce/, { selector: 'summary' })).toBeNull();
});

it('MCP names what other programs can call', async () => {
  answers['GET /api/admin/mcp/inbound'] = [200, { enabled: true, token_required: true, url: 'x', bridge: null, agents: [], tools: ['ask_jarvis', 'list_agents'] }];
  render(<ConsolePanel panelId="mcp" />);
  expect(await screen.findByText('What they can call (2)')).toBeTruthy();
  expect(screen.getByText('ask_jarvis, list_agents')).toBeTruthy();
});

describe('a chat box for a web page', () => {
  const before = V2.INTEROP;
  afterEach(() => { V2.INTEROP = before; });
  const page = async (widgets) => {
    answers['GET /api/admin/widgets'] = () => [200, { widgets }];
    V2.INTEROP = hydrateInterop({ peers: [] }, { servers: [] }, { widgets: [] }, { webhooks: [] });
    render(<InteropMode t={{ interop: 'Connect' }} />);
    expect(asked).toEqual([]);
    await open('Put a chat box on a web page');
  };

  it('is made, and its line is there to copy', async () => {
    const widgets = [];
    answers['POST /api/admin/widgets'] = () => { widgets.push({ token: 'tok_en-1', title: 'Shop' }); return [200, { ok: true }]; };
    await page(widgets);
    fireEvent.change(await screen.findByLabelText('Name on the box'), { target: { value: 'Shop' } });
    fireEvent.click(screen.getByRole('button', { name: 'make a chat box' }));
    const box = within(await screen.findByRole('group', { name: 'Shop' }));
    expect(box.getByText(`<script src="${window.location.origin}/api/widget/tok_en-1"></script>`)).toBeTruthy();
    expect(sent('POST')).toEqual([['/api/admin/widgets', { title: 'Shop' }]]);
  });

  it('is withdrawn after a second press, and a refusal is not called done', async () => {
    answers['DELETE /api/admin/widgets/tok_en-1'] = [404, { error: 'not found' }];
    await page([{ token: 'tok_en-1', title: 'Shop' }]);
    fireEvent.click(await screen.findByRole('button', { name: 'withdraw' }));
    expect(sent('DELETE')).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'confirm withdraw' }));
    expect(await screen.findByText('Not done: not found')).toBeTruthy();
    expect(sent('DELETE')).toEqual([['/api/admin/widgets/tok_en-1', undefined]]);
  });
});
