import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntegrationsPanel } from './integrations';
import { TurnFailureNote, type TurnFailure } from '../turn-failure';

const AUTH_URL = 'https://auth.openai.com/api/accounts/authorize?state=synthetic';
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

function hub(handler: (url: string, method: string, body: unknown) => unknown) {
  const calls: Array<{ url: string; method: string; body: unknown }> = [];
  global.fetch = vi.fn(async (input, init = {}) => {
    const url = String(input);
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    if (url.endsWith('/api/admin/integrations')) return reply({ integrations: [], search: {}, video: {} });
    return handler(url, method, body) as ReturnType<typeof reply>;
  }) as unknown as typeof fetch;
  return calls;
}

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.lang = 'en';
});

describe('ChatGPT plan in Integrations', () => {
  it('keeps the owner account and its status request out of the demo', async () => {
    const calls = hub(() => reply({ connected: true }));
    const previous = window.location.href;
    window.history.replaceState({}, '', '?demo=1');
    try {
      render(<IntegrationsPanel />);
      await screen.findByRole('list', { name: 'integrations' });
      expect(screen.queryByRole('listitem', { name: /ChatGPT plan/i })).toBeNull();
      expect(calls.some(call => call.url.includes('/api/admin/chatgpt-plan'))).toBe(false);
    } finally {
      window.history.replaceState({}, '', previous);
    }
  });
  it('appears in all and model views, separated from OpenAI API keys', async () => {
    const calls = hub(() => reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    expect(within(card).getByText(/account connection/i)).toBeTruthy();
    expect(within(card).queryByLabelText(/API key/i)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'models' }));
    expect(screen.getByRole('listitem', { name: /ChatGPT plan/i })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'search' }));
    expect(screen.queryByRole('listitem', { name: /ChatGPT plan/i })).toBeNull();
    expect(calls.some(c => c.url.endsWith('/api/admin/chatgpt-plan') && c.method === 'GET')).toBe(true);
  });

  it('starts only on user action, validates the official authorization URL and hides the link without a cancellation claim', async () => {
    const calls = hub((url, method) => url.endsWith('/connect') && method === 'POST'
      ? reply({ url: AUTH_URL }) : reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    expect(calls.some(c => c.method === 'POST')).toBe(false);
    fireEvent.click(within(card).getByRole('button', { name: 'Continue with ChatGPT' }));
    const link = await within(card).findByRole('link', { name: /open ChatGPT sign-in/i });
    expect(link.getAttribute('href')).toBe(AUTH_URL);
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toContain('noopener');
    expect(link.getAttribute('rel')).toContain('noreferrer');
    expect(calls.find(c => c.url.endsWith('/connect'))?.body).toEqual({});
    fireEvent.click(within(card).getByRole('button', { name: 'Hide sign-in link' }));
    expect(within(card).queryByRole('link', { name: /open ChatGPT sign-in/i })).toBeNull();
  });

  it('rejects an off-host authorization URL without opening a link', async () => {
    hub((url) => url.endsWith('/connect') ? reply({ url: 'https://example.test/api/accounts/authorize' }) : reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Continue with ChatGPT' }));
    expect(await within(card).findByRole('status')).toHaveProperty('textContent', expect.stringMatching(/sign-in link unavailable/i));
    expect(within(card).queryByRole('link')).toBeNull();
  });

  it('refreshes connection explicitly, lists models in backend order, then disconnects', async () => {
    let connected = false;
    const calls = hub((url, method) => {
      if (url.endsWith('/models')) return reply({ models: [
        { slug: 'first', display_name: 'First' }, { slug: 'second', display_name: 'Second' },
      ] });
      if (url.endsWith('/disconnect') && method === 'POST') { connected = false; return reply({}); }
      return reply({ connected });
    });
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    await within(card).findByText(/not connected/i);
    connected = true;
    fireEvent.click(within(card).getByRole('button', { name: /Refresh connection/i }));
    await within(card).findByText(/connected/i);
    expect(calls.some(c => c.url.endsWith('/models'))).toBe(false);
    fireEvent.click(within(card).getByRole('button', { name: /Show available models/i }));
    const models = await within(card).findByRole('list', { name: /available models/i });
    expect(within(models).getAllByRole('listitem').map(node => node.querySelector('span')?.textContent))
      .toEqual(['First (first)', 'Second (second)']);
    fireEvent.click(within(card).getByRole('button', { name: /Disconnect/i }));
    await within(card).findByText(/not connected/i);
    expect(within(card).getByRole('status').textContent).toMatch(/removed from this hub/i);
    expect(within(card).queryByRole('list', { name: /available models/i })).toBeNull();
    expect(calls.find(c => c.url.endsWith('/disconnect'))?.body).toEqual({});
  });

  it('ignores a connect response after cancellation and a model response after disconnect', async () => {
    let finishConnect!: (value: unknown) => void;
    let finishModels!: (value: unknown) => void;
    let connected = false;
    hub((url) => {
      if (url.endsWith('/connect')) return new Promise(resolve => { finishConnect = resolve; });
      if (url.endsWith('/models')) return new Promise(resolve => { finishModels = resolve; });
      if (url.endsWith('/disconnect')) { connected = false; return reply({}); }
      return reply({ connected });
    });
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Continue with ChatGPT' }));
    fireEvent.click(within(card).getByRole('button', { name: 'Cancel' }));
    finishConnect(reply({ url: AUTH_URL }));
    await waitFor(() => expect(within(card).queryByRole('link')).toBeNull());
    connected = true;
    fireEvent.click(within(card).getByRole('button', { name: /Refresh connection/i }));
    await within(card).findByText(/connected/i);
    fireEvent.click(within(card).getByRole('button', { name: /Show available models/i }));
    fireEvent.click(within(card).getByRole('button', { name: /Disconnect/i }));
    finishModels(reply({ models: [{ slug: 'late', display_name: 'Late' }] }));
    await within(card).findByText(/not connected/i);
    expect(within(card).queryByText('Late')).toBeNull();
  });

  it('uses Romanian text when HUD language changes', async () => {
    hub(() => reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    document.documentElement.lang = 'ro';
    await within(card).findByRole('button', { name: /Continuă cu ChatGPT/i });
    expect(within(card).getByText(/conectare cont/i)).toBeTruthy();
    expect(screen.getByRole('listitem', { name: /plan ChatGPT/i })).toBeTruthy();
  });

  it('reports a refused sign-in without claiming a connection or offering an external link', async () => {
    hub((url) => url.endsWith('/connect') ? reply({ detail: 'unavailable' }, 409) : reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Continue with ChatGPT' }));
    expect(await within(card).findByRole('status')).toHaveProperty('textContent', expect.stringMatching(/sign-in could not start/i));
    expect(within(card).getByText('not connected')).toBeTruthy();
    expect(within(card).queryByRole('link')).toBeNull();
  });

  it('explains the local-hub requirement with the current port', async () => {
    hub(url => url.endsWith('/connect') ? reply({ detail: 'chatgpt_requires_local_hub' }, 403) : reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Continue with ChatGPT' }));
    const message = await within(card).findByRole('status');
    expect(message.textContent).toContain('127.0.0.1');
    if (window.location.port) expect(message.textContent).toContain(window.location.port);
    expect(message.textContent).toMatch(/hub machine/i);
    expect(within(card).queryByRole('link')).toBeNull();
  });

  it('drops a pending sign-in when filtering unmounts the account card', async () => {
    let finishConnect!: (value: unknown) => void;
    hub(url => url.endsWith('/connect')
      ? new Promise(resolve => { finishConnect = resolve; }) : reply({ connected: false }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Continue with ChatGPT' }));
    fireEvent.click(screen.getByRole('button', { name: 'search' }));
    finishConnect(reply({ url: AUTH_URL }));
    fireEvent.click(screen.getByRole('button', { name: 'models' }));
    const fresh = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    expect(within(fresh).queryByRole('link')).toBeNull();
    expect(within(fresh).getByText('not connected')).toBeTruthy();
  });

  it('asks for an exact ChatGPT model choice and handles the normal consent guard', async () => {
    const calls = hub((url, method, body: any) => {
      if (url.endsWith('/models')) return reply({ models: [{ slug: 'gpt-synthetic', display_name: 'Synthetic GPT' }] });
      if (url.endsWith('/select') && method === 'POST') return body.acknowledge_training
        ? reply({ model: 'gpt-synthetic' })
        : reply({ error: 'selection_guard', needs: ['acknowledge_training'], guards: [{
          guard: 'data_policy', needs: 'acknowledge_training', provider: 'chatgpt-plan', model: 'gpt-synthetic',
          message: 'Your messages go to ChatGPT', detail: {},
        }] }, 409);
      return reply({ connected: true });
    });
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Show available models' }));
    fireEvent.click(await within(card).findByRole('button', { name: 'Choose gpt-synthetic for chat' }));
    const dialog = within(card).getByRole('dialog', { name: /Use ChatGPT plan for chat/i });
    expect(within(dialog).getByText('Provider: ChatGPT plan')).toBeTruthy();
    expect(within(dialog).getByText('Model: gpt-synthetic')).toBeTruthy();
    expect(within(dialog).getByRole('link', { name: /Check ChatGPT usage/i }).getAttribute('href'))
      .toBe('https://chatgpt.com/settings/usage');
    expect(calls.some(c => c.url.endsWith('/select'))).toBe(false);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm chat model' }));
    await within(dialog).findByText('Your messages go to ChatGPT');
    expect(calls.filter(c => c.url.endsWith('/select')).map(c => c.body)).toEqual([{ model: 'gpt-synthetic' }]);
    fireEvent.click(within(dialog).getByRole('button', { name: 'I understand, use this model' }));
    await within(card).findByText(/gpt-synthetic selected for chat/i);
    expect(calls.filter(c => c.url.endsWith('/select')).map(c => c.body)).toEqual([
      { model: 'gpt-synthetic' }, { model: 'gpt-synthetic', acknowledge_training: true },
    ]);
    expect(within(card).queryByRole('dialog')).toBeNull();
    expect(within(card).getByText(/prior turns still require separate consent/i)).toBeTruthy();
  });

  it('keeps the choice open after a failed selection and never claims use', async () => {
    hub(url => url.endsWith('/models')
      ? reply({ models: [{ slug: 'gpt-synthetic', display_name: 'Synthetic GPT' }] })
      : url.endsWith('/select') ? reply({ error: 'connection_changed' }, 409)
        : reply({ connected: true }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    fireEvent.click(within(card).getByRole('button', { name: 'Show available models' }));
    fireEvent.click(await within(card).findByRole('button', { name: 'Choose gpt-synthetic for chat' }));
    const dialog = within(card).getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm chat model' }));
    await within(dialog).findByRole('status');
    expect(within(card).queryByText(/selected for chat/i)).toBeNull();
    expect(within(dialog).getByText('Model: gpt-synthetic')).toBeTruthy();
  });

  it('shows only a backend-confirmed selected model after reload', async () => {
    hub(() => reply({ connected: true, selected_model: 'gpt-synthetic' }));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    expect(await within(card).findByText('Selected for chat: gpt-synthetic')).toBeTruthy();
  });

  it('names the connected account, says when ChatGPT ended the sign-in, and starts the next one from there', async () => {
    let status: Record<string, unknown> = { connected: true, account: 'owner@example.invalid', selected_model: 'first' };
    hub(() => reply(status));
    render(<IntegrationsPanel />);
    const card = await screen.findByRole('listitem', { name: /ChatGPT plan/i });
    expect(await within(card).findByText('owner@example.invalid')).toBeTruthy();
    expect(within(card).queryByRole('alert')).toBeNull();
    status = { connected: false, account: 'owner@example.invalid', ended: true };
    fireEvent.click(within(card).getByRole('button', { name: /Refresh connection/i }));
    expect((await within(card).findByRole('alert')).textContent).toMatch(/ended this sign-in.*sign in again/i);
    expect(within(card).getByRole('button', { name: 'Continue with ChatGPT' })).toBeTruthy();
    expect(within(card).queryByText(/Selected for chat/)).toBeNull();
  });

  it('says why there is no sign-in for a Claude plan, with the rule and what to use instead', async () => {
    hub(() => reply({ connected: false }));
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Claude plan, not available' });
    expect(row.textContent).toMatch(/Anthropic does not permit other apps.*Use an Anthropic API key/);
    expect(within(row).getByRole('link').getAttribute('href')).toBe('https://code.claude.com/docs/en/legal-and-compliance');
    expect(within(row).queryByRole('button')).toBeNull();
  });

  it('tells a chat that lost the sign-in to sign in again, never to replace a key, in both languages', () => {
    const failure: TurnFailure = { code: 'auth', source: 'provider', title: 'Your ChatGPT sign-in has ended', action: 'Sign in again.',
      provider: 'chatgpt-plan', model: 'first', status: null, retryable: false, retry_after: null, billing_url: null };
    const { rerender, container } = render(<TurnFailureNote failure={failure} lang="en" />);
    expect(container.textContent).toContain('Your ChatGPT sign-in has ended. Sign in again.');
    rerender(<TurnFailureNote failure={failure} lang="ro" />);
    expect(container.textContent).toMatch(/Conectează-te din nou/);
    expect(container.textContent).not.toMatch(/Înlocuiește cheia/);
    rerender(<TurnFailureNote failure={{ ...failure, status: 401 }} lang="ro" />);
    expect(container.textContent).toMatch(/Nerva reînnoiește întâi conectarea/);
  });
});
