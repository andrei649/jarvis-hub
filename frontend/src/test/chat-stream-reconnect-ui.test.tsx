import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { InputBar } from '../cockpit';
import { savedCutOff, saveCutOff } from '../chat-window';
import { V2 } from '../data';
import { composerSend, openComposerMenu } from '../home/talk/test-support';
import { savedToolOutcomes } from '../home/talk/tool-outcomes';
import { TALK_STRINGS } from '../home/talk/strings';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

beforeEach(() => {
  cleanup(); localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1'); history.replaceState(null, '', '/v2/chat');
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('treats malformed saved statuses as unknown and caps displayed records', () => {
  expect(savedToolOutcomes('bad')).toEqual([]);
  const outcomes = savedToolOutcomes([
    { tool: '  ', outcome: 'applied' },
    { tool: 'write_file', outcome: 'safe', task_id: -1 },
    ...Array.from({ length: 32 }, (_, i) => ({ tool: `read_${i}`, outcome: 'read_only' })),
  ]);
  expect(outcomes).toHaveLength(31);
  expect(outcomes[0]).toEqual({ tool: 'write_file', outcome: 'unknown' });
  expect(outcomes[outcomes.length - 1]?.tool).toBe('read_29');
});

it('reconnects replies by default and remembers in this browser when that is turned off', async () => {
  const requests: Array<{ path: string; init: RequestInit }> = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    requests.push({ path, init });
    if (path === '/chat/stream') return new Response(
      'id: 1\ndata: {"type":"start"}\n\nid: 2\ndata: {"type":"end","text":"Answered"}\n\n',
      { headers: { 'X-Nerva-Reconnect': '1' } });
    if (path === '/chat/stream/discard') return new Response(null, { status: 204 });
    return new Response('{}', { headers: { 'Content-Type': 'application/json' } });
  }));
  render(<App />);
  await screen.findByLabelText('Attach images');
  expect(document.querySelector('.n-talk__reconnect')).toBeNull();
  expect(screen.queryByText(/Reconnect off/)).toBeNull();
  const options = openComposerMenu('options');
  const choice = screen.getByRole('button', { name: 'Reconnect text replies' });
  expect(choice.getAttribute('aria-pressed')).toBe('true');
  expect(options.textContent).toMatch(/while nobody is reading, by default for up to 30 minutes/);
  fireEvent.keyDown(choice, { key: 'Escape' });
  expect(options.querySelector('[role="group"]')?.hasAttribute('hidden')).toBe(true);
  expect(document.activeElement).toBe(options.firstElementChild);
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await screen.findByText('Answered');
  await waitFor(() => expect(requests.some(r => r.path === '/chat/stream/discard')).toBe(true));
  const chat = requests.find(r => r.path === '/chat/stream')!;
  expect((chat.init.headers as Record<string, string>)['X-Nerva-Reconnect']).toMatch(/^[a-f0-9]{64}$/);
  expect(new Headers(chat.init.headers).get('X-Nerva-Save-Partial')).toBe('auto');   // H678: the default
  expect(new Headers(chat.init.headers).has('X-Nerva-Save-Tool-Outcomes')).toBe(false);
  expect(sessionStorage.getItem('X-Nerva-Reconnect')).toBeNull();
  for (const command of ['/reset', '/undo', '/retry']) {
    fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:command}});
    fireEvent.click(composerSend());
    await waitFor(() => {
      const request = requests.filter(r => r.path === '/chat/stream').pop()!;
      expect(JSON.parse(String(request.init.body)).message).toBe(command);
      expect(new Headers(request.init.headers).has('X-Nerva-Reconnect')).toBe(true);
    });
  }
  openComposerMenu('options');
  fireEvent.click(screen.getByRole('button', { name: 'Reconnect text replies' }));
  cleanup();
  render(<App />);
  await screen.findByLabelText('Attach images');
  expect(screen.getByText(/Reconnect off/)).toBeTruthy();
  openComposerMenu('options');
  expect(screen.getByRole('button', { name: 'Reconnect text replies' }).getAttribute('aria-pressed')).toBe('false');
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Another question' } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(requests.filter(r => r.path === '/chat/stream')).toHaveLength(5));
  expect((requests.filter(r => r.path === '/chat/stream')[4].init.headers as Record<string, string>)['X-Nerva-Reconnect']).toBeUndefined();
}, 20_000);

it('keeps a cut-off reply on the hub by default, and remembers in this browser when that is turned off', async () => {
  const requests: Array<{ path: string; init: RequestInit }> = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    requests.push({ path, init });
    if (path === '/chat/stream') return new Response('data: {"type":"end","text":"Answered"}\n\n');
    return Response.json({});
  }));
  render(<App />);
  await screen.findByLabelText('Attach images');
  openComposerMenu('options');
  const choice = screen.getByRole('button', { name: 'Save interrupted text to this hub' });
  expect(choice.getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByText(/short record of tool attempts.*Only the owner/)).toBeTruthy();
  const chats = () => requests.filter(r => r.path === '/chat/stream').map(r => new Headers(r.init.headers));
  const ask = async (text: string) => {
    const before = chats().length;
    fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: text } });
    fireEvent.click(composerSend());
    await waitFor(() => expect(chats()).toHaveLength(before + 1));
    return chats()[before];
  };
  expect((await ask('Question')).get('X-Nerva-Save-Partial')).toBe('auto');
  fireEvent.click(screen.getByRole('button', { name: 'Reconnect text replies' }));
  const plain = await ask('Second question');
  expect([plain.get('X-Nerva-Save-Partial'), plain.has('X-Nerva-Reconnect')]).toEqual(['auto', false]);
  fireEvent.click(choice);
  expect(choice.getAttribute('aria-pressed')).toBe('false');
  expect((await ask('Third question')).get('X-Nerva-Save-Partial')).toBe('0');
  cleanup();
  render(<App />);
  await screen.findByLabelText('Attach images');
  openComposerMenu('options');
  expect(screen.getByRole('button', { name: 'Save interrupted text to this hub' }).getAttribute('aria-pressed')).toBe('false');
}, 20_000);

it('leaves another sign-in out of it unless that is chosen here', () => {
  expect(savedCutOff()).toBe(true);
  localStorage.setItem('hud.user_token', 'guest');
  expect(savedCutOff()).toBe(false);
  saveCutOff(true);
  expect(savedCutOff()).toBe(true);
});

it('says of a question whose reply was cut off that it was, with no text kept or while it is written', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'saved-session');
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path === '/sessions/saved-session/view'
    ? Response.json({ session: 'saved-session', session_instance: 'instance-1', turns: [
      { role: 'user', content: 'Lost question', interrupted_reply: { text: '', truncated: false } },
      { role: 'user', content: 'Live question', interrupted_reply: { text: 'So far', truncated: false, live: true } },
    ] }) : Response.json({})));
  render(<App />);
  const lost = await screen.findByText('This reply was cut off. None of its text is saved.');
  expect(lost.closest('[data-turn="owner"]')?.querySelector('[data-turn-body]')?.textContent).toBe('Lost question');
  expect(lost.closest('aside')?.querySelector('pre')).toBeNull();
  const live = screen.getByText('This reply was still being written').closest('aside')!;
  expect(live.textContent).toContain('So far');
  expect(live.textContent).not.toContain('not confirmed complete');
}, 20_000);

it('reopens an interrupted fragment beside its question as display-only plain text', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'saved-session');
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/sessions/saved-session/view') return Response.json({ session: 'saved-session', session_instance: 'instance-1', turns: [
      { role: 'user', content: 'Original question', interrupted_reply: { text: '**Partial** <script>alert(1)</script>', truncated: true },
        tool_outcomes: [
          { tool: '**write_file** <script>alert(1)</script>', outcome: 'unknown', task_id: 7 },
          { tool: 'read_notes', outcome: 'read_only' },
          { tool: 'write_notes', outcome: 'applied' },
          { tool: 'delete_notes', outcome: 'refused' },
          { tool: 'send_message', outcome: 'pending', task_id: 8 },
          { tool: 'rejected_message', outcome: 'not_run', task_id: 9 },
          { tool: 'approved_message', outcome: 'started', task_id: 10 },
          { tool: 'unsafe_status', outcome: 'unrecognized' },
        ] },
      { role: 'assistant', agent_id: 'jarvis', content: 'Reply', tool_outcomes: [{ tool: 'assistant_tool', outcome: 'applied' }] },
      { role: 'user', content: 'Foreign question', foreign_origin: 'import', tool_outcomes: [{ tool: 'foreign_tool', outcome: 'applied' }] },
    ] });
    return Response.json({});
  }));
  render(<App />);
  const fragment = await screen.findByText('**Partial** <script>alert(1)</script>');
  expect(fragment.closest('[data-saved-fragment]')).toBeTruthy();
  expect(fragment.closest('[data-turn="owner"]')?.querySelector('[data-turn-body]')?.textContent).toBe('Original question');
  expect(screen.getByText('Saved interrupted text')).toBeTruthy();
  expect(screen.getByText(/The saved text ends early: at 64 KiB/)).toBeTruthy();
  expect(fragment.querySelector('strong, script')).toBeNull();
  expect(fragment.closest('[data-turn="reply"]')).toBeNull();
  expect(fragment.closest('[data-saved-fragment]')?.querySelector('button')).toBeNull();
  const outcomes = document.querySelector('[data-tool-outcomes]')!;
  expect(outcomes.closest('[data-turn="owner"]')?.querySelector('[data-turn-body]')?.textContent).toBe('Original question');
  expect(outcomes.textContent).toMatch(/could have changed/);
  expect(outcomes.textContent).toMatch(/Verify before repeating/);
  expect(outcomes.textContent).toMatch(/Reopen this chat for updates/);
  expect(outcomes.textContent).toMatch(/No automatic replay/);
  expect(outcomes.textContent).toMatch(/read.only operation.*completion unconfirmed/i);
  expect(outcomes.textContent).toMatch(/awaiting approval/i);
  expect(outcomes.textContent).toMatch(/verified the file change/i);
  expect(outcomes.textContent).toMatch(/refused this file change/i);
  expect(outcomes.textContent).toMatch(/rejected_message \(task 9\) — Not run\. The request was rejected or expired before it started/);
  expect(outcomes.textContent).toMatch(/approved_message \(task 10\) — Started after approval\. Effect not verified/);
  expect(outcomes.textContent).not.toMatch(/assistant_tool|foreign_tool/);
  expect(outcomes.querySelector('li strong, li script')).toBeNull();
  expect(outcomes.querySelector('li')?.textContent).toMatch(/\*\*write_file\*\* <script>alert\(1\)<\/script>.*Outcome unknown/);
  const rows = outcomes.querySelectorAll('li');
  expect(rows[rows.length - 1]?.textContent).toMatch(/unsafe_status.*Outcome unknown/);
  expect(document.querySelectorAll('[data-tool-outcomes]')).toHaveLength(1);
  expect(outcomes.closest('[data-turn="reply"]')).toBeNull();
});

it('marks a reply incomplete when the accepted relay cannot recover it', async () => {
  let releaseResume!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/chat/stream') return new Response(
      'id: 1\ndata: {"type":"start"}\n\nid: 2\ndata: {"type":"token","text":"Partial"}\n\n',
      { headers: { 'X-Nerva-Reconnect': '1' } });
    if (path === '/chat/stream/resume') return new Promise<Response>(resolve => { releaseResume = resolve; });
    return new Response('{}', { headers: { 'Content-Type': 'application/json' } });
  }));
  render(<App />);
  await screen.findByLabelText('Attach images');
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await screen.findByText(/Reconnecting to the same reply/);
  await act(async () => releaseResume(new Response('{}', { status: 404 })));
  await screen.findByText(/no longer available to resume/i);
  expect(screen.getByText('Partial')).toBeTruthy();
  expect(document.querySelector('.n-composer__reconnect-status')).toBeNull();
});

it('explains the choice and says when it is off in Romanian', () => {
  const change = vi.fn();
  const view = render(<InputBar t={V2.I18N.ro} lang="ro" selectedTurn reconnectChat={false}
    onReconnectChatChange={change} onSubmit={vi.fn()} />);
  const menu = openComposerMenu('options');
  const choice = screen.getByRole('button', { name: 'Reconectează răspunsurile text' });
  expect(choice.getAttribute('aria-pressed')).toBe('false');
  expect(menu.textContent).toMatch(/implicit cel mult 30 de minute/);
  expect(screen.getByText(/Reconectare oprită/)).toBeTruthy();
  fireEvent.click(choice);
  expect(change).toHaveBeenCalledWith(true);
  view.rerender(<InputBar t={V2.I18N.ro} lang="ro" selectedTurn reconnectChat
    onReconnectChatChange={change} onSubmit={vi.fn()} />);
  expect(screen.queryByText(/Reconectare oprită/)).toBeNull();
  expect(TALK_STRINGS.ro.savePartialHelp).toMatch(/evidență a acțiunilor încercate.*Doar proprietarul/);
  expect(TALK_STRINGS.ro.toolOutcomesHelp).toMatch(/Nerva nu repetă automat acțiunile/);
});
