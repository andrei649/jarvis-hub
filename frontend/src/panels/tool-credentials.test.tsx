// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntegrationsPanel } from './integrations';
import { ToolCredentials, TOOL_CREDENTIALS_PATH } from './tool-credentials';

const row = (id, state, over = {}) => ({ id, tool: id, kind: 'plugin', state, tools: [], plugin: null, affects: [`what ${id} does`],
  optional: false, source: state === 'missing' ? null : 'the encrypted key store', checked_at: null, worked_at: null, ends_at: null,
  means: `${id} means`, next: '', keys: [{ name: `${id.toUpperCase()}_KEY`, source: state === 'missing' ? null : 'the encrypted key store', state }], ...over });

const TOOLS = [
  row('Exa', 'working', { tools: ['web_search'], checked_at: 1766700000 }),
  row('n8n', 'revoked', { means: 'It worked before and the service refuses it now.', next: 'Put a new value for N8N_API_KEY where it is set now.' }),
  row('Spotify', 'expired', { source: 'the saved sign-in', keys: [{ name: 'SPOTIFY_ACCESS_TOKEN', source: null, state: 'missing' }],
    next: 'Connect Spotify in Connect, Integrations, Accounts you sign in to.' }),
  row('Linear', 'missing', { next: 'Save linear_token in the console, Trust, Secrets, under exactly that name.' }),
  row('Balance', 'missing', { optional: true }),
];

function hub(tools) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || 'GET' });
    const answer = String(url).includes(TOOL_CREDENTIALS_PATH) ? { tools } : { integrations: [] };
    return { ok: true, status: 200, json: async () => answer };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Keys and sign-ins of your tools', () => {
  it('shows a revoked and an expired credential first, with what to do, and the missing ones on request', async () => {
    const calls = hub(TOOLS);
    render(<ToolCredentials />);
    const list = await screen.findByRole('list', { name: 'keys and sign-ins of your tools' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(3));
    const items = within(list).getAllByRole('listitem');
    expect(within(items[0]).getByText('revoked')).toBeTruthy();
    expect(within(items[0]).getByText(/Put a new value for N8N_API_KEY/)).toBeTruthy();
    expect(within(items[1]).getByText('expired')).toBeTruthy();
    expect(within(items[1]).getByText('from the saved sign-in')).toBeTruthy();
    expect(within(items[2]).getByText('working')).toBeTruthy();
    expect(within(items[2]).getByText('web_search')).toBeTruthy();
    expect(within(items[2]).getByText(/last answer/)).toBeTruthy();
    expect(screen.getByText('1 working · 2 need attention')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'not set (2)' }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    expect(within(list).getAllByText('not set')).toHaveLength(2);
    expect(within(list).getByText('optional')).toBeTruthy();
    expect(within(list).getByText(/Save linear_token/)).toBeTruthy();
    expect(calls.every((call) => call.method === 'GET' && call.url.includes(TOOL_CREDENTIALS_PATH))).toBe(true);
  });

  it('says so when nothing is wrong, and when the list cannot be read', async () => {
    hub([row('Exa', 'working')]);
    const { unmount } = render(<ToolCredentials />);
    fireEvent.click(await screen.findByRole('button', { name: 'needs attention (0)' }));
    expect(screen.getByText('nothing needs your attention')).toBeTruthy();
    unmount();
    global.fetch = vi.fn(async () => ({ ok: false, status: 403, json: async () => ({ detail: 'no' }) }));
    render(<ToolCredentials />);
    expect(await screen.findByText(/not loaded/)).toBeTruthy();
  });

  it('is on the Integrations page and is read again when the page reloads its keys', async () => {
    const calls = hub(TOOLS);
    render(<IntegrationsPanel />);
    expect(await screen.findByText('KEYS AND SIGN-INS OF YOUR TOOLS')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'State of your keys' })).toBeTruthy();
    const asked = () => calls.filter((call) => call.url.includes(TOOL_CREDENTIALS_PATH)).length;
    await waitFor(() => expect(asked()).toBeGreaterThan(0));
    const before = asked();
    const card = screen.getByText('INTEGRATIONS').closest('section') || document.body;
    fireEvent.click(within(card).getAllByRole('button', { name: /reload|refresh/i })[0]);
    await waitFor(() => expect(asked()).toBeGreaterThan(before));
  });
});
