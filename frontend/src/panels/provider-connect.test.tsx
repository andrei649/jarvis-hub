// @ts-nocheck
/* H158 / H208 — the Integrations page: one place to connect and revoke every provider, and
   the proof that the model in use sends the key or address just saved. */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntegrationsPanel } from './integrations';

const BASE = '/api/admin/integrations';
const key = (over = {}) => ({ names: ['OPENROUTER_API_KEY'], name: 'OPENROUTER_API_KEY', set: false, source: null, hint: null,
  editable: true, own: true, shared_with: [], ...over });
const item = (over = {}) => ({ id: 'model.openrouter', kind: 'model', name: 'openrouter', display_name: 'OpenRouter', origin: 'native',
  status: 'not_set_up', key: key(), selectable: true, selected: false, choice_editable: true, models: ['a/b'], last_test: null,
  key_page: 'https://openrouter.ai/settings/keys', used: '',
  facts: { host: 'openrouter.ai', host_country: null, data_policy: 'unknown', data_policy_note: '', price_known: 'no', price_note: 'none', receives: 'your conversations' }, ...over });
const VOICE = item({ id: 'voice.elevenlabs', kind: 'voice', name: 'elevenlabs', display_name: 'ElevenLabs', selectable: false, models: [],
  key: key({ names: ['ELEVENLABS_API_KEY'], name: 'ELEVENLABS_API_KEY' }), used: 'used by a voice set to ElevenLabs' });
const SAVED = item({ status: 'active', selected: true, key: key({ set: true, source: 'hub', hint: '…1111' }) });
const route = (over = {}) => ({ id: 'cloud', provider: 'openrouter', name: 'OpenRouter', model: 'a/b', host: 'openrouter.ai', ready: true, problem: '',
  when: 'Chats use it for every agent that may use the cloud.', key: { kind: 'key', name: 'OPENROUTER_API_KEY', hint: '…1111' }, last_proof: null, ...over });
const server = (over = {}) => ({ key: 'lm_studio_url', name: 'LM Studio', url: 'http://localhost:1234', default: 'http://localhost:1234',
  variable: 'JARVIS_LM_STUDIO_URL', source: 'setting', answers: false, ...over });
const ACCOUNTS = { gmail: { connected: true, configured: true, needs: [], auth_url: null }, calendar: { connected: true, configured: true, needs: [], auth_url: null },
  spotify: { connected: false, configured: false, needs: ['SPOTIFY_CLIENT_ID'], auth_url: 'https://accounts.spotify.com/authorize?client_id=' } };

/** A hub whose state the test changes; *extra* answers first. */
function hub(state, extra = () => undefined) {
  const calls = [];
  global.fetch = vi.fn(async (input, init = {}) => {
    const url = String(input); const method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    const answer = extra(url, method, body) || (
      url === BASE ? { body: { integrations: state.items || [], in_use: state.routes || [], local: state.local || [], apps: state.apps || {},
        fallbacks: state.fallbacks || [], search: {}, video: {} } }
        : url === '/api/oauth/status' ? { body: state.accounts || {} }
          : url.startsWith('/api/oauth/nous/status') ? { body: { authenticated: false, usable: false } }
            : url === '/api/admin/chatgpt-plan' ? { body: { connected: false } }
              : { body: { endpoints: [] } });
    const status = answer.status || 200;
    return { ok: status < 400, status, json: async () => answer.body };
  });
  return calls;
}

beforeEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); localStorage.clear(); document.documentElement.lang = 'en'; });

describe('the model in use, and its proof', () => {
  it('says which model answers, with which key, and proves it on request', async () => {
    const state = { items: [SAVED], routes: [route()] };
    const proof = { ok: true, verdict: 'proven', message: 'The request for a/b went to openrouter.ai with the saved key (OPENROUTER_API_KEY), and OpenRouter answered.',
      at: 1, input_tokens: 20, output_tokens: 2, cost_usd: 0.000004 };
    const calls = hub(state, (url, method) => {
      if (url !== `${BASE}/proof`) return undefined;
      state.routes = [route({ last_proof: proof })];
      return { body: { proof, in_use: state.routes } };
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'OpenRouter' });
    expect(row.textContent).toContain('a/b');
    expect(row.textContent).toContain('key: OPENROUTER_API_KEY (…1111)');
    expect(within(row).queryByText('proven')).toBeNull();
    fireEvent.click(within(row).getByRole('button', { name: 'send a test message to OpenRouter' }));
    expect(await within(row).findByText('proven')).toBeTruthy();
    expect(row.textContent).toContain('with the saved key (OPENROUTER_API_KEY)');
    expect(row.textContent).toContain('20 tokens in, 2 out');
    expect(calls.find((c) => c.url === `${BASE}/proof`)).toMatchObject({ method: 'POST', body: { route: 'cloud' } });
  });

  it('shows why nothing was sent, and does not offer a check where nothing can answer', async () => {
    hub({ routes: [route(), route({ id: 'local', provider: 'ollama', name: 'Ollama', ready: false, problem: 'It does not answer.', key: { kind: 'none', name: '', hint: null } })] },
      (url) => (url === `${BASE}/proof` ? { status: 409, body: { error: 'not_allowed', detail: 'The setting llm.cloud_fallback is "never".' } } : undefined));
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'OpenRouter' });
    fireEvent.click(within(row).getByRole('button', { name: /send a test message/ }));
    expect(await within(row).findByText(/nothing was sent · .*cloud_fallback/)).toBeTruthy();
    const local = screen.getByRole('listitem', { name: 'Ollama' });
    expect(local.textContent).toContain('cannot answer');
    expect(within(local).getByRole('button', { name: /send a test message/ }).disabled).toBe(true);
  });

  it('checks the cache discount of a route that has one, and shows what was counted for each call', async () => {
    const claude = { id: 'anthropic', provider: 'anthropic', name: 'Anthropic', caches: true };
    const state = { items: [], routes: [route(), route({ ...claude, last_cache_check: null })] };
    const last_cache_check = { ok: true, verdict: 'cached', message: 'Anthropic read 5012 of the 5030 prompt tokens from its cache.', cost_usd: 0.02,
      calls: [{ input_tokens: 18, cache_read_tokens: 0, cache_write_tokens: 5012, output_tokens: 4, metered_usd: 0.018909 },
        { input_tokens: 18, cache_read_tokens: 5012, cache_write_tokens: 0, output_tokens: 4, metered_usd: 0.001618 }] };
    const calls = hub(state, (url) => {
      if (url !== `${BASE}/proof`) return undefined;
      state.routes = [route(), route({ ...claude, last_cache_check })];
      return { body: { proof: last_cache_check, in_use: state.routes } };
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Anthropic' });
    expect(within(screen.getByRole('listitem', { name: 'OpenRouter' })).queryByRole('button', { name: /cache discount/ })).toBeNull();
    fireEvent.click(within(row).getByRole('button', { name: 'check the cache discount of Anthropic' }));
    expect(await within(row).findByText('discount given')).toBeTruthy();
    expect(calls.find((c) => c.url === `${BASE}/proof`)).toMatchObject({ method: 'POST', body: { route: 'anthropic', cache: true } });
    const counted = within(row).getByRole('list', { name: 'what Anthropic counted' });
    expect(counted.textContent).toMatch(/5012 written to the cache.*\$0\.018909.*5012 read\s+from it.*\$0\.001618/s);
  });

  it('says when the settings choose another model, does not call the old one proven, and can switch to it', async () => {
    const behind = 'The settings choose other-local, which LM Studio offers too; the running hub uses m.';
    const local = { id: 'local', provider: 'lm-studio', name: 'LM Studio', model: 'm', key: { kind: 'none', name: '', hint: null } };
    const state = { routes: [route({ ...local, behind, other_model: 'other-local',
      last_proof: { ok: false, verdict: 'other_selected', message: 'LM Studio answered, but this is not what you chose.' } })] };
    const calls = hub(state, (url, method) => {
      if (url !== '/api/admin/settings/llm' || method !== 'PUT') return undefined;
      state.routes = [route({ ...local, model: 'other-local', behind: '', other_model: '' })];
      return { body: { updated: 1, applied: 'now' } };
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'LM Studio' });
    expect(row.textContent).toContain(behind);
    expect(within(row).getByText('not proven')).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: 'use other-local now' }));
    await waitFor(() => expect(row.textContent).not.toContain(behind));
    expect(row.textContent).toContain('other-local');
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ values: { default_model: 'other-local' } });
  });

  it('offers the proof in the row of the provider that was just given a key', async () => {
    const state = { items: [item()], routes: [] };
    hub(state, (url, method) => {
      if (method !== 'PUT') return undefined;
      state.items = [SAVED]; state.routes = [route()];
      return { body: { ok: true, applied: 'now' } };
    });
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'set up OpenRouter' }));
    fireEvent.change(screen.getByLabelText(/API key for OpenRouter/), { target: { value: 'typed' } });
    fireEvent.click(screen.getByText('save key'));
    const list = screen.getByRole('list', { name: 'integrations' });
    expect(await within(list).findByRole('button', { name: 'send a test message to OpenRouter' })).toBeTruthy();
  });
});

describe('keys', () => {
  it('names a sign-in as one, says when it no longer works, and names the fallback list', async () => {
    hub({ routes: [route()], fallbacks: ['Google Gemini (g)'], items: [item({ id: 'image.codex', kind: 'image', name: 'codex', display_name: 'Codex OAuth', selectable: false, models: [],
      status: 'error', key_label: 'Codex access token', problem: 'it has run out.', key: key({ names: ['T'], name: 'T', set: true, own: false }) })] });
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'manage Codex OAuth' }));
    expect(screen.getByLabelText('Codex access token for Codex OAuth').type).toBe('password');
    expect(screen.getByText('It cannot be used now: it has run out.')).toBeTruthy();
    expect(screen.getByText(/your fallback list is tried in this order: Google Gemini \(g\)/)).toBeTruthy();
  });

  it('says that a pool of keys in the environment is used instead of the key saved here', async () => {
    const pool = { name: 'GEMINI_API_KEYS', count: 2 };
    const gemini = item({ id: 'model.gemini', name: 'gemini', display_name: 'Google Gemini', selectable: false, selected: true, status: 'active',
      key: key({ names: ['GEMINI_API_KEY'], name: 'GEMINI_API_KEY', set: true, source: 'hub' }), pool });
    hub({ items: [gemini] }, (_url, method) => (method === 'PUT' ? { body: { ok: true, applied: 'not used', pool } } : undefined));
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'manage Google Gemini' }));
    expect(screen.getByText(/Chats use the 2 keys in/).textContent).toContain('GEMINI_API_KEYS');
    fireEvent.change(screen.getByLabelText('Replace the key for Google Gemini'), { target: { value: 'typed' } });
    fireEvent.click(screen.getByText('save key'));
    expect(await screen.findByText('key saved · chats go on with the keys in GEMINI_API_KEYS, not with this one')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'remove key' }));
    expect(screen.getByText(/Chats go on with the keys in GEMINI_API_KEYS/)).toBeTruthy();
    expect(screen.queryByText(/stops working at once/)).toBeNull();
  });

  it('asks before a key is removed, and says what stops', async () => {
    const calls = hub({ items: [SAVED], routes: [route()] });
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'manage OpenRouter' }));
    fireEvent.click(screen.getByRole('button', { name: 'remove key' }));
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
    expect(screen.getByText(/OpenRouter stops working at once, and chats that use it with it/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'yes, remove the key' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url === `${BASE}/model.openrouter/key`)).toBe(true));
  });

  it('groups the providers, links where a key is made, and finds nothing honestly', async () => {
    hub({ items: [item(), VOICE] });
    render(<IntegrationsPanel />);
    expect(await screen.findByRole('heading', { name: 'Model providers' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Voice services' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'set up ElevenLabs' }));
    expect(screen.getByText('used by a voice set to ElevenLabs')).toBeTruthy();
    expect(screen.queryByText('use this provider')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'set up OpenRouter' }));
    const link = screen.getByRole('link', { name: 'get or end a key at OpenRouter' });
    expect([link.getAttribute('href'), link.getAttribute('target')]).toEqual(['https://openrouter.ai/settings/keys', '_blank']);
    fireEvent.click(screen.getByRole('button', { name: 'voice' }));
    expect(screen.queryByText('OpenRouter')).toBeNull();
    fireEvent.change(screen.getByLabelText('Find'), { target: { value: 'zzz' } });
    expect(screen.getByText('nothing matches')).toBeTruthy();
  });

  it('jumps between the parts of the page and opens the rarely used panels from Advanced', async () => {
    hub({ items: [item()] });
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    render(<IntegrationsPanel />);
    const nav = await screen.findByRole('navigation', { name: 'sections of this page' });
    expect(within(nav).getAllByRole('button').map((b) => b.textContent)).toEqual(
      ['In use now', 'Accounts and keys', 'Local and your own endpoints', 'Advanced']);
    fireEvent.click(within(nav).getByRole('button', { name: 'Local and your own endpoints' }));
    expect(scroll.mock.instances[0].id).toBe('integrations-endpoints');
    fireEvent.click(screen.getByText('Provider check'));
    expect(window.location.pathname).toBe('/v2/console/provider-check');
    window.history.replaceState({}, '', '/');
  });
});

describe('accounts', () => {
  it('disconnects Google after a confirmation that names the other half', async () => {
    const state = { accounts: ACCOUNTS };
    const calls = hub(state, (url) => {
      if (url !== '/api/oauth/gmail/disconnect') return undefined;
      state.accounts = { ...ACCOUNTS, gmail: { ...ACCOUNTS.gmail, connected: false, auth_url: 'https://accounts.google.com/o/oauth2/v2/auth?x=1' } };
      return { body: { ok: true, ended_at_provider: false, env_still_set: ['GMAIL_ACCESS_TOKEN'] } };
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Gmail' });
    fireEvent.click(await within(row).findByRole('button', { name: 'disconnect Gmail' }));
    expect(within(row).getByText(/Google Calendar is disconnected too/)).toBeTruthy();
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    fireEvent.click(within(row).getByRole('button', { name: 'yes, disconnect' }));
    const link = await within(row).findByRole('link', { name: 'connect Gmail' });
    expect(link.getAttribute('href')).toContain('https://accounts.google.com/');
    expect(row.textContent).toContain('myaccount.google.com/connections');
    expect(row.textContent).toContain('while GMAIL_ACCESS_TOKEN is set on the hub');
  });

  it('offers connect to a service that Google gave no permission for, and does not call it connected', async () => {
    hub({ accounts: { ...ACCOUNTS, calendar: { connected: false, configured: true, needs: [], missing_permission: true, auth_url: 'https://accounts.google.com/?x=1' } } });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Google Calendar' });
    expect(await within(row).findByText('no permission')).toBeTruthy();
    expect(row.textContent).toContain('without permission for Google Calendar');
    expect(within(row).getByRole('link', { name: 'connect Google Calendar' })).toBeTruthy();
    expect(within(row).getByRole('button', { name: 'disconnect Google Calendar' })).toBeTruthy();
    expect(within(screen.getByRole('listitem', { name: 'Gmail' })).getByText('connected')).toBeTruthy();
  });

  it('says what is missing instead of opening a page that cannot work', async () => {
    hub({ accounts: { ...ACCOUNTS, calendar: { connected: false, configured: true, needs: [], auth_url: 'javascript:alert(1)' } } });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Spotify' });
    expect(await within(row).findByText(/To connect, set/)).toBeTruthy();
    expect(row.textContent).toContain('SPOTIFY_CLIENT_ID');
    expect(within(row).queryByRole('link')).toBeNull();
    expect(within(screen.getByRole('listitem', { name: 'Google Calendar' })).queryByRole('link')).toBeNull();
  });

  it('signs in to Nous with a code and notices by itself when it is done', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let signedIn = false; let polls = 0;
    const calls = hub({}, (url) => {
      if (url.startsWith('/api/oauth/nous/status')) return { body: { authenticated: signedIn, usable: signedIn } };
      if (url === '/api/oauth/nous/login') return { body: { login_id: 'lg-1', user_code: 'ABCD-1234', verification_uri: 'https://portal.nousresearch.com/device' } };
      if (url === '/api/oauth/nous/poll') { polls += 1; signedIn = polls === 2; return { body: signedIn ? { state: 'complete' } : { state: 'pending', retry_after: 5 } }; }
      if (url === '/api/oauth/nous/logout') { signedIn = false; return { body: { cleared: true } }; }
      return undefined;
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Nous Portal' });
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Nous Portal' }));
    expect(await within(row).findByText('ABCD-1234')).toBeTruthy();
    expect(within(row).getByRole('link').getAttribute('href')).toBe('https://portal.nousresearch.com/device');
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    expect(await within(row).findByText('connected')).toBeTruthy();
    expect(calls.filter((c) => c.url === '/api/oauth/nous/poll')).toHaveLength(2);
    fireEvent.click(within(row).getByRole('button', { name: 'disconnect Nous Portal' }));
    fireEvent.click(within(row).getByRole('button', { name: 'yes, disconnect' }));
    expect(await within(row).findByText('not connected')).toBeTruthy();
  });

  it('takes the owner\'s own app on the page, then offers the sign-in, and can forget the app', async () => {
    const value = (name, part, source = null) => ({ name, part, set: !!source, source });
    const google = (source) => ({ name: 'Google', page: 'https://console.cloud.google.com/apis/credentials', redirect_uri: 'http://127.0.0.1:8080/api/oauth/callback',
      values: [value('GOOGLE_CLIENT_ID', 'client_id', source), value('GOOGLE_CLIENT_SECRET', 'client_secret', source)] });
    const off = { connected: false, configured: false, needs: ['GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET'], auth_url: 'https://accounts.google.com/?client_id=' };
    const state = { apps: { google: google(null) }, accounts: { gmail: off, calendar: off } };
    const calls = hub(state, (url, method) => {
      if (url !== `${BASE}/apps/google`) return undefined;
      const saved = method === 'PUT';
      state.apps = { google: google(saved ? 'hub' : null) };
      state.accounts = { gmail: { ...off, configured: saved, needs: [], auth_url: 'https://accounts.google.com/?client_id=mine' }, calendar: off };
      return { body: { ok: true } };
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Gmail' });
    fireEvent.change(await within(row).findByLabelText('Google client id'), { target: { value: ' mine ' } });
    expect(within(row).getByRole('button', { name: 'save the app' }).disabled).toBe(true);
    expect(row.textContent).toContain('http://127.0.0.1:8080/api/oauth/callback');
    expect(within(row).getByLabelText('Google client secret').type).toBe('password');
    fireEvent.change(within(row).getByLabelText('Google client secret'), { target: { value: 'hush' } });
    fireEvent.click(within(row).getByRole('button', { name: 'save the app' }));
    expect((await within(row).findByRole('link', { name: 'connect Gmail' })).getAttribute('href')).toContain('client_id=mine');
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ client_id: 'mine', client_secret: 'hush' });
    expect(document.body.innerHTML).not.toContain('hush');
    fireEvent.click(await within(row).findByRole('button', { name: 'remove your Google app from gmail' }));
    fireEvent.click(within(row).getByRole('button', { name: 'yes, remove it' }));
    expect(await within(row).findByLabelText('Google client id')).toBeTruthy();
    expect(within(row).queryByRole('link', { name: 'connect Gmail' })).toBeNull();
  });

  it('shows a damaged sign-in and lets it be removed', async () => {
    const state = { accounts: { gmail: { connected: false, configured: true, damaged: true, needs: [], auth_url: 'https://accounts.google.com/?x=1' } } };
    const calls = hub(state, (url) => {
      if (url !== '/api/oauth/gmail/disconnect') return undefined;
      state.accounts = { gmail: { ...state.accounts.gmail, damaged: false } };
      return { body: { ok: true, ended_at_provider: false, env_still_set: [] } };
    });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Gmail' });
    expect(await within(row).findByText('damaged sign-in')).toBeTruthy();
    expect(within(row).getByRole('link', { name: 'connect Gmail' })).toBeTruthy();
    expect(within(row).queryByRole('button', { name: /renew/ })).toBeNull();
    fireEvent.click(within(row).getByRole('button', { name: 'disconnect Gmail' }));
    fireEvent.click(within(row).getByRole('button', { name: 'yes, disconnect' }));
    expect(await within(row).findByText('not connected')).toBeTruthy();
    expect(row.textContent).toContain('could not be read, so Google was not asked');
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1);
  });

  it.each(['the page is closed', 'the owner stops waiting'])('asks Nous no more after %s while an answer is on its way', async (how) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let answer; let polls = 0;
    hub({}, (url) => (url === '/api/oauth/nous/login'
      ? { body: { login_id: 'lg-1', user_code: 'ABCD-1234', verification_uri: 'https://portal.nousresearch.com/device' } } : undefined));
    const plain = global.fetch;
    global.fetch = vi.fn((input, init) => {
      if (String(input) !== '/api/oauth/nous/poll') return plain(input, init);
      polls += 1;
      return new Promise((done) => { answer = () => done({ ok: true, status: 200, json: async () => ({ state: 'pending', retry_after: 1 }) }); });
    });
    const page = render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Nous Portal' });
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Nous Portal' }));
    await within(row).findByText('ABCD-1234');
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    expect(polls).toBe(1);
    if (how === 'the page is closed') page.unmount(); else fireEvent.click(within(row).getByRole('button', { name: 'stop waiting' }));
    await act(async () => { answer(); await vi.advanceTimersByTimeAsync(10000); });
    expect(polls).toBe(1);
  });

  it('says why Nous cannot be connected yet', async () => {
    hub({}, (url) => (url === '/api/oauth/nous/login'
      ? { status: 503, body: { ok: false, error: 'Set JARVIS_NOUS_CLIENT_ID on the hub before signing in', reason: 'client_id_required' } } : undefined));
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'Nous Portal' });
    fireEvent.click(await within(row).findByRole('button', { name: 'connect Nous Portal' }));
    expect(await within(row).findByText(/Set JARVIS_NOUS_CLIENT_ID on the hub/)).toBeTruthy();
  });
});

describe('local and own endpoints', () => {
  it('saves where a local server listens and says whether it answers', async () => {
    const state = { local: [server()] };
    const calls = hub(state, (url, method, body) => {
      if (url !== `${BASE}/local`) return undefined;
      if (body.lm_studio_url.includes('example')) return { status: 422, body: { error: 'invalid_address', detail: 'a local model server is on this machine or on your own network' } };
      state.local = [server({ url: body.lm_studio_url, answers: true })];
      return { body: { ok: true, applied: 'now', local: state.local, in_use: [] } };
    });
    render(<IntegrationsPanel />);
    const input = await screen.findByLabelText('LM Studio address');
    fireEvent.change(input, { target: { value: 'https://models.example.com' } });
    fireEvent.click(screen.getByRole('button', { name: 'save address' }));
    expect(await screen.findByText(/not saved · a local model server is on this machine/)).toBeTruthy();
    fireEvent.change(input, { target: { value: 'http://192.168.1.20:1234' } });
    fireEvent.click(screen.getByRole('button', { name: 'save address' }));
    expect(await screen.findByText('saved · LM Studio answers there')).toBeTruthy();
    expect(calls.filter((c) => c.method === 'PUT').at(-1).body).toEqual({ lm_studio_url: 'http://192.168.1.20:1234' });
    expect(await screen.findByRole('button', { name: 'back to http://localhost:1234' })).toBeTruthy();
  });

  it('tells an address that is saved and not in use yet from one that does not answer', async () => {
    hub({ local: [server({ url: 'http://localhost:9', pending: true, asked: 'http://localhost:1234' })] });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'LM Studio' });
    expect(within(row).getByText('saved, not in use yet')).toBeTruthy();
    expect(row.textContent).toContain('still asks http://localhost:1234');
    expect(within(row).queryByText('not answering')).toBeNull();
  });

  it('does not edit an address that the environment sets', async () => {
    hub({ local: [server({ source: 'env' })] });
    render(<IntegrationsPanel />);
    const row = await screen.findByRole('listitem', { name: 'LM Studio' });
    expect(within(row).queryByRole('textbox')).toBeNull();
    expect(row.textContent).toContain('JARVIS_LM_STUDIO_URL');
  });

  it('opens your own endpoints on the same page and refreshes the model in use after a change', async () => {
    const endpoint = { key: 'mine', identity: 'custom:mine', name: 'Mine', host: 'localhost', model: 'm', destination_class: 'loopback',
      data_policy: 'local', revision: 1, credential_configured: true, active: false };
    const calls = hub({ local: [server()] }, (url) => (url === '/api/admin/llm/custom-endpoints'
      ? { body: { endpoints: [endpoint], choice_epoch: 1, active: '' } } : undefined));
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'show your own endpoints' }));
    fireEvent.click(await screen.findByLabelText('I acknowledge unknown model price'));
    const reads = calls.filter((c) => c.url === BASE).length;
    fireEvent.click(await screen.findByRole('button', { name: 'Activate' }));
    await waitFor(() => expect(calls.filter((c) => c.url === BASE).length).toBeGreaterThan(reads));
    expect(calls.some((c) => c.method === 'PUT' && c.url === '/api/admin/llm/custom-endpoints/mine/activate')).toBe(true);
  });
});
