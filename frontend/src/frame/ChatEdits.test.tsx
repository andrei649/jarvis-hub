/* H066, H192: the timed permission for file edits, in the frame of every page. The hub here is a
   small one that keeps the state the real route keeps (tests/test_h066_chat_edit_permission.py pins
   that one), so each test reads what the page shows after the hub was asked again. */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { actionFailures, clearActionFailures } from '../api/client';
import { resetPolling } from '../signals/poll';
import { parseChatEdits } from '../signals/wire';
import { ChatEdits, openChatEditsForm, timeLeft } from './ChatEdits';
import { stubHub, type HubCall } from './test-support';

const HUB_NOW = 5_000;           // the hub's clock is far from this machine's: only differences count
const STATE = '/api/permissions/chat-edits';
const FOLDER = '/srv/files/notes';
const grant = (over = {}) => ({ id: 'g1', session_id: 'chat-a', chat: 'Garden plan', folder: FOLDER, tools: ['file_write', 'file_patch'],
  minutes: 15, created_at: HUB_NOW, expires_at: HUB_NOW + 900, paused: null, ...over });
const card = (over = {}) => ({ task_id: 7, status: 'blocked', title: 't', session_id: 'chat-a', chat: 'Garden plan', folder: FOLDER,
  minutes: 30, tools: ['file_write', 'file_patch'], ...over });
const OFFER = { available: true, reason: null, message: '', folders: [FOLDER, '/srv/files/site'], minutes: [15, 30, 60] };

let hub: { active: unknown[]; waiting: unknown[]; offer: unknown; refuse: null | { status: number; body: unknown }; down: boolean };
let calls: HubCall[];

beforeEach(() => {
  resetPolling();
  hub = { active: [], waiting: [], offer: OFFER, refuse: null, down: false };
  calls = stubHub((method, path, body) => {
    if (hub.down) return 'down';
    if (method === 'GET') return path.startsWith(STATE) ? { status: 200, body: { ok: true, now: HUB_NOW, ...hub, refuse: undefined } } : { status: 404 };
    if (hub.refuse) return hub.refuse;
    if (path === STATE) {
      const asked = body as { session_id: string; folder: string; minutes: number };
      hub.waiting = [card({ session_id: asked.session_id, folder: asked.folder, minutes: asked.minutes })];
      return { status: 200, body: { ok: true, task_id: 7 } };
    }
    if (path === `${STATE}/7/decision`) {
      hub.waiting = [];
      if ((body as { action: string }).action === 'accept') hub.active = [grant()];
      return { status: 200, body: { ok: true, status: hub.active.length ? 'done' : 'rejected', applied: hub.active.length > 0 } };
    }
    if (path === '/api/permissions/g1/revoke') { hub.active = []; return { status: 200, body: { ok: true } }; }
    return { status: 404, body: {} };
  }, (name, value) => vi.stubGlobal(name, value));
});
afterEach(() => { resetPolling(); clearActionFailures(); vi.useRealTimers(); vi.unstubAllGlobals(); });

const posts = () => calls.filter((c) => c.method === 'POST');
const strip = () => document.querySelector('[data-frame="chat-edits"]') as HTMLElement | null;
const line = (kind: string) => document.querySelector(`[data-notice="${kind}"]`) as HTMLElement | null;
const drawn = (kind: string) => waitFor(() => { const el = line(kind); expect(el).not.toBeNull(); return el!; });
const show = (props: Partial<React.ComponentProps<typeof ChatEdits>> = {}) => render(<ChatEdits lang="en" sessionId="chat-a" {...props} />);

describe('file edits without asking, in the frame', () => {
  it('draws nothing while nothing runs or waits, and asks nothing in demo mode', async () => {
    show();
    await waitFor(() => expect(calls.map((c) => c.path)).toEqual([`${STATE}?session_id=chat-a`]));
    await act(async () => {});
    expect(strip()).toBeNull();
    calls.length = 0;
    show({ demo: true });
    act(() => openChatEditsForm());
    expect(calls.every((c) => c.path.startsWith(STATE) && c.method === 'GET')).toBe(true);
  });

  it('says the folder, the chat, the end and the time left, and Stop ends it with one click', async () => {
    hub.active = [grant({ expires_at: HUB_NOW + 611 })];
    show();
    const row = await drawn('chat-edits');
    await waitFor(() => expect(row.textContent).toContain(`Files in ${FOLDER} can be written and patched without asking, only in the chat “Garden plan”.`));
    expect(row.textContent).toMatch(/Ends at \d\d:\d\d, 11 min left\./);
    expect(row.textContent).toContain('Still asks for deletes, commands, hidden files,');
    fireEvent.click(within(row).getByRole('button', { name: `Stop file edits without asking in ${FOLDER}, chat “Garden plan”` }));
    await waitFor(() => expect(strip()).toBeNull());
    expect(posts()).toEqual([{ method: 'POST', path: '/api/permissions/g1/revoke', body: {} }]);
  });

  it('where nothing is signed it draws what runs with its Stop, and neither a request nor the form', async () => {
    hub.active = [grant()];
    hub.waiting = [card({ session_id: 'chat-b' })];
    show({ signs: false });
    const row = await drawn('chat-edits');
    act(() => openChatEditsForm());
    expect(line('chat-edits-waiting')).toBeNull();
    expect(line('chat-edits-form')).toBeNull();
    fireEvent.click(within(row).getByRole('button', { name: /^Stop file edits/ }));
    await waitFor(() => expect(strip()).toBeNull());               // the request alone draws nothing here
    expect(posts().map((c) => c.path)).toEqual(['/api/permissions/g1/revoke']);
  });

  it('counts down, says when the time is up, and goes once the hub says it ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    hub.active = [grant({ expires_at: HUB_NOW + 61 })];
    show();
    await waitFor(() => expect(strip()?.textContent).toContain('2 min left'));
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(strip()?.textContent).toContain('less than a minute left');
    hub.active = [];
    await act(async () => { await vi.advanceTimersByTimeAsync(58_000); });
    await waitFor(() => expect(strip()).toBeNull());
    expect(timeLeft(60_000, 'ro')).toBe('încă 1 min');
  });

  it('says why a running permission is not used now, in both languages', async () => {
    hub.active = [grant({ paused: 'chat_outside_text' })];
    const { rerender } = show();
    await waitFor(() => expect(strip()?.textContent).toContain('that chat read text from outside, so every edit in it asks'));
    rerender(<ChatEdits lang="ro" sessionId="chat-a" />);
    expect(strip()?.textContent).toContain('conversația a citit text din afară');
  });

  it.each([
    ['chat_lookup', /something was looked up for a message in that chat/, /Something was looked up.*Start a new chat, without words such as search/],
    ['chat_reply', /holds an answer no model made from your messages alone/, /such as the answer of a command or a skill/],
    ['chat_message', /not only text you typed/, /a quote or a picture was added/],
    ['chat_tool', /a tool other than the file tools/, /a tool other than the file tools/],
    ['chat_memory', /saved memory was read/, /switch saved memory and long-term recall off/],
    ['chat_project', /what a project says about itself/, /switch off the setting “Read the project's convention files”/],
    ['chat_prompt', /more than your messages/, /an attached file, a loaded skill.*switch them off, then start a new chat/],
    ['chat_steer', /you guided an answer in that chat/, /does not keep that guidance.*Start a new chat/],
    ['chat_tool_text', /tools of an MCP server/, /Switch that server off/],
    ['chat_elsewhere', /a file outside this folder/, /name a folder that holds those files too/],
  ])('says why a chat with %s asks, on the line and in place of the form', async (reason, onTheLine, inTheForm) => {
    hub.active = [grant({ paused: reason })];
    hub.offer = { ...OFFER, available: false, reason, message: 'x', folders: [] };
    show();
    await waitFor(() => expect(strip()?.textContent).toMatch(onTheLine));
    expect(strip()?.textContent).toMatch(/Not used now: .*so every edit in it asks\./);
    act(() => openChatEditsForm());
    await waitFor(() => expect(line('chat-edits-form')?.textContent).toMatch(inTheForm));
  });

  it('says that a chat the hub cannot vouch for asks, on the line and in place of the form', async () => {
    hub.active = [grant({ paused: 'chat_unproven' })];
    hub.offer = { ...OFFER, available: false, reason: 'chat_unproven', message: 'x', folders: [] };
    show();
    await waitFor(() => expect(strip()?.textContent).toContain('the hub can no longer tell whether that chat holds text from outside, so every edit in it asks'));
    act(() => openChatEditsForm());
    await waitFor(() => expect(line('chat-edits-form')?.textContent).toMatch(/continued from a job, copied.*Start a new chat/));
  });

  it('asks from the form, waits for a typed approval, and only then shows it running', async () => {
    show();
    await waitFor(() => expect(calls.length).toBe(1));
    act(() => openChatEditsForm());
    const folder = await screen.findByLabelText('Folder (full path)');
    await waitFor(() => expect(document.activeElement).toBe(folder));
    expect(screen.getByRole('button', { name: 'Ask' })).toHaveProperty('disabled', true);
    fireEvent.change(folder, { target: { value: FOLDER } });
    fireEvent.change(screen.getByLabelText('For'), { target: { value: '30' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
    const waiting = await drawn('chat-edits-waiting');
    expect(posts()).toEqual([{ method: 'POST', path: STATE, body: { session_id: 'chat-a', folder: FOLDER, minutes: 30 } }]);
    expect(waiting.textContent).toContain(`Allow files in ${FOLDER} to be written and patched without asking, for 30 minutes, only in the chat “Garden plan”?`);
    expect(line('chat-edits')).toBeNull();
    fireEvent.click(within(waiting).getByRole('button', { name: `Approve file edits without asking in ${FOLDER}` }));
    const typed = within(waiting).getByLabelText('Type sign to approve');
    const approve = () => within(waiting).getByRole('button', { name: 'Approve' });
    expect(approve()).toHaveProperty('disabled', true);
    fireEvent.change(typed, { target: { value: 'sign' } });
    fireEvent.keyDown(typed, { key: 'Enter' });
    expect(posts()).toHaveLength(1);                                   // Enter never signs
    fireEvent.click(approve());
    await waitFor(() => expect(line('chat-edits')).not.toBeNull());
    expect(posts()[1]).toEqual({ method: 'POST', path: `${STATE}/7/decision`, body: { action: 'accept' } });
  });

  it('declines a waiting request, also one put off in the inbox', async () => {
    hub.waiting = [card({ status: 'deferred' })];
    show();
    fireEvent.click(await screen.findByRole('button', { name: `Decline file edits without asking in ${FOLDER}` }));
    await waitFor(() => expect(strip()).toBeNull());
    expect(posts()).toEqual([{ method: 'POST', path: `${STATE}/7/decision`, body: { action: 'reject' } }]);
  });

  it('says what a refusal means and changes nothing on screen', async () => {
    hub.active = [grant()];
    show();
    const stop = await screen.findByRole('button', { name: /^Stop file edits/ });
    hub.refuse = { status: 409, body: { ok: false, reason: 'folder_is_nerva', message: 'x' } };
    fireEvent.click(stop);
    await waitFor(() => expect(line('chat-edits-problem')?.textContent).toContain('It was not stopped: That folder holds Nerva’s own files.'));
    expect(line('chat-edits')).not.toBeNull();
    expect(actionFailures()).toEqual([]);                              // one event, one alert
    hub.refuse = { status: 403, body: { detail: 'owner required' } };
    fireEvent.click(screen.getByRole('button', { name: /^Stop file edits/ }));
    await waitFor(() => expect(line('chat-edits-problem')?.textContent).toContain('It was not stopped: owner required'));
  });

  it('does not call an approval done when the permission rules refused it afterwards', async () => {
    hub.waiting = [card()];
    show();
    fireEvent.click(await screen.findByRole('button', { name: /^Approve file edits/ }));
    fireEvent.change(screen.getByLabelText('Type sign to approve'), { target: { value: 'sign' } });
    hub.refuse = { status: 200, body: { ok: true, status: 'done', applied: false } };
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(line('chat-edits-problem')?.textContent).toContain('It was not approved'));
  });

  it('keeps the line and says how old it is when the hub stops answering', async () => {
    hub.active = [grant()];
    show();
    await waitFor(() => expect(line('chat-edits')).not.toBeNull());
    hub.down = true;
    fireEvent.click(screen.getByRole('button', { name: /^Stop file edits/ }));
    await waitFor(() => expect(line('chat-edits')?.textContent).toMatch(/Last confirmed by the hub at \d\d:\d\d\./));
    expect(line('chat-edits-problem')).not.toBeNull();
  });

  it('says why this chat may not ask, in place of the form', async () => {
    hub.offer = { ...OFFER, available: false, reason: 'mode_off', message: 'x', folders: [] };
    show({ lang: 'ro' });
    act(() => openChatEditsForm());
    await waitFor(() => expect(line('chat-edits-form')?.textContent).toContain('Modul de aprobare este oprit'));
    fireEvent.keyDown(line('chat-edits-form')!, { key: 'Escape' });
    expect(strip()).toBeNull();
  });

  it('refuses an answer in which a running permission does not say its folder or end', () => {
    const good = { now: HUB_NOW, active: [grant()], waiting: [], offer: OFFER };
    expect(parseChatEdits(good).active[0].folder).toBe(FOLDER);
    for (const bad of [{}, { ...good, active: [grant({ folder: '' })] }, { ...good, active: [grant({ expires_at: null })] },
      { ...good, active: [grant({ paused: 'other' })] }, { ...good, waiting: [card({ task_id: null })] }]) {
      expect(() => parseChatEdits(bad)).toThrow();
    }
  });
});
