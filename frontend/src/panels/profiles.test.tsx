import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stringProblems } from '../frame/strings';
import { ConsolePanel } from '../gap';
import { PROFILES_STRINGS } from './profiles';

const originOf = (hex: string, port: number) => `http://nerva-${hex.repeat(32)}.localhost:${port}`;
const LIST = { active: 'default', truncated: false, profiles: [
  { name: 'default', origin: originOf('a', 8080) }, { name: 'studio', origin: originOf('b', 8123) },
  { name: 'house', origin: originOf('c', 8124) }, { name: 'asleep', origin: null }] };

type Call = { method: string; path: string; headers: Record<string, string>; body: any };
type Reply = { status?: number; body: unknown } | Promise<{ status?: number; body: unknown }>;
let calls: Call[] = [];
let answer: (call: Call) => Reply;

/** What a profile's own hub says about its three lists. */
const hubOf = (name: string) => (path: string): { status?: number; body: unknown } => {
  if (path.includes('jobs')) return { body: { scheduler: { alive: true }, jobs: [{ id: `${name}-job`, name: `${name} job`, enabled: true, schedule_text: 'every day at 9am' }] } };
  if (path.includes('skills')) return { body: { skills: {
    weather: { name: 'weather', disabled: name === 'house', essential: false, disabled_channels: [], description: `${name} weather` },
    trust: { name: 'trust', disabled: false, essential: true, disabled_channels: [] } } } };
  if (path.includes('cursor=')) return { body: { sessions: [{ id: `${name}-old`, title: `${name} old chat` }], next_cursor: null } };
  return { body: { sessions: [{ id: `${name}-chat`, title: `${name} chat` }], next_cursor: 'next' } };
};
const relayed = (name: string, reply: { status?: number; body: unknown }) =>
  ({ body: { profile: name, status: reply.status ?? 200, body: reply.body } });

function standard(call: Call): Reply {
  if (call.path === '/api/admin/local-profiles') return { body: LIST };
  const match = /^\/api\/admin\/local-profiles\/([a-z]+)\/(.*)$/.exec(call.path);
  if (!match) return call.method === 'GET' ? hubOf('default')(call.path) : { body: { ok: true } };
  return relayed(match[1], call.method === 'GET' ? hubOf(match[1])(match[2]) : { body: { ok: true } });
}

beforeEach(() => {
  calls = []; answer = standard; localStorage.clear(); sessionStorage.clear();
  history.replaceState(null, '', '/v2/console/profiles');
  localStorage.setItem('hud.admin_token', 'this-hubs-owner');
  vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL, init: RequestInit = {}) => {
    const call = { method: init.method || 'GET', path: String(url), headers: (init.headers || {}) as Record<string, string>,
      body: init.body ? JSON.parse(String(init.body)) : undefined };
    calls.push(call);
    const reply = await answer(call);
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200 });
  }));
});
afterEach(() => vi.unstubAllGlobals());

const open = async () => { render(<ConsolePanel panelId="profiles" />); await screen.findByText('default job'); };
const choose = (name: string) => fireEvent.change(screen.getByLabelText('Profile to manage'), { target: { value: name } });
const banner = () => screen.getByText(/^You are managing:/).textContent;
const last = <T,>(list: T[]): T | undefined => list[list.length - 1];
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const changes = () => calls.filter((c) => c.method !== 'GET').map((c) => [c.method, c.path, c.body]);

describe('Profiles screen', () => {
  it('switches the three lists and the banner to the chosen profile', async () => {
    await open();
    expect(banner()).toBe('You are managing: default');
    choose('studio');
    await screen.findByText('studio job');
    expect(banner()).toBe('You are managing: studio');
    await screen.findByText('studio weather');
    await screen.findByText('studio chat');
    expect(screen.queryByText(/^default (job|chat|weather)/)).toBeNull();
    expect(screen.getByText(/This tab stays signed in to default/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Open studio in its own tab' }).getAttribute('href')).toBe(`${originOf('b', 8123)}/v2/chat`);
  });

  it('never shows a late answer about the profile chosen before', async () => {
    await open();
    const held: (() => void)[] = [];
    answer = (call) => (call.path.includes('/studio/')
      ? new Promise((resolve) => held.push(() => resolve(standard(call) as { body: unknown }))) : standard(call));
    choose('studio');
    await waitFor(() => expect(held.length).toBe(3));
    choose('house');
    await screen.findByText('house job');
    held.forEach((release) => release());
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText(/^studio (job|chat|weather)/)).toBeNull();
    expect(banner()).toBe('You are managing: house');
    expect(screen.getByText('house chat')).toBeTruthy();
  });

  it('sends each change to the chosen profile only', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    await open();
    choose('studio');
    await screen.findByText('studio chat');
    const base = '/api/admin/local-profiles/studio';
    const steps: [string, unknown[]][] = [
      ['Pause: studio job', ['POST', `${base}/jobs/pause`, { id: 'studio-job' }]],
      ['Delete: studio job', ['POST', `${base}/jobs/delete`, { id: 'studio-job' }]],
      ['Switch off: weather', ['POST', `${base}/skills/switch`, { skill: 'weather', enabled: false }]],
      ['Archive: studio chat', ['POST', `${base}/sessions/archive`, { id: 'studio-chat' }]],
    ];
    for (const [name, sent] of steps) {
      await waitFor(() => expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(false));
      press(name);
      await waitFor(() => expect(last(changes())).toEqual(sent));
      await screen.findByText(/^studio: .* done\.$/);
    }
    expect(vi.mocked(window.confirm).mock.calls[0][0]).toContain('of studio');
    press('Rename: studio chat');
    fireEvent.change(screen.getByLabelText('New title of studio chat'), { target: { value: 'Plan' } });
    press('Save');
    await waitFor(() => expect(last(changes())).toEqual(['POST', `${base}/sessions/rename`, { id: 'studio-chat', title: 'Plan' }]));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Run now: studio job' }) as HTMLButtonElement).disabled).toBe(false));
    press('Run now: studio job');
    await screen.findByText('studio: studio job is queued to run.');
    expect(last(changes())?.[2]).toEqual({ id: 'studio-job', request: expect.stringMatching(/^[0-9a-f-]{36}$/) });
    expect(changes().every((c) => String(c[1]).startsWith(base))).toBe(true);
    expect(screen.queryByRole('button', { name: /: trust$/ })).toBeNull();
  });

  it('uses this hub’s own routes for its own profile', async () => {
    await open();
    press('Pause: default job');
    await waitFor(() => expect(last(changes())).toEqual(['POST', '/api/jobs/default-job/pause', undefined]));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Rename: default chat' }) as HTMLButtonElement).disabled).toBe(false));
    press('Rename: default chat');
    fireEvent.change(screen.getByLabelText('New title of default chat'), { target: { value: 'Mine' } });
    press('Save');
    await waitFor(() => expect(last(changes())).toEqual(['PATCH', '/sessions/default-chat/title', { title: 'Mine' }]));
    expect(calls.filter((c) => c.path.startsWith('/api/admin/local-profiles/'))).toEqual([]);
  });

  it('asks for the other profile’s own key, keeps it off storage and sends it to that profile only', async () => {
    answer = (call) => (call.path.includes('/studio/') && call.headers['X-Profile-Token'] !== 'studio-owner'
      ? relayed('studio', { status: 401, body: { detail: 'admin token required' } }) : standard(call));
    await open();
    choose('studio');
    const field = await screen.findByLabelText('Owner key of studio');
    expect(field.getAttribute('type')).toBe('password');
    fireEvent.change(field, { target: { value: 'wrong' } });
    press('Use this key');
    await screen.findByText('studio did not accept this owner key.');
    fireEvent.change(screen.getByLabelText('Owner key of studio'), { target: { value: 'studio-owner' } });
    press('Use this key');
    await screen.findByText('studio job');
    choose('house');
    await screen.findByText('house job');
    for (const call of calls) if (!call.path.includes('/studio/')) expect(JSON.stringify(call)).not.toContain('studio-owner');
    expect(JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }) + location.href).not.toContain('studio-owner');
    choose('studio');
    await screen.findByText('studio job');            // still held while the page is open
    press('Forget the key');
    await screen.findByText('studio asks for its own owner key.');
  });

  it('names the profile when a change finishes after the owner moved on', async () => {
    await open();
    let release = () => {};
    answer = (call) => (call.method === 'POST'
      ? new Promise((resolve) => { release = () => resolve(relayed('studio', { body: { ok: true } })); }) : standard(call));
    choose('studio');
    await screen.findByText('studio job');
    press('Pause: studio job');
    choose('house');
    await screen.findByText('house job');
    release();
    await screen.findByText('studio: studio job · Pause done.');
    expect(banner()).toBe('You are managing: house');
    expect((screen.getByRole('button', { name: 'Pause: house job' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('says when this hub itself refuses, without asking for the other key', async () => {
    await open();
    answer = (call) => (call.path.includes('/studio/') ? { status: 403, body: { detail: 'direct local owner required' } } : standard(call));
    choose('studio');
    await screen.findByText(/need the owner of this hub/);
    expect(screen.queryByLabelText('Owner key of studio')).toBeNull();
  });

  it('offers Resume for a paused job, and neither for one that already ran its one time', async () => {
    const jobs = [{ id: 'p', name: 'waiting', enabled: true, paused_reason: 'paused by the owner', attempts: 0 },
      { id: 'o', name: 'finished', enabled: true, one_shot: true, attempts: 1 }];
    answer = (call) => (call.method === 'GET' && call.path.endsWith('/studio/jobs') ? relayed('studio', { body: { jobs } }) : standard(call));
    await open();
    choose('studio');
    await screen.findByText('waiting');
    expect(screen.queryByRole('button', { name: /^(Pause|Resume): finished$/ })).toBeNull();
    press('Resume: waiting');
    await waitFor(() => expect(last(changes())).toEqual(['POST', '/api/admin/local-profiles/studio/jobs/resume', { id: 'p' }]));
  });

  it('links an approval to the profile that asks for it', async () => {
    await open();
    answer = (call) => (call.path.endsWith('/house/skills/switch')
      ? relayed('house', { status: 202, body: { status: 'pending', task_id: 7 } }) : standard(call));
    choose('house');
    await screen.findByText('house weather');
    press('Switch on: weather');
    const link = await screen.findByRole('link', { name: 'Open the approval' });
    expect(link.getAttribute('href')).toBe(`${originOf('c', 8124)}/v2/console/decision-inbox?card=7`);
    expect(last(changes())?.[2]).toEqual({ skill: 'weather', enabled: true });
  });

  it('gives the address in the desktop app, which opens no link to another profile', async () => {
    vi.stubGlobal('__TAURI__', { core: { invoke: vi.fn() } });
    await open();
    answer = (call) => (call.path.endsWith('/skills/switch') && call.method === 'POST'
      ? (call.path.includes('/house/') ? relayed('house', { status: 202, body: { status: 'pending', task_id: 7 } })
        : { status: 202, body: { status: 'pending', task_id: 9 } }) : standard(call));
    press('Switch off: weather');                      // any switch: only the pending answer matters
    const own = await screen.findByRole('link', { name: 'Open the approval' });
    expect(own.getAttribute('href')).toContain('/v2/console/decision-inbox?card=9');
    expect(own.getAttribute('target')).toBeNull();     // the app refuses new windows, not its own pages
    choose('house');
    await screen.findByText('house weather');
    expect(screen.getByText(`${originOf('c', 8124)}/v2/chat`)).toBeTruthy();
    press('Switch on: weather');
    await screen.findByText(`${originOf('c', 8124)}/v2/console/decision-inbox?card=7`);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getAllByText(/copy the address into a browser on this computer/i).length).toBe(2);
  });

  it('names a refused change and one whose answer was lost', async () => {
    await open();
    choose('studio');
    await screen.findByText('studio job');
    answer = (call) => (call.method === 'POST' ? relayed('studio', { status: 404, body: { error: 'no such job' } }) : standard(call));
    press('Pause: studio job');
    expect((await screen.findByText(/no such job/)).textContent).toBe('studio: studio job · Pause refused: no such job');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Pause: studio job' }) as HTMLButtonElement).disabled).toBe(false));
    answer = (call) => (call.path.endsWith('/skills/switch')
      ? relayed('studio', { status: 503, body: { error: 'the skill switch could not be requested or saved', reason: 'approval_unavailable' } }) : standard(call));
    press('Switch off: weather');
    await screen.findByText(/Start studio with JARVIS_ACTION_KERNEL=1/);
    await waitFor(() => expect((screen.getByRole('button', { name: 'Pause: studio job' }) as HTMLButtonElement).disabled).toBe(false));
    answer = (call) => (call.method === 'POST' ? { status: 504, body: { error: 'outcome_unknown' } } : standard(call));
    press('Pause: studio job');
    await screen.findByText(/Pause was not confirmed. It may have happened/);
  });

  it('pages through older sessions and shows the archived ones', async () => {
    await open();
    choose('studio');
    await screen.findByText('studio chat');
    press('Show more sessions');
    await screen.findByText('studio old chat');
    expect(screen.getByText('studio chat')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Show more sessions' })).toBeNull();
    fireEvent.click(screen.getByRole('checkbox', { name: /archived/ }));
    await waitFor(() => expect(last(calls)?.path).toBe('/api/admin/local-profiles/studio/sessions?archived=true'));
    await screen.findByRole('button', { name: 'Unarchive: studio chat' });
  });

  it('gives the start command for a stopped profile and asks it nothing', async () => {
    await open();
    choose('asleep');
    // The hub gives no address for a stopped profile and for one that was too slow to answer.
    expect(screen.getByText(/^asleep is not running, or did not answer in time/)).toBeTruthy();
    expect(screen.getByRole('option', { name: 'asleep · not running or not answering' })).toBeTruthy();
    expect(screen.getByText('python scripts/nerva.py profile start asleep --port 8123')).toBeTruthy();
    expect(banner()).toBe('You are managing: asleep');
    expect(calls.some((c) => c.path.includes('/asleep/'))).toBe(false);
  });

  it('asks nothing in demo mode, and shows a refused list', async () => {
    history.replaceState(null, '', '/v2/console/profiles?demo=1');
    const { unmount } = render(<ConsolePanel panelId="profiles" />);
    expect(screen.getByText('Profiles are unavailable in demo mode.')).toBeTruthy();
    expect(calls).toEqual([]);
    unmount();
    history.replaceState(null, '', '/v2/console/profiles');
    answer = () => ({ status: 403, body: {} });
    render(<ConsolePanel panelId="profiles" />);
    expect(within(await screen.findByRole('alert')).getByText(/need the owner of this hub/)).toBeTruthy();
  });

  it('has every sentence in both languages', () => { expect(stringProblems(PROFILES_STRINGS)).toEqual([]); });
});
