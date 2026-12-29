// @ts-nocheck
/* Four Console forms that used to swallow a refusal: storing a secret, starting a prompt A/B,
   committing a prompt version, and creating or deleting a Data Space. Each one is opened as the
   Console opens it (ConsolePanel by panel id), sends its request, and when the hub says no it
   says so in the card and keeps what was typed. A secret's value never reaches the page. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { act, render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { clearActionFailures, actionFailures } from '../api/client';
import { ConsolePanel } from '../gap';

let calls;
let routes;      // 'METHOD /path' -> [status, body] | a Promise of one | Error

const sent = (method, path) => calls.filter((c) => c.method === method && c.path === path);
const DENIED = [403, { detail: 'admin disabled from network' }];

beforeEach(() => {
  clearActionFailures();
  try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); } catch { /* ignore */ }
  calls = [];
  routes = {
    'GET /api/secrets/broker': [200, { names: ['OLD_KEY'] }],
    'GET /api/memory/spaces': [200, { spaces: [{ space: 'home & garden', sources: ['fact'] }], assignments: {} }],
    'GET /api/admin/prompts/jarvis/history': [200, { history: [
      { version: 2, message: 'second', is_current: true }, { version: 1, message: 'first' },
    ] }],
    'GET /api/admin/prompts/jarvis/ab': [200, { ab: null }],
    'GET /api/admin/prompts/jarvis/version/1': [200, { version: 1, content: 'You are Jarvis.' }],
  };
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const path = String(url);
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : undefined, headers: init.headers || {} });
    const answer = await (routes[`${method} ${path}`] || [404, { error: 'no route' }]);
    if (answer instanceof Error) throw answer;
    const [status, body] = answer;
    return { ok: status < 400, status, json: async () => body };
  });
});

const type = (placeholder, value) =>
  fireEvent.change(screen.getByPlaceholderText(placeholder), { target: { value } });
const valueOf = (placeholder) => screen.getByPlaceholderText(placeholder).value;
/** The card's own message; the banner above it has no alert of its own for these texts. */
const refusal = async (text) => {
  await waitFor(() => expect(screen.getAllByRole('alert').some((a) => text.test(a.textContent))).toBe(true));
};
const noRefusal = () => expect(screen.queryAllByRole('alert')).toEqual([]);

describe('SECRET BROKER — storing a secret', () => {
  const VALUE = 'qa-"value"\\ăâ 123456';
  const pageText = () => document.body.textContent + [...document.querySelectorAll('*')]
    .flatMap((n) => [...n.attributes].filter((a) => !(n.tagName === 'INPUT' && a.name === 'value')).map((a) => a.value)).join('\n');
  const neverShown = () => {
    for (const shape of [VALUE, JSON.stringify(VALUE).slice(1, -1), encodeURIComponent(VALUE)]) {
      expect(pageText()).not.toContain(shape);
      expect(JSON.stringify(actionFailures())).not.toContain(JSON.stringify(shape).slice(1, -1));
    }
    expect(screen.getByPlaceholderText('value').type).toBe('password');
  };
  const open = async () => {
    render(<ConsolePanel panelId="secrets" />);
    await screen.findByText('OLD_KEY');
    type('NAME', ' QA_KEY ');
    type('value', VALUE);
  };

  it('sends the name and the value, says it was stored and empties the form', async () => {
    routes['POST /api/secrets/broker'] = [200, { ok: true, name: 'QA_KEY' }];
    await open();
    routes['GET /api/secrets/broker'] = [200, { names: ['OLD_KEY', 'QA_KEY'] }];
    fireEvent.click(screen.getByText('store'));
    expect(await screen.findByText('QA_KEY')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toBe('stored QA_KEY');
    const [post] = sent('POST', '/api/secrets/broker');
    expect(post.body).toEqual({ name: 'QA_KEY', value: VALUE });
    expect(post.headers['X-Admin-Token']).toBe('adm');
    expect(sent('GET', '/api/secrets/broker')[0].headers['X-Admin-Token']).toBe('adm');
    expect([valueOf('NAME'), valueOf('value')]).toEqual(['', '']);
    neverShown();
  });

  it('replaces the value of a name that is already stored and empties the form', async () => {
    routes['POST /api/secrets/broker'] = [200, { ok: true, name: 'OLD_KEY' }];
    await open();
    type('NAME', 'OLD_KEY');
    fireEvent.click(screen.getByText('store'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('stored OLD_KEY'));
    expect(sent('POST', '/api/secrets/broker').map((c) => c.body)).toEqual([{ name: 'OLD_KEY', value: VALUE }]);
    expect(screen.getAllByText('OLD_KEY')).toHaveLength(1);
    expect([valueOf('NAME'), valueOf('value')]).toEqual(['', '']);
    neverShown();
  });

  it('says why a 403 refused it and keeps the name and the value', async () => {
    routes['POST /api/secrets/broker'] = DENIED;
    await open();
    fireEvent.click(screen.getByText('store'));
    await refusal(/^not stored · admin disabled from network \(403\)$/);
    expect([valueOf('NAME'), valueOf('value')]).toEqual([' QA_KEY ', VALUE]);
    neverShown();
    // The next try that works takes the refusal away.
    routes['POST /api/secrets/broker'] = [200, { ok: true }];
    fireEvent.click(screen.getByText('store'));
    await waitFor(() => expect(valueOf('value')).toBe(''));
    expect(screen.getByRole('status').textContent).toBe('stored QA_KEY');
    expect(screen.queryByText(/not stored/)).toBeNull();
  });

  it('never shows the value, even when the refusal repeats it', async () => {
    const echoes = [
      [422, { detail: [{ type: 'string_type', loc: ['body', 'value'], msg: `bad input ${VALUE}`, input: VALUE }] }],
      [400, { error: `invalid value: ${VALUE}` }],
      [400, { error: JSON.stringify({ value: VALUE }) }],
      [400, { error: `at ?value=${encodeURIComponent(VALUE)}` }],
    ];
    await open();
    for (const echo of echoes) {
      routes['POST /api/secrets/broker'] = echo;
      fireEvent.click(screen.getByText('store'));
      await refusal(new RegExp(`^not stored · refused by the hub \\(${echo[0]}\\)$`));
      neverShown();
      routes['POST /api/secrets/broker'] = DENIED;
      fireEvent.click(screen.getByText('store'));
      await refusal(/admin disabled from network/);
    }
  });

  it.each([
    ['base64', (v) => btoa(v)],
    ['base64 inside other data', (v) => btoa('k=' + v + ';')],
    ['hex', (v) => [...v].map((c) => c.charCodeAt(0).toString(16)).join('').toUpperCase()],
    ['another letter case', (v) => v.toUpperCase()],
    ['JSON', (v) => JSON.stringify(v).slice(1, -1)],
    ['a URL', (v) => encodeURIComponent(v)],
  ])('never shows a copy of the value written as %s', async (_name, written) => {
    render(<ConsolePanel panelId="secrets" />);
    await screen.findByText('OLD_KEY');
    type('NAME', 'QA_KEY');
    for (const value of ['Hunter2Secret!', 'a"b"c"d"e"f"g']) {
      type('value', value);
      routes['POST /api/secrets/broker'] = [400, { error: `bad ${written(value)}` }];
      fireEvent.click(screen.getByText('store'));
      await refusal(/^not stored · refused by the hub \(400\)$/);
      expect(document.body.textContent).not.toContain(written(value));
      routes['POST /api/secrets/broker'] = DENIED;       // an ordinary reason still shows
      fireEvent.click(screen.getByText('store'));
      await refusal(/^not stored · admin disabled from network \(403\)$/);
    }
  });

  it('names the administrator\'s rule when the configuration is managed', async () => {
    routes['POST /api/secrets/broker'] = [409, { error: 'managed', detail: 'QA_KEY is managed by your administrator' }];
    await open();
    fireEvent.click(screen.getByText('store'));
    await refusal(/^not stored · QA_KEY is managed by your administrator \(409\)$/);
  });

  it('asks for a name or a value that is missing instead of doing nothing', async () => {
    render(<ConsolePanel panelId="secrets" />);
    await screen.findByText('OLD_KEY');
    type('value', VALUE);
    fireEvent.click(screen.getByText('store'));
    await refusal(/^not stored · a name is needed$/);
    type('NAME', 'QA_KEY');
    type('value', '');
    fireEvent.click(screen.getByText('store'));
    await refusal(/^not stored · a value is needed$/);
    expect(calls.filter((c) => c.method === 'POST')).toEqual([]);
  });

  it('says that the outcome is not known when no answer came back', async () => {
    routes['POST /api/secrets/broker'] = new TypeError(`Failed to fetch ${VALUE}`);
    await open();
    fireEvent.click(screen.getByText('store'));
    await refusal(/^no answer from the hub · reload to see whether it went through$/);
    expect(valueOf('value')).toBe(VALUE);
    neverShown();
  });

  it('says why a stored secret was not deleted', async () => {
    routes['DELETE /api/secrets/broker/OLD_KEY'] = DENIED;
    render(<ConsolePanel panelId="secrets" />);
    await screen.findByText('OLD_KEY');
    fireEvent.click(screen.getByText('✕'));
    await refusal(/^OLD_KEY not deleted · admin disabled from network \(403\)$/);
    expect(screen.getByText('OLD_KEY')).toBeTruthy();
  });
});

describe('PROMPT VERSIONS — A/B and commit', () => {
  const open = async () => {
    render(<ConsolePanel panelId="prompts" />);
    await screen.findByText('v1');
  };
  const pickBoth = () => {
    fireEvent.click(screen.getByText('v1'));
    fireEvent.click(screen.getByText('v2'));
  };
  const edit = async () => {
    fireEvent.click(screen.getAllByTitle('edit → new version')[1]);
    const box = await screen.findByDisplayValue('You are Jarvis.');
    fireEvent.change(box, { target: { value: 'You are Jarvis, terse.' } });
    type('commit message', 'shorter');
  };

  it('starts an A/B between the two picked versions and shows it', async () => {
    routes['POST /api/admin/prompts/jarvis/ab'] = [200, { ok: true }];
    await open();
    pickBoth();
    routes['GET /api/admin/prompts/jarvis/ab'] = [200, { ab: { a: 1, b: 2, split: 0.5, results: {}, means: {} } }];
    fireEvent.click(screen.getByText('A/B 1↔2'));
    expect(await screen.findByText(/A\/B · v1 vs v2 · split 50% → B/)).toBeTruthy();
    expect(sent('POST', '/api/admin/prompts/jarvis/ab')[0].body).toEqual({ a: 1, b: 2, split: 0.5 });
    expect(screen.getByRole('status').textContent).toBe('A/B started · v1 vs v2');
  });

  it('says why the A/B was refused and keeps the two versions picked', async () => {
    routes['POST /api/admin/prompts/jarvis/ab'] = DENIED;
    await open();
    pickBoth();
    fireEvent.click(screen.getByText('A/B 1↔2'));
    await refusal(/^A\/B not started · admin disabled from network \(403\)$/);
    expect(screen.getByText('A/B 1↔2').disabled).toBe(false);
    expect(screen.queryByText(/A\/B · v1 vs v2/)).toBeNull();
  });

  it('commits the edited text with its message', async () => {
    routes['POST /api/admin/prompts/jarvis/commit'] = [200, { ok: true, version: { version: 3 } }];
    await open();
    await edit();
    fireEvent.click(screen.getByText('commit'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('committed v3'));
    expect(sent('POST', '/api/admin/prompts/jarvis/commit')[0].body)
      .toEqual({ content: 'You are Jarvis, terse.', message: 'shorter' });
    expect(screen.queryByDisplayValue('You are Jarvis, terse.')).toBeNull();
    noRefusal();
  });

  it('says why a commit was refused and keeps the text and the message', async () => {
    routes['POST /api/admin/prompts/jarvis/commit'] = DENIED;
    await open();
    await edit();
    fireEvent.click(screen.getByText('commit'));
    await refusal(/^not committed · admin disabled from network \(403\)$/);
    expect(screen.getByDisplayValue('You are Jarvis, terse.')).toBeTruthy();
    expect(valueOf('commit message')).toBe('shorter');
  });

  it('keeps what was typed while the commit was on its way', async () => {
    let land;
    routes['POST /api/admin/prompts/jarvis/commit'] = new Promise((resolve) => { land = resolve; });
    await open();
    await edit();
    fireEvent.click(screen.getByText('commit'));
    fireEvent.change(screen.getByDisplayValue('You are Jarvis, terse.'), { target: { value: 'A later thought' } });
    await act(async () => { land([200, { ok: true, version: { version: 3 } }]); });
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('committed v3'));
    expect(screen.getByDisplayValue('A later thought')).toBeTruthy();
  });

  it.each([
    ['commit', 'commit', DENIED, /^jarvis: not committed · admin disabled from network \(403\)$/],
    ['ab', 'A/B 1↔2', DENIED, /^jarvis: A\/B not started · admin disabled from network \(403\)$/],
    ['rollback', '⟲', DENIED, /^jarvis: /],
    ['commit', 'commit', [200, { ok: true, version: { version: 3 } }], /^jarvis: committed v3$/],
  ])('names the agent when the answer to a %s lands after another agent was picked', async (route, button, answer, text) => {
    let land;
    routes[`POST /api/admin/prompts/jarvis/${route}`] = new Promise((resolve) => { land = resolve; });
    routes['GET /api/admin/prompts/pepper/history'] = [200, { history: [{ version: 7, is_current: true }] }];
    routes['GET /api/admin/prompts/pepper/ab'] = [200, { ab: null }];
    await open();
    pickBoth();
    await edit();
    fireEvent.click(screen.getByText(button));
    type('agent id', 'pepper');
    await screen.findByText('v7');
    await act(async () => { land(answer); });
    const line = await screen.findByText(text);
    expect(line.getAttribute('role')).toBe(answer === DENIED ? 'alert' : 'status');
    expect(screen.queryByDisplayValue('You are Jarvis, terse.')).toBeNull();
    // Back at jarvis, a refused text is still there; a committed one is closed.
    type('agent id', 'jarvis');
    await screen.findByText('v1');
    expect(screen.queryAllByDisplayValue('You are Jarvis, terse.')).toHaveLength(answer === DENIED ? 1 : 0);
  });

  it.each([
    ['commit', 'commit', /^jarvis: not committed · admin disabled from network \(403\)$/],
    ['ab', 'A/B 1↔2', /^jarvis: A\/B not started · admin disabled from network \(403\)$/],
  ])('keeps a refusal of a %s that lands while another agent is being typed, until the next action', async (route, button, text) => {
    let land;
    routes[`POST /api/admin/prompts/jarvis/${route}`] = new Promise((resolve) => { land = resolve; });
    await open();
    pickBoth();
    await edit();
    fireEvent.click(screen.getByText(button));
    type('agent id', 'pep');
    await act(async () => { land(DENIED); });
    await screen.findByText(text);
    type('agent id', 'pepp');
    type('agent id', 'jarvis');
    expect(screen.getByText(text).getAttribute('role')).toBe('alert');
    await screen.findByText('v1');
    routes['POST /api/admin/prompts/jarvis/preview'] = [200, { valid: true, added_lines: 1, removed_lines: 1, diff: '' }];
    fireEvent.click(screen.getByText('preview'));
    await waitFor(() => expect(screen.queryByText(text)).toBeNull());
  });

  it('says why a version could not be opened, compared or previewed', async () => {
    await open();
    pickBoth();
    routes['GET /api/admin/prompts/jarvis/diff?a=1&b=2'] = [404, { error: 'version not found' }];
    fireEvent.click(screen.getByText('diff 1↔2'));
    await refusal(/^no diff · version not found \(404\)$/);
    await edit();
    routes['POST /api/admin/prompts/jarvis/preview'] = DENIED;
    fireEvent.click(screen.getByText('preview'));
    await refusal(/^no preview · admin disabled from network \(403\)$/);
    routes['GET /api/admin/prompts/jarvis/version/1'] = [404, { error: 'not found' }];
    fireEvent.click(screen.getAllByTitle('edit → new version')[1]);
    await refusal(/^v1 not opened · not found \(404\)$/);
    expect(screen.getByDisplayValue('You are Jarvis, terse.')).toBeTruthy();
  });
});

describe('DATA SPACES — create and delete', () => {
  const open = async () => {
    render(<ConsolePanel panelId="data-spaces" />);
    return screen.findByText('home & garden', { selector: 'span' });
  };

  it('creates a space with its sources and empties the form', async () => {
    routes['POST /api/memory/spaces'] = [200, { space: 'qa', sources: ['fact', 'health'] }];
    await open();
    type('space name', ' qa ');
    type('sources, csv', 'fact, health,');
    fireEvent.click(screen.getByText('+ add'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('space qa saved'));
    const [post] = sent('POST', '/api/memory/spaces');
    expect(post.body).toEqual({ name: 'qa', sources: ['fact', 'health'] });
    expect(post.headers['X-Admin-Token']).toBe('adm');
    expect(sent('GET', '/api/memory/spaces').every((c) => c.headers['X-Admin-Token'] === 'adm')).toBe(true);
    expect([valueOf('space name'), valueOf('sources, csv')]).toEqual(['', '']);
  });

  it('says why a space was not created and keeps what was typed', async () => {
    routes['POST /api/memory/spaces'] = DENIED;
    await open();
    type('space name', 'qa');
    type('sources, csv', 'fact, health');
    fireEvent.click(screen.getByText('+ add'));
    await refusal(/^space qa not created · admin disabled from network \(403\)$/);
    expect([valueOf('space name'), valueOf('sources, csv')]).toEqual(['qa', 'fact, health']);
    routes['POST /api/memory/spaces'] = [422, { detail: [{ loc: ['body', 'name'], msg: 'String should have at most 128 characters', input: 'qa' }] }];
    fireEvent.click(screen.getByText('+ add'));
    await refusal(/^space qa not created · String should have at most 128 characters \(422\)$/);
  });

  it('asks for a name instead of doing nothing', async () => {
    await open();
    fireEvent.click(screen.getByText('+ add'));
    await refusal(/^not created · a space name is needed$/);
    expect(calls.filter((c) => c.method === 'POST')).toEqual([]);
  });

  it('deletes the space the row names, whatever is in the name', async () => {
    routes['DELETE /api/memory/spaces/home%20%26%20garden'] = [200, { ok: true }];
    const row = (await open()).parentElement;
    routes['GET /api/memory/spaces'] = [200, { spaces: [], assignments: {} }];
    fireEvent.click(within(row).getByText('✕'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('space home & garden deleted'));
    expect(screen.queryByText('home & garden', { selector: 'span' })).toBeNull();
  });

  it('says why a space was not deleted and leaves it listed', async () => {
    routes['DELETE /api/memory/spaces/home%20%26%20garden'] = DENIED;
    const row = (await open()).parentElement;
    fireEvent.click(within(row).getByText('✕'));
    await refusal(/^space home & garden not deleted · admin disabled from network \(403\)$/);
    expect(screen.getByText('home & garden', { selector: 'span' })).toBeTruthy();
  });

  it('says why an assignment was refused and keeps what was typed', async () => {
    routes['POST /api/memory/spaces/assign'] = DENIED;
    await open();
    type('agent id', 'gecko');
    fireEvent.change(screen.getByLabelText('space to assign'), { target: { value: 'home & garden' } });
    fireEvent.click(screen.getByText('assign'));
    await refusal(/^gecko not assigned · admin disabled from network \(403\)$/);
    expect(valueOf('agent id')).toBe('gecko');
  });
});
