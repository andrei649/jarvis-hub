// @ts-nocheck
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SessionsPanel } from '../panels/sessions';

const hash = 'a'.repeat(64);
const raw = '{"schema_version":1,"session_id":"source-chat"}';
const preview = { preview_sha256: hash, source_session_id: 'source-chat', turn_count: 2,
  title: 'Imported topic', archived: true, pinned: false, legacy: false, existing: false };
const result = { session_id: 'restored-chat', turn_count: 2, title: 'Imported topic', archived: true,
  pinned: false, existing: false };
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body,
  text: async () => JSON.stringify(body) });
let calls;
let onImport;
beforeEach(() => {
  cleanup(); calls = []; onImport = undefined; localStorage.setItem('hud.admin_token', 'owner-token');
  global.fetch = vi.fn(async (url, init = {}) => {
    const parsed = new URL(String(url), 'http://hud.test');
    const call = { path: parsed.pathname, query: parsed.searchParams, method: init.method || 'GET',
      body: init.body, headers: init.headers }; calls.push(call);
    if (call.path === '/sessions/page') return reply(200, { sessions: [{ id: 'source-chat', title: 'Source' }], next_cursor: null });
    if (call.path === '/sessions/import') return onImport ? onImport(call) : reply(200, call.body.includes('confirm_sha256') ? result : preview);
    if (call.path.endsWith('/transcript')) return reply(200, { schema_version: 1, session_id: 'source-chat', scope: 'retained_current_history', redacted: true, turn_count: 0, turns: [] });
    return reply(404, { error: 'not_found' });
  });
});
afterEach(() => { cleanup(); localStorage.clear(); delete globalThis.showSaveFilePicker; vi.restoreAllMocks(); });
const file = (bytes = new TextEncoder().encode(raw)) => ({ size: bytes.length,
  arrayBuffer: vi.fn(async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength)) });
const choose = async (item = file()) => {
  await act(async () => { fireEvent.change(screen.getByLabelText('Choose portable chat JSON'), { target: { files: [item] } }); });
  return item;
};

describe('Sessions portable transfer', () => {
  it('previews once, confirms the exact same text and digest, and shows the imported archived placement without resuming', async () => {
    const selected = vi.fn(); window.addEventListener('nerva:session-selected', selected);
    render(<SessionsPanel />); await screen.findByText('Source'); const chosen = await choose();
    expect(screen.getByText(/Choosing a file sends it to this hub for preview/)).toBeTruthy();
    await screen.findByText(/Imported topic/);
    expect(screen.getByText(/2 turns/)).toBeTruthy();
    expect(screen.getByText(/owner-only imported text/)).toBeTruthy();
    expect(screen.getByText(/no original tools, files, or project links/)).toBeTruthy();
    expect(screen.getByText(/Archive is a list filter/)).toBeTruthy();
    expect(screen.getByText(/Nerva adds a number if it is taken/)).toBeTruthy();
    expect(chosen.arrayBuffer).toHaveBeenCalledTimes(1);
    expect(calls.filter(c => c.path === '/sessions/import')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm chat restore' }));
    await screen.findByText(/restored-chat/);
    expect(calls.filter(c => c.path === '/sessions/import')).toHaveLength(2);
    const [first, second] = calls.filter(c => c.path === '/sessions/import');
    expect(first.headers['X-Admin-Token']).toBe('owner-token');
    expect(JSON.parse(first.body)).toEqual({ transcript: raw });
    expect(JSON.parse(second.body)).toEqual({ transcript: raw, confirm_sha256: hash });
    expect(calls.some(c => c.path === '/sessions/resume')).toBe(false);
    expect(selected).not.toHaveBeenCalled();
    expect(screen.getByRole('tab', { name: 'archived' }).getAttribute('aria-selected')).toBe('true');
    window.removeEventListener('nerva:session-selected', selected);
  });
  it('cancels the preview without a write', async () => {
    render(<SessionsPanel />); await screen.findByText('Source'); await choose();
    await screen.findByRole('button', { name: 'Confirm chat restore' });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel chat restore' }));
    expect(screen.queryByRole('button', { name: 'Confirm chat restore' })).toBeNull();
    expect(calls.filter(c => c.path === '/sessions/import')).toHaveLength(1);
  });
  it('shows legacy defaults in preview and the actual existing title and placement after confirmation', async () => {
    onImport = c => reply(200, c.body.includes('confirm_sha256')
      ? { ...result, title: 'Renamed existing chat', archived: false, pinned: true, existing: true }
      : { ...preview, legacy: true });
    render(<SessionsPanel />); await screen.findByText('Source'); await choose();
    expect(await screen.findByText(/Older exports default to archived and unpinned/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm chat restore' }));
    expect(await screen.findByText(/Renamed existing chat/)).toBeTruthy();
    expect(screen.getByText(/shown in chats · pinned/)).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'chats' }).getAttribute('aria-selected')).toBe('true');
  });
  it('rejects oversized and malformed UTF-8 before any request', async () => {
    render(<SessionsPanel />); await screen.findByText('Source');
    const oversized = { size: 2 * 1024 * 1024 + 1, arrayBuffer: vi.fn() };
    await choose(oversized); expect(await screen.findByRole('alert')).toBeTruthy();
    expect(oversized.arrayBuffer).not.toHaveBeenCalled();
    await choose(file(new Uint8Array([0xff])));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/UTF-8/));
    expect(calls.filter(c => c.path === '/sessions/import')).toHaveLength(0);
  });
  it('ignores a stale preview and blocks duplicate confirmation', async () => {
    let releasePreview; let releaseConfirm;
    onImport = c => {
      if (c.body.includes('confirm_sha256')) return new Promise(resolve => { releaseConfirm = resolve; });
      if (!releasePreview) return new Promise(resolve => { releasePreview = resolve; });
      return reply(200, preview);
    };
    render(<SessionsPanel />); await screen.findByText('Source'); await choose();
    await waitFor(() => expect(releasePreview).toBeDefined()); await choose();
    await screen.findByRole('button', { name: 'Confirm chat restore' });
    await act(async () => releasePreview(reply(403, { error: 'private OLD ERROR' })));
    expect(screen.queryByText(/OLD ERROR/)).toBeNull();
    const confirm = screen.getByRole('button', { name: 'Confirm chat restore' });
    fireEvent.click(confirm); fireEvent.click(confirm);
    await waitFor(() => expect(releaseConfirm).toBeDefined());
    expect(calls.filter(c => c.path === '/sessions/import' && c.body.includes('confirm_sha256'))).toHaveLength(1);
    await act(async () => releaseConfirm(reply(200, { ...result, existing: true })));
    expect(await screen.findByText(/already existed/)).toBeTruthy();
  });
  it('keeps standard download and adds a separately labeled portable download', async () => {
    localStorage.clear(); const clicked = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { clicked.push(this.getAttribute('href')); });
    render(<SessionsPanel />); fireEvent.click(await screen.findByLabelText('preview retained conversation source-chat'));
    await screen.findByLabelText('download retained conversation JSON source-chat');
    expect(screen.getByText(/portable export holds readable private text/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('download portable chat JSON source-chat'));
    await waitFor(() => expect(clicked).toEqual(['/sessions/source-chat/transcript?download=true&transfer=true']));
    fireEvent.click(screen.getByLabelText('download retained conversation JSON source-chat'));
    await waitFor(() => expect(clicked).toHaveLength(2));
    expect(clicked[1]).toBe('/sessions/source-chat/transcript?download=true');
  });
  it('displays archive origin and attached or absent project placement in preview and confirmation', async () => {
    onImport = c => reply(200, c.body.includes('confirm_sha256')
      ? { ...result, archive_origin: 'auto_idle', project_id: null, requested_project_id: 'board-missing', project_status: 'absent' }
      : { ...preview, archive_origin: 'auto_idle', project_id: null, requested_project_id: 'board-missing', project_status: 'absent' });
    render(<SessionsPanel />); await screen.findByText('Source'); await choose();
    expect(await screen.findByText(/auto-idle/)).toBeTruthy();
    expect(screen.getByText(/project board-missing absent · will restore detached/)).toBeTruthy();
    expect(screen.getByText(/no original tools, files, or project links/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm chat restore' }));
    expect(await screen.findByText(/detached from missing project board-missing/)).toBeTruthy();
  });
});
