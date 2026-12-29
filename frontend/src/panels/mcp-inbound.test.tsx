// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { McpPanel } from './mcp';

const TOKEN = 'made-for-one-program';
let state; let sent; let refuse;

beforeEach(() => {
  localStorage.clear(); vi.restoreAllMocks(); window.history.replaceState({}, '', '/v2/console/mcp');
  sent = []; refuse = null;
  state = { enabled: false, token_required: true, url: 'http://hub.test/api/mcp/server/rpc', chosen: false,
    agents: [{ id: 'jarvis', offered: true, local_only: false }, { id: 'frigga', offered: false, local_only: true }],
    tools: ['ask_jarvis'], bridge: { command: '/opt/py/python', args: ['/opt/nerva/bridge.py', '--client-token'], token_env: 'MCP_CLIENT_TOKEN' } };
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, ''); const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    if (method !== 'GET') sent.push([method, path, body]);
    const reply = (status, value) => ({ ok: status < 400, status, json: async () => value });
    if (method !== 'GET' && refuse) return reply(...refuse);
    if (path === '/api/admin/settings/mcp') {
      const v = body.values;
      if ('server_enabled' in v) state = { ...state, enabled: v.server_enabled };
      if ('exposed_agents' in v) state = { ...state, agents: state.agents.map((a) => ({ ...a, offered: v.exposed_agents.includes(a.id) })) };
      return reply(200, { updated: 1 });
    }
    if (path === '/api/mcp/token') return reply(200, { ok: true, token: TOKEN, token_id: 'aa11' });
    if (path === '/api/admin/mcp/inbound') return reply(200, state);
    if (path === '/api/mcp/tokens') return reply(200, { tokens: sent.some(([, p]) => p === '/api/mcp/token')
      ? [{ id: 'aa11', subject: 'my editor', scopes: ['mcp'], issued_at: 1, expires_at: 4102444800 }] : [] });
    if (path === '/api/admin/mcp') return reply(200, { servers: [] });
    return reply(404, { error: 'nope' });
  });
});

const section = () => screen.findByRole('region', { name: 'Let other programs ask Nerva' });

describe('other programs that ask Nerva (H651)', () => {
  it('is off until the owner lets programs in, and shuts them out again', async () => {
    render(<McpPanel />);
    const here = within(await section());
    expect(await here.findByText('off')).toBeTruthy();
    fireEvent.click(here.getByRole('button', { name: 'let other programs in' }));
    fireEvent.click(await here.findByRole('button', { name: 'shut other programs out' }));
    expect(await here.findByRole('button', { name: 'let other programs in' })).toBeTruthy();
    expect(sent).toEqual([['PUT', '/api/admin/settings/mcp', { values: { server_enabled: true } }],
      ['PUT', '/api/admin/settings/mcp', { values: { server_enabled: false } }]]);
  });

  it('offers only the ticked agents, and says which one works on this machine only', async () => {
    render(<McpPanel />);
    const here = within(await section());
    const local = await here.findByRole('checkbox', { name: 'frigga (works on this machine only)' });
    expect(local.checked).toBe(false);
    fireEvent.click(here.getByRole('checkbox', { name: 'jarvis' }));
    await here.findByText('jarvis is no longer offered');
    expect(sent).toEqual([['PUT', '/api/admin/settings/mcp', { values: { exposed_agents: [] } }]]);
  });

  it('shows a new token once, inside the settings to type into the program, and lists it', async () => {
    render(<McpPanel />);
    const here = within(await section());
    fireEvent.change(await here.findByLabelText('Program'), { target: { value: ' my editor ' } });
    fireEvent.click(here.getByRole('button', { name: 'make its token' }));
    const [http, stdio] = Array.from((await here.findByRole('group', { name: 'settings for my editor' })).querySelectorAll('pre'))
      .map((block) => JSON.parse(block.textContent).mcpServers.nerva);
    expect(http).toEqual({ type: 'http', url: state.url, headers: { Authorization: `Bearer ${TOKEN}` } });
    expect(stdio).toEqual({ command: '/opt/py/python', args: state.bridge.args, env: { MCP_CLIENT_TOKEN: TOKEN } });
    expect(await screen.findByRole('button', { name: 'Revoke the token of my editor' })).toBeTruthy();
    fireEvent.click(here.getByRole('button', { name: 'I have copied it' }));
    await waitFor(() => expect(document.body.textContent).not.toContain(TOKEN));
    expect(sent).toEqual([['POST', '/api/mcp/token', { subject: 'my editor', ttl: 2592000 }]]);
  });

  it('makes a narrow token for a program that asks no agent, and says what it still needs', async () => {
    state = { ...state, route_tools: false };
    render(<McpPanel />);
    const here = within(await section());
    fireEvent.change(await here.findByLabelText('Program'), { target: { value: 'status bar' } });
    expect(here.queryByText(/JARVIS_MCP_ROUTE_TOOLS/)).toBeNull();
    fireEvent.change(here.getByLabelText('may'), { target: { value: 'mcp:events' } });
    expect(here.getByText(/opens nothing until the hub is started with JARVIS_MCP_ROUTE_TOOLS=1/)).toBeTruthy();
    fireEvent.click(here.getByRole('button', { name: 'make its token' }));
    await here.findByRole('group', { name: 'settings for status bar' });
    expect(sent).toEqual([['POST', '/api/mcp/token', { subject: 'status bar', ttl: 2592000, scopes: ['mcp:events'] }]]);
  });

  it('does not call a refused change done', async () => {
    refuse = [409, { error: 'managed', message: 'An administrator set this.' }];
    render(<McpPanel />);
    const here = within(await section());
    fireEvent.click(await here.findByRole('button', { name: 'let other programs in' }));
    expect(await here.findByText(/^not done · /)).toBeTruthy();
    expect(here.getByText('off')).toBeTruthy();
  });
});
