import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';

import {CodeReviewPanel} from '../panels/code-review';
import {SessionsPanel} from '../panels/sessions';

const MAIN = '/work/app', CHILD = '/work/app/.worktrees/sub-1';
const at = {first_at: 1, last_at: 2, head: '', repo: MAIN, via: ['edit'], child: '', reviews: []};
const CHECKOUTS = [
  {...at, path: CHILD, branch: 'sub/sub-1', child: 'sub-1', folders: ['pkg/deep'], on_branch: true, reviewable: true,
    now: {state: 'dirty', branch: 'sub/sub-1', changed: 1, untracked: 2, unpushed: 0},
    reviews: [{review_id: 'rev-aaaaaaaaaaaa', title: 'Child fix', branch: 'sub/sub-1', open_comments: 1}]},
  {...at, path: MAIN, branch: 'feature/x', folders: ['.'], on_branch: false, reviewable: false,
    now: {state: 'clean', branch: 'main', changed: 0, untracked: 0, unpushed: 0}},
  {...at, path: '/work/gone', repo: '/work/gone', branch: 'main', folders: [], via: ['unsure'], on_branch: false,
    reviewable: false, now: {state: 'missing'}},
];
const review = (review_id: string, title: string, repo_path: string, branch: string) => ({review_id, title, repo_path,
  branch, base_ref: 'HEAD', staged: false, head_sha: 'a'.repeat(40), stats: {files_changed: 1, additions: 1, deletions: 0},
  comments: [{comment_id: 'cmt-1', file_path: 'a.py', side: 'RIGHT', line_number: 1, body: `note on ${title}`,
    severity: 'nit', resolved: false}], last_pr_draft: null});
const REVIEWS = [review('rev-bbbbbbbbbbbb', 'Main fix', MAIN, 'main'), review('rev-aaaaaaaaaaaa', 'Child fix', CHILD, 'sub/sub-1')];

let diffs: string[];
beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner-d05');
  document.documentElement.lang = 'en';
  diffs = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://hub.test');
    let body: any = {ok: true};
    if (url.pathname.endsWith('/sessions/chat-1/checkouts')) body = {session: 'chat-1', checkouts: CHECKOUTS};
    else if (url.pathname.endsWith('/sessions/chat-1/transcript')) body = {session_id: 'chat-1', turn_count: 0, turns: [], redacted: true};
    else if (url.pathname.endsWith('/sessions/page')) body = {sessions: [{id: 'chat-1', title: 'Work'}], next_cursor: null};
    else if (url.pathname.endsWith('/api/code-review/sessions')) body = {ok: true, sessions: REVIEWS};
    else if (url.pathname.endsWith('/api/code-review/diff')) {
      const repo_path = url.searchParams.get('repo_path') || MAIN;
      diffs.push(repo_path);
      body = {ok: true, repo_path, branch: repo_path === CHILD ? 'sub/sub-1' : 'main', base_ref: 'HEAD', staged: false,
        head_sha: 'a'.repeat(40), stats: {files_changed: 1, additions: 1, deletions: 0},
        files: [{path: 'a.py', old_path: 'a.py', status: 'modified', additions: 1, deletions: 0, hunks: [{header: '@@ -0,0 +1 @@',
          old_start: 0, new_start: 1, lines: [{kind: 'add', old_line: null, new_line: 1, text: `line of ${repo_path}`}]}]}]};
    }
    return new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
  }));
});
afterEach(() => { cleanup(); localStorage.clear(); window.location.hash = ''; vi.unstubAllGlobals(); });

it('shows the checkouts and branches a chat changed, and links the review of each to that very folder', async () => {
  render(<SessionsPanel />);
  fireEvent.click(await screen.findByRole('button', {name: 'preview retained conversation chat-1'}));
  fireEvent.click(await screen.findByRole('button', {name: 'changed checkouts of chat-1'}));
  const rows = within(await screen.findByRole('list', {name: 'checkouts changed by chat-1'})).getAllByRole('listitem');
  expect(rows).toHaveLength(3);
  expect(rows[0].textContent).toContain(`sub/sub-1 · ${CHILD}`);
  expect(rows[0].textContent).toContain(`worktree of ${MAIN} · by sub-agent sub-1 · in pkg/deep · not committed: 1 changed, 2 new`);
  const links = within(rows[0]).getAllByRole('link').map(a => new URLSearchParams(new URL((a as HTMLAnchorElement).href).hash.slice(1)));
  expect(links.map(l => [l.get('checkout'), l.get('review')])).toEqual([[CHILD, null], [CHILD, 'rev-aaaaaaaaaaaa']]);
  expect(rows[1].textContent).toContain('the folder is now on main');
  expect(rows[2].textContent).toContain('too large to tell what it changed · the folder is gone');
  expect(within(rows[1]).queryByRole('link')).toBeNull();
  expect(within(rows[2]).queryByRole('link')).toBeNull();
});

it('opens a linked review on its own checkout, and a linked checkout without another one\'s review', async () => {
  window.location.hash = new URLSearchParams({checkout: CHILD, review: 'rev-aaaaaaaaaaaa'}).toString();
  render(<CodeReviewPanel />);
  expect(await screen.findByText(/note on Child fix/)).toBeTruthy();
  expect(screen.getByTestId('reviewed-checkout').textContent).toContain(`sub/sub-1 · ${CHILD}`);
  expect(diffs).toEqual([CHILD]);
  cleanup();
  window.location.hash = new URLSearchParams({checkout: '/work/other'}).toString();
  render(<CodeReviewPanel />);
  expect(await screen.findByText('+line of /work/other')).toBeTruthy();
  expect(screen.queryByText(/note on/)).toBeNull();
  // Picking a saved review moves to the checkout it was opened on.
  fireEvent.click(await screen.findByRole('button', {name: 'Main fix (1)'}));
  expect(await screen.findByText(/note on Main fix/)).toBeTruthy();
  expect(diffs[diffs.length - 1]).toBe(MAIN);
});
