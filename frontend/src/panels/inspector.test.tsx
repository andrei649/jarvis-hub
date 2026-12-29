// @ts-nocheck
/* H227 — the Inspector panel reads GET /api/admin/inspector for an agent as a chosen
   principal and shows the status line, then folding sections for the offered tools, the
   prompt's skills, the MCP servers and the resolved prompt. fetch is mocked. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { INSPECTOR_VIEWS, InspectorPanel, inspectorPath, statusLine } from './inspector';
import { CONSOLE_PANELS } from '../console-routes';

let reply;
let calls;
let heads;

const PAYLOAD = {
  agent: 'jarvis', view: 'owner', posture: 'operator/owner',
  status: { version: '1.0.0', backend: 'lmstudio', model: 'qwen3-8b', model_state: 'ready', loaded_model: 'qwen3-8b',
    context_tokens: 0, tool_loop: true, safe_mode: false },
  tools: { loop_enabled: true, wired: true, registry: 3, offer_tokens: 442,
    offered: [
      { name: 'file_write', gated: true, untrusted_output: false, description: 'Write one file', tokens: 125 },
      { name: 'web_search', gated: false, untrusted_output: true, description: 'Search the web' },
    ],
    withheld: ['memory'] },
  skills: { in_prompt: true, count: 1, rows: [{ skill: 'weather', command: 'weather', description: 'run weather' }] },
  mcp: { connected: 1, servers: [
    { name: 'notes', transport: 'streamable-http', trust: 'read-only', connected: true, tools: 2, tool_names: ['search', 'read'] },
    { name: 'fs', transport: 'stdio', trust: 'full', connected: false, tools: 0, tool_names: [] },
  ] },
  system_prompt: { system: 'You are Jarvis.', turn: 'Available skills:\n  - weather: run weather', bytes: 60, tokens: 15, cap: 65536,
    truncated: false, withheld: false, resolved: true, model: 'qwen3-8b', route: 'local' },
};

beforeEach(() => {
  cleanup();
  try { localStorage.clear(); } catch { /* ignore */ }
  calls = [];
  heads = [];
  reply = { status: 200, body: PAYLOAD };
  global.fetch = vi.fn(async (url, init) => {
    calls.push(String(url));
    heads.push((init || {}).headers || {});
    return { ok: reply.status < 400, status: reply.status, json: async () => reply.body, text: async () => JSON.stringify(reply.body) };
  });
});

describe('InspectorPanel — H227', () => {
  it('shows the status line and every section of the payload', async () => {
    try { localStorage.setItem('hud.admin_token', 'adm'); } catch { /* ignore */ }
    render(<InspectorPanel />);
    await waitFor(() => expect(screen.getByText(
      'backend lmstudio · model qwen3-8b · ready (qwen3-8b) · context budget 75% of the model window · tool loop on')).toBeTruthy());
    expect(calls[0].endsWith('/api/admin/inspector?agent=jarvis&view=owner')).toBe(true);
    expect(heads[0]['X-Admin-Token']).toBe('adm');
    expect(screen.getByText('jarvis · operator/owner')).toBeTruthy();
    expect(screen.getByText('file_write')).toBeTruthy();
    expect(screen.getByText('gated')).toBeTruthy();
    expect(screen.getByText('untrusted output')).toBeTruthy();
    expect(screen.getByText('withheld (1): memory')).toBeTruthy();
    expect(screen.getByText(/2 offered of 3, about 442 tokens/)).toBeTruthy();
    expect(screen.getByText('Write one file (125 tokens)')).toBeTruthy();
    expect(screen.getByText('weather')).toBeTruthy();
    expect(screen.getByText('notes')).toBeTruthy();
    expect(screen.getByText('connected')).toBeTruthy();
    expect(screen.getByText('down')).toBeTruthy();
    expect(screen.getByText('2 tools: search, read')).toBeTruthy();
    expect(screen.getByLabelText('System part').textContent).toBe('You are Jarvis.');
    expect(screen.getByLabelText('Turn part').textContent).toContain('Available skills:');
    expect(screen.getByText(/about 15 tokens before any history · 60 bytes/)).toBeTruthy();
    expect(screen.getByText(/resolved empty-turn preview · model qwen3-8b · route local/)).toBeTruthy();
    expect(screen.getByText(/Fixed empty-turn preview.*active history.*tool schemas.*cached runtime facts may differ/)).toBeTruthy();
  });

  it('replaces the resolved route and preview text after refresh', async () => {
    render(<InspectorPanel />);
    await waitFor(() => expect(screen.getByText(/resolved empty-turn preview · model qwen3-8b · route local/)).toBeTruthy());
    reply = { status: 200, body: { ...PAYLOAD, system_prompt: {
      ...PAYLOAD.system_prompt, system: 'Fresh prompt', model: 'new-model', route: 'cloud' } } };
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect(screen.getByText(/resolved empty-turn preview · model new-model · route cloud/)).toBeTruthy());
    expect(screen.queryByText(/resolved empty-turn preview · model qwen3-8b · route local/)).toBeNull();
    expect(screen.getByLabelText('System part').textContent).toBe('Fresh prompt');
    reply = { status: 200, body: { ...PAYLOAD, system_prompt: {
      ...PAYLOAD.system_prompt, system: 'hidden secret', turn: 'hidden turn', withheld: true,
      model: 'hidden-model', route: 'cloud' } } };
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect(screen.getByText('withheld: the secret redactor could not be loaded')).toBeTruthy());
    expect(screen.queryByLabelText('System part')).toBeNull();
    expect(screen.queryByText(/new-model|hidden-model|Fresh prompt|hidden secret|hidden turn/)).toBeNull();
  });

  it('calls a failed route preview unresolved and its system text base only', async () => {
    reply = { status: 200, body: { ...PAYLOAD, system_prompt: {
      ...PAYLOAD.system_prompt, resolved: false, route_error: 'unavailable' } } };
    render(<InspectorPanel />);
    await waitFor(() => expect(screen.getByText(/unresolved · base system prompt only · route unavailable/)).toBeTruthy());
    expect(screen.queryByText(/resolved empty-turn preview/)).toBeNull();
    expect(screen.getByLabelText('System part').textContent).toBe('You are Jarvis.');
  });

  it('marks a legacy response as unverified instead of assuming resolution', async () => {
    const { resolved, model, route, ...legacy } = PAYLOAD.system_prompt;
    reply = { status: 200, body: { ...PAYLOAD, system_prompt: legacy } };
    render(<InspectorPanel />);
    await waitFor(() => expect(screen.getByText(/legacy preview · route resolution not reported/)).toBeTruthy());
    expect(screen.getByText(/model-specific prompt additions unverified/)).toBeTruthy();
    expect(screen.queryByText(/resolved empty-turn preview/)).toBeNull();
  });

  it('asks again as another principal, and for another agent', async () => {
    render(<InspectorPanel />);
    await waitFor(() => expect(calls.length).toBe(1));
    fireEvent.click(screen.getByText('stranger · channel'));
    await waitFor(() => expect(calls.some((u) => u.endsWith('view=inbound'))).toBe(true));
    fireEvent.change(screen.getByLabelText('Agent'), { target: { value: 'friday' } });
    fireEvent.submit(screen.getByLabelText('Agent').closest('form'));
    await waitFor(() => expect(calls.some((u) => u.includes('agent=friday&view=inbound'))).toBe(true));
  });

  it('says when the tool loop is off, when the prompt is withheld and when the agent is unknown', async () => {
    reply = { status: 200, body: { ...PAYLOAD,
      tools: { ...PAYLOAD.tools, loop_enabled: false },
      system_prompt: { system: '', turn: '', bytes: 0, cap: 65536, truncated: false, withheld: true } } };
    render(<InspectorPanel />);
    await waitFor(() => expect(screen.getByText(/the tool loop is off/)).toBeTruthy());
    expect(screen.getByText('withheld: the secret redactor could not be loaded')).toBeTruthy();
    expect(screen.queryByLabelText('System part')).toBeNull();
    expect(screen.queryByText(/resolved empty-turn preview/)).toBeNull();
    cleanup();
    reply = { status: 404, body: { error: 'unknown_agent', agent: 'jarvis' } };
    render(<InspectorPanel />);
    await waitFor(() => expect(screen.getByText('no agent named jarvis')).toBeTruthy());
  });

  it('looks at one conversation, through its own door unless a view is chosen', async () => {
    reply = { status: 200, body: { ...PAYLOAD, view: 'inbound-owner@telegram', session: { id: 'ch_telegram_sender_1', title: 'Garden' },
      status: { ...PAYLOAD.status, context: { used: 5200, window: 32768, percent: 15.9, turns: 12, history_tokens: 900 } },
      tools: { ...PAYLOAD.tools, plan_mode: true, offered: [{ ...PAYLOAD.tools.offered[0], refused: 'plan_mode' }, PAYLOAD.tools.offered[1]] },
      skills: { in_prompt: true, count: 2, loaded: ['weather'], rows: PAYLOAD.skills.rows, groups: [
        { category: 'home', names_only: false, skills: [{ skill: 'weather', text: 'weather: the forecast (commands: weather)' },
          { skill: 'house-style', text: 'house-style: how we write' }] }] },
      mcp: { connected: 1, servers: [{ ...PAYLOAD.mcp.servers[0], offered: 1, one_conversation: true }] } } };
    render(<InspectorPanel />);
    await waitFor(() => expect(calls.length).toBe(1));
    fireEvent.change(screen.getByLabelText('Conversation'), { target: { value: 'Garden' } });
    fireEvent.submit(screen.getByLabelText('Conversation').closest('form'));
    await waitFor(() => expect(calls.some((u) => u.endsWith('/api/admin/inspector?agent=jarvis&session=Garden'))).toBe(true));
    await waitFor(() => expect(screen.getByText(/what the next message of this conversation would find: Garden · inbound-owner@telegram/)).toBeTruthy());
    expect(screen.getByText('context about 5200 of 32768 tokens (15.9%) · 12 messages kept, about 900 tokens of them')).toBeTruthy();
    expect(screen.getAllByText('refused in plan mode').length).toBe(1);
    expect(screen.getByText('how we write')).toBeTruthy();          // a skill with no command
    expect(screen.getByText('read in full by this conversation: weather')).toBeTruthy();
    expect(screen.getByText('only this conversation')).toBeTruthy();
    expect(screen.getByText('2 tools, 1 offered: search, read')).toBeTruthy();
    fireEvent.click(screen.getByText('guest · HUD'));
    await waitFor(() => expect(calls.some((u) => u.endsWith('?agent=jarvis&view=guest&session=Garden'))).toBe(true));
  });

  it('says why a conversation cannot be looked at', async () => {
    render(<InspectorPanel />);
    await waitFor(() => expect(calls.length).toBe(1));
    reply = { status: 404, body: { error: 'session_not_found' } };
    fireEvent.change(screen.getByLabelText('Conversation'), { target: { value: 'gone' } });
    fireEvent.submit(screen.getByLabelText('Conversation').closest('form'));
    await waitFor(() => expect(screen.getByText('no saved conversation has that id or title')).toBeTruthy());
    expect(screen.queryByText(/no agent named/)).toBeNull();
  });

  it('builds its path and status line, and is an admin console panel', () => {
    expect(INSPECTOR_VIEWS).toEqual(['owner', 'guest', 'inbound-owner', 'group-owner', 'inbound', 'internal']);
    expect(inspectorPath('  ', 'guest')).toBe('/api/admin/inspector?agent=jarvis&view=guest');
    expect(inspectorPath('friday', 'inbound-owner')).toBe('/api/admin/inspector?agent=friday&view=inbound-owner');
    expect(statusLine({ backend: 'lmstudio', model: 'm', model_state: 'ready', context_tokens: 24000, tool_loop: false, safe_mode: true }))
      .toBe('backend lmstudio · model m · ready · context budget 24000 · tool loop off · SAFE MODE');
    expect(statusLine(null)).toBe('');
    expect(statusLine({ backend: 'lm-studio', model: 'm', model_state: 'ready', loaded_model: 'qwen3:8b', loaded_on: 'ollama' }))
      .toContain('ready (qwen3:8b on ollama)');
    // H076: a chosen model is named with who chose it; one that cannot answer says so.
    expect(statusLine({ runtime: { chosen: 'ollama:m', source: 'channel', route: 'local-ollama' } }))
      .toContain('chosen ollama:m (channel) via local-ollama');
    expect(statusLine({ runtime: { chosen: 'ollama:m', source: 'channel', problem: 'x' } }))
      .toContain('the chosen model cannot answer');
    expect(CONSOLE_PANELS.find((p) => p.component === 'InspectorPanel')?.group).toBe('Admin');
  });
});
