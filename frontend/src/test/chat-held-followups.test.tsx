import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { unsentNow } from '../crash-recovery';

const streams: Array<{ body: { message: string }; event: (frame: any) => void }> = [];
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  const postStream = (_path: string, body: { message: string }, event: (frame: any) => void) => new Promise<void>(() => {
    streams.push({ body, event });
  });
  return { ...actual, apiGet: () => Promise.resolve({}), postStream, postReconnectStream: postStream };
});

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ok: true, interrupted: 1 })));
  localStorage.clear();
  sessionStorage.clear();
  history.replaceState(null, '', '/v2/chat');
  streams.length = 0;
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function send(text: string) {
  const input = await waitFor(() => {
    const element = document.querySelector<HTMLTextAreaElement>('[data-composer]');
    expect(element).toBeTruthy();
    return element!;
  });
  fireEvent.change(input, { target: { value: text } });
  fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
}

it('holds two typed follow-ups through interruption and sends only the one explicitly released', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));

  await send('First request');
  await waitFor(() => expect(streams).toHaveLength(1));
  expect(document.querySelector('[data-composer-send]')?.textContent).toBe('Hold');
  await send('Follow-up one');
  await send('Follow-up two');
  expect(streams).toHaveLength(1);
  expect(screen.getByText('2 held follow-ups')).toBeTruthy();
  expect(document.querySelectorAll('details[open]')).toHaveLength(0);

  fireEvent.click(screen.getByRole('button', { name: 'Stop this reply' }));
  act(() => streams[0].event({ type: 'end', text: 'Stopped', agent: 'jarvis', session_id: 'sess_real', session_instance: 'first' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop this reply' })).toBeNull());
  expect(streams).toHaveLength(1);

  const firstReview = screen.getByText('Review follow-up 1').closest('details')!;
  fireEvent.click(screen.getByText('Review follow-up 1'));
  const release = firstReview.querySelector('button')!;
  fireEvent.click(release);
  fireEvent.click(release);
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(streams.map(stream => stream.body.message)).toEqual(['First request', 'Follow-up one']);
  expect(streams[1].body).toMatchObject({session_id: 'sess_real', expected_session_instance: 'first'});
  expect(screen.getByText('1 held follow-up')).toBeTruthy();
  expect(screen.getByText('Follow-up two')).toBeTruthy();
  act(() => streams[1].event({type: 'session_replaced'}));
  expect(await screen.findByText('2 held follow-ups')).toBeTruthy();
  expect(screen.getByText(/This chat was replaced/)).toBeTruthy();
  expect(streams).toHaveLength(2);
}, 20_000);

it('counts a running reply and held text as things a reload would lose (H210)', async () => {
  const view = render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  await waitFor(() => expect(unsentNow()).toEqual({ busy: false, texts: [] }));
  await send('First request');
  await waitFor(() => expect(streams).toHaveLength(1));
  await waitFor(() => expect(unsentNow()).toEqual({ busy: true, texts: [] }));
  await send('Held for later');
  await waitFor(() => expect(unsentNow().texts).toEqual(['Held for later']));
  view.unmount();
  expect(unsentNow()).toEqual({ busy: false, texts: [] });
}, 20_000);

it('keeps held text bound to the original instance after explicit selection of its replacement', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  const select = (sessionInstance: string) => act(() => {
    window.dispatchEvent(new CustomEvent('nerva:session-selected', {
      detail: {sessionId: 'same', sessionInstance, turns: []},
    }));
  });
  select('before');
  await send('Start');
  await send('Keep this');
  act(() => streams[0].event({type: 'end', text: 'Done', session_id: 'same', session_instance: 'before'}));
  select('after');
  fireEvent.click(screen.getByText('Review follow-up 1'));
  fireEvent.click(screen.getByRole('button', {name: 'Send this follow-up'}));
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('changed'));
  expect(streams).toHaveLength(1);
  expect(screen.getByText('Keep this')).toBeTruthy();
}, 20_000);

it('keeps command drafts unsent while a held follow-up exists', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  await send('First request');
  await send('Plain follow-up');
  await send('/status');
  expect(streams).toHaveLength(1);
  expect((document.querySelector('[data-composer]') as HTMLTextAreaElement).value).toBe('/status');
  expect(screen.getByRole('alert').textContent).toContain('Only ordinary text');

  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'With context' } });
  if (!screen.queryByRole('button', { name: 'Direct reply' })) fireEvent.click(screen.getByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Direct reply' }));
  fireEvent.keyDown(document.querySelector('[data-composer]')!, { key: 'Enter', code: 'Enter' });
  expect(streams).toHaveLength(1);
  expect((document.querySelector('[data-composer]') as HTMLTextAreaElement).value).toBe('With context');
});

it('refuses release when the chat changes and hides held text after a principal switch', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  await send('First request');
  await send('Private follow-up');
  act(() => streams[0].event({ type: 'end', text: 'Done', agent: 'jarvis', session_id: 'sess_one' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop this reply' })).toBeNull());

  act(() => window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: { sessionId: 'sess_two', turns: [] } })));
  fireEvent.click(screen.getByText('Review follow-up 1'));
  fireEvent.click(screen.getByRole('button', { name: 'Send this follow-up' }));
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('changed'));
  expect(streams).toHaveLength(1);

  localStorage.setItem('hud.user_token', 'other-owner');
  fireEvent.focus(window);
  await waitFor(() => expect(screen.queryByText('Private follow-up')).toBeNull());
  expect(streams).toHaveLength(1);
});

it('holds the first follow-up typed after Stop on the default Jarvis chat', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  await send('First request');
  await waitFor(() => expect(streams).toHaveLength(1));
  fireEvent.click(screen.getByRole('button', { name: 'Stop this reply' }));
  act(() => streams[0].event({ type: 'end', text: 'Stopped', agent: 'jarvis', session_id: 'sess_real', session_instance: 'first' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop this reply' })).toBeNull());
  await send('After Stop');
  expect(streams).toHaveLength(1);
  expect(screen.getByText('1 held follow-up')).toBeTruthy();
});

it('keeps ordinary commands available when there is nothing to hold', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  await send('/status');
  await waitFor(() => expect(streams.map(turn => turn.body.message)).toEqual(['/status']));
});

const unanswered = (session = 'sess_real') => ({ type: 'end', text: "⚠️ I can't reach the local model right now.", agent: 'jarvis',
  session_id: session, session_instance: 'first', outcome: { completion: { kind: 'failed', explanation: 'x', severity: 'info', unanswered_tool_results: 0 },
    tools: { proposed: 0, queued: 0, executed: 0, failures: 0, basis: 'observed' } } });

it('offers to ask an unanswered question again and sends it once, past the messages that wait', async () => {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  await send('Is the model there?');
  await waitFor(() => expect(streams).toHaveLength(1));
  await send('Waiting question');
  act(() => streams[0].event(unanswered()));
  const again = await screen.findByRole('button', { name: 'Ask again' });
  expect(screen.getByRole('link', { name: 'Open Model setup in a new tab' }).getAttribute('href')).toBe('/v2/console/model-setup');
  expect(streams).toHaveLength(1);
  fireEvent.click(again);
  fireEvent.click(again);
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(streams[1].body).toMatchObject({ message: 'Is the model there?', agent: 'jarvis', session_id: 'sess_real', expected_session_instance: 'first' });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Ask again' })).toBeNull());
  expect(screen.getByText('1 held follow-up')).toBeTruthy();
  act(() => streams[1].event({ type: 'end', text: '[1] It is.', agent: 'jarvis', session_id: 'sess_real', session_instance: 'first',
    outcome: { completion: { kind: 'answered', explanation: 'x', severity: 'info', unanswered_tool_results: 0 } } }));
  await screen.findByText('[1] It is.');
  expect(screen.queryByRole('group', { name: 'This question has no answer yet.' })).toBeNull();
  expect(streams).toHaveLength(2);
}, 20_000);

it('does not ask again for a command, which may have acted already', async () => {
  render(<App />);
  await send('/plan the week');
  await waitFor(() => expect(streams).toHaveLength(1));
  act(() => streams[0].event(unanswered()));
  expect((await screen.findByRole('group', { name: 'This question has no answer yet.' })).textContent).toContain('send the question again yourself');
  expect(screen.queryByRole('button', { name: 'Ask again' })).toBeNull();
}, 20_000);

// What the hub sends (a real one was read): a tool ran, then the model failed. It cannot count failures then.
it.each([['ran a tool', { proposed: 1, queued: 0, executed: 1, failures: null, basis: 'unknown' }],
  ['put a step up for approval', { proposed: 1, queued: 1, executed: 0, failures: 0, basis: 'observed' }],
  ['cannot be told', { proposed: 1, queued: 0, executed: null, failures: null, basis: 'unknown' }]])(
  'does not ask again for a question that %s before the model failed, and says to check first', async (_, tools) => {
    render(<App />);
    await send('Add milk to the list');
    await waitFor(() => expect(streams).toHaveLength(1));
    const end = unanswered();
    act(() => streams[0].event({ ...end, outcome: { ...end.outcome, tools } }));
    expect((await screen.findByRole('group', { name: 'This question has no answer yet.' })).textContent).toContain('Check what was done');
    expect(screen.queryByRole('button', { name: 'Ask again' })).toBeNull();
  }, 20_000);
