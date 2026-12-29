// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ChannelsConfigPanel } from './channels-config';
import { changedFields } from './channel-profiles';

const place = (name, over = {}) => ({ place: name, own: {}, personality: { value: null, from: 'policy', problem: '' },
  skills: { value: [], from: 'policy' }, verbosity: { value: 'normal', from: 'derived', can_set: true }, shows: {},
  instructions: { value: false, from: 'policy' }, ...over });
const VIEW = { problem: null, personalities: ['concise', 'formal'], skills: ['pm', 'release-notes', 'weather'], levels: [], max_skills: 3,
  places: [
    place('telegram', { own: { personality: 'concise' }, personality: { value: 'concise', from: 'channel', problem: '' } }),
    place('web'), place('voice', { verbosity: { value: 'quiet', from: 'derived', can_set: false } }),
    place('telegram:42', { own: { skills: ['release-notes', 'pm'] }, personality: { value: 'formal', from: 'session', problem: '' },
      skills: { from: 'chat', value: [{ name: 'release-notes', loaded: false, why: 'switched off', agents: [] }, { name: 'pm', loaded: true, why: '', agents: ['hephaestus'] }] },
      shows: { in_place: { value: true, from: 'global' }, working: { value: 'tools', from: 'verbose' }, learning: { value: 'on', from: 'global' } } }),
  ] };

function hub(put = () => ({ status: 200, body: { ok: true } }), view = VIEW) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    const answer = method === 'PUT' ? put(body) : { status: 200, body: String(url).includes('/profiles') ? view : { channels: [] } };
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
  });
  return calls;
}
const opened = async () => {
  render(<ChannelsConfigPanel />);
  fireEvent.click(await screen.findByText('voice, skills and detail'));
  return screen.findByRole('list', { name: 'profiles' });
};
const row = (name) => screen.getByRole('list', { name: `in force for ${name}` }).textContent;

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('voice, skills and detail', () => {
  it('says what is in force in each place, where it comes from, and why a skill is not read', async () => {
    hub();
    await opened();
    expect(row('Telegram')).toMatch(/Personality: concise · set for the channel/);
    expect(row('Telegram')).toMatch(/Beside the answer: normal · follows from what the channel can do/);
    expect(row('Telegram chat 42')).toMatch(/Personality: formal · chosen in the conversation with \/personality/);
    expect(row('Telegram chat 42')).toMatch(/Skills: release-notes \(not loaded: switched off\), pm \(only when hephaestus answers\) · set for this chat/);
    expect(row('Telegram chat 42')).toMatch(/a long answer also names its tools · set in the chat with \/verbose/);
    expect(row('Voice')).toMatch(/the answer alone/);
  });

  it('sends only what was changed, and shows the hub’s own reason for a refusal', async () => {
    let refuse = true;
    const calls = hub(() => (refuse ? { status: 422, body: { error: 'invalid_profile', detail: 'there is no personality named x' } } : { status: 200, body: { ok: true } }));
    await opened();
    fireEvent.click(screen.getByLabelText('change the profile of Telegram chat 42'));
    const form = screen.getByRole('group', { name: 'change Telegram chat 42' });
    fireEvent.click(within(form).getByLabelText('take pm away'));
    fireEvent.change(within(form).getByLabelText('add a skill'), { target: { value: 'weather' } });
    fireEvent.change(within(form).getByLabelText('Beside the answer'), { target: { value: 'quiet' } });
    fireEvent.click(within(form).getByText('save'));
    expect((await screen.findByRole('alert')).textContent).toMatch(/Telegram chat 42 not changed · there is no personality named x/);
    refuse = false;
    fireEvent.click(within(form).getByText('save'));
    await waitFor(() => expect(screen.queryByRole('group', { name: /^change / })).toBeNull());
    expect(calls.filter((c) => c.method === 'PUT').at(-1).body).toEqual({ place: 'telegram:42', fields: { skills: ['release-notes', 'weather'], verbosity: 'quiet' } });
  });

  it('offers no level where only the answer is given, and gives a field back to the wider place', async () => {
    const calls = hub();
    await opened();
    fireEvent.click(screen.getByLabelText('change the profile of Voice'));
    expect(within(screen.getByRole('group', { name: 'change Voice' })).queryByLabelText('Beside the answer')).toBeNull();
    fireEvent.click(screen.getByLabelText('change the profile of Telegram'));
    const form = screen.getByRole('group', { name: 'change Telegram' });
    fireEvent.change(within(form).getByLabelText('Personality'), { target: { value: '' } });
    fireEvent.click(within(form).getByText('save'));
    await waitFor(() => expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ place: 'telegram', fields: { personality: null } }));
    expect(changedFields({}, { personality: '', skills: [], verbosity: '' })).toEqual({ skills: [] });
  });

  it('asks the hub for a chat that has nothing of its own, and refuses an id that is no number', async () => {
    const calls = hub();
    await opened();
    fireEvent.change(screen.getByLabelText('Telegram chat id'), { target: { value: 'me' } });
    fireEvent.click(screen.getByText('show this chat'));
    expect(screen.getByRole('alert').textContent).toMatch(/are numbers/);
    fireEvent.change(screen.getByLabelText('Telegram chat id'), { target: { value: '-1005' } });
    fireEvent.change(screen.getByLabelText('topic id, if one'), { target: { value: '7' } });
    fireEvent.click(screen.getByText('show this chat'));
    await waitFor(() => expect(calls.at(-1).url).toContain('/api/admin/channels/profiles?also=telegram%3A-1005%3A7'));
  });

  it('says that a damaged setting is not in force, and offers no change', async () => {
    hub(undefined, { ...VIEW, problem: 'telegram: skills is a list' });
    await opened();
    expect(screen.getByRole('alert').textContent).toMatch(/not valid: telegram: skills is a list/);
    expect(screen.queryByLabelText(/^change the profile/)).toBeNull();
  });
});
