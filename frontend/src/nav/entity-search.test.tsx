/* H189: sessions, projects and skills are found from the Ctrl K sheet, in one ranked list with the
   pages. The hub's side of a typed or pasted text is tests/test_h189_palette_sessions.py; the whole
   App is driven in src/test/h189-palette-opens.test.tsx. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CommandSheet, type CommandSheetProps } from './CommandSheet';
import { RECENT_KEY } from './commands';
import { loadOwnerSession } from '../api/owner-session';

type Answer = { status?: number; body?: unknown } | 'down' | 'silent';
let hub: Record<string, Answer | ((body: any) => Answer)>;
let calls: { method: string; path: string; body: any }[];
const open = vi.fn();

const row = (id: string, title: string, more: object = {}) => ({ id, instance_id: `i-${id}`, title, started_at: '2026-12-03T10:00:00+00:00', project_id: null, ...more });
const found = (id: string, title: string, more: object = {}) => ({ session_id: id, session_instance: `i-${id}`, title, names: [], archived: false, last_activity: '2025-01-05T10:00:00+00:00', ...more });

beforeEach(() => {
  localStorage.clear(); open.mockClear(); calls = [];
  hub = {
    'GET /sessions/page': { body: { sessions: [row('s1', 'Weekend plans'), row('s2', 'Atlas trip budget', { project_id: 'b1' }), row('s3', 'Approve budget'), row('s4', 'Weekend plans')], next_cursor: null } },
    'GET /api/workshop/boards': { body: { ok: true, boards: [{ id: 'b1', title: 'Museum of Atlas', goal: 'A room plan' }, { id: 'b2', title: 'Kitchen', goal: '' }] } },
    'GET /skills': { body: { skills: { atlas: { name: 'atlas', description: 'Maps of places', category: 'travel', disabled: true, commands: [{ command: '/map' }] }, notes: { name: 'notes', description: 'Sort notes', category: '' } } } },
    'POST /sessions/resolve': { body: { sessions: [], total: 0 } },
  };
  vi.stubGlobal('fetch', vi.fn((input: string, init: RequestInit = {}) => {
    const path = new URL(String(input), 'http://hub.test').pathname, method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body });
    const rule = hub[`${method} ${path}`];
    const answer = typeof rule === 'function' ? rule(body) : rule ?? { status: 404, body: {} };
    if (answer === 'down') return Promise.reject(new TypeError('no answer'));
    if (answer === 'silent') return new Promise((_, no) => init.signal?.addEventListener('abort', () => no(new DOMException('gone', 'AbortError'))));
    return Promise.resolve(new Response(JSON.stringify(answer.body ?? {}), { status: answer.status ?? 200 }));
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function props(over: Partial<CommandSheetProps> = {}, demo = false): CommandSheetProps {
  return {
    open: true, filter: null, onClose: vi.fn(), lang: 'en', navigate: vi.fn(), agents: [], onOpenAgent: vi.fn(), onWriteTo: vi.fn(),
    actions: { onGlance: vi.fn(), onCinema: vi.fn(), onShortcuts: vi.fn(), onVerifyRecord: vi.fn(), onRefresh: vi.fn(), demo, setDemo: vi.fn(), onPersonalisation: vi.fn() },
    ui: {}, accent: 'cyan', setAccent: vi.fn(), setLang: vi.fn(), shortcutOverrides: {}, entities: { open, demo }, ...over,
  };
}
const input = () => screen.getByRole('combobox');
const type = (value: string) => fireEvent.change(input(), { target: { value } });
const names = () => screen.queryAllByRole('option').map((o) => o.getAttribute('data-command')!);
const chosen = () => screen.getAllByRole('option').find((o) => o.getAttribute('aria-selected') === 'true')?.getAttribute('data-command');
const notes = () => document.querySelector('[data-cmd="notes"]')?.textContent ?? '';
const none = () => document.querySelector('[data-cmd="none"]')?.textContent ?? '';
const option = (id: string) => document.querySelector(`[data-command="${id}"]`) as HTMLElement;
const settled = () => waitFor(() => expect(notes()).not.toContain('Still looking'));
const show = async (query: string, over: Partial<CommandSheetProps> = {}) => {
  const p = props(over);
  render(<CommandSheet {...p} />);
  type(query);
  await settled();
  return p;
};

describe('one ranked list', () => {
  it('ranks a skill, a session and a project together and Enter opens the first, each by what it is', async () => {
    const p = await show('atlas');
    // the exact name, the start of a title, a word of a title
    expect(names().filter((n) => /^(session|project|skill):/.test(n))).toEqual(['skill:atlas', 'session:s2', 'project:b1']);
    expect(names()[0]).toBe('skill:atlas');
    expect(option('session:s2').textContent).toMatch(/Museum of Atlas · .*2026.*Session$/);
    expect(option('project:b1').textContent).toBe('Museum of AtlasWorkshop · A room planProject');
    expect(option('skill:atlas').textContent).toBe('atlasSwitched off · travel · Maps of placesSkill');
    fireEvent.keyDown(input(), { key: 'Enter' });
    expect(open).toHaveBeenLastCalledWith({ kind: 'skill', name: 'atlas' });
    expect(p.onClose).toHaveBeenCalledTimes(1);
    fireEvent.click(option('session:s2'));
    expect(open).toHaveBeenLastCalledWith({ kind: 'session', id: 's2', instance: 'i-s2' });
    fireEvent.click(option('project:b1'));
    expect(open).toHaveBeenLastCalledWith({ kind: 'project', id: 'b1' });
  });

  it('ranks pages in the same list: a page of that name before a session that only mentions it', async () => {
    hub['GET /sessions/page'] = { body: { sessions: [row('s1', 'Which logs are kept'), row('s2', 'Logs of the garden')] } };
    await show('logs');
    const at = (id: string) => names().indexOf(id);
    expect(at('page:panel:logs')).toBe(0);
    expect(at('session:s2')).toBeGreaterThan(0);
    expect(at('session:s1')).toBeGreaterThan(at('session:s2'));
  });

  it('keeps two sessions with one title, and one named like a decision only opens', async () => {
    await show('weekend');
    expect(names()).toEqual(expect.arrayContaining(['session:s1', 'session:s4']));
    type('approve budget');
    await waitFor(() => expect(names()[0]).toBe('session:s3'));
    fireEvent.keyDown(input(), { key: 'Enter' });
    expect(open).toHaveBeenLastCalledWith({ kind: 'session', id: 's3', instance: 'i-s3' });
    expect(calls.every((c) => c.method === 'GET' || c.path === '/sessions/resolve')).toBe(true);
  });

  it('finds a skill by its command and category, and a date in a hint matches nothing', async () => {
    await show('map');
    expect(names()).toContain('skill:atlas');
    type('travel');
    await waitFor(() => expect(names()).toContain('skill:atlas'));
    type('2026');
    await settled();
    expect(names().filter((n) => n.startsWith('session:'))).toEqual([]);
  });

  it('speaks Romanian', async () => {
    render(<CommandSheet {...props({ lang: 'ro' })} />);
    type('atlas');
    await waitFor(() => expect(option('skill:atlas')?.textContent).toBe('atlasOprită · travel · Maps of placesAbilitate'));
    expect(option('session:s2').textContent).toMatch(/Sesiune$/);
    expect(option('project:b1').textContent).toMatch(/Atelier · A room planProiect$/);
  });
});

describe('every saved session', () => {
  it('asks the hub for the words typed, and lists an old session, an archived one and one found by its earlier name', async () => {
    hub['POST /sessions/resolve'] = { body: { total: 3, sessions: [found('o1', 'Lisbon in May', { names: ['Harbour walk'] }), found('o2', 'Harbour', { archived: true }), found('o3', 'Harbour')] } };
    await show('harbour');
    expect(calls.filter((c) => c.path === '/sessions/resolve').map((c) => c.body)).toEqual([{ selector: 'harbour', suggest: true }]);
    expect(names().slice(0, 3)).toEqual(['session:o2', 'session:o3', 'session:o1']);
    expect(option('session:o2').textContent).toContain('Archived');
  });

  it('puts the session of a pasted id first, also one that is not in the list', async () => {
    const id = 'session_833d03eaf74c491184229d99d523e30c';
    hub['POST /sessions/resolve'] = (body) => ({ body: { total: 1, sessions: body.selector === id ? [found(id, '')] : [] } });
    await show(` ${id} `);
    expect(names()[0]).toBe(`session:${id}`);
    expect(option(`session:${id}`).textContent).toContain('Untitled session');
    type('b2');
    await waitFor(() => expect(names()[0]).toBe('project:b2'));
  });

  it('does not move the choice to another row when more rows arrive', async () => {
    let answer!: () => void;
    hub['POST /sessions/resolve'] = { body: { total: 1, sessions: [found('o9', 'Atlas')] } };
    const real = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
      if (init.method === 'POST') await new Promise<void>((yes) => { answer = yes; });
      return real(input, init);
    }));
    render(<CommandSheet {...props()} />);
    type('atlas');
    await waitFor(() => expect(names()).toContain('project:b1'));
    fireEvent.keyDown(input(), { key: 'ArrowDown' });
    const before = chosen();
    await waitFor(() => expect(answer).toBeTruthy());
    await act(async () => { answer(); });
    await waitFor(() => expect(names()).toContain('session:o9'));
    expect(chosen()).toBe(before);
  });

  it('asks for one letter too: in some scripts it is a whole word', async () => {
    hub['POST /sessions/resolve'] = (body) => ({ body: { total: 1, sessions: body.selector === '\u732b' ? [found('o1', '\u732b')] : [] } });
    await show('\u732b');
    expect(names()).toEqual(['session:o1']);
  });

  it('reads again when the sign-in is settled while it looks, and does not wait for ever', async () => {
    hub['GET /api/auth/session'] = { body: { signed_in: true, csrf: 'c1' } };
    try {
      render(<CommandSheet {...props()} />);
      type('atlas');
      await act(async () => { await loadOwnerSession(true); });
      await settled();
      expect(names()).toEqual(expect.arrayContaining(['skill:atlas', 'session:s2', 'project:b1']));
    } finally {
      hub['GET /api/auth/session'] = { body: { signed_in: false } };
      await act(async () => { await loadOwnerSession(true); });
    }
  });

  it('says so when more sessions match than it lists', async () => {
    hub['POST /sessions/resolve'] = { body: { total: 80, sessions: [found('o1', 'Atlas 1')] } };
    await show('atlas');
    expect(notes()).toContain('More sessions match than are listed.');
  });
});

describe('what could not be searched', () => {
  it('names each of them and never says that nothing matches', async () => {
    hub['GET /sessions/page'] = hub['GET /sessions'] = { status: 401 };
    hub['GET /api/workshop/boards'] = 'down';
    await show('zzzzqq');
    expect(notes()).toContain('Not searched: sessions. Sign in as the owner to search them.');
    expect(notes()).toContain('Not searched: projects. The hub did not answer.');
    expect(none()).toBe('Nothing matches “zzzzqq” in what could be searched.');
    type('atlas');
    await waitFor(() => expect(names()).toContain('skill:atlas'));
    expect(calls.some((c) => c.path === '/sessions/resolve'), 'a guest is not asked for the owner\'s history').toBe(false);
  });

  it('shows a guest the list a guest may read, and says that it is short', async () => {
    hub['GET /sessions/page'] = { status: 403 };
    hub['GET /sessions'] = { body: { sessions: [row('g1', 'Guest talk')] } };
    await show('guest talk');
    expect(names()[0]).toBe('session:g1');
    expect(notes()).toContain('Only your 20 newest sessions are searched.');
    expect(calls.some((c) => c.path === '/sessions/resolve')).toBe(false);
  });

  it('says that only the newest sessions were searched when the rest did not answer', async () => {
    hub['POST /sessions/resolve'] = { status: 503 };
    await show('atlas');
    expect(names()).toContain('session:s2');
    expect(notes()).toContain('Only your 100 newest sessions are searched.');
  });

  it('is still looking until each has answered, and refuses an answer of another shape', async () => {
    hub['GET /skills'] = 'silent';
    hub['GET /api/workshop/boards'] = { body: { boards: 'none' } };
    render(<CommandSheet {...props()} />);
    type('zzzzqq');
    await waitFor(() => expect(notes()).toContain('Still looking in your skills.'));
    expect(none()).toBe('Looking for “zzzzqq”…');
    expect(notes()).toContain('Not searched: projects.');
  });

  it('leaves out a bad row and keeps the rest', async () => {
    hub['GET /sessions/page'] = { body: { sessions: [null, { id: '../etc' }, { id: 7 }, row('ok', 'Atlas ok'), row('ok', 'Atlas ok')] } };
    hub['GET /skills'] = { body: { skills: { bad: null, atlas: { commands: 'x', description: 5 } } } };
    await show('atlas');
    expect(names().filter((n) => n.startsWith('session:'))).toEqual(['session:ok']);
    expect(names()).toContain('skill:atlas');
  });

  it('reads nothing of the owner in the demo sample, and says so', async () => {
    render(<CommandSheet {...props({}, true)} />);
    type('zzzzqq');
    expect(notes()).toBe('The demo sample is on: your sessions, projects and skills are not searched.');
    await new Promise((done) => setTimeout(done, 250));
    expect(calls).toEqual([]);
  });
});

it('with the Panels filter lists panels only, and a recent keeps an id, never a title', async () => {
  const view = render(<CommandSheet {...props({ filter: 'panels' })} />);
  type('atlas');
  await new Promise((done) => setTimeout(done, 20));
  expect(names().every((n) => n.startsWith('page:panel:'))).toBe(true);
  expect(notes()).toBe('');
  view.unmount();
  await show('weekend');
  fireEvent.click(option('session:s4'));
  expect(JSON.parse(localStorage.getItem(RECENT_KEY)!)).toEqual(['session:s4']);
  cleanup();
  render(<CommandSheet {...props()} />);
  await waitFor(() => expect(names()[0]).toBe('session:s4'));
  expect(JSON.stringify({ ...localStorage })).not.toContain('Weekend');
});
