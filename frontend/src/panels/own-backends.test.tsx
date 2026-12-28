// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { OWN_BACKENDS_PATH, OwnBackends } from './own-backends';

const KINDS = ['image', 'video', 'web', 'tts', 'stt', 'browser', 'terminal'];
const row = (over) => ({ kind: 'web', name: 'finder', protocol: 'json_search', url: 'http://192.168.1.20:8030/search', models: [],
  source: 'registered', removable: true, ready: false, reason: 'Not in use. Choose it to use it.', chosen: false, ...over });
const ASKS = 'finder at http://192.168.1.20:8030/search will receive every search query. Nerva does not know what it does with them.';

/** A hub that keeps the rows, as the real one does. */
function hub(rows = [], { problem = '', inEnv = false } = {}) {
  const calls = [];
  const state = { rows };
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    let status = 200;
    let answer = { ok: true };
    if (method === 'GET') {
      answer = { kinds: KINDS.map((kind) => ({ kind, how: `how to add ${kind}`, registers_here: true, choice_in_env: inEnv && kind === 'web',
        problem: kind === 'web' ? problem : '', backends: state.rows.filter((one) => one.kind === kind) })) };
    } else if (String(url).endsWith('/use')) {
      if (!body.acknowledge) { status = 409; answer = { error: 'acknowledge', detail: ASKS }; }
      else state.rows = state.rows.map((one) => ({ ...one, chosen: true, ready: true, reason: '' }));
    } else if (method === 'DELETE') state.rows = [];
    else if (body.name === 'tavily') { status = 409; answer = { error: 'name_taken', detail: 'tavily is the name of a backend that comes with Nerva.' }; }
    else { status = 201; state.rows = [...state.rows, row({ kind: body.kind, name: body.name, url: body.url, models: body.models })]; }
    return { ok: status < 400, status, json: async () => answer };
  });
  return calls;
}
const open = async () => {
  render(<OwnBackends onChanged={() => {}} />);
  fireEvent.click(screen.getByRole('button', { name: 'show and register them' }));
  await screen.findByRole('form', { name: 'register a backend' });
};

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Your own media backends', () => {
  it('asks the hub nothing until it is opened, then lists all seven kinds with how one is added', async () => {
    const calls = hub([row({ kind: 'browser', name: 'work', url: '', ready: true, reason: '', chosen: null, removable: false })]);
    render(<OwnBackends onChanged={() => {}} />);
    expect(calls).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'show and register them' }));
    for (const kind of KINDS) expect(await screen.findByText(`how to add ${kind}`)).toBeTruthy();
    const browser = screen.getByRole('listitem', { name: 'Browser work' });
    expect(within(browser).getByText('can be used')).toBeTruthy();
    expect(within(browser).queryByRole('button')).toBeNull();
  });

  it('registers a search program by its address and says that nothing goes to it yet', async () => {
    const calls = hub();
    await open();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'finder' } });
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: 'http://192.168.1.20:8030/search' } });
    fireEvent.click(screen.getByRole('button', { name: 'register' }));
    expect(await screen.findByText('finder is registered. Nothing goes to it until you choose it.')).toBeTruthy();
    expect(calls.find((one) => one.method === 'POST')).toEqual({ url: OWN_BACKENDS_PATH, method: 'POST',
      body: { kind: 'web', name: 'finder', url: 'http://192.168.1.20:8030/search', models: [] } });
    expect(await screen.findByRole('listitem', { name: 'Web search finder' })).toBeTruthy();
  });

  it('sends the models of a video program, and cannot be sent without one', async () => {
    const calls = hub();
    await open();
    fireEvent.change(screen.getByLabelText('For'), { target: { value: 'video' } });
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'studio' } });
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: 'http://127.0.0.1:8020' } });
    expect(screen.getByRole('button', { name: 'register' }).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Models, with commas'), { target: { value: 'fast, slow ,' } });
    fireEvent.click(screen.getByRole('button', { name: 'register' }));
    await waitFor(() => expect(calls.find((one) => one.method === 'POST')?.body.models).toEqual(['fast', 'slow']));
  });

  it('shows who will receive what before it is used, and uses it only after the yes', async () => {
    const calls = hub([row({})]);
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'use finder' }));
    expect(await screen.findByText(ASKS, { exact: false })).toBeTruthy();
    expect(calls.filter((one) => one.url.endsWith('/use')).map((one) => one.body)).toEqual([{ acknowledge: false }]);
    fireEvent.click(screen.getByRole('button', { name: 'I understand, use it' }));
    expect(await screen.findByText('in use')).toBeTruthy();
    expect(calls.filter((one) => one.url.endsWith('/use')).pop()).toEqual({ url: `${OWN_BACKENDS_PATH}/web/finder/use`, method: 'POST', body: { acknowledge: true } });
  });

  it('removes one', async () => {
    const calls = hub([row({})]);
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'remove finder' }));
    expect(calls.some((one) => one.method === 'DELETE')).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'confirm remove' }));
    await waitFor(() => expect(screen.queryByRole('listitem', { name: 'Web search finder' })).toBeNull());
    expect(calls.find((one) => one.method === 'DELETE').url).toBe(`${OWN_BACKENDS_PATH}/web/finder`);
  });

  it('says why the hub refused, what cannot be read and what .env decides', async () => {
    hub([row({})], { problem: 'The list of your own backends cannot be read.', inEnv: true });
    await open();
    expect(screen.getByText('The list of your own backends cannot be read.')).toBeTruthy();
    expect(screen.getByText('Which one is used is set in the .env file, change it there.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'use finder' })).toBeNull();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'tavily' } });
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: 'https://example.org/find' } });
    fireEvent.click(screen.getByRole('button', { name: 'register' }));
    expect(await screen.findByText('tavily is the name of a backend that comes with Nerva.')).toBeTruthy();
    expect(screen.getByLabelText('Name').value).toBe('tavily');
  });
});
