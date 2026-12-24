// @ts-nocheck
/* H260 — an agent's own model and on/off switch in its Dossier: every surface with its value,
   who set it and what it inherits; a change goes to PUT /api/admin/agents/{id} with the admin
   token, and the hub's refusal is shown in its own words. fetch is mocked. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, cleanup, fireEvent, within } from '@testing-library/react';
import { AgentConfig } from '../agent-config';
import { Dossier } from '../modes';

let calls;
let routes;

const row = (surface, title, more = {}) => ({
  surface, title, enabled: true, enabled_source: 'default', enabled_inherited: true, own: { model: null, enabled: null },
  model: 'shared', chosen: null, model_source: 'policy', model_inherited: true, leaves_machine: false, problem: null, takes_model: true, ...more,
});
const VIEW = {
  agent: 'friday', always_on: false, problem: null, own: { model: 'ollama:big', enabled: false }, approved_models: ['big', 'small'],
  sources: { agent: 'set for this agent', agent_channel: 'set for this agent here', policy: "Nerva's own routing", default: 'on unless turned off' },
  surfaces: [
    row('web', 'Chat', { enabled: false, enabled_source: 'agent', chosen: 'ollama:big', model_source: 'agent' }),
    row('telegram', 'Telegram', { enabled_source: 'agent_channel', enabled_inherited: false, own: { model: 'gemini:x', enabled: true }, chosen: 'gemini:x', model_source: 'agent_channel', model_inherited: false, leaves_machine: true }),
    row('heartbeat', 'Heartbeats', { enabled: false, enabled_source: 'agent', takes_model: false }),
  ],
};

beforeEach(() => {
  cleanup();
  try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); } catch { /* ignore */ }
  calls = [];
  routes = {
    'GET /api/admin/agents/friday/config': [200, VIEW],
    'PUT /api/admin/agents/friday': [200, { saved: true, settings: { ...VIEW, own: { model: null, enabled: null } } }],
    'GET /api/agents/friday/soul': [200, { agent_id: 'friday', soul: 'You are Friday.\n', description: '' }],
    'GET /api/agents/friday/history': [200, { agent_id: 'friday', runs: [] }],
  };
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : undefined, headers: init.headers || {} });
    const [status, body] = routes[`${method} ${path}`] || [404, { error: 'no route' }];
    return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) };
  });
});

const puts = () => calls.filter((c) => c.method === 'PUT').map((c) => c.body);
const cells = (surface) => within(document.querySelector(`[data-surface="${surface}"]`));

describe('AgentConfig — H260', () => {
  it('shows each surface with its value, who set it and what it inherits', async () => {
    render(<AgentConfig id="friday" />);
    await screen.findByRole('table', { name: 'Settings of friday on every surface' });
    expect(cells('web').getByText('off')).toBeTruthy();
    expect(cells('web').getAllByText('set for this agent · inherited')).toHaveLength(2);
    expect(cells('web').getByText('ollama:big')).toBeTruthy();
    expect(cells('telegram').getAllByText('set for this agent here')).toHaveLength(2);
    expect(cells('telegram').getByText(/leaves this machine/)).toBeTruthy();
    expect(cells('heartbeat').getByText('asks no model')).toBeTruthy();
    expect(screen.getByText('big, small')).toBeTruthy();
  });

  it('names what an administrator pinned for this agent, and the file (H498)', async () => {
    routes['GET /api/admin/agents/friday/config'] = [200, { ...VIEW,
      managed: { source: '/etc/nerva/config.yaml', fields: { llm_policy: 'local', approved_models: ['small'], tools: [] } } }];
    render(<AgentConfig id="friday" />);
    expect(await screen.findByText(/managed by your administrator \(\/etc\/nerva\/config\.yaml\)/)).toBeTruthy();
    expect(screen.getByText('llm_policy: local · approved_models: small · tools: none')).toBeTruthy();
  });

  it('saves a switch for one surface and a model for every surface, and takes them away again', async () => {
    const onChanged = vi.fn();
    render(<AgentConfig id="friday" onChanged={onChanged} />);
    await screen.findByRole('table');
    fireEvent.change(screen.getByLabelText('Set for'), { target: { value: 'telegram' } });
    fireEvent.click(screen.getByText('Turn off'));
    await screen.findByText(/off · Telegram · kept across restarts/);
    fireEvent.change(screen.getByLabelText('Set for'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: ' ollama:small ' } });
    fireEvent.click(screen.getByText('Save model'));
    await screen.findByText(/model saved · every surface/);
    fireEvent.change(screen.getByLabelText('Set for'), { target: { value: 'telegram' } });
    fireEvent.click(screen.getByText('Inherit model'));
    await waitFor(() => expect(puts()).toHaveLength(3));
    expect(puts()).toEqual([
      { updates: { enabled: false }, channel: 'telegram' },
      { updates: { model: 'ollama:small' }, channel: '' },
      { updates: { model: null }, channel: 'telegram' },
    ]);
    expect(Object.values(calls.find((c) => c.method === 'PUT').headers)).toContain('adm');
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(3));
  });

  it('says why the hub refused a model and keeps what was shown', async () => {
    routes['PUT /api/admin/agents/friday'] = [422, { error: 'model_not_approved', detail: 'huge is not on the approved models of friday (agents.yaml): big, small', approved: ['big', 'small'] }];
    render(<AgentConfig id="friday" />);
    await screen.findByRole('table');
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'ollama:huge' } });
    fireEvent.click(screen.getByText('Save model'));
    expect((await screen.findByRole('alert')).textContent).toBe('not saved: huge is not on the approved models of friday (agents.yaml): big, small');
    expect(screen.getByLabelText('Model').value).toBe('ollama:huge');
    expect(cells('web').getByText('ollama:big')).toBeTruthy();
  });

  it('is in the Dossier of an agent, and Jarvis cannot be turned off there', async () => {
    routes['GET /api/admin/agents/friday/config'] = [200, { ...VIEW, always_on: true }];
    render(<Dossier id="friday" onClose={() => {}} onOpen={() => {}} />);
    await screen.findByText(/Always on/);
    expect(screen.queryByText('Turn off')).toBeNull();
  });

  it('asks for nothing until it is opened when the HUD holds no admin token', async () => {
    localStorage.clear();
    render(<AgentConfig id="friday" />);
    expect(calls).toEqual([]);
    fireEvent.click(screen.getByText('Show settings'));
    await screen.findByRole('table');
  });
});
