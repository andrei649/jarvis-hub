// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { CustomEndpointsPanel } from './custom-endpoints';

const catalog = { endpoints: [{ key: 'office', identity: 'custom:office', name: 'Office',
  host: 'example.org', model: 'm', auth_type: 'bearer', data_policy: 'unknown',
  destination_class: 'public', revision: 2, active: false, credential_configured: false,
  credential_generation: 0 }], choice_epoch: 7, active: null,
  legacy_recovery_candidate: null, unavailable: false };

function mockResponses() {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    calls.push([String(url), init]);
    return { ok: true, status: 200, json: async () =>
      init.method === 'GET' || !init.method ? catalog : { ok: true } };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('named custom endpoint owner panel', () => {
  it('shows an unsuccessful models validation as a failure', async () => {
    global.fetch = vi.fn(async (url, init = {}) => ({
      ok: true, status: 200, json: async () =>
        String(url).endsWith('/validate') ? { ok: false, models: 0, identity: 'custom:office' }
        : { ...catalog, endpoints: [{ ...catalog.endpoints[0], active: true }], active: 'custom:office' },
    }));
    render(<CustomEndpointsPanel />);
    await screen.findByText(/Office · custom:office/);
    fireEvent.click(screen.getByText('Validate /models'));
    await screen.findByText(/validation failed/);
    expect(screen.queryByText(/validation completed/)).toBeNull();
  });
  it('uses revisioned activation and an explicit price acknowledgement', async () => {
    const calls = mockResponses();
    render(<CustomEndpointsPanel />);
    await screen.findByText(/Office · custom:office/);
    const activate = screen.getByText('Activate');
    expect(activate.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I acknowledge unknown model price/));
    fireEvent.click(screen.getByLabelText(/Grant this exact LAN or public destination for activation/));
    fireEvent.click(activate);
    await waitFor(() => expect(calls.some(([url]) => url.includes('/office/activate'))).toBe(true));
    const [, init] = calls.find(([url]) => url.includes('/office/activate'));
    expect(JSON.parse(init.body)).toEqual({ expected_revision: 2,
      expected_choice_epoch: 7, acknowledge_unknown_price: true,
      acknowledge_data_policy: false, grant_destination: true });
  });

  it('keeps the secret input empty after a credential mutation', async () => {
    const calls = mockResponses();
    render(<CustomEndpointsPanel />);
    await screen.findByText(/Office · custom:office/);
    fireEvent.click(screen.getByText('Credential'));
    const field = screen.getByLabelText('secret for office');
    fireEvent.change(field, { target: { value: 'synthetic-private-key' } });
    fireEvent.click(screen.getByText('Set or rotate'));
    await waitFor(() => expect(field.value).toBe(''));
    expect(screen.queryByText('synthetic-private-key')).toBeNull();
    const [, init] = calls.find(([url, options]) =>
      url.includes('/office/credential') && options.method === 'PUT');
    expect(JSON.parse(init.body)).toEqual({ secret: 'synthetic-private-key' });
  });

  it('clears a refused secret and shows only the bounded refusal', async () => {
    global.fetch = vi.fn(async (url, init = {}) => {
      if (String(url).includes('/credential') && init.method === 'PUT') {
        return { ok: false, status: 409, json: async () => ({ error: 'custom_endpoint_refused' }) };
      }
      return { ok: true, status: 200, json: async () => catalog };
    });
    render(<CustomEndpointsPanel />);
    await screen.findByText(/Office · custom:office/);
    fireEvent.click(screen.getByText('Credential'));
    const field = screen.getByLabelText('secret for office');
    fireEvent.change(field, { target: { value: 'synthetic-refused-secret' } });
    fireEvent.click(screen.getByText('Set or rotate'));
    await waitFor(() => expect(field.value).toBe(''));
    expect(screen.queryByText('synthetic-refused-secret')).toBeNull();
    expect(screen.getByText(/refused · HTTP 409/)).toBeTruthy();
  });

  const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

  it('sends the declared headers, body and price with a new endpoint', async () => {
    const calls = mockResponses();
    render(<CustomEndpointsPanel />);
    await screen.findByText(/Office · custom:office/);
    for (const [field, value] of [['key', 'lab'], ['name', 'Lab'], ['base_url', 'http://127.0.0.1:9/v1'], ['model', 'm']])
      fill(field, value);
    // One call without a price holds the day's cloud requests: said before the owner adds one.
    expect(screen.getByText(/With a daily cloud cap, set the price before the first turn/)).toBeTruthy();
    fill('extra headers new endpoint', 'X-Title: home hub\nX-Route: a:b');
    fill('extra body new endpoint', '{"top_p": 0.9}');
    fill('input price new endpoint', '1.5');
    fill('output price new endpoint', '0');
    fireEvent.click(screen.getByText('Add without probing'));
    await waitFor(() => expect(calls.some(([, init]) => init.method === 'POST')).toBe(true));
    const [, init] = calls.find(([, options]) => options.method === 'POST');
    expect(JSON.parse(init.body)).toEqual({ key: 'lab', name: 'Lab', base_url: 'http://127.0.0.1:9/v1',
      model: 'm', auth_type: 'none', data_policy: 'unknown', grant_destination: false,
      options: { extra_headers: { 'X-Title': 'home hub', 'X-Route': 'a:b' }, extra_body: { top_p: 0.9 },
        input_usd_per_mtok: 1.5, output_usd_per_mtok: 0 } });
  });

  it('shows option names and prices, and replaces them against the seen revision', async () => {
    const calls = mockResponses();
    const known = { ...catalog, endpoints: [{ ...catalog.endpoints[0], options: {
      extra_headers: ['x-title'], extra_body: ['top_p'], input_usd_per_mtok: 1, output_usd_per_mtok: 2 } }] };
    const plain = global.fetch;
    global.fetch = vi.fn(async (url, init = {}) => init.method && init.method !== 'GET' ? plain(url, init)
      : { ok: true, status: 200, json: async () => known });
    render(<CustomEndpointsPanel />);
    await screen.findByText('headers x-title · body top_p · your price $1 in / $2 out per million tokens');
    fireEvent.click(screen.getByText('Options'));
    fill('input price office', '3');
    fill('output price office', '4');
    fireEvent.click(screen.getByText('Save options'));
    await screen.findByText('Options replaced');
    const [url, init] = calls.find(([, options]) => options.method === 'PUT');
    expect(url).toMatch(/custom-endpoints\/office$/);
    expect(JSON.parse(init.body)).toEqual({ expected_revision: 2,
      options: { input_usd_per_mtok: 3, output_usd_per_mtok: 4 } });
  });

  it('names the refused field and never sends a draft it cannot read', async () => {
    const sent = [];
    global.fetch = vi.fn(async (url, init = {}) => {
      if (init.method !== 'PUT') return { ok: true, status: 200, json: async () => catalog };
      sent.push(init);
      return { ok: false, status: 422, json: async () => ({ error: 'custom_endpoint_option_refused',
        field: 'extra_headers', reason: 'holds_a_credential' }) };
    });
    render(<CustomEndpointsPanel />);
    await screen.findByText(/Office · custom:office/);
    fireEvent.click(screen.getByText('Options'));
    fill('extra body office', '{nope');
    fireEvent.click(screen.getByText('Save options'));
    await screen.findByText(/not sent · extra body is not valid JSON/);
    fill('extra body office', '');
    fill('extra headers office', 'X-A: first\nx-a: second');
    fireEvent.click(screen.getByText('Save options'));
    const twice = await screen.findByText(/not sent · a header name is given twice/);
    expect(twice.textContent).not.toMatch(/first|second/);
    expect(sent).toHaveLength(0);
    fill('extra headers office', 'X-Trace: synthetic-value');
    fireEvent.click(screen.getByText('Save options'));
    const status = await screen.findByText(/extra headers: holds a credential/);
    expect(status.textContent).not.toContain('synthetic-value');
  });
});
