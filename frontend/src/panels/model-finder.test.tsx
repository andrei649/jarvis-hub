// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntegrationsPanel } from './integrations';

const about = { name: 'Opal 5.5', retired: false, preview: false, context_tokens: 200000, vision: true, tools: true, efforts: ['low', 'high'], input_usd: 2, output_usd: 10 };
const CARD = { id: 'model.openrouter', kind: 'model', name: 'openrouter', display_name: 'OpenRouter', origin: 'native', status: 'key_set',
  key: { names: ['OPENROUTER_API_KEY'], name: 'OPENROUTER_API_KEY', set: true, source: 'hub', hint: '…1111', editable: true, own: true, shared_with: [] },
  facts: { host: 'openrouter.ai', host_country: null, data_policy: 'unknown', data_policy_note: '', price_known: 'no', price_note: 'no price', receives: 'your chats' },
  selectable: true, selected: false, choice_editable: true, models: ['first/listed'], default_model: '', last_test: null };
const FOUND = { as_of: '2027-06-01T00:00:00+00:00', origin: 'shipped', problem: '', models: 9, providers: 2, find: { more: 3, models: [
  { model: 'anthropic/opal-5-5', name: 'Opal 5.5', released: '2027-02-01', offers: [
    { ...about, provider: 'openrouter', provider_name: 'OpenRouter', model: 'anthropic/opal-5.5', keyed: true, group: null },
    { ...about, provider: 'anthropic', provider_name: 'Anthropic Claude', model: 'opal-5-5', keyed: false, group: null }] }] } };

function hub(routes) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const call = { url: String(url), method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : undefined };
    calls.push(call);
    const answer = routes(call) || { status: 200, body: { integrations: [CARD], search: null, model: { selected: '' } } };
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
  });
  return calls;
}
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); Element.prototype.scrollIntoView = vi.fn(); });

describe('Find a model', () => {
  it('shows who serves a model and opens that provider with the exact model filled in', async () => {
    const calls = hub(({ url }) => url.includes('/api/llm/catalog') && { status: 200, body: FOUND });
    render(<IntegrationsPanel />);
    await screen.findByText('OpenRouter');
    expect(calls.some((c) => c.url.includes('/api/llm/catalog'))).toBe(false);          // nothing is asked before the owner searches
    type('Model name', ' opal 5.5 ');
    fireEvent.click(screen.getByText('find'));
    const list = await screen.findByLabelText('models found');
    expect(calls.at(-1).url).toContain('/api/llm/catalog?find=opal%205.5');
    expect(within(list).getAllByText(/reads 200,000 tokens · reads images · effort low, high · list price \$2 in, \$10 out per million tokens/)).toHaveLength(2);
    expect(screen.getByText(/Model list of 2027-06-01, which came with Nerva/)).toBeTruthy();
    expect(screen.getByText(/3 more/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('open OpenRouter with anthropic/opal-5.5'));
    expect(screen.getByLabelText('Model').value).toBe('anthropic/opal-5.5');
    expect(calls.every((c) => c.method === 'GET')).toBe(true);                           // finding chooses nothing
  });

  it('says when the list is old and when the hub reads it by itself, and neither when it is not so', async () => {
    let extra = { stale: true, automatic: true };
    hub(({ url }) => url.includes('/api/llm/catalog') && { status: 200, body: { ...FOUND, ...extra } });
    render(<IntegrationsPanel />);
    await screen.findByText('OpenRouter');
    type('Model name', 'opal');
    fireEvent.click(screen.getByText('find'));
    expect(await screen.findByText(/It may be out of date: limits and prices are the ones of that day/)).toBeTruthy();
    expect(screen.getByText(/The hub reads it again once a day/)).toBeTruthy();
    extra = { stale: false, automatic: false };
    fireEvent.click(screen.getByText('find'));
    await waitFor(() => expect(screen.queryByText(/It may be out of date/)).toBeNull());
    expect(screen.queryByText(/reads it again/)).toBeNull();
  });

  it('says the higher price of a long request, and the day of a row that was read earlier than the list', async () => {
    const [first, second] = FOUND.find.models[0].offers;
    const offers = [{ ...first, read: '2027-05-01', long_prices: [{ above_tokens: 200000, input_usd: 4, output_usd: 15 }] },
      { ...second, read: '2027-06-01', long_prices: [] }];
    hub(({ url }) => url.includes('/api/llm/catalog') && { status: 200,
      body: { ...FOUND, find: { more: 0, models: [{ ...FOUND.find.models[0], offers }] } } });
    render(<IntegrationsPanel />);
    await screen.findByText('OpenRouter');
    type('Model name', 'opal');
    fireEvent.click(screen.getByText('find'));
    expect(await screen.findByText(/\$2 in, \$10 out per million tokens; above 200,000 tokens \$4 in, \$15 out · read 2027-05-01$/)).toBeTruthy();
    expect(screen.getByText(/\$2 in, \$10 out per million tokens$/)).toBeTruthy();
  });

  it('says where to choose a model of a provider that has no model field here', async () => {
    const claude = { ...CARD, id: 'model.anthropic', name: 'anthropic', display_name: 'Anthropic Claude', selectable: false };
    hub(({ url }) => (url.includes('/api/llm/catalog') ? { status: 200, body: FOUND }
      : url.endsWith('/integrations') ? { status: 200, body: { integrations: [CARD, claude], search: null, model: { selected: '' } } } : null));
    render(<IntegrationsPanel />);
    await screen.findByText('OpenRouter');
    type('Model name', 'opal');
    fireEvent.click(screen.getByText('find'));
    fireEvent.click(await screen.findByLabelText('open Anthropic Claude with opal-5-5'));
    expect(screen.getByText(/To use opal-5-5, set it as this provider's model in the Admin settings/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('manage OpenRouter'));
    expect(screen.queryByText(/To use opal-5-5/)).toBeNull();
  });

  it('fills the model field of a provider whose model is chosen here, although its key alone puts it in use', async () => {
    const claude = { ...CARD, id: 'model.anthropic', name: 'anthropic', display_name: 'Anthropic Claude', selectable: false,
      model_facts: [], chosen_model: 'opal-4', any_model: true };
    hub(({ url }) => (url.includes('/api/llm/catalog') ? { status: 200, body: FOUND }
      : url.endsWith('/integrations') ? { status: 200, body: { integrations: [CARD, claude], search: null, model: { selected: '' } } } : null));
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByLabelText('manage Anthropic Claude'));
    expect(screen.getByLabelText('Model').value).toBe('opal-4');
    type('Model name', 'opal');
    fireEvent.click(screen.getByText('find'));
    fireEvent.click(await screen.findByLabelText('open Anthropic Claude with opal-5-5'));
    expect(screen.getByLabelText('Model').value).toBe('opal-5-5');
    expect(screen.queryByText(/in the Admin settings/)).toBeNull();
    expect(screen.getByText('use this model')).toBeTruthy();
  });

  it('updates the list only when asked, and says why it did not', async () => {
    const calls = hub(({ url }) => url.includes('/catalog/refresh') && { status: 502, body: { ok: false, detail: 'models.dev did not send its list. The list you have stays in use.' } });
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByText('update the list from models.dev'));
    expect(await screen.findByText(/not updated · .*The list you have stays in use/)).toBeTruthy();
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1);
  });

  it('puts the exact model in place of a name before anything is chosen', async () => {
    const calls = hub(({ url, body }) => url.endsWith('/use') && (body.model === 'opal'
      ? { status: 409, body: { error: 'model_alias', model: 'anthropic/opal-5.5', detail: 'opal is another name' } }
      : body.model === 'flash' ? { status: 409, body: { error: 'model_ambiguous', detail: 'flash fits several models here: a/1, b/2. Name one of them.', candidates: ['a/1', 'b/2'] } }
        : { status: 200, body: { ok: true, applied: 'now', model: body.model } }));
    render(<IntegrationsPanel />);
    fireEvent.click(await screen.findByLabelText('manage OpenRouter'));
    expect(screen.getByLabelText('Model').value).toBe('');            // several vendors' models: none is preset
    type('Model', 'flash');
    fireEvent.click(screen.getByText('use this provider'));
    expect(await screen.findByText(/flash fits several models here: a\/1, b\/2/)).toBeTruthy();
    type('Model', 'opal');
    fireEvent.click(screen.getByText('use this provider'));
    expect(await screen.findByText(/opal means anthropic\/opal-5\.5 here/)).toBeTruthy();
    expect(screen.getByLabelText('Model').value).toBe('anthropic/opal-5.5');
    fireEvent.click(screen.getByText('use this provider'));
    await waitFor(() => expect(calls.filter((c) => c.url.endsWith('/use')).map((c) => c.body.model)).toEqual(['flash', 'opal', 'anthropic/opal-5.5']));
    expect(await screen.findByText(/in use now · anthropic\/opal-5\.5/)).toBeTruthy();
  });
});
