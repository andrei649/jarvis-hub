import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';

import {CodeReviewPanel} from '../panels/code-review';

beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner-f56');
  document.documentElement.lang = 'en';
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.lang = 'en';
  vi.unstubAllGlobals();
});

describe('F56 CodeReviewPanel local Git Diff & inline review', () => {
  it('renders unified diff lines, creates/resolves inline comments, and compiles a governed PR draft', async () => {
    const calls: {method: string; url: string; body: any}[] = [];
    let sessionObj: any = null;

    const diffPayload = {
      ok: true,
      repo_path: '/workspace/repo',
      branch: 'feat/f56',
      base_ref: 'HEAD',
      staged: false,
      head_sha: 'abcdef0123456789abcdef0123456789abcdef01',
      stats: {files_changed: 1, additions: 1, deletions: 1},
      files: [
        {
          path: 'agents/app.py',
          old_path: 'agents/app.py',
          status: 'modified',
          additions: 1,
          deletions: 1,
          hunks: [
            {
              header: '@@ -1,2 +1,2 @@',
              old_start: 1,
              new_start: 1,
              lines: [
                {kind: 'del', old_line: 1, new_line: null, text: 'old_call()'},
                {kind: 'add', old_line: null, new_line: 1, text: 'new_call()'},
              ],
            },
          ],
        },
      ],
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({method, url, body});

        if (method === 'GET' && url.includes('/api/code-review/diff')) {
          return new Response(JSON.stringify(diffPayload), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (method === 'GET' && url.endsWith('/api/code-review/sessions')) {
          return new Response(
            JSON.stringify({ok: true, sessions: sessionObj ? [sessionObj] : []}),
            {status: 200, headers: {'Content-Type': 'application/json'}},
          );
        }
        if (method === 'POST' && url.endsWith('/api/code-review/sessions')) {
          sessionObj = {
            review_id: 'rev-012345abcdef',
            title: body.title,
            repo_path: '/workspace/repo',
            branch: 'feat/f56',
            base_ref: 'HEAD',
            staged: false,
            head_sha: diffPayload.head_sha,
            stats: diffPayload.stats,
            comments: [],
            last_pr_draft: null,
          };
          return new Response(JSON.stringify({ok: true, session: sessionObj}), {
            status: 201,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (method === 'POST' && url.endsWith('/comments')) {
          const comment = {
            comment_id: 'cmt-0011223344',
            ...body,
            resolved: false,
          };
          sessionObj = {...sessionObj, comments: [...sessionObj.comments, comment]};
          return new Response(JSON.stringify({ok: true, comment, session: sessionObj}), {
            status: 201,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (method === 'PATCH' && url.includes('/comments/cmt-0011223344')) {
          sessionObj = {
            ...sessionObj,
            comments: sessionObj.comments.map((c: any) => ({...c, resolved: body.resolved})),
          };
          return new Response(
            JSON.stringify({ok: true, comment: sessionObj.comments[0], session: sessionObj}),
            {status: 200, headers: {'Content-Type': 'application/json'}},
          );
        }
        if (method === 'POST' && url.endsWith('/pr-draft')) {
          const draft = {
            title: body.title,
            head_branch: 'feat/f56',
            base_branch: body.base_branch,
            repo_slug: body.repo_slug || null,
            markdown: '## Summary\nCompiled PR draft checklist',
            unresolved_count: 0,
            resolved_count: 1,
            writeback: {ok: true, queued: false, requires_approval: true},
          };
          return new Response(JSON.stringify({ok: true, draft}), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        return new Response(JSON.stringify({ok: true}), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }),
    );

    render(<CodeReviewPanel />);
    expect(await screen.findByText('agents/app.py')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', {name: 'Start review session'}));
    const addBtn = await screen.findByRole('button', {name: 'Add comment agents/app.py RIGHT L1'});
    fireEvent.click(addBtn);

    fireEvent.change(screen.getByRole('textbox', {name: 'Inline comment'}), {
      target: {value: 'Guard return value'},
    });
    fireEvent.click(screen.getByRole('button', {name: 'Save inline comment'}));

    expect(await screen.findByText(/Guard return value/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: 'Resolve cmt-0011223344'}));
    expect(await screen.findByRole('button', {name: 'Reopen cmt-0011223344'})).toBeTruthy();

    fireEvent.click(screen.getByRole('button', {name: 'Prepare PR draft'}));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url.endsWith('/pr-draft'))).toBe(true),
    );
    expect(await screen.findByText(/Compiled PR draft checklist/)).toBeTruthy();
  });

  it('localizes CodeReviewPanel in Romanian', async () => {
    document.documentElement.lang = 'ro';
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/code-review/diff')) {
          return new Response(
            JSON.stringify({
              ok: true,
              repo_path: '/workspace/repo',
              branch: 'main',
              base_ref: 'HEAD',
              staged: false,
              head_sha: 'a'.repeat(40),
              files: [],
              stats: {files_changed: 0, additions: 0, deletions: 0},
            }),
            {status: 200, headers: {'Content-Type': 'application/json'}},
          );
        }
        return new Response(JSON.stringify({ok: true, sessions: []}), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }),
    );

    render(<CodeReviewPanel />);
    expect(await screen.findByText(/REVIZUIRE COD/)).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Încarcă diff'})).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Pornește sesiune de revizuire'})).toBeTruthy();
  });
});
