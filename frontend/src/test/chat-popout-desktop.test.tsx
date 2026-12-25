/** H180 in the desktop app: its shell opens no new window, so a chat moves to the floating one. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { claimChat, type ChatClaim } from '../chat-ownership';
import { openComposerMenu } from '../home/talk/test-support';
import { installWindows } from './chat-windows-support';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const SID = 'chat-1', INSTANCE = 'instance-1';
let windows: ReturnType<typeof installWindows>;
let actions: string[];
let others: ChatClaim[];

beforeEach(() => {
  cleanup(); localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1'); sessionStorage.setItem('nerva.chat.session_id', SID);
  windows = installWindows(); actions = []; others = [];
  (window as any).__TAURI__ = { core: { invoke: async (command: string, args: any) => {
    if (command === 'desktop_action') actions.push(args.action);
    return {};
  } } };
  vi.stubGlobal('open', vi.fn(() => null));   // the shell answers every new window with Deny
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = String(url).split('?')[0];
    if (/^\/sessions\/[^/]+\/view$/.test(path)) return Response.json({ session: path.split('/')[2], session_instance: INSTANCE,
      turns: [{ role: 'assistant', content: 'Saved answer', timestamp: '2026-01-02T10:00:00Z' }] });
    if (path === '/chat/stream/live') return Response.json({ turns: [], run: 'run-1' });
    return Response.json({ ok: true });
  }));
});
afterEach(() => {
  cleanup(); others.forEach(other => other.stop()); windows.remove();
  delete (window as any).__TAURI__; vi.unstubAllGlobals();
});

const field = () => document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
const channel = () => new windows.Channel('nerva-desktop-popout');
const show = async (floating: boolean) => {
  history.replaceState(null, '', floating ? '/v2/chat?desktop=floating' : '/v2/chat');
  render(<App floating={floating} />);
  await screen.findByText('Saved answer');
  await waitFor(() => expect(windows.owners()).toBeGreaterThan(0));
};
const other = (options: { popout?: boolean; draft?: string; session?: string } = {}) => {
  const claim = claimChat({ principal: JSON.stringify(['', '', '']), session: options.session ?? SID, instance: INSTANCE, popout: options.popout ?? false },
    { onState: () => {}, yields: () => !options.popout, canMove: () => true, release: () => {}, draft: () => options.draft ?? '',
      draftMoved: () => {}, onDraft: () => {}, onChanged: () => {} });
  others.push(claim);
  return claim;
};
async function popOut() {
  openComposerMenu('options');
  fireEvent.click(await screen.findByRole('button', { name: 'Open chat in the floating window' }));
}

it('the main window moves a chat into the floating one and takes it back with "Open in app"', async () => {
  await show(false);
  const floating = channel();
  floating.onmessage = ({ data }: any) => {
    floating.postMessage({ answered: data.offer, result: 'opened' });
    void other({ popout: true, draft: 'typed in the floating window' });
  };
  await popOut();
  // The offer may take 4 seconds to be answered; a busy machine needs more than the default one.
  await screen.findByRole('button', { name: 'Bring back here' }, { timeout: 4000 });
  expect(actions).toEqual(['show']);
  expect(window.open).not.toHaveBeenCalled();
  expect(windows.heard.find(message => message.data.offer)?.data).toMatchObject({ session: SID, instance: INSTANCE });
  fireEvent.change(field(), { target: { value: 'mine' } });
  act(() => { window.dispatchEvent(new Event('nerva-desktop-handoff')); });
  await waitFor(() => expect(field().value).toBe('mine\ntyped in the floating window'));
  expect(screen.queryByText(/open in another window/)).toBeNull();
}, 20_000);

/** The floating window with chat-2, which was moved into it, while the main one shows another chat. */
async function floatingHoldsAnother() {
  await show(false);
  const floating = channel();
  floating.onmessage = ({ data }: any) => { if (data.holding) floating.postMessage({ holds: data.holding, session: 'chat-2', instance: INSTANCE }); };
  await other({ popout: true, session: 'chat-2', draft: 'typed in the floating window' }).ready;
}
const openInApp = () => act(() => { window.dispatchEvent(new Event('nerva-desktop-handoff')); });

it('"Open in app" opens the moved chat although the main window went on to another one', async () => {
  await floatingHoldsAnother();
  openInApp();
  await waitFor(() => expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('chat-2'));
  await waitFor(() => expect(field().value).toBe('typed in the floating window'));
  expect(screen.queryByText(/open in another window/)).toBeNull();
  expect(actions).toEqual([]);
});

it('"Open in app" never drops what the main window holds: the floating one comes back and says why', async () => {
  await floatingHoldsAnother();
  fireEvent.change(field(), { target: { value: 'half a sentence' } });
  openInApp();
  await screen.findByText(/chat from the floating window stays there/);
  expect(actions).toEqual(['show']);
  expect([field().value, sessionStorage.getItem('nerva.chat.session_id')]).toEqual(['half a sentence', SID]);
});

it('the floating window names its chat only when one was moved into it', async () => {
  await show(true);
  const main = channel(), held: any[] = [];
  main.onmessage = ({ data }: any) => { if (data.holds) held.push([data.holds, data.session, data.instance]); };
  main.postMessage({ holding: 'one' });
  await new Promise(resolve => setTimeout(resolve, 50));
  sessionStorage.setItem('nerva.chat.popout', '1');
  main.postMessage({ holding: 'two' });
  await waitFor(() => expect(held).toEqual([['two', SID, INSTANCE]]));
});

it('says why a chat stays when the floating window cannot take it', async () => {
  await show(false);
  const floating = channel();
  floating.onmessage = ({ data }: any) => floating.postMessage({ answered: data.offer, result: 'busy' });
  await popOut();
  await screen.findByText(/floating window has unsent text/);
  expect(screen.queryByRole('button', { name: 'Bring back here' })).toBeNull();
  floating.close();
  (window as any).__TAURI__.core.invoke = async () => { throw new Error('Floating window unavailable'); };
  await popOut();
  await screen.findByText(/floating window did not answer/);
});

it('the floating window loads the chat it is given, never over unsent text of another one', async () => {
  await show(true);
  const main = channel(), answers: string[] = [];
  main.onmessage = ({ data }: any) => { if (data.answered) answers.push(data.result); };
  const offer = (session: string) => main.postMessage({ offer: 'one', session, instance: 'instance-2', recipient: '{"agent":"frigga"}' });
  fireEvent.change(field(), { target: { value: 'half a sentence' } });
  offer('chat-2');
  await waitFor(() => expect(answers).toEqual(['busy']));
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe(SID);
  // The chat it shows already moves to it as it is, text included.
  main.postMessage({ offer: 'two', session: SID, instance: INSTANCE, recipient: null });
  await waitFor(() => expect(answers).toEqual(['busy', 'opened']));
  expect(field().value).toBe('half a sentence');
  fireEvent.change(field(), { target: { value: '' } });
  offer('chat-2');
  await waitFor(() => expect(answers).toEqual(['busy', 'opened', 'opened']));
  expect(JSON.parse(sessionStorage.getItem('nerva.chat.window')!)).toEqual({ id: 'chat-2', instance: 'instance-2' });
  expect([sessionStorage.getItem('nerva.chat.popout'), sessionStorage.getItem('nerva.chat.recipient')]).toEqual(['1', '{"agent":"frigga"}']);
});

it('the hidden floating window does not keep the chat from the main one', async () => {
  await other().ready;
  await show(false);
  await waitFor(() => expect(field()).toBeTruthy());
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(screen.queryByText(/open in another window/)).toBeNull();
  // A chat given to the floating window stays there.
  cleanup();
  const kept = claimChat({ principal: JSON.stringify(['', '', '']), session: SID, instance: INSTANCE, popout: true },
    { onState: () => {}, yields: () => false, canMove: () => true, release: () => {}, draft: () => '',
      draftMoved: () => {}, onDraft: () => {}, onChanged: () => {} });
  others.push(kept);
  await kept.ready;
  sessionStorage.removeItem('nerva.chat.owner');
  await show(false);
  await screen.findByText(/open in another window/);
});
