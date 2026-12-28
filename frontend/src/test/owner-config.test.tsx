// @ts-nocheck
/* H268 / H632 — Settings → Configuration: one box that sets any name the hub declares (a
   key, a channel's setting, a variable), says whether it needs a restart, asks for the
   consent the hub asks for, never keeps a typed secret on screen, and shows where each
   value comes from. fetch is mocked with the shapes of agents/core/routers/owner_config.py. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { SettingsPanel } from '../gap';

const TYPED = 'typed-synthetic-key-0123456789';
const NAMES = [
  { name: 'EXA_API_KEY', lane: 'provider_key', secret: true, set: false, source: null, restart_required: false, applies: 'in effect now', purpose: 'Exa API key', choices: [] },
  { name: 'GEMINI_API_KEY', lane: 'provider_key', secret: true, set: false, source: null, restart_required: false, applies: 'in effect now', purpose: 'Gemini API key', choices: [] },
  { name: 'NERVA_LOG_LEVEL', lane: 'env_file', secret: false, set: true, value: 'info', source: 'the data-home .env', restart_required: true, applies: 'restart the hub to apply it', purpose: 'Log level', choices: ['info', 'debug'] },
  { name: 'NERVA_PORT', lane: 'env_file', secret: false, set: false, value: null, source: null, restart_required: true, applies: 'restart the hub to apply it', purpose: 'Port', choices: [] },
];
const MAP = {
  map: { setting_sources: [], kinds: [], rules: [],
    variable_sources: [{ id: 'managed', label: "your administrator's .env" }, { id: 'process', label: 'the process environment' }],
    files: [{ id: 'soul', group: 'instructions', name: 'Persona (SOUL.md)', where: '<data home>/souls/<agent>/SOUL.local.md', holds: 'who one agent is', written_by: 'you', read_when: 'at start' }] },
  effective: { profile: 'work', managed: { active: false, writes: 'allowed' }, pending_restart: [], unread: ['NERVA_PROT'],
    settings: [{ name: 'llm.ollama_url', value: 'http://a', supplied_by: 'the settings store', applies: '', outranked_by: 'NERVA_OLLAMA_URL' }],
    variables: [{ name: 'EXA_API_KEY', supplied_by: 'the encrypted key store', also_set_in: ['the repo .env'], applies: '' }],
    files: [{ name: 'persona of jarvis', in_use: '<data home>/souls/jarvis/SOUL.local.md' }] },
};

let calls;
let answer;
let pending;
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });

beforeEach(() => {
  cleanup();
  try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'admin-secret'); } catch { /* ignore */ }
  calls = [];
  pending = [];
  answer = () => reply(200, { ok: true });
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = String(url).replace(/^https?:\/\/[^/]+/, '');
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    if (method !== 'GET') calls.push({ method, url: u, body });
    if (u === '/api/admin/settings') return reply(200, { plugins: [{ key: 'weather', value: true, default: true, source: 'default', label: 'Weather', kind: 'toggle' }] });
    if (u === '/api/admin/config/names') return reply(200, { names: NAMES, pending_restart: pending });
    if (u === '/api/admin/config/map') return reply(200, MAP);
    if (method !== 'GET') return answer(u, body);
    return reply(404, { error: 'unexpected' });
  });
});

async function open() {
  render(<SettingsPanel />);
  fireEvent.click(screen.getByRole('tab', { name: 'Configuration' }));
  return waitFor(() => expect(document.querySelectorAll('datalist#owner-config-names option').length).toBe(4));
}
const name = () => screen.getByLabelText('name to change');
const value = () => screen.getByLabelText('new value');

describe('Settings → Configuration', () => {
  it('sets a key as a password, clears it from the screen and says it is in effect', async () => {
    answer = () => reply(200, { ok: true, name: 'EXA_API_KEY', secret: true, changed: true, stored_in: 'the encrypted key store', restart_required: false, applies: 'in effect now' });
    await open();
    fireEvent.change(name(), { target: { value: 'EXA_API_KEY' } });
    expect(value().type).toBe('password');
    fireEvent.change(value(), { target: { value: TYPED } });
    fireEvent.click(screen.getByRole('button', { name: 'set' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/EXA_API_KEY set in the encrypted key store · in effect now/));
    expect(calls[0]).toEqual({ method: 'PUT', url: '/api/admin/config/value', body: { name: 'EXA_API_KEY', value: TYPED } });
    expect(value().value).toBe('');
    expect(document.body.innerHTML).not.toContain(TYPED);
  });

  it('hides what is typed for a name it does not know, which may be a secret', async () => {
    await open();
    fireEvent.change(name(), { target: { value: 'EXA_API_KEYS' } });
    expect(value().type).toBe('password');
  });

  it('offers the choices of a variable and lists what waits for a restart', async () => {
    answer = () => { pending = ['NERVA_LOG_LEVEL']; return reply(200, { ok: true, name: 'NERVA_LOG_LEVEL', secret: false, value: 'debug', changed: true, stored_in: 'the data-home .env', restart_required: true, applies: 'restart the hub to apply it' }); };
    await open();
    fireEvent.change(name(), { target: { value: 'NERVA_LOG_LEVEL' } });
    expect(value().tagName).toBe('SELECT');
    fireEvent.change(value(), { target: { value: 'debug' } });
    fireEvent.click(screen.getByRole('button', { name: 'set' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/restart the hub to apply it/));
    await waitFor(() => expect(screen.getByTestId('pending-restart').textContent).toMatch(/NERVA_LOG_LEVEL/));
  });

  it('shows the hub reason and the closest name when a name is refused', async () => {
    answer = () => reply(404, { error: 'undeclared', detail: 'NERVA_PROT is not a variable this build declares — did you mean NERVA_PORT?', did_you_mean: 'NERVA_PORT' });
    await open();
    fireEvent.change(name(), { target: { value: 'NERVA_PROT' } });
    fireEvent.change(value(), { target: { value: '9000' } });
    fireEvent.click(screen.getByRole('button', { name: 'set' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/NERVA_PROT is not a variable this build declares/));
    fireEvent.click(screen.getByRole('button', { name: 'use NERVA_PORT' }));
    expect(name().value).toBe('NERVA_PORT');
  });

  it('asks for the consent the hub asks for and sends it with the same value', async () => {
    answer = (u, body) => (body.acknowledge_training
      ? reply(200, { ok: true, name: 'GEMINI_API_KEY', secret: true, changed: true, stored_in: 'the encrypted key store', restart_required: false, applies: 'in effect now' })
      : reply(409, { error: 'selection_guard', detail: 'the vendor may train on your prompts', needs: ['acknowledge_training'], guards: [] }));
    await open();
    fireEvent.change(name(), { target: { value: 'GEMINI_API_KEY' } });
    fireEvent.change(value(), { target: { value: TYPED } });
    fireEvent.click(screen.getByRole('button', { name: 'set' }));
    await waitFor(() => expect(screen.getByText(/may train on your prompts/)).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'I understand, set it' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/in effect now/));
    expect(calls[1].body).toEqual({ name: 'GEMINI_API_KEY', value: TYPED, acknowledge_training: true });
  });

  it('does not send a consent given for one name with another', async () => {
    answer = () => reply(409, { error: 'selection_guard', detail: 'the vendor may train on your prompts', needs: ['acknowledge_training'], guards: [] });
    await open();
    fireEvent.change(name(), { target: { value: 'GEMINI_API_KEY' } });
    fireEvent.change(value(), { target: { value: TYPED } });
    fireEvent.click(screen.getByRole('button', { name: 'set' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'I understand, set it' })).toBeTruthy());
    fireEvent.change(name(), { target: { value: 'EXA_API_KEY' } });
    expect(screen.queryByRole('button', { name: 'I understand, set it' })).toBeNull();
    expect(value().value).toBe('');
  });

  it('takes a value out on a second step', async () => {
    answer = () => reply(200, { ok: true, name: 'NERVA_LOG_LEVEL', secret: false, changed: true, stored_in: 'the data-home .env', restart_required: true, applies: 'restart the hub to apply it' });
    await open();
    fireEvent.change(name(), { target: { value: 'NERVA_LOG_LEVEL' } });
    fireEvent.click(screen.getByRole('button', { name: 'take out' }));
    expect(calls).toEqual([]);
    fireEvent.click(await screen.findByRole('button', { name: 'confirm take out' }));
    await waitFor(() => expect(calls).toEqual([{ method: 'POST', url: '/api/admin/config/unset', body: { name: 'NERVA_LOG_LEVEL' } }]));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/taken out of the data-home \.env/));
  });

  it('reloads what was written outside the hub and says what moved', async () => {
    answer = () => reply(200, { ok: true, changed: ['EXA_API_KEY'], removed: ['NERVA_PORT'], count: 2, needs_restart: ['NERVA_HARDENED'], unread: ['the data-home .env'] });
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'reload files and keys' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/2 values reloaded.*EXA_API_KEY.*NERVA_PORT.*not read again.*the data-home .env.*NERVA_HARDENED/));
    expect(calls).toEqual([{ method: 'POST', url: '/api/admin/config/reload', body: {} }]);
  });

  it('sends a setting as it was typed and does not call a change set that waits for approval', async () => {
    answer = () => reply(202, { ok: true, name: 'retention.enabled', changed: false, pending: 7, gated: ['retention.enabled'], restart_required: false, applies: 'not changed yet: it waits for your approval in Approvals' });
    await open();
    fireEvent.change(name(), { target: { value: 'retention.enabled' } });
    fireEvent.change(value(), { target: { value: 'on' } });
    fireEvent.click(screen.getByRole('button', { name: 'set' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('retention.enabled · not changed yet: it waits for your approval in Approvals'));
    expect(calls[0].body).toEqual({ name: 'retention.enabled', value: 'on' });
  });

  it('shows the profile, the source of each value, a misspelled name and which file is read when', async () => {
    await open();
    const view = await screen.findByTestId('effective-config');
    for (const text of ['profile work', 'the encrypted key store', 'also in the repo .env', 'NERVA_OLLAMA_URL is set and wins', 'NERVA_PROT', '<data home>/souls/jarvis/SOUL.local.md']) {
      expect(view.textContent).toContain(text);
    }
    expect(within(view).getByText(/at start/)).toBeTruthy();
    expect(screen.getByRole('link', { name: /every source/ }).getAttribute('href')).toMatch(/configuration/);
  });

  it('the settings save says which of the saved values need a restart', async () => {
    answer = () => reply(200, { ok: true, updated: 1, category: 'plugins', restart_required: ['plugins.weather'] });
    render(<SettingsPanel />);
    fireEvent.click(await screen.findByRole('checkbox'));
    fireEvent.click(screen.getByText(/save 1 change/));
    await waitFor(() => expect(screen.getByTestId('restart-required').textContent).toMatch(/restart the hub to apply: plugins\.weather/));
  });

  it('a value that is saved as it was at the start is taken off the list of what waits for a restart', async () => {
    const answers = [{ restart_required: ['plugins.weather'] }, {}];
    answer = () => reply(200, { ok: true, updated: 1, category: 'plugins', ...answers.shift() });
    render(<SettingsPanel />);
    fireEvent.click(await screen.findByRole('checkbox'));
    fireEvent.click(screen.getByText(/save 1 change/));
    await waitFor(() => expect(screen.getByTestId('restart-required').textContent).toMatch(/plugins\.weather/));
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(await screen.findByText(/save 1 change/));
    await waitFor(() => expect(screen.queryByTestId('restart-required')).toBeNull());
  });

  it('the settings save says when the other saved values count, in the hub\'s own words', async () => {
    const applies = { 'plugins.weather': { when: 'now', text: 'in effect now' },
      'llm.channel_tools': { when: 'next_message', text: 'a tool taken away is refused from its next call on' },
      'general.timezone': { when: 'restart', text: 'restart the hub to apply it' } };
    answer = () => reply(200, { ok: true, updated: 1, category: 'plugins', applies });
    render(<SettingsPanel />);
    fireEvent.click(await screen.findByRole('checkbox'));
    fireEvent.click(screen.getByText(/save 1 change/));
    await waitFor(() => expect(screen.getByTestId('when-it-counts').textContent)
      .toBe('plugins.weather: in effect nowllm.channel_tools: a tool taken away is refused from its next call on'));
  });
});
