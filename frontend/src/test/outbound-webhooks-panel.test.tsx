// @ts-nocheck
/* H409: the outbound half of the WEBHOOKS card, drawn from the card itself. fetch is mocked. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { WebhooksPanel } from '../panels/webhooks';

const EVENTS = [
  { event: 'tool.completed', about: "a tool call ended: the tool's name and status", carries_command_text: false },
  { event: 'approval.smart.requested', about: 'a command waits', carries_command_text: true },
];
const row = (more = {}) => ({ id: 'whs_1', name: 'ci', url: 'https://ci.example.test/…', readable: true, enabled: true,
  events: ['tool.completed'], waiting: 1, delivered: 3, failed: 0, dropped: 0, last: null, ...more });
let hooks; let calls; let hold; let refuse; let ping;
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });

beforeEach(() => {
  localStorage.clear(); localStorage.setItem('hud.admin_token', 'admin-key');
  hooks = [row()]; calls = []; hold = ''; refuse = null;
  ping = { ok: true, delivery: { id: 'd', event: 'webhook.ping', state: 'delivered', attempts: 1, max_attempts: 5, status: 200 } };
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = new URL(String(url), 'http://hub.test').pathname;
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    if (!path.startsWith('/api/outbound-webhooks')) return reply(200, { webhooks: [] });
    calls.push({ method, path, body, admin: (init.headers || {})['X-Admin-Token'] });
    if (method !== 'GET' && refuse) return reply(422, refuse);
    if (path.endsWith('/test')) return reply(200, ping);
    if (path.endsWith('/rotate')) return reply(200, { ...hooks[0], signing_secret: 'second-one-time' });
    if (path.endsWith('/deliveries')) return reply(200, { deliveries: [{ id: 'd1', event: 'tool.completed', state: 'waiting',
      attempts: 1, max_attempts: 5, status: 503, detail: 'the receiver had a fault', created_at: 1790000000, next_at: 1790000005 }] });
    if (method === 'GET') return reply(200, { webhooks: hooks, events: EVENTS, running: true, hold: hold || null, hold_text: hold });
    if (method === 'POST') { hooks = [...hooks, row({ id: 'whs_2', name: body.name })]; return reply(201, { ...hooks[1], signing_secret: 'first-one-time' }); }
    if (method === 'PATCH') { hooks = [row(body)]; return reply(200, { ok: true, webhook: hooks[0] }); }
    hooks = []; return reply(200, { ok: true });
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const sent = (method) => calls.filter((call) => call.method === method);

describe('outbound webhooks', () => {
  it('registers an address for the ticked events, with the admin credential, and shows its secret once', async () => {
    render(<WebhooksPanel />);
    await screen.findByText('ci');
    fireEvent.click(screen.getByText('add webhook'));
    expect((await screen.findByTestId('outbound-note')).textContent).toContain('at least one event');
    expect(sent('POST')).toEqual([]);
    fireEvent.change(screen.getByLabelText('outbound address'), { target: { value: ' https://b.example.test/x ' } });
    fireEvent.change(screen.getByLabelText('outbound name'), { target: { value: 'board' } });
    fireEvent.click(screen.getByLabelText('tool.completed'));
    fireEvent.click(screen.getByText('add webhook'));
    expect((await screen.findByTestId('outbound-secret')).textContent).toBe('first-one-time');
    expect(sent('POST')[0]).toMatchObject({ path: '/api/outbound-webhooks', admin: 'admin-key',
      body: { url: 'https://b.example.test/x', name: 'board', events: ['tool.completed'] } });
    expect(screen.getByText('add webhook').disabled).toBe(true);
    fireEvent.click(within(screen.getByTestId('outbound-reveal')).getByText('I have saved it'));
    expect(document.body.textContent).not.toContain('first-one-time');
  });

  it('marks the events that carry command text, and ticks none by itself', async () => {
    render(<WebhooksPanel />);
    const box = await screen.findByLabelText('approval.smart.requested');
    expect(box.closest('label').textContent).toContain('command text');
    expect(screen.getByLabelText('tool.completed').closest('label').textContent).not.toContain('command text');
    expect(box.checked || screen.getByLabelText('tool.completed').checked).toBe(false);
  });

  it('says why nothing is sent', async () => {
    hold = 'the emergency stop is on; it sends again when you lift it';
    render(<WebhooksPanel />);
    expect((await screen.findByTestId('outbound-hold')).textContent).toContain('the emergency stop is on');
  });

  it('tests a webhook and shows what the receiver answered, or why nothing was sent', async () => {
    render(<WebhooksPanel />);
    fireEvent.click(await screen.findByLabelText('test ci'));
    await waitFor(() => expect(screen.getByTestId('outbound-note').textContent).toContain('HTTP 200'));
    ping = { ok: false, delivery: null, hold_text: 'the hub runs in safe mode' };
    fireEvent.click(screen.getByLabelText('test ci'));
    await waitFor(() => expect(screen.getByTestId('outbound-note').textContent).toContain('nothing sent · the hub runs in safe mode'));
  });

  it('shows the deliveries of a webhook with the tries and the next one', async () => {
    render(<WebhooksPanel />);
    fireEvent.click(await screen.findByText('ci'));
    const line = await screen.findByText(/try 1 of 5/);
    expect(line.textContent).toContain('HTTP 503');
    expect(line.textContent).toContain('the receiver had a fault');
    expect(line.textContent).toContain('next try');
  });

  it('asks before it deletes and before it ends a secret, and switches off at once', async () => {
    render(<WebhooksPanel />);
    fireEvent.click(await screen.findByLabelText('switch off ci'));
    await waitFor(() => expect(sent('PATCH')[0].body).toEqual({ enabled: false }));
    fireEvent.click(await screen.findByLabelText('new secret for ci'));
    expect(sent('POST')).toEqual([]);
    fireEvent.click(await screen.findByLabelText('end the old secret of ci'));
    expect((await screen.findByTestId('outbound-secret')).textContent).toBe('second-one-time');
    fireEvent.click(screen.getByText('I have saved it'));
    fireEvent.click(await screen.findByLabelText('delete ci'));
    expect(sent('DELETE')).toEqual([]);
    fireEvent.click(await screen.findByLabelText('delete ci for good'));
    await waitFor(() => expect(screen.queryByLabelText('delete ci')).toBeNull());
    expect(sent('DELETE')[0].path).toBe('/api/outbound-webhooks/whs_1');
  });

  it('shows the hub’s own reason when it refuses', async () => {
    refuse = { error: 'http:// is only for an address of this computer', code: 'url' };
    render(<WebhooksPanel />);
    fireEvent.change(await screen.findByLabelText('outbound address'), { target: { value: 'http://x.test' } });
    fireEvent.click(await screen.findByLabelText('tool.completed'));
    fireEvent.click(screen.getByText('add webhook'));
    await waitFor(() => expect(screen.getByTestId('outbound-note').textContent).toContain('http:// is only for'));
    expect(screen.getByLabelText('outbound address').value).toBe('http://x.test');
  });
});
