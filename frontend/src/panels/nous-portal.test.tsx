import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntegrationsPanel } from './integrations';

const PORTAL = '/api/admin/nous-portal';
const places = { conversations: [], next_messages: [], channels: [], agents: [], fallback: false, pictures: false };
const MODEL = { id: 'vendor/careful-1', name: 'Careful', context: 128000, input: 2, output: 8, cached: 0.2 };
const start = { step: 'allow', terms: ['Who gets it: Nous Research.', 'What Nerva adds: product=nerva.'], revision: 'a'.repeat(64),
  allowed: false, terms_changed: false, client_id: true, sign_in: 'none', model: null, tried: null, held: '', blocked: '', places,
  choose_with: null, tools: 'Search tools use your own keys.', renewal: null };
const ready = { ...start, step: 'use', allowed: true, sign_in: 'ok', model: MODEL, tried: { answer: 'ready' }, choose_with: '/model nous-portal:vendor/careful-1' };
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

function hub(state: { now: any }, handler: (path: string, body: any) => unknown = () => reply({}, 404)) {
  const calls: Array<{ path: string; method: string; body: any }> = [];
  global.fetch = vi.fn(async (input, init = {}) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname + url.search;
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path, method: init.method || 'GET', body });
    if (path === '/api/admin/integrations') return reply({ integrations: [], search: {}, video: {} });
    if (path === PORTAL) return state.now ? reply(state.now) : reply({ error: 'It could not be read', reason: 'unreadable' }, 503);
    if (path.startsWith(PORTAL)) return handler(path.slice(PORTAL.length), body);
    return reply({});
  }) as unknown as typeof fetch;
  return calls;
}
const line = () => screen.findByRole('listitem', { name: 'Nous Portal for chat' });
const press = (card: HTMLElement, name: string | RegExp) => fireEvent.click(within(card).getByRole('button', { name }));

beforeEach(() => { vi.restoreAllMocks(); localStorage.clear(); document.documentElement.lang = 'en'; });

describe('Nous Portal for chat in Integrations', () => {
  it('shows what it means first, and agrees to exactly the text that was shown', async () => {
    const state = { now: start as any };
    const calls = hub(state, (path, body) => {
      if (path !== '/allow' || body.revision !== start.revision) return reply({ error: 'no' }, 409);
      state.now = { ...start, step: 'sign_in', allowed: true };
      return reply(state.now);
    });
    render(<IntegrationsPanel />);
    const card = await line();
    await within(card).findByText('not allowed');
    press(card, 'set up');
    expect(within(card).getByText(/product=nerva/)).toBeTruthy();
    expect(within(card).queryByRole('button', { name: /sign in/ })).toBeNull();
    press(card, 'I agree, allow it');
    await within(card).findByRole('button', { name: 'sign in to Nous' });
    expect(calls.filter((c) => c.path.startsWith(PORTAL) && c.method === 'POST').map((c) => c.path)).toEqual([`${PORTAL}/allow`]);
  });

  it.each([['the sign-in ended', { ...ready, step: 'sign_in', sign_in: 'ended' }],
    ['the text changed', { ...ready, step: 'allow', allowed: false, terms_changed: true, model: null }]])(
    'still turns off what was turned on when %s', async (_why, now) => {
      const tool = { id: 'web_search', title: 'Web search', partner: 'Firecrawl', offered: true, state: 'portal', uses: 'Nous Portal',
        on: true, terms: ['What is sent.'], revision: 'c'.repeat(64), terms_changed: false, why: 'the sign-in has ended', calls: 1 };
      const hosted = { page: 'https://portal.example/', tools: [tool], proxy: { ...tool, id: 'proxy', on: false, why: '', path: '/v1/nous', api_on: true, owner_keys: 1 } };
      const calls = hub({ now: { ...now, places: { ...places, tools: ['web_search'], proxy: false } } }, () => reply(hosted));
      render(<IntegrationsPanel />);
      const card = await line();
      await within(card).findByRole('button', { name: 'withdraw' });
      press(card, /details|set up/);
      fireEvent.click(await within(card).findByRole('button', { name: 'turn off Web search' }));
      await waitFor(() => expect(calls.filter((c) => c.method === 'POST')).toEqual([{ path: `${PORTAL}/tools/web_search`, method: 'POST', body: { on: false } }]));
    });

  it('asks again before a dear model is set, and names its price', async () => {
    const state = { now: { ...ready, step: 'model', model: null } as any };
    const dear = { ...MODEL, id: 'vendor/huge-9', input: 50, output: 400 };
    const guard = { guard: 'cost', needs: 'confirm_expensive', setting: 's', provider: 'nous-portal', model: dear.id, message: 'costs $400/M output' };
    const calls = hub(state, (path, body) => {
      if (path === '/models') return reply({ models: [MODEL, dear] });
      if (path !== '/model') return reply({}, 404);
      if (!body.confirm_expensive) return reply({ error: 'selection_guard', needs: ['confirm_expensive'], guards: [guard] }, 409);
      state.now = { ...ready, model: dear };
      return reply(state.now);
    });
    render(<IntegrationsPanel />);
    const card = await line();
    press(card, /set up|details/);
    fireEvent.click(await within(card).findByRole('button', { name: 'show the models' }));
    fireEvent.click(await within(card).findByRole('button', { name: `use ${dear.id}` }));
    const dialog = await within(card).findByRole('alertdialog');
    expect(within(dialog).getByText(/costs \$400\/M output/)).toBeTruthy();
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: dear.id } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'choose it anyway' }));
    await waitFor(() => expect(calls.filter((c) => c.path === `${PORTAL}/model`).pop()?.body).toEqual(
      { model: dear.id, confirm_expensive: true }));
  });

  it('lists what used it, and after a withdrawal says who answers now', async () => {
    const state = { now: { ...ready, places: { ...places, conversations: ['c1'] } } as any };
    hub(state, (path) => {
      if (path === '/usage') return reply({ total: 1, older: 0, days: 30, cost_usd: 0.001, requests: [{ id: 'r1', at: 1798150000, session: 'c1', title: 'Boat plans',
        agent: 'jarvis', purpose: 'chat', model: MODEL.id, state: 'settled', input_tokens: 1000, output_tokens: 10, cache_read_tokens: 600,
        cost_usd: 0.001, set_aside_usd: null }] });
      if (path !== '/withdraw') return reply({}, 404);
      state.now = start;
      return reply({ portal: 'the portal ended the sign-in', conversations: [{ session: 'c1', title: 'Boat plans', now: "Nerva's own routing" }],
        channels: [], agents: [], fallback: true, still_named: [] });
    });
    render(<IntegrationsPanel />);
    const card = await line();
    await within(card).findByText('ready');
    press(card, 'details');
    expect(within(card).getByText(/Used in: 1 conversation/)).toBeTruthy();
    press(card, 'what used it');
    const table = await within(card).findByRole('table', { name: 'what used Nous Portal' });
    for (const said of ['chat', 'jarvis', 'Boat plans', '$0.001000']) expect(within(table).getByText(said)).toBeTruthy();
    expect(within(table).getByText(/600 from the cache/)).toBeTruthy();
    expect(within(card).queryByRole('button', { name: 'show older' })).toBeNull();
    press(card, 'withdraw');
    press(card, 'yes, withdraw');
    await within(card).findByText(/Boat plans: answered by Nerva's own routing from now on/);
    expect(within(card).getByText(/the portal ended the sign-in/)).toBeTruthy();
    expect(within(card).getByText('not allowed')).toBeTruthy();
  });

  it('goes on to the older requests until the first one', async () => {
    const all = ['newest', 'middle', 'first one'].map((title, i) => ({ id: `r&${i}`, at: 1798150000 - i, session: `c${i}`, title,
      agent: 'jarvis', purpose: 'chat', model: MODEL.id, state: 'settled', input_tokens: 1, output_tokens: 1, cache_read_tokens: 0,
      cost_usd: 0.001, set_aside_usd: null }));
    let broken = true;
    const calls = hub({ now: ready }, (path) => {
      const at = all.findIndex((r) => path === `/usage?before=${encodeURIComponent(r.id)}`) + 1;
      if (path !== '/usage' && !at) return reply({}, 404);
      if (at === 1 && broken) { broken = false; return reply({ error: 'The record of cloud requests cannot be read' }, 503); }
      return reply({ total: 3, older: 2 - at, days: 30, cost_usd: 0.003, requests: [all[at]] });
    });
    render(<IntegrationsPanel />);
    const card = await line();
    await within(card).findByText('ready');
    press(card, 'details');
    press(card, 'what used it');
    await within(card).findByText('and 2 older');
    press(card, 'show older');
    await within(card).findByText(/The record of cloud requests cannot be read/);       // and what is listed stays
    expect(within(card).getByText('newest')).toBeTruthy();
    press(card, 'show older');
    await within(card).findByText('and 1 older');
    press(card, 'show older');
    await within(card).findByText('first one');
    const rows = within(within(card).getByRole('table', { name: 'what used Nous Portal' })).getAllByRole('row').slice(1);
    expect(rows.map((row) => within(row).getByText(/newest|middle|first one/).textContent)).toEqual(['newest', 'middle', 'first one']);
    expect(within(card).queryByRole('button', { name: 'show older' })).toBeNull();
    expect(within(card).getByText(/The last 30 days: 3 requests/)).toBeTruthy();
    expect(calls.filter((c) => c.path.includes('before=')).length).toBe(3);
  });

  it.each([['the text changed', { ...ready, step: 'allow', allowed: false, terms_changed: true, model: null }],
    ['the saved sign-in cannot be read', null]])('can be withdrawn when %s', async (_why, found) => {
    const state = { now: found as any };
    const calls = hub(state, (path) => {
      if (path !== '/withdraw') return reply({}, 404);
      state.now = start;
      return reply({ portal: 'there was no sign-in to end', conversations: [], channels: [], agents: [], fallback: false, still_named: [] });
    });
    render(<IntegrationsPanel />);
    const card = await line();
    fireEvent.click(await within(card).findByRole('button', { name: 'withdraw' }));
    press(card, 'yes, withdraw');
    await within(card).findByText(/there was no sign-in to end/);
    await within(card).findByText('not allowed');
    expect(within(card).queryByRole('button', { name: 'withdraw' })).toBeNull();
    expect(calls.filter((c) => c.method === 'POST').map((c) => c.path)).toEqual([`${PORTAL}/withdraw`]);
  });

  it('says when the account may not be used although every step is done', async () => {
    hub({ now: { ...ready, blocked: 'chat may not choose a cloud model while the admin setting llm.chat_cloud_models is off' } });
    render(<IntegrationsPanel />);
    const card = await line();
    await within(card).findByText('ready');
    press(card, 'details');
    expect(within(card).getByText(/Not used now: chat may not choose/)).toBeTruthy();
  });
});
