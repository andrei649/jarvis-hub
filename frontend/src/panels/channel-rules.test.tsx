// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ChannelsConfigPanel } from './channels-config';
import { inWords, placeName, ruleOf } from './channel-rules';

const now = (over = {}) => ({ mention: true, observe: false, answer: true, wake_words: [], senders: 'any', hours: 'always', ...over });
const ROOM = ['mention', 'wake_words', 'observe', 'hours'];
const RULES = { setting: 'channels.inbound_rules', problem: null, zone: 'Europe/Bucharest', limits: { chats: ['-1001'], senders: [] },
  places: [
    { place: '*', own: null, applies: ROOM, in_force: now(), from: {} },
    { place: 'telegram', own: { wake_words: ['hey house'] }, applies: ROOM, in_force: now({ wake_words: ['hey house'] }), from: {} },
    { place: 'web', own: null, applies: ['hours'], in_force: now(), from: {} },
    { place: 'voice', own: null, applies: ['hours'], in_force: now(), from: {} },
    { place: 'telegram:-1001', own: { mention: false, hours: ['mon-fri 08:00-20:00'] }, applies: [...ROOM, 'senders', 'answer'],
      in_force: now({ mention: false, wake_words: ['hey house'], hours: ['mon-fri 08:00-20:00'] }), from: {} },
  ],
  ignored: [{ place: 'telegram:-1002', rule: 'not_addressed', count: 12, last: 1767600000 }] };

function hub(put) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    const answer = method === 'PUT' ? put(body) : { status: 200, body: String(url).includes('/rules') ? RULES : { channels: [] } };
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
  });
  return calls;
}
const opened = async () => {
  render(<ChannelsConfigPanel />);
  fireEvent.click(await screen.findByText('who is answered, and when'));
  return screen.findByRole('list', { name: 'places' });
};

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('who is answered, and when', () => {
  it('says what holds in each place, what .env limits, and what was left unanswered and why', async () => {
    hub(() => ({ status: 200, body: { ok: true } }));
    const list = await opened();
    expect(within(list).getByText('Telegram chat -1001')).toBeTruthy();
    expect(within(list).getByText('in a group, answers every message · mon-fri 08:00-20:00')).toBeTruthy();
    expect(within(list).queryByText('Browser channel')).toBeNull();       // this page's chat has no rules
    expect(screen.getByText(/limits Telegram groups to the chats -1001/)).toBeTruthy();
    expect(screen.getByRole('list', { name: 'not answered' }).textContent).toMatch(/Telegram chat -1002 · did not name the bot · 12/);
  });

  it('saves only what was set, for the place that was typed, and shows the hub’s own reason for a refusal', async () => {
    let refuse = true;
    const calls = hub(() => (refuse ? { status: 422, body: { error: 'invalid_rule', detail: 'hours are written like this' } }
      : { status: 200, body: { ok: true } }));
    await opened();
    fireEvent.change(screen.getByLabelText('Telegram chat id'), { target: { value: 'me' } });
    fireEvent.click(screen.getByText('make a rule for it'));
    expect(screen.getByRole('alert').textContent).toMatch(/are numbers/);
    fireEvent.change(screen.getByLabelText('Telegram chat id'), { target: { value: '-1005' } });
    fireEvent.change(screen.getByLabelText('topic id, if one'), { target: { value: '7' } });
    fireEvent.click(screen.getByText('make a rule for it'));
    const form = screen.getByRole('group', { name: 'rule for Telegram chat -1005, topic 7' });
    fireEvent.change(within(form).getByLabelText('In a group, answer'), { target: { value: 'no' } });
    fireEvent.change(within(form).getByLabelText(/People heard here/), { target: { value: '42, 43' } });
    fireEvent.change(within(form).getByLabelText(/Hours, one line each/), { target: { value: 'whenever' } });
    fireEvent.click(within(form).getByText('save'));
    expect((await screen.findByRole('alert')).textContent).toMatch(/not changed · hours are written like this/);
    refuse = false;
    fireEvent.change(within(form).getByLabelText(/Hours, one line each/), { target: { value: 'mon-fri 08:00-20:00\nsat 10:00-12:00' } });
    fireEvent.click(within(form).getByText('save'));
    await waitFor(() => expect(screen.queryByRole('group', { name: /rule for/ })).toBeNull());
    expect(calls.filter((c) => c.method === 'PUT').at(-1)).toMatchObject({ body: { place: 'telegram:-1005:7',
      rule: { mention: false, senders: ['42', '43'], hours: ['mon-fri 08:00-20:00', 'sat 10:00-12:00'] } } });
  });

  it('opens a rule with what it has, and removes it', async () => {
    const calls = hub(() => ({ status: 200, body: { ok: true } }));
    await opened();
    fireEvent.click(screen.getByLabelText('change Telegram chat -1001'));
    expect((screen.getByLabelText('In a group, answer') as HTMLSelectElement).value).toBe('no');
    expect((screen.getByLabelText(/Hours, one line each/) as HTMLTextAreaElement).value).toBe('mon-fri 08:00-20:00');
    fireEvent.click(screen.getByLabelText('remove the rule of Telegram chat -1001'));
    await waitFor(() => expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ place: 'telegram:-1001', rule: null }));
  });

  it('keeps the words for "no limit" apart from an empty field', () => {
    const form = { mention: '', observe: '', answer: '', wake_words: 'none', senders: 'any', hours: 'Always' };
    expect(ruleOf(form, ['wake_words', 'senders', 'hours'])).toEqual({ wake_words: [], senders: 'any', hours: 'always' });
    expect(ruleOf({ ...form, wake_words: '', senders: '', hours: ' ' }, ['hours'])).toBeNull();
    expect(placeName('*')).toBe('Every channel');
    expect(inWords({ ...RULES.places[4], in_force: now({ answer: false }) })).toBe('no message is answered');
  });
});
