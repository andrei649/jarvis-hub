// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChannelsConfigPanel } from './channels-config';

const KEY = 'typed-acme-key-4471';
const ROW = { id: 'ext-acme-main', extension: 'acme', version: '1.0.0', label: 'Acme Chat', host: 'api.acme.test',
  poll_seconds: 5, on: false, running: false, health: null, why: null, send_kinds: ['channel.send'],
  keys: [{ name: 'bot_key', label: 'Bot key', required: true, set: false }, { name: 'workspace', label: 'Workspace', required: false, set: false }] };

function hub(rows, answers = {}) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url), method = init.method || 'GET';
    calls.push({ path, method, body: init.body ? JSON.parse(init.body) : undefined });
    const body = method !== 'GET' ? (answers[path.split('/').pop()] || { ok: true })
      : path.endsWith('/channels/packages') ? { channels: rows() } : path.includes('/pairing') ? { senders: [], summary: {} } : { channels: [] };
    return { ok: true, status: 200, json: async () => body };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('messengers from extensions', () => {
  it('draws nothing while no extension adds one', async () => {
    const calls = hub(() => []);
    render(<ChannelsConfigPanel />);
    await waitFor(() => expect(calls.some((c) => c.path.endsWith('/channels/packages'))).toBe(true));
    expect(screen.queryByLabelText('messengers from extensions')).toBeNull();
  });

  it('takes a key once, never shows it, and turns the messenger on only when asked', async () => {
    let row = ROW;
    const calls = hub(() => [row], { enable: { ok: false, status: 'missing_key', detail: 'Acme Chat: It was not turned on: these keys are not set: Bot key.' } });
    const { container } = render(<ChannelsConfigPanel />);
    const flip = await screen.findByRole('switch', { name: 'Acme Chat is on' });
    expect((flip as HTMLInputElement).checked).toBe(false);
    expect(calls.some((c) => c.method !== 'GET')).toBe(false);
    fireEvent.click(flip);
    expect(await screen.findByText(/these keys are not set: Bot key/)).toBeTruthy();

    fireEvent.click(screen.getByLabelText('configure Acme Chat'));
    expect(screen.getByText('api.acme.test')).toBeTruthy();
    expect(screen.queryByText('pair a phone')).toBeNull();          // this messenger knows no pairing links
    const input = screen.getByLabelText('Bot key') as HTMLInputElement;
    expect(input.type).toBe('password');
    row = { ...ROW, keys: [{ ...ROW.keys[0], set: true }, ROW.keys[1]] };
    fireEvent.change(input, { target: { value: KEY } });
    fireEvent.click(screen.getAllByText('save')[0]);
    await waitFor(() => expect(calls.find((c) => c.method === 'PUT')).toMatchObject({
      path: expect.stringMatching(/\/api\/admin\/channels\/packages\/ext-acme-main\/secret$/), body: { name: 'bot_key', value: KEY } }));
    await screen.findByText('set');
    expect(container.innerHTML).not.toContain(KEY);
    expect(calls.filter((c) => c.path.endsWith('/enable')).length).toBe(1);
  });

  it('says why one that is on does not get through, and turns it off', async () => {
    const calls = hub(() => [{ ...ROW, on: true, running: true, health: { state: 'fatal' }, why: 'the service does not accept the key' }]);
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText(/stopped by an error · the service does not accept the key/)).toBeTruthy();
    fireEvent.click(screen.getByRole('switch', { name: 'Acme Chat is on' }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith('/ext-acme-main/disable') && c.method === 'POST')).toBe(true));
  });
});
