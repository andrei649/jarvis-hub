// @ts-nocheck
/* H377: see prices and abilities, pick a model, choose it, and read what the provider says of it. */
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntegrationsPanel } from './integrations';

const SONNET = { context_tokens: 200000, vision: true, tools: true, efforts: ['low', 'high'], input_usd: 3, output_usd: 15, price_checked: '2026-08-18' };
const key = (name, set = true) => ({ names: [name], name, set, source: set ? 'hub' : null, hint: null, editable: true, own: set, shared_with: [] });
const provider = (over) => ({
  kind: 'model', origin: 'native', status: 'key_set', selectable: true, selected: false, choice_editable: true, last_test: null, models: [], model_facts: [],
  chosen_model: '', any_model: true,
  facts: { host: 'api.example', host_country: null, data_policy: 'no-training', data_policy_note: '', price_known: 'some', price_note: '', receives: 'your conversations' }, ...over });
const ANTHROPIC = provider({ id: 'model.anthropic', name: 'anthropic', display_name: 'Anthropic Claude', selectable: false, key: key('ANTHROPIC_API_KEY'),
  models: ['claude-sonnet-4-6'], chosen_model: 'claude-sonnet-4-6', selected: true, status: 'active',
  model_facts: [{ model: 'claude-sonnet-4-6', about: SONNET }, { model: 'claude-odd', about: { context_tokens: 0, vision: null, tools: null, efforts: null, input_usd: null, output_usd: null } }] });
const OPENROUTER = provider({ id: 'model.openrouter', name: 'openrouter', display_name: 'OpenRouter', key: key('OPENROUTER_API_KEY') });
const LIST = Array.from({ length: 12 }, (_, n) => ({ model: `acme/model-${n}`, about: { input_usd: n, output_usd: n * 2, price_from: 'provider', vision: false, tools: true } }))
  .concat([{ model: 'anthropic/claude-opus-4.6', about: { ...SONNET, input_usd: 5, output_usd: 25, price_checked: '', price_from: 'provider' } }]);

let calls = [];
let answers = {};
beforeEach(() => {
  localStorage.clear(); calls = []; answers = {};
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url), body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ path, body });
    const said = Object.entries(answers).find(([end]) => path.endsWith(end))?.[1];
    const { status = 200, ...json } = said || (path.endsWith('/api/admin/integrations') ? { integrations: [ANTHROPIC, OPENROUTER] } : {});
    return { ok: status < 400, status, json: async () => json };
  });
});
afterEach(cleanup);
const open = async (name) => {
  render(<IntegrationsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: `manage ${name}` }));
};
const asked = (end) => calls.filter(call => call.path.endsWith(end)).map(call => call.body);

it('shows price and abilities before a choice, and says unknown for what nobody recorded', async () => {
  await open('Anthropic Claude');
  const table = screen.getByRole('table', { name: 'Anthropic Claude models' });
  const [known, odd] = within(table).getAllByRole('row').slice(1);
  expect(within(known).getAllByRole('cell').map(cell => cell.textContent)).toEqual([
    'claude-sonnet-4-6 in use', '$3', '$15', 'context 200,000 · images yes · tools yes · effort low/high']);
  expect(within(odd).getAllByRole('cell').slice(1).map(cell => cell.textContent)).toEqual([
    'unknown', 'unknown', 'context unknown · images unknown · tools unknown · effort unknown']);
  expect(screen.getByText(/List prices as checked on 2026-08-18/)).toBeTruthy();
  expect(asked('/models')).toEqual([]);      // nobody was asked for it
});

it("reads a provider's own list, finds a model by the name people use, chooses it and probes it", async () => {
  answers = {
    '/model.openrouter/models': { models: LIST, complete: true },
    '/model.openrouter/use': { ok: true, model: 'anthropic/claude-opus-4.6' },
    '/model.openrouter/test': { test: { ok: true, model_listed: false, message: 'The provider accepted the key. It does not list anthropic/claude-opus-4.6.' } },
  };
  await open('OpenRouter');
  expect(screen.getByText(/Nerva has no model list of its own for OpenRouter/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'read the list from OpenRouter' }));
  expect(await screen.findByText('13 models')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Find a model'), { target: { value: 'Claude Opus 4-6' } });
  expect(screen.getAllByRole('button', { name: /^pick / })).toHaveLength(1);
  expect(screen.getByText('$25')).toBeTruthy();
  expect(screen.getByText(/Prices are OpenRouter's own/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'pick anthropic/claude-opus-4.6' }));
  expect(screen.getByLabelText('Model').value).toBe('anthropic/claude-opus-4.6');
  expect(asked('/use')).toEqual([]);         // picking a row chooses nothing yet
  fireEvent.click(screen.getByRole('button', { name: 'use this provider' }));
  await waitFor(() => expect(asked('/model.openrouter/test')).toEqual([{ model: 'anthropic/claude-opus-4.6' }]));
  expect(asked('/model.openrouter/use')).toEqual([{ model: 'anthropic/claude-opus-4.6' }]);
  expect(await screen.findByText(/It does not list anthropic\/claude-opus-4\.6/)).toBeTruthy();
});

it('chooses the model of a provider that answers as soon as its key is set', async () => {
  answers = { '/model.anthropic/use': { ok: true, model: 'claude-odd' } };
  await open('Anthropic Claude');
  fireEvent.click(screen.getByRole('button', { name: 'pick claude-odd' }));
  fireEvent.click(screen.getByRole('button', { name: 'use this model' }));
  await waitFor(() => expect(asked('/model.anthropic/use')).toEqual([{ model: 'claude-odd' }]));
});

it('says why a list was not read, and keeps the models it already shows', async () => {
  answers = { '/model.anthropic/models': { status: 409, error: 'models_unavailable', detail: "Anthropic Claude's list was not read: the provider refused this key" } };
  await open('Anthropic Claude');
  fireEvent.click(screen.getByRole('button', { name: 'read the list from Anthropic Claude' }));
  expect(await screen.findByText(/not read · .*the provider refused this key/)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'pick claude-sonnet-4-6' })).toBeTruthy();
});
