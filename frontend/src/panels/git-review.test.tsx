import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CodeReviewPanel } from './code-review';
import { stageWords } from './git-review';

const REPO = '/work/project';
const DIGEST = 'd'.repeat(64);
type Call = { method: string; path: string; body: any };
let calls: Call[];
let answers: Record<string, (body: any, url: URL) => [number, unknown]>;

const change = (path: string, text: string) => ({ path, old_path: path, status: 'modified', additions: 1, deletions: 0,
  hunks: [{ header: '@@ -1 +1 @@', old_start: 1, new_start: 1, lines: [{ kind: 'add', old_line: null, new_line: 1, text }] }] });
const status = (more: object = {}) => ({ repo_path: REPO, branch: 'work', head: 'a'.repeat(40), files: [{ path: 'app.py', status: 'M ' }, { path: 'new.txt', status: '??' }],
  in_progress: '', protected: false, remotes: [{ name: 'origin', address: 'https://github.com/o/p.git', github: 'o/p' }], base: 'main', refused: null, receipts: [], ...more });
const plan = (action: string, more: object = {}) => ({ action, summary: `Would ${action}`, digest: DIGEST, undo: `How ${action} goes back`, notes: ['A note.'], files: [{ path: 'app.py', status: 'M ' }], ...more });
const row = (more: object) => ({ id: 'r'.repeat(16), action: 'commit', state: 'done', at: 1766900000, summary: 'Commit 1 file on work', undo: 'The branch goes back.', can_undo: true, undo_asks: true, ...more });

beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner');
  document.documentElement.lang = 'en';
  window.location.hash = '';
  calls = [];
  answers = {
    'GET /api/code-review/diff': () => [200, { ok: true, repo_path: REPO, branch: 'work', base_ref: 'HEAD', staged: false, head_sha: 'a'.repeat(40), scope: 'uncommitted',
      files: [change('app.py', 'two'), { ...change('new.txt', ''), hunks: [], omitted: 'too_large' }], stats: { files_changed: 2, additions: 2, deletions: 0 },
      seen: { files: { 'app.py': 's1', 'new.txt': 's2' }, index: 'i1' } }],
    'GET /api/code-review/sessions': () => [200, { ok: true, sessions: [] }],
    'GET /api/git/repos': () => [200, { repos: [{ path: REPO, name: 'project', branch: 'work' }], more: false }],
    'GET /api/git/status': () => [200, status()],
    'GET /api/git/branches': () => [200, { branches: [{ name: 'main' }, { name: 'origin/main' }], current: 'work', base: 'origin/main' }],
    'POST /api/git/actions/preview': (body) => [200, plan(body.action, body.action === 'commit' ? { message: body.message } : {})],
    'POST /api/git/actions': (body) => (['stage', 'unstage', 'branch'].includes(body.action)
      ? [200, { ok: true, status: 'done', receipt: row({ action: body.action, summary: `Did ${body.action}` }) }]
      : [202, { ok: true, status: 'pending_approval', task_id: 9, receipt: row({ state: 'requested' }) }]),
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://hub');
    const method = (init?.method || 'GET').toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, path: url.pathname, body });
    const [code, answer] = (answers[`${method} ${url.pathname}`] || (() => [404, { error: 'not_found' }] as [number, unknown]))(body, url);
    return new Response(JSON.stringify(answer), { status: code, headers: { 'Content-Type': 'application/json' } });
  }));
});

afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals(); });

const sent = (path: string) => calls.filter((call) => call.method === 'POST' && call.path === path).map((call) => call.body);
const bar = () => screen.findByRole('region', { name: 'Commit and share' });

describe('H186 the review ships', () => {
  it('stages the ticked file at once, bound to the diff that is on the screen, and loads the diff again', async () => {
    render(<CodeReviewPanel />);
    const region = await bar();
    expect(within(region).getByRole('button', { name: 'Stage' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByText('Too large to show here.')).toBeTruthy();
    expect((await screen.findByText(/· new, not staged/)).textContent).toContain('new.txt');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Tick app.py' }));
    const before = calls.filter((call) => call.path === '/api/code-review/diff').length;
    fireEvent.click(within(region).getByRole('button', { name: 'Stage' }));
    await waitFor(() => expect(sent('/api/git/actions')).toEqual([
      { repo_path: REPO, action: 'stage', paths: ['app.py'], seen: { 'app.py': 's1' }, digest: DIGEST }]));
    await waitFor(() => expect(calls.filter((call) => call.path === '/api/code-review/diff').length).toBe(before + 1));
  });

  it('takes both names of a renamed file, or half of the rename would stay behind', async () => {
    const [code, found] = answers['GET /api/code-review/diff'](null, new URL('http://hub')) as [number, any];
    answers['GET /api/code-review/diff'] = () => [code, { ...found, files: [{ ...change('moved.py', 'two'), old_path: 'app.py', status: 'renamed' }],
      seen: { files: { 'app.py': 's1', 'moved.py': 's3' }, index: 'i1' } }];
    render(<CodeReviewPanel />);
    const region = await bar();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Tick moved.py' }));
    fireEvent.click(within(region).getByRole('button', { name: 'Unstage' }));
    await waitFor(() => expect(sent('/api/git/actions')).toEqual([
      { repo_path: REPO, action: 'unstage', paths: ['moved.py', 'app.py'], seen: { 'app.py': 's1', 'moved.py': 's3' }, digest: DIGEST }]));
  });

  it('shows the whole plan of a commit with its undo, and asks for approval only on a second click', async () => {
    render(<CodeReviewPanel />);
    const region = await bar();
    fireEvent.change(within(region).getByRole('textbox', { name: 'Commit message' }), { target: { value: 'Say two' } });
    fireEvent.click(within(region).getByRole('button', { name: 'Commit and push…' }));
    const shown = await screen.findByRole('region', { name: 'What would be done' });
    expect(document.activeElement).toBe(shown);
    for (const text of ['Would commit', 'Say two', 'A note.', 'How commit goes back']) expect(within(shown).getByText(text, { exact: false })).toBeTruthy();
    expect(sent('/api/git/actions')).toEqual([]);
    answers['GET /api/git/status'] = () => [200, status({ receipts: [row({ state: 'requested', can_undo: false })] })];
    fireEvent.click(within(shown).getByRole('button', { name: 'Ask for approval' }));
    await waitFor(() => expect(sent('/api/git/actions')).toEqual([
      { repo_path: REPO, action: 'commit', message: 'Say two', push: true, seen_index: 'i1', digest: DIGEST }]));
    expect(await screen.findByText('It waits for your decision.')).toBeTruthy();
    expect((await screen.findByRole('link', { name: 'Open the decisions →' })).getAttribute('href')).toContain('/v2/console/decision-inbox');
  });

  it('says in the hub’s own words why something is refused', async () => {
    answers['POST /api/git/actions/preview'] = () => [409, { error: 'preview_changed', detail: 'app.py changed since the diff was loaded. Load it again and look' }];
    render(<CodeReviewPanel />);
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Tick app.py' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes…' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Load it again and look');
    expect(sent('/api/git/actions')).toEqual([]);
  });

  it('lists what was done with how far its undo goes, and takes it back', async () => {
    answers['GET /api/git/status'] = () => [200, status({ receipts: [row({ commit: 'c'.repeat(40) }), row({ id: 'f'.repeat(16), summary: 'Push work', state: 'failed', reason: 'The remote moved.', can_undo: false })] })];
    answers[`POST /api/git/actions/${'r'.repeat(16)}/rollback`] = () => [202, { ok: true, task_id: 10, receipt: row({ action: 'undo', state: 'requested' }) }];
    render(<CodeReviewPanel />);
    const list = await screen.findByRole('list', { name: 'What was done here' });
    expect(within(list).getByText(/The branch goes back\./)).toBeTruthy();
    expect(within(list).getByText('The remote moved.')).toBeTruthy();
    expect(within(list).getAllByRole('button')).toHaveLength(1);
    fireEvent.click(within(list).getByRole('button', { name: 'Undo Commit 1 file on work' }));
    await waitFor(() => expect(sent(`/api/git/actions/${'r'.repeat(16)}/rollback`)).toEqual([{}]));
  });

  it('changes the question of the review, and offers no ticks where nothing can be staged', async () => {
    render(<CodeReviewPanel />);
    await bar();
    answers['GET /api/code-review/diff'] = (_body, url) => [200, { ok: true, repo_path: REPO, branch: 'work', base_ref: 'HEAD', staged: false, head_sha: 'a'.repeat(40),
      scope: url.searchParams.get('scope'), files: [{ ...change('app.py', 'B'), changed_since: true }], stats: { files_changed: 1, additions: 1, deletions: 0 }, turn: { at: 1766900000, by: 'sub-agent', steps: 2 } }];
    fireEvent.change(screen.getByRole('combobox', { name: 'Show' }), { target: { value: 'last-turn' } });
    expect((await screen.findByText(/by a sub-agent/)).textContent).toContain('Turn of');
    expect(screen.getByText(/changed again since that turn/)).toBeTruthy();
    expect(screen.queryByRole('checkbox', { name: 'Tick app.py' })).toBeNull();
  });

  it('puts a suggested message in the field and nowhere else', async () => {
    answers['POST /api/git/commit-message'] = () => [200, { message: 'Say two louder', cut: true }];
    render(<CodeReviewPanel />);
    const region = await bar();
    fireEvent.click(within(region).getByRole('button', { name: 'Suggest a message' }));
    await waitFor(() => expect((within(region).getByRole('textbox', { name: 'Commit message' }) as HTMLTextAreaElement).value).toBe('Say two louder'));
    expect(within(region).getByRole('status').textContent).toContain('only the beginning');
    expect(sent('/api/git/actions')).toEqual([]);
  });

  it('makes a worktree with a chat in it, and removes one only after a second click', async () => {
    answers['GET /api/git/worktrees'] = () => [200, { project: REPO, trees: [
      { name: 'project', path: REPO, branch: 'main', primary: true, verdict: 'keep', reason: 'primary_checkout' },
      { name: 'login', path: `${REPO}/.worktrees/login`, branch: 'nerva/login', primary: false, verdict: 'removable', reason: 'clean', begun: 'main at 1' }] }];
    answers['POST /sessions/worktree'] = () => [200, { session_id: 'session_1', said: 'It works there now.' }];
    answers['POST /api/git/worktrees/remove'] = () => [409, { error: 'uncommitted_changes', detail: 'The tree login is kept: it has changes that are not committed.' }];
    render(<CodeReviewPanel />);
    await bar();
    const summary = screen.getByText('Worktrees: a copy of the project for each chat');
    (summary.parentElement as HTMLDetailsElement).open = true;
    fireEvent(summary.parentElement!, new Event('toggle'));
    fireEvent.click(await screen.findByRole('button', { name: 'Remove login' }));
    expect(sent('/api/git/worktrees/remove')).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Yes, remove login' }));
    expect((await screen.findByRole('alert')).textContent).toContain('not committed');
    fireEvent.change(screen.getByRole('textbox', { name: 'New worktree' }), { target: { value: 'fix' } });
    fireEvent.change(screen.getByRole('combobox', { name: 'begun at' }), { target: { value: 'origin/main' } });
    fireEvent.click(screen.getByRole('button', { name: 'Make it, with a chat in it' }));
    await waitFor(() => expect(sent('/sessions/worktree')).toEqual([{ name: 'fix', base: 'origin/main' }]));
    expect((await screen.findByRole('link', { name: 'Open that chat →' })).getAttribute('href')).toContain('session=session_1');
  });

  it('says where a file stands', () => {
    const en = (english: string) => english;
    expect(['??', 'M ', ' M', 'MM'].map((each) => stageWords(each, en))).toEqual(['new, not staged', 'staged', 'not staged', 'staged, and changed again since']);
  });
});
