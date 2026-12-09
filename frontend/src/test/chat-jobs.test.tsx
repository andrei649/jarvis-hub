import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { InputBar } from '../cockpit';
import { SessionHeartbeat } from '../session-heartbeat';
import { openComposerMenu } from '../home/talk/test-support';

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ jobs: [], blueprints: [], scheduler: { alive: true } })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.removeItem('hud.admin_token'); });

it.each([['en', 'Scheduled jobs', 'chat'], ['ro', 'Sarcini programate', 'chat'], ['en', 'Scheduled jobs', 'floating']] as const)
  ('opens scheduled jobs in %s/%s/%s without losing the draft', async (lang, label, variant) => {
  const send = vi.fn();
  render(<InputBar selectedTurn agent="jarvis" variant={variant} lang={lang} onSubmit={send} />);
  const draft = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(draft, { target: { value: 'Keep this draft' } });
  openComposerMenu('options');
  const trigger = screen.getByRole('button', { name: label });
  expect(trigger.getAttribute('aria-haspopup')).toBe('dialog');
  fireEvent.click(trigger);
  const dialog = await screen.findByRole('dialog', { name: label });
  expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: lang === 'ro' ? 'Închide' : 'Close' }));
  const customJob = await within(dialog).findByRole('button', { name: 'custom job' });
  expect(draft.value).toBe('Keep this draft');
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(customJob);
  const child = await screen.findByRole('dialog', { name: 'Create scheduled job' });
  fireEvent.keyDown(child, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Create scheduled job' })).toBeNull());
  expect(screen.getByRole('dialog', { name: label })).toBeTruthy();
  fireEvent.keyDown(dialog, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog', { name: label })).toBeNull());
  expect(draft.value).toBe('Keep this draft');
  expect(document.activeElement).toBe(screen.getByRole('button', { name: lang === 'ro' ? 'Opțiuni' : 'Options' }));
  expect(send).not.toHaveBeenCalled();
});

it('omits scheduled jobs from demo Chat', () => {
  render(<InputBar selectedTurn demo agent="jarvis" variant="chat" />);
  openComposerMenu('options');
  expect(screen.queryByRole('button', { name: 'Scheduled jobs' })).toBeNull();
});

it('starts only after explicit confirmation and keeps the selected chat and draft', async () => {
  localStorage.setItem('hud.admin_token', 'test-token');
  let heartbeat: any = null;
  const calls: { path: string; init?: RequestInit }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    calls.push({ path, init });
    if (path.includes('/heartbeat')) {
      if (init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        heartbeat = { ...body, revision: 'r1', channel: 'desktop', status: body.action === 'pause' ? 'paused' : 'active', runs: 0, next_at: 1700000000, last_started_at: null, last_finished_at: null, reason: null };
      }
      return Response.json({ heartbeat, scheduler_running: true });
    }
    return Response.json({ jobs: [], blueprints: [], scheduler: { alive: true } });
  }));
  const refresh = vi.fn();
  render(<InputBar selectedTurn agent="jarvis" agents={[{ id: 'jarvis', name: 'Jarvis', rosterSource: 'api' }]} variant="chat"
    sessionId="saved" draftInstance="instance-1" chatWindow={{ refresh }} />);
  const draft = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(draft, { target: { value: 'Unsaved draft' } });
  openComposerMenu('options');
  fireEvent.click(screen.getByRole('button', { name: 'Scheduled jobs' }));
  const section = await screen.findByRole('region', { name: 'This conversation: recurring instruction' });
  await within(section).findByText(/Scheduler: Available/);
  expect(calls.some(call => call.path === '/sessions/saved/heartbeat?expected_session_instance=instance-1' && call.init?.headers &&
    (call.init.headers as Record<string, string>)['X-Admin-Token'] !== undefined)).toBeTruthy();
  fireEvent.change(within(section).getByRole('textbox', { name: 'Instruction' }), { target: { value: 'Review my open work' } });
  fireEvent.click(within(section).getByRole('button', { name: 'Start recurring instruction' }));
  expect(calls.filter(call => call.init?.method === 'POST')).toHaveLength(0);
  expect(within(section).getByText(/normal owner turns/)).toBeTruthy();
  fireEvent.click(within(section).getByRole('button', { name: 'Confirm start' }));
  await within(section).findByText('Review my open work');
  const posted = calls.find(call => call.init?.method === 'POST')!;
  expect(JSON.parse(String(posted.init?.body))).toEqual({ expected_session_instance: 'instance-1', action: 'start', revision: null,
    prompt: 'Review my open work', agent: 'jarvis', interval_seconds: 3600, limit: 10 });
  fireEvent.click(within(section).getByRole('button', { name: 'Pause recurring instruction' }));
  await waitFor(() => expect(calls.filter(call => call.init?.method === 'POST')).toHaveLength(2));
  expect(JSON.parse(String(calls.filter(call => call.init?.method === 'POST')[1].init?.body))).toEqual({ expected_session_instance: 'instance-1', action: 'pause', revision: 'r1' });
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(draft.value).toBe('Unsaved draft');
  fireEvent.click(screen.getByRole('button', { name: 'Refresh saved messages' }));
  expect(refresh).toHaveBeenCalledOnce();
});

it('requires a saved instance and blocks a stale mutation until refresh', async () => {
  const fetcher = vi.fn(async (_path: string, init?: RequestInit) => init?.method === 'POST'
    ? Response.json({ error: 'stale_revision' }, { status: 409 })
    : Response.json({ heartbeat: { revision: 'r1', prompt: 'Work', agent: 'jarvis', channel: 'desktop', status: 'paused', interval_seconds: 60,
      limit: 2, runs: 1, next_at: null, last_started_at: null, last_finished_at: null, reason: 'paused' }, scheduler_running: true }));
  vi.stubGlobal('fetch', fetcher);
  const agents = [{ id: 'jarvis', rosterSource: 'api' }];
  const { rerender } = render(<SessionHeartbeat lang="en" sessionId="saved" instance={null} agent="jarvis" agents={agents} onAvailabilityChange={vi.fn()} />);
  expect(screen.getByText(/Save and open a conversation/)).toBeTruthy();
  expect(fetcher).not.toHaveBeenCalled();
  rerender(<SessionHeartbeat lang="en" sessionId="saved" instance="instance-1" agent="jarvis" agents={agents} onAvailabilityChange={vi.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Resume recurring instruction' }));
  await screen.findByText(/changed elsewhere/);
  expect(screen.getByRole('button', { name: 'Resume recurring instruction' }).hasAttribute('disabled')).toBe(true);
  expect(fetcher.mock.calls.filter(call => call[1]?.method === 'POST')).toHaveLength(1);
  expect(screen.getByRole('button', { name: 'Refresh recurring instruction' })).toBeTruthy();
});

it('shows a saved schedule update control without opening the panel and keeps it safe during a turn', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path.includes('/heartbeat')
    ? Response.json({ heartbeat: { revision: 'r1' }, scheduler_running: true })
    : Response.json({ jobs: [], blueprints: [], scheduler: { alive: true } })));
  const refresh = vi.fn();
  const props = { selectedTurn: true, agent: 'jarvis', variant: 'chat' as const, sessionId: 'saved', draftInstance: 'instance-1', chatWindow: { refresh } };
  const { rerender } = render(<InputBar {...props} turnActive />);
  const button = await screen.findByRole('button', { name: 'Refresh saved messages' });
  expect(button.hasAttribute('disabled')).toBe(true);
  rerender(<InputBar {...props} turnActive={false} />);
  fireEvent.click(button);
  expect(refresh).toHaveBeenCalledOnce();
});

it('refreshes a running instruction in place and hides resume at its run limit', async () => {
  let status: 'running' | 'paused' = 'running';
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ heartbeat: { revision: 'r1', prompt: 'Work', agent: 'jarvis', channel: 'desktop',
    status, interval_seconds: 60, limit: 1, runs: 1, next_at: null, last_started_at: null, last_finished_at: null, reason: 'interrupted' }, scheduler_running: true })));
  const agents = [{ id: 'jarvis', rosterSource: 'api' }];
  render(<SessionHeartbeat lang="en" sessionId="saved" instance="instance-1" agent="jarvis" agents={agents} onAvailabilityChange={vi.fn()} />);
  expect(await screen.findByRole('button', { name: 'Pause recurring instruction' })).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Clear recurring instruction' })).toBeTruthy();
  status = 'paused';
  fireEvent.click(screen.getByRole('button', { name: 'Refresh recurring instruction' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Pause recurring instruction' })).toBeNull());
  expect(screen.queryByRole('button', { name: 'Resume recurring instruction' })).toBeNull();
});
