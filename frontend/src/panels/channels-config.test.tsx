// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChannelsConfigPanel } from './channels-config';
import { CONSOLE_PANELS } from '../console-routes';

const SECRET = '123456789:typed-telegram-token-AAAA';
const field = (over) => ({ name: 'X', label: 'X', kind: 'text', secret: false, applies: 'restart', set: false,
  source: null, editable: true, value: null, ...over });
const LISTING = { precedence: 'env', setting: 'channels.config', channels: [
  { id: 'telegram', label: 'Telegram', note: '', running: true, restart_required: true, changed: ['TELEGRAM_BOT_TOKEN'], fields: [
    field({ name: 'TELEGRAM_BOT_TOKEN', label: 'Bot token', kind: 'secret', secret: true, set: true, source: 'hub' }),
    field({ name: 'TELEGRAM_ALLOWED_USER_IDS', label: 'Owner ids', kind: 'int_list', set: true, source: 'env', editable: false, value: '42' }),
  ] },
] };

function hub(routes) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    const answer = routes(String(url), method, body);
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Channels panel', () => {
  it('is registered as an admin console panel', () => {
    expect(CONSOLE_PANELS).toContainEqual({ id: 'channels-config', label: 'Channels', group: 'Admin', component: 'ChannelsConfigPanel' });
  });

  it('shows running state, a waiting restart, and a secret only as set', async () => {
    hub(() => ({ status: 200, body: LISTING }));
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText(/Restart Nerva to apply the changes to Telegram/)).toBeTruthy();
    expect(screen.getByText('running')).toBeTruthy();
    fireEvent.click(screen.getAllByText('configure')[0]);
    expect(screen.getByText('set')).toBeTruthy();
    expect(screen.getByText('set in .env')).toBeTruthy();
    expect((screen.getByLabelText('Bot token') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Bot token') as HTMLInputElement).type).toBe('password');
  });

  it('sends a secret once, clears the input, and never renders it', async () => {
    const calls = hub((url, method) => (method === 'PUT'
      ? { status: 200, body: { ok: true, secret: { name: 'TELEGRAM_BOT_TOKEN', set: true, source: 'hub' } } }
      : { status: 200, body: LISTING }));
    const { container } = render(<ChannelsConfigPanel />);
    await screen.findByText('Telegram');
    fireEvent.click(screen.getAllByText('configure')[0]);
    const input = screen.getByLabelText('Bot token') as HTMLInputElement;
    fireEvent.change(input, { target: { value: SECRET } });
    fireEvent.click(screen.getAllByText('save')[0]);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.url).toContain('/api/admin/channels/telegram/secret');
    expect(put.body).toEqual({ name: 'TELEGRAM_BOT_TOKEN', value: SECRET });
    await waitFor(() => expect(container.innerHTML).not.toContain(SECRET));
  });

  it('says why a pasted secret was refused, without the secret (H008)', async () => {
    hub((url, method) => (method === 'PUT'
      ? { status: 422, body: { error: 'invalid_value', field: 'TELEGRAM_BOT_TOKEN', detail: 'the key contains a character that no key has' } }
      : { status: 200, body: LISTING }));
    const { container } = render(<ChannelsConfigPanel />);
    await screen.findByText('Telegram');
    fireEvent.click(screen.getAllByText('configure')[0]);
    fireEvent.change(screen.getByLabelText('Bot token'), { target: { value: SECRET } });
    fireEvent.click(screen.getAllByText('save')[0]);
    expect(await screen.findByText(/TELEGRAM_BOT_TOKEN is not valid: the key contains a character that no key has/)).toBeTruthy();
    expect(container.innerHTML).not.toContain(SECRET);
  });

  it('tests the bot and connects it without a restart, and says what the hub answered (H017, H101)', async () => {
    const waiting = { ...LISTING, channels: [{ ...LISTING.channels[0], running: false, health: null }] };
    const live = { ...LISTING, channels: [{ ...LISTING.channels[0], restart_required: false, changed: [], health: { state: 'healthy', error: null } }] };
    let started = false;
    const calls = hub((url, method) => {
      if (method !== 'POST') return { status: 200, body: started ? live : waiting };
      if (url.endsWith('/test')) return { status: 200, body: { test: { ok: false, kind: 'proxy_error', via: 'proxy', detail: 'The proxy could not be reached.' } } };
      started = true;
      return { status: 200, body: { ok: true, status: 'resumed', detail: 'The bot is connected and receives messages now.' } };
    });
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText('not running')).toBeTruthy();
    fireEvent.click(screen.getAllByText('configure')[0]);
    fireEvent.click(screen.getByText('test'));
    expect(await screen.findByText('The proxy could not be reached.')).toBeTruthy();
    fireEvent.click(screen.getByText('connect now'));
    expect(await screen.findByText('The bot is connected and receives messages now.')).toBeTruthy();
    expect(await screen.findByText('connected')).toBeTruthy();
    expect(calls.filter((c) => c.method === 'POST').map((c) => c.url.replace(/^https?:\/\/[^/]+/, '')))
      .toEqual(['/api/admin/channels/telegram/test', '/api/admin/channels/telegram/activate']);
  });

  it('checks delivery on a running bot only after a second press, and says what Telegram confirmed (H018, H070)', async () => {
    const report = { ok: false, mode: 'live', steps: [
      { step: 'addressed-send', status: 'passed', detail: 'One message arrived.', checks: [] },
      { step: 'media', status: 'failed', detail: 'Telegram confirmed 1 of 2 files.', checks: [] }] };
    const calls = hub((_url, method) => ({ status: 200, body: method === 'POST' ? report : LISTING }));
    render(<ChannelsConfigPanel />);
    await screen.findByText('Telegram');
    fireEvent.click(screen.getAllByText('configure')[0]);
    fireEvent.click(screen.getByText('delivery check'));
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    fireEvent.click(screen.getByText('send 5 messages and 2 files now'));
    expect(await screen.findByText('addressed-send: passed. One message arrived. media: failed. Telegram confirmed 1 of 2 files.')).toBeTruthy();
    expect(calls.filter((c) => c.method === 'POST').map((c) => c.url.replace(/^https?:\/\/[^/]+/, '')))
      .toEqual(['/api/admin/channels/telegram/trial']);
  });

  it('says why a channel is not connected when the hub refuses', async () => {
    hub((_url, method) => (method === 'POST'
      ? { status: 503, body: { error: 'not_ready', detail: 'the hub is starting or stopping' } }
      : { status: 200, body: { ...LISTING, channels: [{ ...LISTING.channels[0], health: { state: 'retrying', error: 'proxy_error' } }] } }));
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText(/connection fails · proxy_error/)).toBeTruthy();
    fireEvent.click(screen.getAllByText('configure')[0]);
    fireEvent.click(screen.getByText('connect now'));
    expect(await screen.findByText('Not connected · the hub is starting or stopping')).toBeTruthy();
  });

  it('writes a plain setting and says why a refused one was refused', async () => {
    const editable = { ...LISTING, channels: [{ ...LISTING.channels[0], fields: [
      LISTING.channels[0].fields[0],
      field({ name: 'TELEGRAM_ALLOWED_USER_IDS', label: 'Owner ids', kind: 'int_list' }),
    ] }] };
    const calls = hub((url, method) => (method === 'PUT'
      ? { status: 422, body: { error: 'invalid_value', field: 'TELEGRAM_ALLOWED_USER_IDS' } }
      : { status: 200, body: editable }));
    render(<ChannelsConfigPanel />);
    await screen.findByText('Telegram');
    fireEvent.click(screen.getAllByText('configure')[0]);
    fireEvent.change(screen.getByLabelText('Owner ids'), { target: { value: 'bad ids' } });
    fireEvent.click(screen.getAllByText('save')[1]);
    expect(await screen.findByText(/TELEGRAM_ALLOWED_USER_IDS not changed · TELEGRAM_ALLOWED_USER_IDS is not valid/)).toBeTruthy();
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ values: { TELEGRAM_ALLOWED_USER_IDS: 'bad ids' } });
  });
});
