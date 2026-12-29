// @ts-nocheck
/* HUD-v3 C9 — the Console Backup & Export panel reads the admin backup registry
   (/api/admin/backup) and drives back-up / restore-drill / export-me. fetch is
   mocked, like kernel-safety-panels.test.tsx. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { BackupPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('BackupPanel — data-sovereignty controls are live', () => {
  it('GETs /api/admin/backup and lists a snapshot with its size + encrypted tag', async () => {
    const fn = mockFetch({ backups: [
      { name: 'jarvis-2026-06-28.tar.gz.enc', bytes: 2_400_000, encrypted: true, modified_at: 1 },
    ] });
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText('jarvis-2026-06-28.tar.gz.enc')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/admin/backup'))).toBe(true);
    expect(screen.getByText('encrypted')).toBeTruthy();
    expect(screen.getByText('2.4MB')).toBeTruthy();
  });

  it('POSTs a backup when "back up now" is clicked', async () => {
    const fn = mockFetch({ backups: [], ok: true, bytes: 1024 });
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText('back up now')).toBeTruthy());
    fireEvent.click(screen.getByText('back up now'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/api/admin/backup') && c[1]?.method === 'POST')
    ).toBe(true));
  });

  it('says which key opens a new backup, so the owner can keep a copy of it', async () => {
    mockFetch({ backups: [], ok: true, bytes: 1024, key_note: 'Encrypted with the key file /keys/backup.cipher.key. Keep a copy of it.' });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByText('back up now'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('backup created · 1KB · Encrypted with the key file /keys/backup.cipher.key'));
  });

  it('names the key in the list too, for backups the nightly run made', async () => {
    mockFetch({ backups: [{ name: 'a.tar.gz.enc', bytes: 2048, encrypted: true }], key_note: 'Encrypted with JARVIS_BACKUP_KEY. Keep a copy of it.' });
    render(<BackupPanel />);
    expect(await screen.findByText('Encrypted with JARVIS_BACKUP_KEY. Keep a copy of it.')).toBeTruthy();
  });

  it('says why no backup was made when no key can be kept', async () => {
    global.fetch = vi.fn(async (url, init) => init?.method === 'POST'
      ? { ok: false, status: 500, json: async () => ({ error: 'backup_key_unwritable', detail: 'make JARVIS_KEY_DIR writable or set JARVIS_BACKUP_KEY; no backup was made' }) }
      : { ok: true, status: 200, json: async () => ({ backups: [] }) });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByText('back up now'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('backup not made · make JARVIS_KEY_DIR writable'));
  });

  it('offers no download of a plain archive and says how to get an encrypted one', async () => {
    mockFetch({ backups: [
      { name: 'plain.tar.gz', bytes: 2048, encrypted: false },
      { name: 'sealed.tar.gz.enc', bytes: 2048, encrypted: true },
    ] });
    render(<BackupPanel />);
    expect(await screen.findByRole('button', { name: 'download sealed.tar.gz.enc' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'download plain.tar.gz' })).toBeNull();
    expect(screen.getByText(/No download: this archive is not encrypted/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'verify plain.tar.gz' })).toBeTruthy();
  });

  it('verifies the chosen archive by name and reports its result accessibly', async () => {
    const name = 'jarvis-backup-quick-old.tar.gz.enc';
    const fn = vi.fn(async (url, init) => String(url).includes('/api/admin/backup/verify')
      ? { ok: true, status: 200, json: async () => ({ ok: true, file_count: 7 }) }
      : { ok: true, status: 200, json: async () => ({ backups: [{ name, bytes: 2048, quick: true, encrypted: true }] }) });
    global.fetch = fn;
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole('button', { name: `verify ${name}` }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain(`${name} · restore-drill OK · 7 files`));
    expect(JSON.parse(fn.mock.calls.find((c) => String(c[0]).includes('/api/admin/backup/verify'))[1].body)).toEqual({ name });
    expect(screen.queryByRole('button', { name: 'verify' })).toBeNull();
    expect(screen.getByText('quick')).toBeTruthy();
    expect(screen.getByText('encrypted')).toBeTruthy();
  });

  it('keeps older archives reachable and labels plain full backups', async () => {
    const backups = Array.from({ length: 10 }, (_, i) => ({ name: `backup-${i}.tar.gz`, bytes: 2048, quick: false, encrypted: false }));
    mockFetch({ backups });
    render(<BackupPanel />);
    expect(await screen.findByRole('button', { name: 'verify backup-9.tar.gz' })).toBeTruthy();
    expect(screen.getAllByText('full')).toHaveLength(10);
    expect(screen.getAllByText('unencrypted')).toHaveLength(10);
  });

  it('names the archive and problem when the restore drill fails', async () => {
    const name = 'bad.tar.gz.enc';
    global.fetch = vi.fn(async (url) => String(url).includes('/api/admin/backup/verify')
      ? { ok: true, status: 200, json: async () => ({ ok: false, problem: 'manifest missing' }) }
      : { ok: true, status: 200, json: async () => ({ backups: [{ name, bytes: 2048, encrypted: true }] }) });
    render(<BackupPanel />);
    fireEvent.click(await screen.findByRole('button', { name: `verify ${name}` }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain(`${name} · verify failed · manifest missing`));
  });

  it('explains that credentials and hooks stay live unless selected', async () => {
    const name = 'one.tar.gz.enc';
    mockFetch({ backups: [{ name, bytes: 2048, encrypted: true }] });
    render(<BackupPanel />);
    const checkbox = await screen.findByRole('checkbox', { name: `also replace credentials and hooks from ${name}` });
    expect(checkbox.checked).toBe(false);
    expect(screen.getByText(/Keep current credentials and hooks by default/)).toBeTruthy();
  });

  it('exports the user data (POST export) and reports the size', async () => {
    mockFetch({ backups: [], bytes: 512_000 });
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText('export my data')).toBeTruthy());
    fireEvent.click(screen.getByText('export my data'));
    await waitFor(() => expect(screen.getByText(/export written/)).toBeTruthy());
  });

  it('gates "forget me" behind a typed FORGET confirmation', async () => {
    const fn = mockFetch({ backups: [] });
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText('forget me…')).toBeTruthy());
    fireEvent.click(screen.getByText('forget me…'));
    const confirmBtn = await screen.findByText('confirm erase');
    // empty token → confirm is disabled → no forget POST
    fireEvent.click(confirmBtn);
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/admin/forget'))).toBe(false);
    // wrong token → still blocked
    fireEvent.change(screen.getByPlaceholderText('FORGET'), { target: { value: 'forget' } });
    fireEvent.click(confirmBtn);
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/admin/forget'))).toBe(false);
  });

  it('POSTs {confirm:"FORGET"} only once the exact token is typed', async () => {
    const fn = mockFetch({ backups: [], ok: true });
    render(<BackupPanel />);
    await waitFor(() => expect(screen.getByText('forget me…')).toBeTruthy());
    fireEvent.click(screen.getByText('forget me…'));
    fireEvent.change(await screen.findByPlaceholderText('FORGET'), { target: { value: 'FORGET' } });
    fireEvent.click(screen.getByText('confirm erase'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/api/admin/forget')
        && c[1]?.method === 'POST' && String(c[1]?.body).includes('"confirm":"FORGET"'))
    ).toBe(true));
  });
});
