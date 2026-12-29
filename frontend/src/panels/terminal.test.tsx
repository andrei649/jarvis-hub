/* H138, H185 — the page of the owner's terminals: a line and the yes to it, what the program shows, what is typed
   into it, the size, and that a terminal is found again after another page, a reload and a lost connection. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CONSOLE_PANELS } from '../console-routes';
import { stringProblems } from '../frame/strings';
import { TERMINAL_STRINGS, TerminalPanel, type Terminal } from './terminal';
import { askTerminal } from './terminal-requests';

const TICKET = 'a'.repeat(64);
const base = (id: string, more: Partial<Terminal> = {}): Terminal => ({ id, state: 'idle', cwd: `/srv/${id}`, cols: 80, rows: 24, line: null, real: true, echo: true, ...more });
const line = (more = {}) => ({ task_id: 7, process_id: null, cwd: '/srv/shop', minutes: 60, risk: null, ends_at: null, command: 'npm test', hidden: false, typed_input: false, ...more });

class Socket {
  static all: Socket[] = [];
  readyState = 0; onopen: any; onmessage: any; onclose: any; sent: any[] = [];
  constructor(public url: string, public protocols: string[]) {
    Socket.all.push(this);
    setTimeout(() => { if (!this.readyState) { this.readyState = 1; this.onopen?.(); } }, 0);
  }
  send(text: string) { this.sent.push(JSON.parse(text)); }
  close(code = 1000) { if (this.readyState < 3) { this.readyState = 3; this.onclose?.({ code }); } }
  frame(frame: object) { act(() => this.onmessage({ data: JSON.stringify(frame) })); }
  get since() { return new URL(this.url).searchParams.get('since'); }
}
let hub: { sessions: Terminal[]; available: boolean; why: string; folders: string[]; most_at_once: number };
let sent: [string, string, any][];
let refuse: ((method: string, path: string) => { status: number; body: unknown } | null) | null;
let watchers: (() => void)[];
let width: number;
const last = () => Socket.all[Socket.all.length - 1];
const output = () => screen.getByRole('log').textContent;

async function shown(id: string, more: Partial<Terminal> = {}) {
  await waitFor(() => { expect(last()?.url).toContain(`/${id}/ws`); expect(last().onmessage).toBeTruthy(); });
  const socket = last();
  socket.readyState = 1;
  socket.frame({ type: 'state', ...base(id, more) });
  return socket;
}

beforeEach(() => {
  localStorage.clear();
  Socket.all = [];
  hub = { sessions: [base('shop')], available: true, why: '', folders: ['/srv'], most_at_once: 16 };
  sent = [];
  refuse = null;
  watchers = [];
  width = 816;
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('ResizeObserver', class { constructor(private tell: () => void) { watchers.push(tell); } observe() {} disconnect() {} });
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(() => width);
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(416);
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ width: 80, height: 16 } as DOMRect);
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(String(input), 'http://hub.test');
    const method = init?.method ?? 'GET';
    sent.push([method, url.pathname + url.search, init?.body ? JSON.parse(String(init.body)) : null]);
    const no = refuse?.(method, url.pathname);
    if (no) return new Response(JSON.stringify(no.body), { status: no.status });
    let body: unknown = { ok: true };
    if (url.pathname === '/api/terminal/ticket') body = { ticket: TICKET };
    else if (url.pathname === '/api/terminal/sessions' && method === 'GET') body = hub;
    else if (url.pathname === '/api/terminal/sessions') { hub.sessions = [...hub.sessions, base(`new${hub.sessions.length}`)]; body = hub.sessions[hub.sessions.length - 1]; }
    else if (url.pathname.endsWith('/lines')) body = base('shop', { state: 'waiting', line: line() });
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers(); document.documentElement.lang = 'en'; });

describe('The terminals', () => {
  it('has a page of its own and says everything in both languages', () => {
    expect(CONSOLE_PANELS.find((p) => p.id === 'terminal')?.component).toBe('TerminalPanel');
    expect(stringProblems(TERMINAL_STRINGS)).toEqual([]);
  });

  it('asks for a line, runs it only after the yes, and shows what comes as it comes', async () => {
    render(<TerminalPanel />);
    const socket = await shown('shop');
    expect(socket.protocols).toEqual(['nerva-terminal', `nerva-ticket.${TICKET}`]);
    fireEvent.change(screen.getByRole('textbox', { name: 'Command' }), { target: { value: 'npm test' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ask to run' }));
    const card = await screen.findByRole('group', { name: 'Run this program?' });
    expect(card.textContent).toContain('npm test');
    expect(card.textContent).toContain('Nothing can be typed into it.');
    expect(sent.find(([, path]) => path.endsWith('/lines'))![2]).toEqual({ line: 'npm test', typed_input: false, minutes: 60 });
    expect(document.activeElement).not.toBe(within(card).getByRole('button', { name: 'Run it' }));     // a held Enter approves nothing
    fireEvent.click(within(card).getByRole('button', { name: 'Run it' }));
    await waitFor(() => expect(sent.some(([m, path, body]) => m === 'POST' && path === '/autonomy/tasks/7/decision' && body.action === 'accept')).toBe(true));
    socket.frame({ type: 'state', ...base('shop', { state: 'running', line: line({ process_id: 'proc_1' }) }) });
    socket.frame({ type: 'output', text: '\x1b[32mpassed\x1b[0m 1\r\n', from: 0, next: 19, missed: 0 });
    expect(output()).toContain('passed 1');
    expect((within(screen.getByRole('log')).getByText('passed') as HTMLElement).style.color).toBe('var(--green)');
    socket.frame({ type: 'tail', text: '50%' });
    socket.frame({ type: 'tail', text: '50%\r90%' });
    expect(output()).toContain('90%');
    expect(output()).not.toContain('50%');
    expect(screen.queryByRole('textbox')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Ctrl+C' }));
    expect(socket.sent.pop()).toEqual({ type: 'interrupt' });
  });

  it('shows what a program writes as text, never as a part of the page', async () => {
    render(<TerminalPanel />);
    (await shown('shop')).frame({ type: 'output', text: '<img src=x onerror=alert(1)>\n', from: 0, next: 29, missed: 0 });
    expect(output()).toContain('<img src=x onerror=alert(1)>');
    expect(document.querySelector('[role=log] img')).toBeNull();
  });

  it('says why a line was refused and keeps it to be changed', async () => {
    render(<TerminalPanel />);
    await shown('shop');
    refuse = (_m, path) => (path.endsWith('/lines') ? { status: 409, body: { ok: false, reason: 'shell_syntax_unsupported', detail: 'Pipes are read by a shell.' } } : null);
    const field = screen.getByRole('textbox', { name: 'Command' }) as HTMLInputElement;
    fireEvent.change(field, { target: { value: 'a | b' } });
    fireEvent.submit(field.closest('form')!);
    expect((await screen.findByRole('alert')).textContent).toBe('Pipes are read by a shell.');
    expect(field.value).toBe('a | b');
  });

  it('types into a program that allows it: lines, the keys of a menu, the end of the input, and a password unseen', async () => {
    render(<TerminalPanel />);
    const socket = await shown('shop', { state: 'running', line: line({ process_id: 'proc_1', typed_input: true }) });
    const field = screen.getByLabelText('Type into the program') as HTMLInputElement;
    fireEvent.keyDown(field, { key: 'ArrowDown' });
    fireEvent.change(field, { target: { value: 'yes' } });
    fireEvent.keyDown(field, { key: 'ArrowUp' });                                   // it moves in the field now
    fireEvent.submit(field.closest('form')!);
    fireEvent.keyDown(field, { key: 'd', ctrlKey: true });
    fireEvent.keyDown(field, { key: 'c', ctrlKey: true });
    expect(socket.sent.filter((f) => f.type !== 'resize')).toEqual([
      { type: 'input', text: '\x1b[B' }, { type: 'input', text: 'yes\r' }, { type: 'input', text: '\x04' }, { type: 'interrupt' }]);
    socket.frame({ type: 'state', ...base('shop', { state: 'running', echo: false, line: line({ process_id: 'proc_1', typed_input: true }) }) });
    expect((screen.getByLabelText(/does not show what you type/) as HTMLInputElement).type).toBe('password');
    socket.frame({ type: 'refused', reason: 'raw_credential_refused', detail: 'This holds a key the hub keeps.' });
    expect(screen.getByRole('alert').textContent).toBe('This holds a key the hub keeps.');
  });

  it('tells the hub its size when it opens and when it changes', async () => {
    render(<TerminalPanel />);
    const socket = await shown('shop');
    await waitFor(() => expect(socket.sent).toContainEqual({ type: 'resize', cols: 100, rows: 25 }));
    width = 416;
    act(() => { for (const tell of watchers) tell(); });
    await waitFor(() => expect(socket.sent).toContainEqual({ type: 'resize', cols: 50, rows: 25 }));
  });

  it('is found again after another page, from where it had read to, and after a reload from the start', async () => {
    hub.sessions = [base('kept')];
    const first = render(<TerminalPanel />);
    (await shown('kept')).frame({ type: 'output', text: 'one\n', from: 0, next: 4, missed: 0 });
    first.unmount();                                                                // another page
    expect(last().readyState).toBe(3);
    const count = Socket.all.length;
    render(<TerminalPanel />);
    await waitFor(() => expect(Socket.all.length).toBe(count + 1));
    const again = await shown('kept');
    expect(again.since).toBe('4');
    again.frame({ type: 'output', text: 'two\n', from: 4, next: 8, missed: 0 });
    expect(output()!.replace(/\u00a0/g, '')).toBe('onetwo');
    cleanup();
    vi.resetModules();                                                              // a reload: nothing is remembered but the browser's own
    const fresh = await import('./terminal');
    render(<fresh.TerminalPanel />);
    await waitFor(() => expect(Socket.all.length).toBe(count + 2));
    expect((await shown('kept')).since).toBe('0');
  });

  it('comes back by itself after a lost connection, and says who has it when another window took it', async () => {
    render(<TerminalPanel />);
    const socket = await shown('shop');
    socket.frame({ type: 'output', text: 'one\n', from: 0, next: 4, missed: 0 });
    const before = Socket.all.length;
    act(() => socket.close(1006));
    expect(screen.getByText(/The connection is lost/)).toBeTruthy();
    await waitFor(() => expect(Socket.all.length).toBe(before + 1), { timeout: 3_000 });
    const second = await shown('shop');
    act(() => second.close(4409));
    expect(screen.getByText('Another window shows this terminal now.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Use it here' }));
    await waitFor(() => expect(Socket.all.length).toBe(before + 2));
    act(() => { last().readyState = 1; last().close(4404); });
    expect(await screen.findByText(/This terminal is closed/)).toBeTruthy();
  });

  it('says of a terminal that was open before the hub was started again that it is gone', async () => {
    localStorage.setItem('hud.terminals', JSON.stringify({ active: 'old', open: [{ id: 'old', name: 'shop' }] }));
    hub.sessions = [];
    render(<TerminalPanel />);
    fireEvent.click(await screen.findByRole('tab', { name: 'shop' }));
    expect(screen.getByText(/The hub was started again/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Remove shop' }));
    expect(screen.getByText(/No terminal is open/)).toBeTruthy();
  });

  it('has a tab for each terminal, and keys to open, change and close them', async () => {
    hub.sessions = [base('shop'), base('site')];
    render(<TerminalPanel />);
    await shown('shop');
    await waitFor(() => expect(screen.getAllByRole('tab').map((t) => t.getAttribute('aria-selected'))).toEqual(['true', 'false']));
    act(() => { expect(askTerminal('next')).toBe(true); });
    await shown('site');
    expect(Socket.all[0].readyState).toBe(3);                                       // the hidden one lets go; its program goes on in the hub
    expect(sent.some(([method]) => method === 'DELETE')).toBe(false);
    act(() => { askTerminal('new'); });
    await waitFor(() => expect(screen.getAllByRole('tab')).toHaveLength(3));
    expect(sent.find(([m, path]) => m === 'POST' && path === '/api/terminal/sessions')![2]).toEqual({ cwd: '/srv/site' });
    act(() => { askTerminal('close'); });
    await waitFor(() => expect(screen.getAllByRole('tab')).toHaveLength(2));
    cleanup();
    expect(askTerminal('close')).toBe(false);                                       // no page: the key stays the browser's
  });

  it('asks what becomes of a program before it closes its terminal', async () => {
    render(<TerminalPanel />);
    await shown('shop', { state: 'running', line: line({ process_id: 'proc_1' }) });
    fireEvent.click(screen.getByRole('button', { name: 'Close shop' }));
    const asked = await screen.findByRole('alertdialog');
    expect(asked.textContent).toContain('npm test still runs.');
    expect(sent.some(([method]) => method === 'DELETE')).toBe(false);
    fireEvent.click(within(asked).getByRole('button', { name: 'Leave it running and close' }));
    await waitFor(() => expect(sent).toContainEqual(['DELETE', '/api/terminal/sessions/shop?running=leave', null]));
    expect(await screen.findByText(/You find it in Background programs/)).toBeTruthy();
  });

  it('says what to switch on where no terminal can be opened', async () => {
    hub = { ...hub, sessions: [], available: false, why: 'Set JARVIS_TERMINAL_LOCAL_HOST to 1.' };
    render(<TerminalPanel />);
    expect(await screen.findByText(/Set JARVIS_TERMINAL_LOCAL_HOST to 1/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'New terminal' })).toBeNull();
  });
});
