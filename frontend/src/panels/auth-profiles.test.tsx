// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { AuthProfilesPanel } from '../gap';

const KEY = 'sk-or-typed-secret-0123456789-WXYZ';
const row = (over) => ({ key_id: 'aaaaaaaaaa', key_hint: 'sk-o…', label: '', source: 'environment', state: 'ready',
  reason: null, last_status: null, retry_in_s: 0, remedy: '', ...over });
const pool = (over) => ({ display_name: 'OpenRouter', key_name: 'OPENROUTER_API_KEY', strategy: 'fill_first', size: 2, healthy: 1,
  exhausted: false, removed: 0, error: '', in_use: true, profiles: [
    row({ key_id: 'aaaaaaaaaa', state: 'resting', reason: 'billing', last_status: 402, retry_in_s: 3100, remedy: 'the account is out of credit: add credit' }),
    row({ key_id: 'bbbbbbbbbb', label: 'work account', source: 'added' })], ...over });
const EMPTY = pool({ display_name: 'Google Gemini', size: 0, healthy: 0, profiles: [], in_use: false });
const listing = (pools) => ({ pools, strategies: ['fill_first', 'round_robin', 'least_used', 'random'] });

function hub(answer) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    const r = method === 'GET' ? { status: 200, body: listing({ openrouter: pool({}), gemini: EMPTY }) } : answer(String(url), method, body);
    return { ok: r.status < 400, status: r.status, json: async () => r.body };
  });
  return calls;
}
const writes = (calls) => calls.filter((c) => c.method !== 'GET');
beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Provider key pools (H033, H372)', () => {
  it('says how many keys rest, which one, why, for how long and what to do', async () => {
    hub(() => ({ status: 500, body: {} }));
    render(<AuthProfilesPanel />);
    const card = await screen.findByRole('listitem', { name: 'OpenRouter' });
    expect(within(card).getByText('1 of 2 keys resting')).toBeTruthy();
    const resting = within(card).getByRole('listitem', { name: 'key aaaaaaaaaa' });
    expect(resting.textContent).toContain('out of credit · 52 min');
    expect(resting.textContent).toContain('add credit');
    expect(within(card).getByRole('listitem', { name: 'work account' }).textContent).toContain('ready');
    // A provider without a key is offered in the add form only.
    expect(screen.queryByRole('listitem', { name: 'Google Gemini' })).toBeNull();
    expect(within(screen.getByLabelText('provider')).getByText('Google Gemini · gemini')).toBeTruthy();
    // Not one character of a key, not even the masked hint.
    expect(document.body.textContent).not.toContain('sk-o');
  });

  it('chooses the strategy and uses a resting key again', async () => {
    const calls = hub(() => ({ status: 200, body: { ok: true } }));
    render(<AuthProfilesPanel />);
    fireEvent.change(await screen.findByLabelText('how OpenRouter picks a key'), { target: { value: 'round_robin' } });
    await waitFor(() => expect(writes(calls)).toHaveLength(1));
    fireEvent.click(await screen.findByRole('button', { name: 'use key aaaaaaaaaa again now' }));
    await waitFor(() => expect(writes(calls)).toHaveLength(2));
    expect(writes(calls)).toEqual([
      { url: '/api/llm/auth-profiles/openrouter/strategy', method: 'PUT', body: { strategy: 'round_robin' } },
      { url: '/api/llm/auth-profiles/openrouter/reset', method: 'POST', body: { key_id: 'aaaaaaaaaa' } }]);
  });

  it('removes a key only after a yes, and says where it is still set', async () => {
    const calls = hub(() => ({ status: 200, body: { ok: true, removed: [{ key_id: 'aaaaaaaaaa', still_in: 'environment' }] } }));
    render(<AuthProfilesPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'remove key aaaaaaaaaa' }));
    expect(writes(calls)).toHaveLength(0);
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('still set in .env'));
    expect(writes(calls)).toEqual([{ url: '/api/llm/auth-profiles/openrouter/keys/aaaaaaaaaa', method: 'DELETE', body: undefined }]);
  });

  it('adds a key after the data-policy question and never shows it again', async () => {
    const calls = hub((_u, _m, body) => body.acknowledge_training
      ? { status: 200, body: { ok: true, added: true } }
      : { status: 409, body: { error: 'selection_guard', needs: ['acknowledge_training'],
          guards: [{ guard: 'data_policy', needs: 'acknowledge_training', setting: 'GEMINI_API_KEY', provider: 'gemini', model: '', message: 'the vendor may train on your prompts' }] } });
    render(<AuthProfilesPanel />);
    fireEvent.change(await screen.findByLabelText('provider'), { target: { value: 'gemini' } });
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: KEY } });
    fireEvent.click(screen.getByRole('button', { name: 'add key' }));
    await screen.findByText(/the vendor may train on your prompts/);
    expect(document.body.innerHTML).not.toContain(KEY);
    expect(screen.getByLabelText('API key').value).toBe('');
    fireEvent.click(screen.getByRole('button', { name: 'I understand, add the key' }));
    await screen.findByText('key added; it is never shown again');
    expect(writes(calls).map((c) => c.body)).toEqual([{ value: KEY, label: '' }, { value: KEY, label: '', acknowledge_training: true }]);
    expect(document.body.innerHTML).not.toContain(KEY);
  });

  it.each([['when used', 'no model of this provider answers now'], ['restart', 'restart the hub to use it']])(
    'says so when the model router did not take the change (%s)', async (applied, said) => {
      hub(() => ({ status: 200, body: { ok: true, added: true, removed: [], applied } }));
      render(<AuthProfilesPanel />);
      fireEvent.click(await screen.findByRole('button', { name: 'remove key aaaaaaaaaa' }));
      fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Remove' }));
      await waitFor(() => expect(screen.getByRole('status').textContent).toContain(said));
      fireEvent.change(screen.getByLabelText('provider'), { target: { value: 'openrouter' } });
      fireEvent.change(screen.getByLabelText('API key'), { target: { value: KEY } });
      fireEvent.click(screen.getByRole('button', { name: 'add key' }));
      await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/^key added/));
      expect(screen.getByRole('status').textContent).toContain(said);
    });

  it('says so when the hub refuses a change', async () => {
    const calls = hub(() => ({ status: 403, body: { error: 'kernel_denied', detail: 'kernel denied: halted' } }));
    render(<AuthProfilesPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'use key aaaaaaaaaa again now' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('not done · kernel denied: halted'));
    expect(writes(calls)).toHaveLength(1);
  });
});
