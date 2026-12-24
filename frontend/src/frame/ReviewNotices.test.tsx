// H403: a finished background review is said on every page, with no message sent.
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { clearActionFailures } from '../api/client';
import { parseHudRoute } from '../hud-routing';
import { pageForRoute } from '../nav/routes';
import { resetPolling } from '../signals/poll';
import { Frame } from './Frame';
import { ReviewNotices } from './ReviewNotices';
import { initialHubSnapshot } from './types';

const ID = (n: number) => String(n).repeat(16);
const row = (n: number, line = `Background review: User profile updated (+${n}) (conversation web-${n})`) =>
  ({ id: ID(n), session_id: `web-${n}`, line, finished_at: 1766500000 });

let waiting: ReturnType<typeof row>[] = [];
let refuse = false;
const posts: { url: string; admin: string | null }[] = [];

beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'test-admin');
  waiting = []; refuse = false; posts.length = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posts.push({ url: String(url), admin: new Headers(init.headers).get('X-Admin-Token') });
      if (refuse) return new Response(JSON.stringify({ error: 'no' }), { status: 500 });
      waiting = waiting.filter((notice) => !String(url).includes(notice.id));
      return new Response(JSON.stringify({ ok: true, waiting: true }), { status: 200 });
    }
    return new Response(JSON.stringify({ notices: waiting }), { status: 200 });
  }));
});
afterEach(() => { cleanup(); resetPolling(); clearActionFailures(); vi.unstubAllGlobals(); localStorage.clear(); });

describe('ReviewNotices', () => {
  it('says what a finished review did, and Dismiss tells the hub it was read', async () => {
    waiting = [row(1)];
    render(<ReviewNotices lang="en" />);
    const said = await screen.findByRole('status');
    expect(said.textContent).toContain('A background review finished');
    expect(said.textContent).toContain('User profile updated (+1) (conversation web-1)');
    expect(screen.getByRole('link', { name: 'Open Long-Term Memory' }).getAttribute('href')).toContain('/console/long-term-memory');
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
    expect(posts).toEqual([{ url: expect.stringContaining(`/api/learning/review-notices/${ID(1)}/read`), admin: 'test-admin' }]);
  });

  it('shows three at once and dismisses only what it showed', async () => {
    waiting = [row(5), row(4), row(3), row(2)];
    render(<ReviewNotices lang="ro" />);
    const said = await screen.findByRole('status');
    expect(said.textContent).toContain('S-au terminat 4 revizuiri de fundal');
    expect(said.textContent).toContain('și încă 1');
    expect(said.textContent).not.toContain('web-2');
    fireEvent.click(screen.getByRole('button', { name: 'Închide' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('web-2'));
    expect(posts.map((post) => post.url.split('/').slice(-2)[0])).toEqual([ID(5), ID(4), ID(3)]);
  });

  it('shows a notice again when the hub did not take the dismissal', async () => {
    waiting = [row(1)]; refuse = true;
    render(<ReviewNotices lang="en" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(posts).toHaveLength(1));
    await screen.findByText(/User profile updated/);
  });

  it('draws nothing when nothing waits, and asks nothing in demo mode', async () => {
    const { container } = render(<ReviewNotices lang="en" />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(container.textContent).toBe('');
    cleanup();
    resetPolling();
    vi.mocked(fetch).mockClear();
    waiting = [row(1)];
    const demo = render(<ReviewNotices lang="en" demo />);
    expect(demo.container.textContent).toBe('');
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each(['/v2/console/settings', '/v2/chat'])('appears by itself in the frame of %s, already open when the review finishes', async (path) => {
    const said = () => document.querySelector('[data-notice="review"]');
    const asked = () => vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/api/learning/review-notices')).length;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const route = parseHudRoute(path);
      const nothing = () => {};
      const props = { route, page: pageForRoute(route), hub: initialHubSnapshot(), lang: 'en', setLang: nothing, scheme: 'light', schemePreference: 'light',
        setScheme: nothing, theme: { schemes: ['light', 'dark'] }, navigation: { navigate: nothing }, onFind: nothing, onGlance: nothing } as any;
      render(<Frame {...props}><button>save</button></Frame>);
      await waitFor(() => expect(asked()).toBe(1));
      expect(said()).toBeNull();
      waiting = [row(1)];
      await act(() => vi.advanceTimersByTimeAsync(61_000));
      await waitFor(() => expect(said()?.textContent).toContain('User profile updated (+1) (conversation web-1)'));
    } finally {
      vi.useRealTimers();
    }
  });
});
