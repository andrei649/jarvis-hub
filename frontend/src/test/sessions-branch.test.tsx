// @ts-nocheck
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SessionsPanel } from '../panels/sessions';

const revision = 'a'.repeat(64);
const review = { session_id: 'chat-a', revision, source: 'claude', project_id: null,
  projects: [{ id: 'project-a', title: 'Project A' }], members: [{ session_id: 'chat-a', project_id: null },
    { session_id: 'chat-older', project_id: null }],
  turns: [{ turn: 0, role: 'user', content: '<private question>', agent_id: null, timestamp: '' },
    { turn: 3, role: 'assistant', content: 'Reviewed answer', agent_id: 'claude', timestamp: '' }], branch_from: null };
const receipt = { session_id: 'new-chat', source_session_id: 'chat-a', through_turn: 0,
  project_id: 'project-a', turn_count: 1, existing: false };
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });
let calls, onBranch, onMove, onReview;
beforeEach(() => {
  cleanup(); sessionStorage.clear(); calls = []; onBranch = undefined; onMove = undefined; onReview = undefined;
  localStorage.setItem('hud.admin_token', 'owner-token');
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = new URL(String(url), 'http://hud.test').pathname;
    const call = { path, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null, headers: init.headers };
    calls.push(call);
    if (path === '/sessions/page') return reply(200, { sessions: [{ id: 'chat-a', title: 'Source' }], next_cursor: null });
    if (path === '/sessions/chat-a/transcript') return reply(200, { schema_version: 1, session_id: 'chat-a', scope: 'retained_current_history',
      redacted: true, turn_count: 1, turns: [{ role: 'user', content: 'preview', agent_id: null, timestamp: '' }] });
    if (path === '/sessions/chat-a/branch') return call.method === 'GET'
      ? onReview ? onReview(call) : reply(200, review) : onBranch ? onBranch(call) : reply(201, receipt);
    if (path === '/sessions/chat-a/project') return onMove ? onMove(call) : reply(200, { session_id: 'chat-a', project_id: 'project-a', moved: 2 });
    if (path === '/sessions/resume') return reply(200, { session: 'new-chat', turns: [] });
    return reply(404, { error: 'not_found' });
  });
});
afterEach(() => { cleanup(); sessionStorage.clear(); localStorage.clear(); vi.restoreAllMocks(); });
const open = async () => {
  render(<SessionsPanel />);
  fireEvent.click(await screen.findByLabelText('preview retained conversation chat-a'));
  fireEvent.click(await screen.findByLabelText('review branch and project chat-a'));
  await screen.findByText('Reviewed answer');
};

describe('Sessions branch and project review', () => {
  it('requires an explicit revisioned review, copies an exact inclusive turn, and retains a resume receipt after refresh', async () => {
    render(<SessionsPanel />);
    fireEvent.click(await screen.findByLabelText('preview retained conversation chat-a'));
    expect(calls.filter(c => c.path.endsWith('/branch'))).toHaveLength(0);
    fireEvent.click(await screen.findByLabelText('review branch and project chat-a'));
    await screen.findByText('Reviewed answer');
    expect(document.querySelector('private')).toBeNull();
    expect(screen.getByText('<private question>')).toBeTruthy();
    expect(screen.getByText(/whole conversation through the selected message.*approvals and jobs are not copied\. Imported history keeps/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Copy through message 0'));
    fireEvent.change(screen.getByLabelText('Project for branch chat-a'), { target: { value: 'project-a' } });
    fireEvent.click(screen.getByText('create independent branch through message 0'));
    expect((await screen.findByTestId('session-branch-receipt')).textContent).toContain('new-chat');
    const write = calls.find(c => c.path.endsWith('/branch') && c.method === 'POST');
    expect(write.headers['X-Admin-Token']).toBe('owner-token');
    expect(write.body).toEqual({ revision, through_turn: 0, project_id: 'project-a', request_id: expect.any(String) });
    expect(write.body.request_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
    expect(calls.filter(c => c.path === '/sessions/page').length).toBeGreaterThan(1);
    fireEvent.click(screen.getByLabelText('resume new branch new-chat'));
    await waitFor(() => expect(calls.find(c => c.path === '/sessions/resume')?.body).toEqual({ session_id: 'new-chat' }));
    expect(calls.find(c => c.path === '/sessions/resume').headers['X-Admin-Token']).toBe('owner-token');
  });

  it('retries an uncertain branch with the same request ID and freezes choices', async () => {
    onBranch = vi.fn().mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce(reply(201, receipt));
    await open(); fireEvent.click(screen.getByLabelText('Copy through message 0'));
    fireEvent.change(screen.getByLabelText('Project for branch chat-a'), { target: { value: 'project-a' } });
    fireEvent.click(screen.getByText('create independent branch through message 0'));
    expect((await screen.findByRole('alert')).textContent).toContain('uncertain');
    expect(screen.getByLabelText('Copy through message 3').matches(':disabled')).toBe(true);
    expect(screen.getByLabelText('review branch and project chat-a').disabled).toBe(true);
    fireEvent.click(screen.getByText('retry same branch request'));
    await screen.findByTestId('session-branch-receipt');
    const writes = calls.filter(c => c.path.endsWith('/branch') && c.method === 'POST');
    expect(writes).toHaveLength(2); expect(writes[1].body).toEqual(writes[0].body);
  });

  it('requires re-review after a stale revision and refuses malformed review data', async () => {
    onReview = () => reply(200, { ...review, revision: 'bad' });
    render(<SessionsPanel />); fireEvent.click(await screen.findByLabelText('preview retained conversation chat-a'));
    fireEvent.click(await screen.findByLabelText('review branch and project chat-a'));
    expect((await screen.findByRole('alert')).textContent).toContain('invalid response');
    expect(calls.some(c => c.method === 'POST')).toBe(false);
    onReview = () => reply(200, review);
    fireEvent.click(screen.getByLabelText('review branch and project chat-a'));
    await screen.findByText('Reviewed answer');
    onBranch = () => reply(409, { error: 'review_changed' });
    fireEvent.click(screen.getByText('create independent branch through message 3'));
    expect((await screen.findByRole('alert')).textContent).toContain('Review it again');
    expect(screen.queryByText('Reviewed answer')).toBeNull();
  });

  it('moves reviewed related parts only after confirmation and makes a separate PUT', async () => {
    await open();
    fireEvent.change(screen.getByLabelText('Project for original chat-a'), { target: { value: 'project-a' } });
    expect(screen.getByText(/Affected: chat-a.*chat-older/)).toBeTruthy();
    expect(calls.some(c => c.method === 'PUT')).toBe(false);
    fireEvent.click(screen.getByText(/Confirm moving 2 reviewed parts/));
    fireEvent.click(screen.getByText('move original and related parts'));
    await screen.findByText('Moved 2 sessions to project-a.');
    const write = calls.find(c => c.method === 'PUT');
    expect(write.path).toBe('/sessions/chat-a/project');
    expect(write.body).toEqual({ revision, project_id: 'project-a' });
    expect(write.headers['X-Admin-Token']).toBe('owner-token');
  });

  it('can normalize mixed related parts into the source project', async () => {
    onReview = () => reply(200, { ...review, project_id: 'project-a', members: [
      { session_id: 'chat-a', project_id: 'project-a' }, { session_id: 'chat-older', project_id: null }] });
    await open();
    expect(screen.getByLabelText('Project for original chat-a').value).toBe('project-a');
    fireEvent.click(screen.getByText(/Confirm moving 2 reviewed parts/));
    fireEvent.click(screen.getByText('move original and related parts'));
    await screen.findByText('Moved 2 sessions to project-a.');
    expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision, project_id: 'project-a' });
  });

  it('shows a missing current board and allows explicit detach', async () => {
    onReview = () => reply(200, { ...review, project_id: 'deleted-board', members: [
      { session_id: 'chat-a', project_id: 'deleted-board' }, { session_id: 'chat-older', project_id: 'deleted-board' }] });
    onMove = () => reply(200, { session_id: 'chat-a', project_id: null, moved: 2 });
    await open();
    expect(screen.getByText(/Current project deleted-board is missing/)).toBeTruthy();
    expect(screen.getByLabelText('Project for branch chat-a').value).toBe('');
    expect(screen.getByLabelText('Project for original chat-a').value).toBe('deleted-board');
    fireEvent.change(screen.getByLabelText('Project for original chat-a'), { target: { value: '' } });
    fireEvent.click(screen.getByText(/Confirm moving 2 reviewed parts/));
    fireEvent.click(screen.getByText('detach original and related parts'));
    await screen.findByText('Moved 2 sessions to unfiled.');
    expect(calls.find(c => c.method === 'PUT')?.body.project_id).toBeNull();
  });

  it('blocks another branch ID after an uncertain result, even if the preview is reopened', async () => {
    onReview = () => reply(200, { ...review, project_id: 'project-a' });
    onBranch = () => Promise.reject(new Error('lost response'));
    await open();
    fireEvent.change(screen.getByLabelText('Project for branch chat-a'), { target: { value: '' } });
    fireEvent.click(screen.getByText('create independent branch through message 3'));
    await screen.findByRole('alert');
    const first = calls.find(c => c.method === 'POST' && c.path.endsWith('/branch')).body;
    fireEvent.click(screen.getByLabelText('close retained conversation chat-a'));
    fireEvent.click(screen.getByLabelText('preview retained conversation chat-a'));
    fireEvent.click(await screen.findByLabelText('review branch and project chat-a'));
    await screen.findByText('Reviewed answer');
    expect(screen.getByText('retry same branch request')).toBeTruthy();
    expect(screen.getByLabelText('Project for branch chat-a').value).toBe('');
    fireEvent.click(screen.getByText('retry same branch request'));
    await waitFor(() => expect(calls.filter(c => c.method === 'POST' && c.path.endsWith('/branch'))).toHaveLength(2));
    expect(calls.filter(c => c.method === 'POST' && c.path.endsWith('/branch'))[1].body).toEqual(first);
  });

  it('drops a request the hub refused for good, so the owner can choose again', async () => {
    onBranch = () => reply(422, {error: 'invalid_turn'});
    await open();
    fireEvent.click(screen.getByText('create independent branch through message 3'));
    expect((await screen.findByRole('alert')).textContent).toMatch(/Review it again/i);
    fireEvent.click(screen.getByLabelText('review branch and project chat-a'));
    expect((await screen.findByLabelText('Copy through message 0')).matches(':disabled')).toBe(false);
    expect(screen.queryByText('retry same branch request')).toBeNull();
  });

  it('keeps the original request when a busy source delays confirmation', async () => {
    onBranch = () => reply(409, {error: 'source_busy'});
    await open();
    fireEvent.click(screen.getByText('create independent branch through message 3'));
    await screen.findByText('retry same branch request');
    expect(screen.getByLabelText('Copy through message 0').matches(':disabled')).toBe(true);
  });

  it('pages through a long conversation, keeps the project choice and counts every copied message (H195)', async () => {
    const page = (first, extra) => ({ ...review, ...extra, turns: [
      { turn: first, role: 'user', content: 'Reviewed answer', agent_id: null, timestamp: '', images: 2 },
      { turn: first + 1, role: 'assistant', content: `at ${first + 1}`, agent_id: 'jarvis', timestamp: '', tools: 1 }] });
    onReview = call => reply(200, call.from === '30' ? page(30, { earlier_turns: 30, next_turn: 130 }) : page(130, { earlier_turns: 128 }));
    const inner = global.fetch;
    global.fetch = vi.fn((url, init) => {
      const from = new URL(String(url), 'http://hud.test').searchParams.get('from_turn');
      return from ? Promise.resolve(onReview({ from })) : inner(url, init);
    });
    await open();
    expect(screen.getByText(/128 earlier messages are not on this page. A branch copies them too/)).toBeTruthy();
    expect(screen.getByText(/2 images/)).toBeTruthy(); expect(screen.getByText(/1 tool call/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Project for branch chat-a'), { target: { value: 'project-a' } });
    fireEvent.click(screen.getByText('show earlier messages'));
    fireEvent.click(await screen.findByLabelText('Copy through message 30'));
    expect(screen.getByText('show later messages')).toBeTruthy();
    // 30 messages before this page, and the one selected.
    onBranch = () => reply(201, { ...receipt, through_turn: 30, turn_count: 31 });
    fireEvent.click(screen.getByText('create independent branch through message 30'));
    await screen.findByTestId('session-branch-receipt');
    expect(calls.find(c => c.method === 'POST' && c.path.endsWith('/branch')).body)
      .toMatchObject({ through_turn: 30, project_id: 'project-a' });
  });
});
