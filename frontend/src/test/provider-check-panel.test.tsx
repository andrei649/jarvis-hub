// @ts-nocheck
/* H380 — the owner asks each cloud provider whether its key works; nothing is probed
   until asked; a failing key, a throttled re-check and a refused request are shown. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { PROBE_PATH, ProviderCheckPanel } from '../panels/provider-check';
import { CONSOLE_PANELS } from '../console-routes';

let calls;
let replies;

function reply(status, data) {
  return { ok: status < 400, status, json: async () => data, text: async () => JSON.stringify(data) };
}

const ROWS = [
  { provider: 'anthropic', display_name: 'Anthropic Claude', verdict: 'ok', working: true, models: 7, status_code: 200 },
  { provider: 'gemini', display_name: 'Google Gemini', verdict: 'auth_failed', working: false, models: null, status_code: 400 },
  { provider: 'xai', display_name: 'xAI Grok', verdict: 'not_configured', working: false, models: null },
  { provider: 'openrouter', display_name: 'OpenRouter', verdict: 'error', working: false, status_code: 500 },
  { provider: 'openai-compatible', display_name: 'Custom', verdict: 'no_listing', working: false, models: 0, status_code: 404 },
];

beforeEach(() => {
  cleanup();
  calls = [];
  replies = [() => reply(200, { providers: ROWS })];
  global.fetch = vi.fn(async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : undefined });
    const next = replies.length > 1 ? replies.shift() : replies[0];
    return next();
  });
});

describe('ProviderCheckPanel — H380', () => {
  it('probes nothing until asked, then shows each verdict', async () => {
    render(<ProviderCheckPanel />);
    expect(calls).toHaveLength(0);
    fireEvent.click(screen.getByText('check all providers'));
    await waitFor(() => expect(screen.getByText('key works')).toBeTruthy());
    expect(calls[0].url.endsWith(PROBE_PATH)).toBe(true);
    expect(calls[0].body).toEqual({ force: false, report: true });
    expect(screen.getByText('7 model(s)')).toBeTruthy();
    expect(screen.getByText('key rejected')).toBeTruthy();                // Gemini refuses a bad key with a 400
    expect(screen.getByText('HTTP 400')).toBeTruthy();
    expect(screen.getByText('no key set')).toBeTruthy();
    expect(screen.getByText('HTTP 500')).toBeTruthy();
    expect(screen.getByText('key not verified (nothing at this URL)')).toBeTruthy();
    expect(screen.getByText('HTTP 404')).toBeTruthy();
    expect(screen.queryByText('0 model(s)')).toBeNull();
    expect(screen.queryByLabelText('re-check xai')).toBeNull();          // nothing to re-check
    expect(screen.getByText('3 failing')).toBeTruthy();
  });

  it('re-checks one provider with force and says when it was throttled', async () => {
    render(<ProviderCheckPanel />);
    fireEvent.click(screen.getByText('check all providers'));
    await waitFor(() => expect(screen.getByLabelText('re-check gemini')).toBeTruthy());
    replies = [() => reply(200, { providers: [{ ...ROWS[1], verdict: 'ok', working: true, models: 3, throttled: true, cached: true }] })];
    fireEvent.click(screen.getByLabelText('re-check gemini'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('checked moments ago; showing that result'));
    expect(calls[1].body).toEqual({ force: true, provider: 'gemini', report: true });
    expect(screen.getByText('3 model(s)')).toBeTruthy();
    expect(screen.getAllByText('key works')).toHaveLength(2);
    expect(screen.getByText('2 failing')).toBeTruthy();
  });

  it('names every key of the report, what went wrong and what to do (H008)', async () => {
    const row = (extra) => ({ table: 'model', key_index: 1, key_count: 1, working: false, message: '', action: '', ...extra });
    const pool = [
      row({ provider: 'anthropic', display_name: 'Anthropic Claude', key_name: 'ANTHROPIC_API_KEYS', key_count: 2, verdict: 'ok', state: 'working', working: true, models: 7 }),
      row({ provider: 'anthropic', display_name: 'Anthropic Claude', key_name: 'ANTHROPIC_API_KEYS', key_index: 2, key_count: 2, verdict: 'auth_failed', state: 'failed', status_code: 401,
        message: 'the provider rejected the key (HTTP 401)', action: 'put a new key in ANTHROPIC_API_KEYS' }),
    ];
    replies = [() => reply(200, { providers: [
      ...pool,
      row({ provider: 'alibaba', display_name: 'Alibaba', key_name: 'DASHSCOPE_API_KEY', verdict: 'not_checkable', state: 'not_checkable',
        message: 'DASHSCOPE_API_KEY is also read by alibaba-cn, so it was not sent' }),
      row({ table: 'search', provider: 'exa', display_name: 'Exa', key_name: 'EXA_API_KEY', verdict: 'not_proven', state: 'unverified', status_code: 403,
        message: 'the service neither accepted the key nor said it is wrong (HTTP 403)' }),
      row({ table: 'voice', provider: 'elevenlabs', display_name: 'ElevenLabs', key_name: 'ELEVENLABS_API_KEY', verdict: 'malformed_key', state: 'failed',
        message: 'the saved key contains a character that no key has, so it was not sent', action: 'put a new key in ELEVENLABS_API_KEY' }),
      row({ provider: 'xai', display_name: 'xAI Grok', verdict: 'not_configured', state: 'not_configured', message: 'no key is set (XAI_API_KEY)' }),
      row({ provider: 'ollama', display_name: 'Ollama', verdict: 'not_cloud', state: 'no_key_needed' }),
    ] })];
    render(<ProviderCheckPanel />);
    fireEvent.click(screen.getByText('check all providers'));
    await waitFor(() => expect(screen.getByText('ANTHROPIC_API_KEYS · key 2 of 2')).toBeTruthy());
    expect(screen.getByText('the provider rejected the key (HTTP 401). To do: put a new key in ANTHROPIC_API_KEYS.')).toBeTruthy();
    expect(screen.getByText(/also read by alibaba-cn/)).toBeTruthy();
    expect(screen.getByText('key not verified')).toBeTruthy();
    expect(screen.getByText('key is not usable')).toBeTruthy();
    expect(screen.getByText(/a character that no key has, so it was not sent. To do: put a new key in ELEVENLABS_API_KEY/)).toBeTruthy();
    expect(screen.getByText('2 without a key')).toBeTruthy();
    expect(screen.getByText('2 failing')).toBeTruthy();                    // a named or unproven row is not a failure
    expect(screen.queryByLabelText('re-check alibaba')).toBeNull();
    expect(screen.queryByLabelText('re-check exa')).toBeNull();
    // Both rows of the pool are replaced by the answer to one re-check.
    replies = [() => reply(200, { providers: [{ ...pool[0], models: 9 }, { ...pool[1], verdict: 'ok', state: 'working', working: true, models: 8 }] })];
    fireEvent.click(screen.getByLabelText('re-check anthropic (key 2)'));
    await waitFor(() => expect(screen.getByText('8 model(s)')).toBeTruthy());
    expect(screen.getByText('9 model(s)')).toBeTruthy();
    expect(screen.getAllByText('Anthropic Claude')).toHaveLength(2);
    expect(screen.getByText('Alibaba')).toBeTruthy();
    expect(screen.getByText('1 failing')).toBeTruthy();
  });

  it('tells a limited key and a key that another row judged from a failed one (H008)', async () => {
    const row = (extra) => ({ table: 'model', key_index: 1, key_count: 1, key_name: 'OPENAI_API_KEY', working: false, message: '', action: '', ...extra });
    replies = [() => reply(200, { providers: [
      row({ provider: 'openai-responses', display_name: 'OpenAI Responses', verdict: 'listing_denied', state: 'unverified', status_code: 403,
        message: 'the provider knows the key, but the key may not list models (HTTP 403)', action: 'the first message sent through it is the test' }),
      row({ provider: 'openai-compatible', display_name: 'Custom', verdict: 'same_key', state: 'same_key', message: 'The same key goes to the same address' }),
      row({ table: 'search', provider: 'brave-free', display_name: 'Brave', key_name: 'BRAVE_SEARCH_API_KEY', verdict: 'ok', state: 'working', working: true,
        message: 'the service accepted the key', action: 'run one search' }),
    ] })];
    render(<ProviderCheckPanel />);
    fireEvent.click(screen.getByText('check all providers'));
    await waitFor(() => expect(screen.getByText('key not verified (it may not list models)')).toBeTruthy());
    expect(screen.getByText(/may not list models \(HTTP 403\). To do: the first message/)).toBeTruthy();
    expect(screen.getByText('same key')).toBeTruthy();
    expect(screen.queryByLabelText('re-check openai-compatible')).toBeNull();
    expect(screen.getByText('the service accepted the key. To do: run one search.')).toBeTruthy();
    expect(screen.queryByText(/failing/)).toBeNull();
  });

  it('shows a refused request and is an admin console panel', async () => {
    replies = [() => reply(403, { detail: 'admin token required' })];
    render(<ProviderCheckPanel />);
    fireEvent.click(screen.getByText('check all providers'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('not checked'));
    expect(CONSOLE_PANELS.find((p) => p.component === 'ProviderCheckPanel')?.group).toBe('Admin');
  });
});
