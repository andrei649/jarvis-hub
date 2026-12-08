import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { InputBar } from '../cockpit';
import { V2 } from '../data';
import { composerSend, openComposerMenu } from '../home/talk/test-support';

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

it('offers a tab-only, default-off reconnect choice for ordinary typed chat', async () => {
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
  expect(screen.queryByText(/Reconnect on/)).toBeNull();
  const options = openComposerMenu('options');
  const choice = screen.getByRole('button', { name: 'Reconnect text replies' });
  expect(choice.getAttribute('aria-pressed')).toBe('false');
  expect(options.textContent).toMatch(/server may continue work for 10 seconds/);
  fireEvent.click(choice);
  expect(choice.getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByText(/Reconnect on/)).toBeTruthy();
  fireEvent.keyDown(choice, { key: 'Escape' });
  expect(options.querySelector('[role="group"]')?.hasAttribute('hidden')).toBe(true);
  expect(document.activeElement).toBe(options.firstElementChild);
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await screen.findByText('Answered');
  await waitFor(() => expect(requests.some(r => r.path === '/chat/stream/discard')).toBe(true));
  const chat = requests.find(r => r.path === '/chat/stream')!;
  expect((chat.init.headers as Record<string, string>)['X-Nerva-Reconnect']).toMatch(/^[a-f0-9]{64}$/);
  expect(sessionStorage.getItem('X-Nerva-Reconnect')).toBeNull();
  for (const command of ['/reset', '/undo']) {
    fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:command}});
    fireEvent.click(composerSend());
    await waitFor(() => {
      const request = requests.filter(r => r.path === '/chat/stream').pop()!;
      expect(JSON.parse(String(request.init.body)).message).toBe(command);
      expect(new Headers(request.init.headers).has('X-Nerva-Reconnect')).toBe(false);
    });
  }
  cleanup();
  render(<App />);
  await screen.findByLabelText('Attach images');
  expect(screen.queryByText(/Reconnect on/)).toBeNull();
  openComposerMenu('options');
  expect(screen.getByRole('button', { name: 'Reconnect text replies' }).getAttribute('aria-pressed')).toBe('false');
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Another question' } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(requests.filter(r => r.path === '/chat/stream')).toHaveLength(4));
  expect((requests.filter(r => r.path === '/chat/stream')[3].init.headers as Record<string, string>)['X-Nerva-Reconnect']).toBeUndefined();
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
  openComposerMenu('options');
  fireEvent.click(screen.getByRole('button', { name: 'Reconnect text replies' }));
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(document.querySelector('.n-composer__reconnect-status')?.textContent).toBe('Reconnecting…'));
  await act(async () => releaseResume(new Response('{}', { status: 404 })));
  await screen.findByText(/Connection ended before completion/);
  expect(screen.getByText('Partial')).toBeTruthy();
  expect(document.querySelector('.n-composer__reconnect-status')).toBeNull();
});

it('explains the opt-in and its active state in Romanian', () => {
  const change = vi.fn();
  const view = render(<InputBar t={V2.I18N.ro} lang="ro" selectedTurn reconnectChat={false}
    onReconnectChatChange={change} onSubmit={vi.fn()} />);
  const menu = openComposerMenu('options');
  const choice = screen.getByRole('button', { name: 'Reconectează răspunsurile text' });
  expect(choice.getAttribute('aria-pressed')).toBe('false');
  expect(menu.textContent).toMatch(/10 secunde după ce detectează deconectarea/);
  fireEvent.click(choice);
  expect(change).toHaveBeenCalledWith(true);
  view.rerender(<InputBar t={V2.I18N.ro} lang="ro" selectedTurn reconnectChat
    onReconnectChatChange={change} onSubmit={vi.fn()} />);
  expect(screen.getByText(/Reconectare activă/)).toBeTruthy();
});
