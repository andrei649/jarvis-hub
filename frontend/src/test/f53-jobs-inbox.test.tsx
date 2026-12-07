import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';

const navigateHud = vi.fn();
vi.mock('../hud-routing', async (orig) => ({
  ...(await orig<typeof import('../hud-routing')>()),
  navigateHud: (...args: unknown[]) => navigateHud(...args),
}));

import {JobsPanel} from '../panels/jobs';

beforeEach(() => {
  navigateHud.mockClear();
  localStorage.setItem('hud.admin_token', 'owner-f53');
  document.documentElement.lang = 'en';
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.lang = 'en';
  vi.unstubAllGlobals();
});

function stubFetch(routes: Record<string, any>) {
  const calls: {method: string; url: string; body: any}[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || 'GET').toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      calls.push({method, url, body});
      const hit = Object.entries(routes).find(([key]) => {
        const [m, p] = key.split(' ');
        return m === method && url.includes(p);
      });
      const payload = hit ? hit[1] : {};
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: {'Content-Type': 'application/json'},
      });
    }),
  );
  return calls;
}

describe('F53 JobsPanel Unread Results Inbox', () => {
  it('renders unread count badge, marks an item read, and continues an agent run into Chat', async () => {
    const agentItem = {
      run_id: 41,
      job_id: 'aabbccddeeff',
      job_name: 'Morning Digest',
      agent_id: 'jarvis',
      job_kind: 'agent',
      content: 'Revenue summary ready.',
      summary: 'Revenue summary ready.',
      recorded_at: '2026-12-07T08:00:00+00:00',
      bounded: false,
      read_at: null,
      unread: true,
      continued_session_id: null,
      can_continue_in_chat: true,
    };
    const scriptItem = {
      run_id: 42,
      job_id: '112233445566',
      job_name: 'Disk Script',
      agent_id: 'jarvis',
      job_kind: 'script',
      content: '/dev/sda1 40%',
      summary: '/dev/sda1 40%',
      recorded_at: '2026-12-07T08:05:00+00:00',
      bounded: false,
      read_at: null,
      unread: true,
      continued_session_id: null,
      can_continue_in_chat: false,
    };

    const calls = stubFetch({
      'GET /api/jobs/inbox': {unread_count: 2, items: [agentItem, scriptItem]},
      'POST /api/jobs/inbox/42/read': {
        ok: true,
        unread_count: 1,
        item: {...scriptItem, unread: false, read_at: '2026-12-07T08:10:00+00:00'},
      },
      'POST /api/jobs/inbox/41/continue': {
        ok: true,
        reused: false,
        session_id: 'job_run_41_abcdef123456',
        job_id: 'aabbccddeeff',
        run_id: 41,
        agent_id: 'jarvis',
        unread_count: 0,
        item: {
          ...agentItem,
          unread: false,
          read_at: '2026-12-07T08:11:00+00:00',
          continued_session_id: 'job_run_41_abcdef123456',
        },
      },
      'GET /api/jobs/blueprints': {blueprints: []},
      'GET /api/jobs/doctor': {toolsets: []},
      'GET /api/jobs': {jobs: [], scheduler: {alive: true}, unread_inbox_count: 2},
    });

    render(<JobsPanel />);
    const toggle = await screen.findByRole('button', {name: 'unread results (2)'});
    fireEvent.click(toggle);

    const region = await screen.findByRole('region', {name: 'Unread scheduled results'});
    expect(region).toBeTruthy();
    expect(screen.getByText('script-only (no Chat)')).toBeTruthy();
    expect(screen.queryByRole('button', {name: 'Continue in Chat #42'})).toBeNull();

    fireEvent.click(screen.getByRole('button', {name: 'Mark read #42'}));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url.includes('/api/jobs/inbox/42/read'))).toBe(true),
    );
    expect(await screen.findByRole('button', {name: 'unread results (1)'})).toBeTruthy();

    fireEvent.click(screen.getByRole('button', {name: 'Continue in Chat #41'}));
    await waitFor(() => expect(navigateHud).toHaveBeenCalledWith('/v2/cockpit'));
    expect(calls.some((c) => c.method === 'POST' && c.url.includes('/api/jobs/inbox/41/continue'))).toBe(
      true,
    );
  });

  it('localizes the Unread Results Inbox controls in Romanian', async () => {
    document.documentElement.lang = 'ro';
    stubFetch({
      'GET /api/jobs/inbox': {
        unread_count: 1,
        items: [
          {
            run_id: 7,
            job_id: 'aabbccddeeff',
            job_name: 'Raport zilnic',
            agent_id: 'jarvis',
            job_kind: 'agent',
            content: ' Rezumat pregătit.',
            summary: 'Rezumat pregătit.',
            recorded_at: '2026-12-07T08:00:00+00:00',
            bounded: false,
            read_at: null,
            unread: true,
            continued_session_id: null,
            can_continue_in_chat: true,
          },
        ],
      },
      'GET /api/jobs/blueprints': {blueprints: []},
      'GET /api/jobs/doctor': {toolsets: []},
      'GET /api/jobs': {jobs: [], scheduler: {alive: true}, unread_inbox_count: 1},
    });

    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'rezultate necitite (1)'}));
    expect(await screen.findByRole('region', {name: 'Rezultate programate necitite'})).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Marchează citit #7'})).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Continuă în Chat #7'})).toBeTruthy();
  });
});
