// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChannelsConfigPanel, shapeProblem } from './channels-config';
import { CONSOLE_PANELS } from '../console-routes';

const SECRET = '123456789:typed-telegram-token-AAAA-BBBB-CCCC';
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

  it('cuts the bot off for the connection check only after a second press, and shows each step (H083, H092)', async () => {
    const report = { ok: false, mode: 'live', steps: [
      { step: 'reconnect', status: 'passed', detail: 'It was connected again by itself.', checks: [] },
      { step: 'pause', status: 'failed', detail: '/platform resume did not connect it.', checks: [] }] };
    const calls = hub((_url, method) => ({ status: 200, body: method === 'POST' ? report : LISTING }));
    render(<ChannelsConfigPanel />);
    await screen.findByText('Telegram');
    fireEvent.click(screen.getAllByText('configure')[0]);
    // A first press of the other check does not count as the first press of this one.
    fireEvent.click(screen.getByText('delivery check'));
    fireEvent.click(screen.getByText('connection check'));
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    fireEvent.click(screen.getByText('cut the bot off for half a minute now'));
    expect(await screen.findByText('reconnect: passed. It was connected again by itself. pause: failed. /platform resume did not connect it.')).toBeTruthy();
    const sent = calls.filter((c) => c.method === 'POST');
    expect(sent.map((c) => c.url.replace(/^https?:\/\/[^/]+/, ''))).toEqual(['/api/admin/channels/telegram/trial']);
    expect(sent[0].body).toEqual({ steps: ['rich', 'menu', 'reconnect', 'pause'] });
  });

  it('asks for a voice note only after a second press and says which part of the way failed (H071)', async () => {
    const report = { ok: false, mode: 'live', steps: [
      { step: 'voice', status: 'failed', detail: 'The answer was not spoken: the speech engine failed. Its words stand.', checks: [] }] };
    const calls = hub((_url, method) => ({ status: 200, body: method === 'POST' ? report : LISTING }));
    render(<ChannelsConfigPanel />);
    await screen.findByText('Telegram');
    fireEvent.click(screen.getAllByText('configure')[0]);
    fireEvent.click(screen.getByText('voice check'));
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    fireEvent.click(screen.getByText('the bot asks me for a voice note now'));
    expect(await screen.findByText('voice: failed. The answer was not spoken: the speech engine failed. Its words stand.')).toBeTruthy();
    expect(calls.filter((c) => c.method === 'POST')[0].body).toEqual({ steps: ['voice'] });
  });

  it('says in words what a conflict on the bot means (H100)', async () => {
    hub(() => ({ status: 200, body: { ...LISTING, channels: [{ ...LISTING.channels[0], health: { state: 'retrying', error: 'conflict' } }] } }));
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText('connection fails · another program reads this bot, or a webhook is set for it')).toBeTruthy();
  });

  it('calls a browser channel without a window and a voice channel with a closed microphone running, and says which (H100, H118)', async () => {
    const row = LISTING.channels[0];
    hub(() => ({ status: 200, body: { ...LISTING, channels: [
      { ...row, id: 'web', label: 'Browser', health: { state: 'idle', error: 'window_lost' } },
      { ...row, id: 'voice', label: 'Voice', health: { state: 'stopped', error: 'not_consented' } }] } }));
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText('running · no window open')).toBeTruthy();
    expect(screen.getByText('running · the microphone of this computer is not allowed')).toBeTruthy();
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
    fireEvent.change(screen.getByLabelText('Owner ids'), { target: { value: '42, 43' } });
    fireEvent.click(screen.getAllByText('save')[1]);
    expect(await screen.findByText(/TELEGRAM_ALLOWED_USER_IDS not changed · TELEGRAM_ALLOWED_USER_IDS is not valid/)).toBeTruthy();
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ values: { TELEGRAM_ALLOWED_USER_IDS: '42, 43' } });
  });

  /* A hub that keeps one Telegram card and its senders, as the real one answers. */
  function cardHub({ enabled = true, senders = [], owner_ids = 0, decide = () => ({}) } = {}) {
    const state = { enabled, senders };
    const calls = hub((url, method, body) => {
      const path = url.replace(/^https?:\/\/[^/]+/, '');
      if (path.startsWith('/api/channels/pairing?')) return { status: 200, body: { senders: state.senders, owner_ids, summary: { enabled: true } } };
      if (path === '/api/channels/pairing/decide') return { status: 200, body: { audited: true, ...decide(state, body) } };
      if (path === '/api/channels/pairing/link') return { status: 200, body: { ok: true, token: 'tok', ttl_seconds: 300, url: body.bot_username ? `https://t.me/${body.bot_username}?start=tok` : '' } };
      if (path.endsWith('/deactivate')) { state.enabled = false; return { status: 200, body: { ok: true, detail: 'The Telegram channel is off, and stays off after a restart.' } }; }
      if (path.endsWith('/activate')) { state.enabled = true; return { status: 200, body: { ok: true, detail: 'The bot is connected and receives messages now.' } }; }
      return { status: 200, body: { ...LISTING, channels: [{ ...LISTING.channels[0], restart_required: false, changed: [], bot: state.enabled ? 'house_bot' : null,
        running: state.enabled, enabled: state.enabled, switch: state.enabled, setup: ['Open @BotFather.', 'Press test.'] }] } };
    });
    const posts = () => calls.filter((c) => c.method === 'POST').map((c) => [c.url.replace(/^https?:\/\/[^/]+/, ''), c.body]);
    return { calls, posts, state };
  }

  it('turns a channel off and on again with its switch, now (H151)', async () => {
    const { posts } = cardHub();
    render(<ChannelsConfigPanel />);
    const on = await screen.findByRole('switch', { name: 'Telegram is on' }) as HTMLInputElement;
    expect(on.checked).toBe(true);
    fireEvent.click(on);
    expect(await screen.findByText('The Telegram channel is off, and stays off after a restart.')).toBeTruthy();
    expect(await screen.findByText('turned off')).toBeTruthy();
    await waitFor(() => expect((screen.getByRole('switch') as HTMLInputElement).checked).toBe(false));
    fireEvent.click(screen.getByRole('switch'));
    expect(await screen.findByText('The bot is connected and receives messages now.')).toBeTruthy();
    await waitFor(() => expect((screen.getByRole('switch') as HTMLInputElement).checked).toBe(true));
    expect(posts().map(([path]) => path)).toEqual(['/api/admin/channels/telegram/deactivate', '/api/admin/channels/telegram/activate']);
  });

  it('turns off, and not on again, a channel that is chosen off and still runs (H151)', async () => {
    // Turned off in Settings, or a stop that was not confirmed: "press the switch again" has to stop it.
    const row = { ...LISTING.channels[0], running: true, switch: false, enabled: false, restart_required: true, changed: ['channels.telegram_enabled'] };
    const calls = hub((url, method) => {
      if (method === 'POST') { row.running = false; row.restart_required = false; return { status: 200, body: { ok: true, detail: 'It is off.' } }; }
      return { status: 200, body: { ...LISTING, channels: [row] } };
    });
    render(<ChannelsConfigPanel />);
    expect(await screen.findByText(/Telegram is turned off but still runs/)).toBeTruthy();
    expect(screen.queryByText(/press connect now\.$/)).toBeNull();
    fireEvent.click(screen.getByRole('switch', { name: 'Telegram is on' }));
    expect(await screen.findByText('It is off.')).toBeTruthy();
    expect(calls.filter((c) => c.method === 'POST').map((c) => c.url.replace(/^.*\/channels\//, ''))).toEqual(['telegram/deactivate']);
    await waitFor(() => expect((screen.getByRole('switch') as HTMLInputElement).checked).toBe(false));
  });

  it('shows the steps, and sends nothing that is not a bot token (H118)', async () => {
    const { calls } = cardHub();
    const { container } = render(<ChannelsConfigPanel />);
    fireEvent.click(await screen.findByText('configure'));
    expect(screen.getByRole('list', { name: 'set up Telegram' }).textContent).toBe('Open @BotFather.Press test.');
    for (const wrong of ['my token', '123456789:short', `x${SECRET}`]) {
      fireEvent.change(screen.getByLabelText('Bot token'), { target: { value: wrong } });
      fireEvent.click(screen.getAllByText('save')[0]);
      expect(await screen.findByText(/Bot token not saved · That is not a bot token/)).toBeTruthy();
      expect(container.innerHTML).not.toContain(wrong);
    }
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
  });

  it.each([
    ['int_list', '1, two', false], ['int_list', '1, -2', true], ['id', '-100', false], ['id', '42', true], ['int', '1.5', false],
    ['int', '60', true], ['proxy', 'proxy:3128', false], ['proxy', 'http://proxy:3128', true], ['list', 'host, hud', true], ['int', '', true],
  ])('checks a field of the kind %s before it is sent: %s', (kind, value, fine) => {
    expect(shapeProblem({ name: 'X', kind }, value) === null).toBe(fine);
  });

  it('approves then revokes a sender on the Telegram card, which shows no other channel (H201)', async () => {
    const senders = [
      { channel: 'telegram', sender_id: '901', name: 'old friend', status: 'allowed', heard: true },
      { channel: 'telegram', sender_id: '902', name: 'new person', status: 'pending', heard: false },
      { channel: 'voice', sender_id: '903', name: 'kitchen', status: 'pending', heard: false },
    ];
    const { posts } = cardHub({ senders, decide: (state, body) => {
      const approve = body.action === 'approve';
      state.senders = approve ? senders.map((s) => (s.sender_id === body.sender_id ? { ...s, status: 'allowed', heard: true } : s))
        : state.senders.filter((s) => s.sender_id !== body.sender_id);
      return approve ? { status: 'allowed', heard: true } : { unpaired: true, heard: false };
    } });
    render(<ChannelsConfigPanel />);
    fireEvent.click(await screen.findByText('configure'));
    expect(await screen.findByText('1 waiting · 1 approved · 0 blocked')).toBeTruthy();
    expect(screen.queryByText('kitchen')).toBeNull();
    // Who waits for an answer comes first.
    expect(screen.getByRole('list', { name: 'senders' }).textContent).toMatch(/^new person902/);
    fireEvent.click(screen.getByRole('button', { name: 'approve 902' }));
    expect(await screen.findByText('902 approved')).toBeTruthy();
    fireEvent.click(await screen.findByRole('button', { name: 'unpair 902' }));
    expect(await screen.findByText('902 revoked; they can ask again')).toBeTruthy();
    await waitFor(() => expect(screen.queryByText('new person')).toBeNull());
    expect(posts()).toEqual([
      ['/api/channels/pairing/decide', { channel: 'telegram', sender_id: '902', action: 'approve' }],
      ['/api/channels/pairing/decide', { channel: 'telegram', sender_id: '902', action: 'unpair' }]]);
  });

  it('says when revoking or approving does not settle who is heard (H201)', async () => {
    cardHub({ owner_ids: 1, senders: [
      { channel: 'telegram', sender_id: '7', status: 'allowed', heard: true, allowlisted: true },
      { channel: 'telegram', sender_id: '8', status: 'pending', heard: false }],
    decide: (_state, body) => (body.action === 'approve' ? { status: 'allowed', heard: false } : { unpaired: true, heard: true, allowlisted: true }) });
    render(<ChannelsConfigPanel />);
    fireEvent.click(await screen.findByText('configure'));
    expect(await screen.findByText(/Owner ids are set, so the bot answers only them/)).toBeTruthy();
    expect(screen.getByText('always heard: in the owner ids')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'unpair 7' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/7 revoked.*but the bot still answers them/);
    fireEvent.click(screen.getByRole('button', { name: 'approve 8' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/8 approved, but the bot does not answer them/));
  });

  it('pairs a phone with a link that names the connected bot, with no name typed (H118)', async () => {
    const { posts } = cardHub();
    render(<ChannelsConfigPanel />);
    fireEvent.click(await screen.findByText('configure'));
    fireEvent.click(await screen.findByText('pair a phone'));
    expect(await screen.findByText('https://t.me/house_bot?start=tok')).toBeTruthy();
    expect(screen.getByText(/One use, then dead/)).toBeTruthy();
    expect(posts()).toEqual([['/api/channels/pairing/link', { channel: 'telegram', bot_username: 'house_bot' }]]);
  });
});
