/** Unsent text that moves between windows goes with the agent it was written to: the App on one side,
 *  another window's claim on the other. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { claimChat, type ChatClaim } from '../chat-ownership';
import { composerField, composerSend } from '../home/talk/test-support';
import { installWindows } from './chat-windows-support';

const roster = vi.hoisted(() => ({ agents: [] as any[], refresh: async () => {} }));
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../api/loaders', () => ({
  loadJarvisData: async () => ({ agents: roster.agents, ticker: [], tasks: [], calendar: [], heartbeat: [], weather: null, sys: null, live: true,
    serverUp: true, sources: { agents: true, tasks: false, trust: false }, llm: { state: 'unknown', model: null, residents: [] }, trust: { mic: 'on', strict_local: false } }),
  createLatestRefreshRunner: ({ loadData, commitData }: any) => {
    roster.refresh = async () => commitData(await loadData());
    return { refresh: roster.refresh, stop: () => {} };
  },
}));

// Every test here draws the whole App, which passes 5 seconds on a busy machine.
vi.setConfig({ testTimeout: 20_000 });

const SID = 'chat-1', INSTANCE = 'instance-1';
const agent = (id: string, name: string, routing: string) => ({ id, name, rosterSource: 'api', chat_routing: routing, enabled: true });
const ALL = [agent('jarvis', 'Jarvis', 'orchestrated'), agent('athena', 'Athena', 'cloud'), agent('frigga', 'Frigga', 'local')];
let windows: ReturnType<typeof installWindows>;
let sent: any[];
let claims: ChatClaim[];

beforeEach(() => {
  cleanup(); localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1'); sessionStorage.setItem('nerva.chat.session_id', SID);
  history.replaceState(null, '', '/v2/chat');
  windows = installWindows(); roster.agents = ALL; sent = []; claims = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = String(url).split('?')[0];
    if (path === '/chat/stream') sent.push(JSON.parse(String(init.body)));
    if (path === `/sessions/${SID}/view`) return Response.json({ session: SID, session_instance: INSTANCE, turns: [] });
    if (path === '/chat/stream/live') return Response.json({ turns: [], run: 'run-1' });
    return Response.json({ ok: true });
  }));
});
afterEach(() => { claims.forEach(claim => claim.stop()); cleanup(); windows.remove(); vi.unstubAllGlobals(); });

/** The other window. `recipient` null is a page of an older Nerva, which names nobody. */
const other = (options: { draft?: string; recipient?: string | null; hadIt?: boolean; popout?: boolean; heard?: (text: string, recipient: string) => void } = {}) => {
  const claim = claimChat({ principal: JSON.stringify(['', '', '']), session: SID, instance: INSTANCE, popout: options.popout ?? true, hadIt: options.hadIt },
    { onState: () => {}, yields: () => false, canMove: () => true, release: () => {}, draft: () => options.draft ?? '', draftMoved: () => {}, onChanged: () => {},
      onDraft: options.heard ?? (() => {}), ...(options.recipient === null ? {} : { recipient: () => options.recipient ?? 'jarvis' }) });
  claims.push(claim);
  return claim;
};
const to = () => document.querySelector<HTMLElement>('.n-composer__to')!.dataset.recipient;
const picker = () => document.querySelector<HTMLSelectElement>('.n-composer__to select')!;
const type = (value: string) => fireEvent.change(composerField(), { target: { value } });
const question = () => document.querySelector<HTMLElement>('[data-recipient-switch]');
const canSend = () => !composerSend().disabled;
const bringBack = () => fireEvent.click(screen.getByRole('button', { name: 'Continue here' }));
async function peer(options: Parameters<typeof other>[0]) {
  const popped = other(options);
  await popped.ready;
  render(<App />);
  await screen.findByText(/open in another window/, {}, { timeout: 5000 });   // the first page of a file loads slowly
  await waitFor(() => expect(picker()).toBeTruthy());
  return popped;
}

it('text written to a strictly local agent comes back addressed to it, and is sent to nobody else', async () => {
  await peer({ draft: 'Private words', recipient: 'frigga' });
  expect(to()).toBe('jarvis');
  bringBack();
  await waitFor(() => expect(composerField().value).toBe('Private words'));
  await waitFor(() => expect(canSend()).toBe(true));
  expect([to(), question()]).toEqual(['frigga', null]);
  fireEvent.click(composerSend());
  await waitFor(() => expect(sent.map(body => [body.agent, body.message])).toEqual([['frigga', 'Private words']]));
});

it('the text of a separate window that is closed keeps its agent too', async () => {
  const popped = await peer({ draft: 'Private words', recipient: 'frigga' });
  window.dispatchEvent(new Event('pagehide'));
  popped.stop();
  await waitFor(() => expect(composerField().value).toBe('Private words'));
  await waitFor(() => expect(to()).toBe('frigga'));
});

it('a message box that already holds words asks who gets them all, and sends nothing before the answer', async () => {
  await peer({ draft: 'Private words', recipient: 'frigga' });
  type('mine');
  bringBack();
  await waitFor(() => expect(composerField().value).toBe('mine\nPrivate words'));
  await waitFor(() => expect(question()?.textContent).toContain('was written to Frigga. Choose who gets everything in the message box.'));
  expect([to(), canSend()]).toEqual(['jarvis', false]);
  fireEvent.keyDown(composerField(), { key: 'Enter' });
  expect(sent).toEqual([]);
  // Another window that asks for this text now is not told that it was written to Jarvis.
  const heard: string[][] = [];
  const third = other({ popout: false, heard: (...said) => heard.push(said) });
  await third.ready;
  await act(async () => { await third.take({ draft: true }); });
  expect(heard).toEqual([['mine\nPrivate words', '']]);
});

it('the question is answered either way by the owner', async () => {
  await peer({ draft: 'Private words', recipient: 'frigga' });
  type('mine');
  bringBack();
  fireEvent.click(await screen.findByRole('button', { name: 'Write to Frigga' }));
  await waitFor(() => expect([to(), canSend(), question()]).toEqual(['frigga', true, null]));
  expect(composerField().value).toBe('mine\nPrivate words');
});

it('text whose agent leaves the roster while the question stands waits for a choice', async () => {
  await peer({ draft: 'Private words', recipient: 'frigga' });
  type('mine');
  bringBack();
  await waitFor(() => expect(question()).toBeTruthy());
  roster.agents = ALL.filter(row => row.id !== 'frigga');
  await act(async () => { await roster.refresh(); });
  expect([to(), canSend(), question()]).toEqual(['', false, null]);
  expect(screen.getByText('Frigga is not available now. Nothing is sent until you choose who to write to.')).toBeTruthy();
});

it('text for an agent that is not on the roster waits for a choice', async () => {
  roster.agents = ALL.filter(row => row.id !== 'frigga');
  await peer({ draft: 'Private words', recipient: 'frigga' });
  bringBack();
  await waitFor(() => expect(composerField().value).toBe('Private words'));
  await screen.findByText(/is not available now\. Nothing is sent until you choose/);
  expect(canSend()).toBe(false);
});

it('text that does not say whom it was written to is sent to nobody until the owner chooses', async () => {
  await peer({ draft: 'Private words', recipient: null });
  bringBack();
  await waitFor(() => expect(composerField().value).toBe('Private words'));
  await screen.findByText(/does not say who it was written to/);
  expect([to(), canSend()]).toEqual(['', false]);
  fireEvent.change(picker(), { target: { value: 'frigga' } });
  await waitFor(() => expect([to(), canSend()]).toEqual(['frigga', true]));
});

it('words here that are for nobody yet: the line says whom the text brought here was written to', async () => {
  await peer({ draft: 'Private words', recipient: 'frigga' });
  fireEvent.change(picker(), { target: { value: 'athena' } });
  await waitFor(() => expect(to()).toBe('athena'));
  roster.agents = ALL.filter(row => row.id !== 'athena');
  await act(async () => { await roster.refresh(); });
  expect(to()).toBe('');
  type('mine');
  bringBack();
  await waitFor(() => expect(composerField().value).toBe('mine\nPrivate words'));
  await screen.findByText('The text brought here from the other window was written to Frigga. Choose who gets everything in the message box.');
  expect([to(), canSend(), question(), screen.queryByText(/does not say who/)]).toEqual(['', false, null, null]);
});

it('text for the agent already chosen here changes nothing and asks nothing', async () => {
  await peer({ draft: 'More', recipient: 'jarvis' });
  type('mine');
  bringBack();
  await waitFor(() => expect(composerField().value).toBe('mine\nMore'));
  await waitFor(() => expect(canSend()).toBe(true));
  expect([to(), question()]).toEqual(['jarvis', null]);
});

it.each([['', 'jarvis'], ['mine', 'jarvis']])('a separate window that was only reloaded takes its text and its agent back (here: "%s")', async (mine, before) => {
  const popped = await peer({ draft: 'Private words', recipient: 'frigga' });
  if (mine) type(mine);
  window.dispatchEvent(new Event('pagehide'));
  popped.stop();
  await waitFor(() => expect(composerField().value).toContain('Private words'));
  await waitFor(() => expect(mine ? !!question() : to() === 'frigga').toBe(true));
  const back: string[][] = [];
  other({ hadIt: true, recipient: 'frigga', heard: (...said) => back.push(said) });
  await waitFor(() => expect(back).toEqual([['Private words', 'frigga']]));
  await waitFor(() => expect([composerField().value, to(), question()]).toEqual([mine, before, null]));
});

it('a separate window with no agent chosen that was only reloaded gives this one its own agent back', async () => {
  const popped = await peer({ draft: 'Private words', recipient: '' });
  type('mine');
  window.dispatchEvent(new Event('pagehide'));
  popped.stop();
  await screen.findByText(/does not say who it was written to/);
  other({ hadIt: true, recipient: '' });
  await waitFor(() => expect(composerField().value).toBe('mine'));
  await waitFor(() => expect(to()).toBe('jarvis'));
  expect(screen.queryByText(/does not say who/)).toBeNull();
});

it('this window says whom its own text is written to when another one takes it', async () => {
  render(<App />);
  await waitFor(() => expect(picker()?.querySelector('option[value="frigga"]')).toBeTruthy());
  fireEvent.change(picker(), { target: { value: 'frigga' } });
  type('Private words');
  const heard: string[][] = [];
  const taker = other({ popout: false, heard: (...said) => heard.push(said) });
  await taker.ready;
  await act(async () => { await taker.take({ draft: true }); });
  expect(heard).toEqual([['Private words', 'frigga']]);
});
