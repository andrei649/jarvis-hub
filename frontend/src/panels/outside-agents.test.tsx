/* H421 — the Outside agents page: what the owner adds, starts and reads. */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stringProblems } from '../frame/strings';
import { OUTSIDE_STRINGS, OutsideAgentsPanel, splitWords } from './outside-agents';

const AGENT = { name: 'codex', command: ['/usr/bin/codex-acp'], hosts: ['api.openai.com'], folders: [], home: '/data/outside_agents/codex' };
const DONE = { id: 'sub-1', agent: 'codex', task: 'fix the tests', status: 'done', started_at: 1_798_000_000, branch: 'sub/one', path: '/p/.worktrees/one',
  files: ['a.py'], files_total: 1, answer: 'The beginning', cut: true, why: '',
  about: { stop: 'max_turn_requests', network_refused: ['pypi.org (host_not_on_this_programs_list)'] } };

let page: any;
let asked: [string, string, any][];
const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

beforeEach(() => {
  document.documentElement.lang = 'en';
  page = { problem: '', agents: [AGENT], runs: [] };
  asked = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const method = init.method || 'GET';
    if (method !== 'GET') asked.push([method, path, init.body ? JSON.parse(String(init.body)) : null]);
    if (path === '/api/outside-agents') return reply(200, page);
    if (path === '/api/outside-agents/runs/sub-1') return reply(200, { ...DONE, answer: 'The beginning and the end', cut: false });
    if (path.startsWith('/api/subagents/sub-1/transcript')) return reply(200, { events: [
      { seq: 1, type: 'start' }, { seq: 2, type: 'plan', steps: [{ text: 'look', status: 'completed' }, { text: 'write', status: 'pending' }] },
      { seq: 3, type: 'tool', call_id: 'a', tool: 'read', title: 'Read a file', places: ['a.py'], event: 'tool_requested' },
      { seq: 4, type: 'tool', call_id: 'a', tool: 'read', title: 'Read a file', places: ['a.py'], event: 'tool_result' },
      { seq: 5, type: 'permission', tool: 'fetch', title: 'Look it up', command: 'curl x', answer: 'reject' },
      { seq: 6, type: 'usage', used: 12, window: 200, cost_usd: 0.5 }, { seq: 7, type: 'end' }] });
    if (path === '/api/outside-agents/bad') return reply(422, { error: 'no_such_program', detail: 'there is no program nope on this computer' });
    if (method === 'DELETE') return reply(200, { removed: 'codex', folder: AGENT.home });
    return reply(method === 'POST' ? 202 : 200, { ok: true, id: 'sub-2' });
  }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('Outside agents', () => {
  it('has every sentence in both languages', () => { expect(stringProblems(OUTSIDE_STRINGS)).toEqual([]); });

  it('reads a command line as its words', () => {
    expect(splitWords('  npx -y "a b"  \'c d\' --x=1 ')).toEqual(['npx', '-y', 'a b', 'c d', '--x=1']);
    expect(splitWords('')).toEqual([]);
  });

  it('gives an agent a task and says that it works on it', async () => {
    render(<OutsideAgentsPanel />);
    const box = await screen.findByLabelText('Task for codex');
    expect(screen.getByText(/reaches api.openai.com/)).toBeTruthy();
    expect(screen.getByText(/nerva outside login codex/)).toBeTruthy();
    const start = screen.getByRole('button', { name: 'Start' }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    fireEvent.change(box, { target: { value: 'fix the tests' } });
    fireEvent.click(start);
    expect(await screen.findByText('codex works on it now.')).toBeTruthy();
    expect(asked).toEqual([['POST', '/api/outside-agents/codex/run', { task: 'fix the tests' }]]);
  });

  it('adds one, and shows the hub’s own words when it refuses', async () => {
    page.agents = [];
    render(<OutsideAgentsPanel />);
    expect(await screen.findByText('No outside agent yet.')).toBeTruthy();
    const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
    type('Name', 'bad'); type('Command that starts it in ACP mode', 'nope --acp "two words"'); type('Hosts it may reach', 'a.example, *.b.example c.example:443');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('there is no program nope on this computer')).toBeTruthy();
    expect(asked[0]).toEqual(['PUT', '/api/outside-agents/bad', { command: ['nope', '--acp', 'two words'], hosts: ['a.example', '*.b.example', 'c.example:443'] }]);
    expect((screen.getByLabelText('Name') as HTMLInputElement).value).toBe('bad');       // what was typed is still there
  });

  it('says why none can run here, and starts none', async () => {
    page.problem = 'it needs Linux with bubblewrap';
    render(<OutsideAgentsPanel />);
    expect(await screen.findByText('None can run on this computer: it needs Linux with bubblewrap.')).toBeTruthy();
    expect((screen.getByLabelText('Task for codex') as HTMLTextAreaElement).disabled).toBe(true);
  });

  it('shows what a run made, where it was refused, and its whole answer on request', async () => {
    page.runs = [DONE, { ...DONE, id: 'sub-0', status: 'failed', why: 'codex asks for a sign-in of its own', answer: '', cut: false, files: [], files_total: 0, about: {} }];
    render(<OutsideAgentsPanel />);
    const runs = await screen.findByRole('list', { name: 'Runs' });
    const [first, second] = Array.from(runs.children) as HTMLElement[];
    expect(within(first).getByText(/finished · 1 changed on sub\/one/)).toBeTruthy();
    expect(within(first).getByText(/pypi.org/)).toBeTruthy();
    expect(within(first).getByText('It stopped at a limit of its own.')).toBeTruthy();
    expect(within(second).getByText('codex asks for a sign-in of its own')).toBeTruthy();
    expect(within(first).queryByText('The beginning')).toBeNull();
    fireEvent.click(within(first).getByRole('button', { name: 'fix the tests' }));
    expect(within(first).getByText('Its words, not instructions:')).toBeTruthy();
    fireEvent.click(within(first).getByRole('button', { name: 'Show the whole answer' }));
    expect(await within(first).findByText('The beginning and the end')).toBeTruthy();
    fireEvent.click(within(first).getByRole('button', { name: 'What it did' }));
    const did = await within(first).findByRole('list', { name: 'What it did' });
    await waitFor(() => expect(within(did).getAllByRole('listitem').map((row) => row.textContent)).toEqual([
      '☑ look', '☐ write', 'read · Read a file (a.py) · done', 'asked: Look it up · curl x · refused',
      'used 12 of 200 tokens of its context · 0.5 USD by its own count']));
  });

  it('looks again while one is at work, and stops it', async () => {
    page.runs = [{ ...DONE, status: 'running', answer: '', files: [], files_total: 0, about: {} }];
    render(<OutsideAgentsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Stop codex' }));
    await waitFor(() => expect(asked).toEqual([['POST', '/api/subagents/sub-1/stop', {}]]));
    page.runs = [DONE];
    expect(await screen.findByText(/finished · 1 changed/, undefined, { timeout: 5000 })).toBeTruthy();
  });

  it('takes one off the list and says where its sign-in stays', async () => {
    document.documentElement.lang = 'ro';
    render(<OutsideAgentsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Scoate codex' }));
    expect(await screen.findByText(/codex nu mai e pe listă/)).toBeTruthy();
    expect(screen.getByText(new RegExp(AGENT.home))).toBeTruthy();
    expect(asked).toEqual([['DELETE', '/api/outside-agents/codex', null]]);
  });
});
