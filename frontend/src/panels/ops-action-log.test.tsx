// @ts-nocheck
/* H160 — the live log of a restart or an update on the Sessions page: it follows the hub's
   stream across the restart, tells the outcome, and stays out of the way of everyone else. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { applyFrame, OpsActionLog, OPS_STREAM_PATH } from './ops-action-log';
import { ProjectsMode } from '../gap';

const RUN = { id: 'a1b2c3d4e5f60718', kind: 'update', status: 'running', phase: 'fast_forwarded' };
let streams, answer;

function open() {
  let controller;
  const body = new ReadableStream({ start(c) { controller = c; } });
  const send = (action, from, lines) => controller.enqueue(new TextEncoder().encode(
    `data: ${JSON.stringify({ type: 'ops_action', action, from, lines })}\n\n`));
  return { response: { ok: true, status: 200, body }, send, end: () => controller.close() };
}

beforeEach(() => {
  streams = [];
  answer = () => { const s = open(); streams.push(s); return s.response; };
  global.fetch = vi.fn(async (url, init) => (String(url).endsWith(OPS_STREAM_PATH) ? answer(init)
    : { ok: false, status: 404, json: async () => ({}), text: async () => '{}' }));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const asked = () => global.fetch.mock.calls.filter(([url]) => String(url).endsWith(OPS_STREAM_PATH)).length;
const stream = async (n) => { await waitFor(() => expect(streams.length).toBeGreaterThanOrEqual(n)); return streams[n - 1]; };
const shown = () => screen.getByRole('log').textContent;

describe('the live action log (H160)', () => {
  it('is on the page that lists the sessions, and only while there is an action', async () => {
    render(<ProjectsMode />);
    const hub = await stream(1);
    hub.send(null, 0, []);
    expect(screen.queryByRole('log')).toBeNull();
    hub.send(RUN, 0, ['checkout fast-forwarded to b2c3']);
    await screen.findByRole('log');
    expect(shown()).toBe('checkout fast-forwarded to b2c3');
    expect(screen.getByText(/Update in progress · fast forwarded/)).toBeTruthy();
    expect(asked()).toBe(1);
  });

  it('adds lines as they come, goes on after the restart without repeating any, and says how it ended', async () => {
    render(<OpsActionLog retryMs={5} />);
    const first = await stream(1);
    first.send(RUN, 0, ['one']);
    first.send(RUN, 1, ['two']);
    await waitFor(() => expect(shown()).toBe('one\ntwo'));
    first.end();
    await screen.findByText(/Update: Nerva is not answering right now/);
    const second = await stream(2);
    second.send({ ...RUN, phase: 'verifying' }, 0, ['one', 'two', 'started again']);
    second.send({ ...RUN, status: 'failed', phase: 'rolled_back' }, 3, ['update rolled back']);
    await screen.findByText(/Update did not succeed: the last lines say why/);
    expect(shown()).toBe('one\ntwo\nstarted again\nupdate rolled back');
  });

  it('says whether the new version or the one before it runs, and offers the pages of it (H173)', async () => {
    const { unmount } = render(<OpsActionLog retryMs={5} />);
    const first = await stream(1);
    first.send({ ...RUN, phase: 'restarting' }, 0, ['restart requested']);
    await screen.findByText(/Update in progress · restarting/);
    expect(screen.queryByRole('button', { name: 'reload this page' })).toBeNull();
    first.end();
    (await stream(2)).send({ ...RUN, status: 'ok', phase: 'verified', result: { result: 'verified' } }, 0, ['restart requested', 'update verified']);
    expect(await screen.findByText(/Update finished: Nerva runs the new version/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'reload this page' })).toBeTruthy();
    unmount();
    render(<OpsActionLog />);
    (await stream(3)).send({ ...RUN, id: 'eeeeeeeeeeeeeeee', status: 'failed', phase: 'rolled_back', result: { result: 'rolled_back' } }, 0, ['update rolled back']);
    expect(await screen.findByText(/Update did not go through: Nerva is back on the version before it/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'reload this page' })).toBeTruthy();
  });

  it('says that a rollback this hub could not restart for waits for a restart', async () => {
    render(<OpsActionLog />);
    (await stream(1)).send({ ...RUN, kind: 'rollback', status: 'failed', phase: 'restart_needed' }, 0, ['not restarted: estop_engaged']);
    expect(await screen.findByText(/Rollback: restart Nerva to finish it/)).toBeTruthy();
  });

  it('is put away until the next action', async () => {
    render(<OpsActionLog />);
    const hub = await stream(1);
    const done = { ...RUN, id: 'dddddddddddddddd', status: 'ok' };
    hub.send(done, 0, ['done']);
    fireEvent.click(await screen.findByRole('button', { name: 'dismiss' }));
    expect(screen.queryByRole('log')).toBeNull();
    cleanup();                                      // to another page and back
    render(<OpsActionLog />);
    const back = await stream(2);
    back.send(done, 0, ['done']);
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(screen.queryByRole('log')).toBeNull();
    back.send({ ...RUN, id: 'ffffffffffffffff', kind: 'restart' }, 0, ['restart requested']);
    await waitFor(() => expect(shown()).toBe('restart requested'));
  });

  it('shows nothing and asks once where the hub does not let this person read it', async () => {
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue('');
    answer = () => ({ ok: false, status: 403, json: async () => ({}) });
    const { container } = render(<OpsActionLog retryMs={1} />);
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect(asked()).toBe(1);
    expect(container.textContent).toBe('');
    expect(prompt).not.toHaveBeenCalled();
  });

  it('lets its connection go in a background tab and reads the whole log again on return', async () => {
    let hidden = false;
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden);
    let signal;
    const plain = answer;
    answer = (init) => { signal = signal || init.signal; return plain(); };
    render(<OpsActionLog />);
    (await stream(1)).send(RUN, 0, ['one']);
    await screen.findByRole('log');
    hidden = true;
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(signal.aborted).toBe(true);
    expect(shown()).toBe('one');
    hidden = false;
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    (await stream(2)).send({ ...RUN, status: 'ok' }, 0, ['one', 'two']);
    await waitFor(() => expect(shown()).toBe('one\ntwo'));
  });

  it('says how many lines a long log no longer keeps, and replaces what it cannot follow', async () => {
    const before = { action: RUN, lines: ['a', 'b'], link: 'live' };
    expect(applyFrame(before, 2, { action: RUN, from: 9, lines: ['j'] })[0].lines).toEqual(['j']);
    expect(applyFrame(before, 2, { action: { ...RUN, id: 'other' }, from: 2, lines: ['x'] })[0].lines).toEqual(['x']);
    render(<OpsActionLog />);
    (await stream(1)).send({ ...RUN, dropped: 54 }, 54, ['later']);
    expect(await screen.findByText('54 earlier line(s) are no longer kept')).toBeTruthy();
  });
});
