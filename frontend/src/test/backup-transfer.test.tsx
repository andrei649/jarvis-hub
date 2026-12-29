// @ts-nocheck
/* H162 — the Backup panel restores (through a card), downloads, uploads and lists checkpoints.
   fetch is mocked per URL. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { BackupPanel } from '../gap';
import { restoreQueuedNote } from '../panels/backup-transfer';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });
afterEach(() => { vi.restoreAllMocks(); document.querySelectorAll('iframe').forEach((f) => f.remove()); });

const NAME = 'jarvis-backup-20261111T000000_000000Z_abcdef.tar.gz';

function route(handlers) {
  const fn = vi.fn(async (url, init) => {
    const u = String(url);
    for (const [key, h] of handlers) {
      if (u.includes(key) && (!h.method || h.method === (init?.method || 'GET'))) {
        const out = typeof h.reply === 'function' ? h.reply(u, init) : h.reply;
        return { ok: (out.status || 200) < 400, status: out.status || 200, json: async () => out.body,
                 blob: async () => new Blob(['archive-bytes']) };
      }
    }
    return { ok: true, status: 200, json: async () => ({ backups: [{ name: NAME, bytes: 2048 }] }) };
  });
  global.fetch = fn;
  return fn;
}

const calls = (fn, part, method) => fn.mock.calls.filter((c) => String(c[0]).includes(part)
  && (c[1]?.method || 'GET') === method);

describe('BackupPanel — H162 restore, download, upload, checkpoints', () => {
  it('asks for a restore only after the typed RESTORE confirmation and says a card waits', async () => {
    const fn = route([['/api/admin/backup/restore', { method: 'POST', reply: { status: 202, body: { pending: 41, restart: 'self' } } }]]);
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`restore ${NAME}`));
    const ask = await screen.findByText('ask to restore');
    fireEvent.click(ask);
    expect(calls(fn, '/api/admin/backup/restore', 'POST')).toHaveLength(0);
    fireEvent.change(screen.getByPlaceholderText('RESTORE'), { target: { value: 'RESTORE' } });
    fireEvent.click(screen.getByText('ask to restore'));
    await waitFor(() => expect(calls(fn, '/api/admin/backup/restore', 'POST')).toHaveLength(1));
    expect(JSON.parse(calls(fn, '/api/admin/backup/restore', 'POST')[0][1].body)).toEqual({ name: NAME, replace_credentials: false });
    await waitFor(() => expect(screen.getByText(/card #41 in the decision inbox/)).toBeTruthy());
  });

  it('shows why a restore was refused (the drill failed)', async () => {
    route([['/api/admin/backup/restore', { method: 'POST', reply: { status: 422, body: { error: 'the backup failed its restore drill', verify: { ok: false, problem: 'manifest missing' } } } }]]);
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`restore ${NAME}`));
    fireEvent.change(await screen.findByPlaceholderText('RESTORE'), { target: { value: 'RESTORE' } });
    fireEvent.click(screen.getByText('ask to restore'));
    await waitFor(() => expect(screen.getByText(/restore not asked · .*manifest missing/)).toBeTruthy());
  });

  it('shows a staged restore and withdraws it with DELETE after a confirm', async () => {
    const fn = route([
      ['/api/admin/backup/restore', { method: 'DELETE', reply: { body: { ok: true, cancelled: NAME } } }],
      ['/api/admin/backup/checkpoints', { reply: { body: { ok: true, items: [] } } }],
      ['/api/admin/backup', { reply: { body: { backups: [], pending_restore: { name: NAME, state: 'waiting' } } } }],
    ]);
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText(/applied at the next hub start/)).toBeTruthy());
    fireEvent.click(screen.getByText('withdraw'));
    fireEvent.click(await screen.findByText('confirm withdraw'));
    await waitFor(() => expect(calls(fn, '/api/admin/backup/restore', 'DELETE')).toHaveLength(1));
    await waitFor(() => expect(screen.getByText(/withdrew the staged restore/)).toBeTruthy());
  });

  it('downloads with the browser itself (no Blob) when no header token is needed', async () => {
    const clicked: string[] = [];
    const orig = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () { clicked.push(this.getAttribute('href') || ''); };
    URL.createObjectURL = vi.fn(() => 'blob:x');
    try {
      const fn = route([]);
      render(<BackupPanel />);
      fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
      await waitFor(() => expect(screen.getByText(`download of ${NAME} started in your browser · keep this tab open and check Downloads for completion`)).toBeTruthy());
      expect(clicked.some((h) => h.includes('/api/admin/backup/download') && h.includes(encodeURIComponent(NAME)))).toBe(true);
      expect(calls(fn, '/api/admin/backup/download', 'GET')).toHaveLength(0);   // never fetched into memory
      expect(URL.createObjectURL).not.toHaveBeenCalled();
    } finally { HTMLAnchorElement.prototype.click = orig; }
  });

  /* jsdom has no form navigation: `submit` stands in for the browser and sees what it would send. */
  function browserForm(answer?: (frame: HTMLIFrameElement) => void) {
    const sent: any[] = [];
    vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(function (this: HTMLFormElement) {
      const frame = document.querySelector(`iframe[name="${this.target}"]`) as HTMLIFrameElement;
      sent.push({ action: this.getAttribute('action'), method: this.method, target: this.target,
        fields: [...new FormData(this).entries()], framed: !!frame && frame.hidden });
      answer?.(frame);
    });
    return sent;
  }

  it('with a header token and neither a picker nor a worker, the browser saves it with a one-use ticket', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    const fn = route([['/api/admin/backup/download-ticket', { method: 'POST', reply: { body: { ticket: 'one-use', expires_in: 60 } } }]]);
    const sent = browserForm();
    render(<BackupPanel />);
    const button = await screen.findByLabelText(`download ${NAME}`);
    vi.useFakeTimers({ shouldAdvanceTime: true, advanceTimeDelta: 200 });
    try {
      fireEvent.click(button);
      await waitFor(() => expect(sent).toHaveLength(1));
      await vi.advanceTimersByTimeAsync(3000);
      await waitFor(() => expect(screen.getByText(new RegExp(`download of ${NAME} requested`))).toBeTruthy());
    } finally { vi.useRealTimers(); }
    const asked = calls(fn, '/api/admin/backup/download-ticket', 'POST');
    expect(asked).toHaveLength(1);
    expect(asked[0][1].headers['X-Admin-Token']).toBe('adm');
    expect(JSON.parse(asked[0][1].body)).toEqual({ name: NAME });
    expect(sent[0]).toMatchObject({ action: '/api/backup/download', method: 'post', framed: true, fields: [['ticket', 'one-use']] });
    expect(document.querySelector('form[action="/api/backup/download"]')).toBeNull();
    expect(calls(fn, '/api/admin/backup/download?', 'GET')).toHaveLength(0);   // never fetched into the page
  });

  it('says why when the hub refuses the ticket form', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    route([['/api/admin/backup/download-ticket', { method: 'POST', reply: { body: { ticket: 'late' } } }]]);
    browserForm((frame) => {
      frame.dispatchEvent(new Event('load'));       // the empty frame's own load says nothing
      Object.defineProperty(frame, 'contentDocument', { value: { URL: 'http://localhost/api/backup/download',
        body: { textContent: '{"error":"this download link has expired or was already used"}' } } });
      frame.dispatchEvent(new Event('load'));
    });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
    expect(await screen.findByText(/not downloaded · this download link has expired or was already used/)).toBeTruthy();
    expect(document.querySelector('iframe')).toBeNull();
  });

  it('a refusal that comes after the wait still replaces the note', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    route([['/api/admin/backup/download-ticket', { method: 'POST', reply: { body: { ticket: 'late' } } }]]);
    let frame: any;
    const sent = browserForm((f) => { frame = f; });
    render(<BackupPanel />);
    const button = await screen.findByLabelText(`download ${NAME}`);
    vi.useFakeTimers({ shouldAdvanceTime: true, advanceTimeDelta: 200 });
    try {
      fireEvent.click(button);
      await waitFor(() => expect(sent).toHaveLength(1));
      await vi.advanceTimersByTimeAsync(3000);
      await waitFor(() => expect(screen.getByText(new RegExp(`download of ${NAME} requested`))).toBeTruthy());
      await vi.advanceTimersByTimeAsync(60000);            // a busy hub answers a minute later
      expect(document.contains(frame)).toBe(true);         // taking the frame away would end the request
      Object.defineProperty(frame, 'contentDocument', { value: { URL: 'http://localhost/api/backup/download',
        body: { textContent: '{"detail":"too many requests"}' } } });
      frame.dispatchEvent(new Event('load'));
      await waitFor(() => expect(screen.getByText(/not downloaded · too many requests/)).toBeTruthy());
    } finally { vi.useRealTimers(); }
    expect(document.querySelector('iframe')).toBeNull();
  });

  it('a worker that cannot take the stream hands over to one ticket', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    const postMessage = vi.fn(() => { throw new DOMException('streams cannot be transferred', 'DataCloneError'); });
    const had = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true,
      value: { controller: { scriptURL: new URL('/sw-v2.js', location.origin).href, postMessage } } });
    try {
      const fn = route([['/api/admin/backup/download-ticket', { method: 'POST', reply: { body: { ticket: 'one-use' } } }]]);
      const answer = fn.getMockImplementation();
      fn.mockImplementation((url: any, init: any) => String(url).includes('/backup/download?')
        ? Promise.resolve(new Response('x', { headers: { 'Content-Type': 'application/octet-stream',
          'Content-Disposition': `attachment; filename="${NAME}"` } })) : answer(url, init));
      const sent = browserForm();
      render(<BackupPanel />);
      fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
      await waitFor(() => expect(sent).toHaveLength(1));
      expect(postMessage).toHaveBeenCalledOnce();
      expect(calls(fn, '/api/admin/backup/download-ticket', 'POST')).toHaveLength(1);
      expect(sent[0]).toMatchObject({ action: '/api/backup/download', fields: [['ticket', 'one-use']] });
    } finally {
      if (had) Object.defineProperty(navigator, 'serviceWorker', had); else delete (navigator as any).serviceWorker;
    }
  });

  it('says why when no ticket is given', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    route([['/api/admin/backup/download-ticket', { method: 'POST', reply: { status: 404, body: { error: 'backup not found' } } }]]);
    const sent = browserForm();
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
    expect(await screen.findByText(/not downloaded · backup not found/)).toBeTruthy();
    expect(sent).toHaveLength(0);
  });

  it('a stored guest token does not stand in the way of the owner session', async () => {
    localStorage.setItem('hud.user_token', 'guest');
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    route([]);
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
    expect(await screen.findByText(new RegExp(`download of ${NAME} started in your browser`))).toBeTruthy();
    expect(clicked).toHaveBeenCalledOnce();
  });

  it('with a header token, streams the body into the file the owner picked', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    const piped: any[] = [];
    (globalThis as any).showSaveFilePicker = vi.fn(async () => ({ createWritable: async () => 'W' }));
    try {
      const fn = vi.fn(async (url) => {
        if (String(url).includes('/api/admin/backup/download')) {
          return { ok: true, status: 200, headers:new Headers({'Content-Type':'application/octet-stream'}), body: { pipeTo: async (w) => { piped.push(w); } } };
        }
        return { ok: true, status: 200, json: async () => ({ backups: [{ name: NAME, bytes: 2048 }] }) };
      });
      global.fetch = fn;
      render(<BackupPanel />);
      fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
      await waitFor(() => expect(screen.getByText(`downloaded ${NAME}`)).toBeTruthy());
      expect(piped).toEqual(['W']);
      const call = fn.mock.calls.find((c) => String(c[0]).includes('/api/admin/backup/download'));
      expect(call[1].headers['X-Admin-Token']).toBe('adm');
    } finally { delete (globalThis as any).showSaveFilePicker; }
  });

  it.each([[206, 'application/octet-stream'], [200, 'text/html']])('refuses an incomplete or unexpected backup response (%s)', async (status, type) => {
    localStorage.setItem('hud.admin_token', 'adm');
    const createWritable = vi.fn(), cancel = vi.fn();
    (globalThis as any).showSaveFilePicker = vi.fn(async () => ({createWritable}));
    try {
      global.fetch = vi.fn(async url => String(url).includes('/backup/download')
        ? {ok:true, status, headers:new Headers({'Content-Type':type}), body:{cancel}}
        : {ok:true, status:200, json:async () => ({backups:[{name:NAME, bytes:2048}]})});
      render(<BackupPanel />);
      fireEvent.click(await screen.findByLabelText(`download ${NAME}`));
      expect(await screen.findByText(/Expected a complete backup archive/)).toBeTruthy();
      expect(cancel).toHaveBeenCalledOnce();
      expect(createWritable).not.toHaveBeenCalled();
    } finally { delete (globalThis as any).showSaveFilePicker; }
  });

  it('asks to replace credentials only when the owner ticks it', async () => {
    const fn = route([['/api/admin/backup/restore', { method: 'POST', reply: { status: 202, body: { pending: 5, restart: 'self' } } }]]);
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`also replace credentials and hooks from ${NAME}`));
    fireEvent.click(screen.getByLabelText(`restore ${NAME}`));
    expect(screen.getByText(/including the credentials/)).toBeTruthy();
    fireEvent.change(await screen.findByPlaceholderText('RESTORE'), { target: { value: 'RESTORE' } });
    fireEvent.click(screen.getByText('ask to restore'));
    await waitFor(() => expect(calls(fn, '/api/admin/backup/restore', 'POST')).toHaveLength(1));
    expect(JSON.parse(calls(fn, '/api/admin/backup/restore', 'POST')[0][1].body)).toEqual({ name: NAME, replace_credentials: true });
  });

  it('asks to remove what was made since the backup only when the owner ticks it, and never of a quick snapshot', async () => {
    const quick = 'jarvis-backup-quick-20261111T000000_000000Z_abcdef.tar.gz';
    const fn = route([
      ['/api/admin/backup/restore', { method: 'POST', reply: { status: 202, body: { pending: 6, restart: 'self' } } }],
      ['/api/admin/backup', { method: 'GET', reply: { body: { backups: [{ name: NAME, bytes: 2048 }, { name: quick, bytes: 9, quick: true }] } } }],
    ]);
    render(<BackupPanel />);
    fireEvent.click(await screen.findByLabelText(`also remove files made since ${NAME}`));
    expect(screen.queryByLabelText(`also remove files made since ${quick}`)).toBeNull();
    fireEvent.click(screen.getByLabelText(`restore ${NAME}`));
    expect(screen.getByText(/and remove every file made since it/)).toBeTruthy();
    fireEvent.change(await screen.findByPlaceholderText('RESTORE'), { target: { value: 'RESTORE' } });
    fireEvent.click(screen.getByText('ask to restore'));
    await waitFor(() => expect(calls(fn, '/api/admin/backup/restore', 'POST')).toHaveLength(1));
    expect(JSON.parse(calls(fn, '/api/admin/backup/restore', 'POST')[0][1].body)).toEqual({ name: NAME, replace_credentials: false, exact: true });
  });

  it('uploads a file as a raw PUT and reports the drilled, listed name', async () => {
    const fn = route([['/api/admin/backup/upload', { method: 'PUT', reply: { status: 201, body: { ok: true, name: 'jarvis-backup-upload-x.tar.gz' } } }]]);
    render(<BackupPanel />);
    const input = await screen.findByLabelText('upload a backup archive');
    const file = new File(['bytes'], 'offsite.tar.gz', { type: 'application/gzip' });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(calls(fn, '/api/admin/backup/upload', 'PUT')).toHaveLength(1));
    expect(calls(fn, '/api/admin/backup/upload', 'PUT')[0][1].headers['Content-Type']).toBe('application/octet-stream');
    await waitFor(() => expect(screen.getByText(/listed as jarvis-backup-upload-x.tar.gz/)).toBeTruthy());
  });

  it('says why an upload was refused', async () => {
    route([['/api/admin/backup/upload', { method: 'PUT', reply: { status: 422, body: { error: 'failed_drill', verify: { ok: false, problem: 'no manifest' } } } }]]);
    render(<BackupPanel />);
    const input = await screen.findByLabelText('upload a backup archive');
    fireEvent.change(input, { target: { files: [new File(['x'], 'bad.tar.gz')] } });
    await waitFor(() => expect(screen.getByText(/bad.tar.gz not added · failed_drill · no manifest/)).toBeTruthy());
  });

  it('lists checkpoints read-only', async () => {
    route([
      ['/api/admin/backup/checkpoints', { reply: { body: { ok: true, items: [
        { id: 'file:abc123', type: 'file', path: 'src/a.py' },
        { id: 'group:7f', type: 'group', root: '/p/.worktrees/one', branch: 'nerva/one' },
      ] } } }],
      ['/api/admin/backup', { reply: { body: { backups: [] } } }],
    ]);
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText('file:abc123')).toBeTruthy());
    expect(screen.getByText('src/a.py')).toBeTruthy();
    expect(screen.getByText('/p/.worktrees/one')).toBeTruthy();
    expect(screen.getByText('nerva/one')).toBeTruthy();
    expect(screen.getByText('CHECKPOINTS')).toBeTruthy();
  });

  it('words the queued note by restart mode', () => {
    expect(restoreQueuedNote({ pending: 3, existing: true, restart: 'manual' }, 'a')).toMatch(/already waiting.*restart the hub after your accept/);
  });
});
