// @ts-nocheck
/* Faults the writers of the manual met: what a backup leaves out, what of a file change can be taken
   back, and that each of the two stops names the other. `fetch` is mocked by address. */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { decisionCard } from '../api/loaders';
import { BackupPanel, KillSwitchPanel } from '../gap';
import { AdminMode } from '../modes3';
import { TierGlyph } from '../frame/kit/Mark';

const answers = (byPath) => {
  global.fetch = vi.fn(async (url, init) => ({
    ok: true, status: 200,
    json: async () => byPath[`${init?.method || 'GET'} ${String(url).split('?')[0]}`] ?? {},
  }));
};
beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

describe('the Backup page', () => {
  const name = 'jarvis-backup-nightly-1.tar.gz.enc';
  it('says what no backup holds, what the last restore left out, and which copies the nightly job made', async () => {
    answers({
      'GET /api/admin/backup': {
        backups: [{ name, bytes: 2048, encrypted: true, nightly: true }, { name: 'mine.tar.gz.enc', bytes: 2048, encrypted: true }],
        not_included: 'Not in any backup: skills you added (/data/skills). Copy these yourself.',
        last_restore: { name: 'old.tar.gz.enc' }, last_restore_note: 'not brought over: the stored keys and sign-ins (security/)',
      },
      'POST /api/admin/backup': { ok: true, bytes: 1024, key_note: 'Keep the key.', not_included: 'Not in this backup: skills you added.' },
      'POST /api/admin/backup/verify': { ok: true, file_count: 7, not_included: 'Not in this backup: the .env file.' },
    });
    render(<BackupPanel />);
    expect(await screen.findByText(/Not in any backup: skills you added \(\/data\/skills\)/)).toBeTruthy();
    expect(screen.getByText('Last restore of old.tar.gz.enc: not brought over: the stored keys and sign-ins (security/).')).toBeTruthy();
    expect(screen.getAllByText('nightly')).toHaveLength(1);
    fireEvent.click(screen.getByText('back up now'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('backup created · 1KB · Keep the key. · Not in this backup: skills you added.'));
    fireEvent.click(screen.getByRole('button', { name: `verify ${name}` }));
    expect(await screen.findByText(`${name} · restore-drill OK · 7 files · Not in this backup: the .env file.`)).toBeTruthy();
  });
});

describe('a request to change a file', () => {
  it('is not called irreversible when the hub keeps the file as it was', () => {
    const task = { id: 3, kind: 'toolrpc.file_write', title: 'Write notes.md', reversible: false };
    expect(decisionCard({ ...task, kept_copy: { restorable: true, label: 'restorable', text: 'x' } }).kindLabel).toBe('Needs approval · restorable');
    expect(decisionCard(task).kindLabel).toBe('Needs approval · irreversible');
    const { container } = render(<><TierGlyph tier={3} word said="Changes a file, old copy kept" /><TierGlyph tier={3} word /></>);
    const words = Array.from(container.querySelectorAll('.n-tier__word')).map((word) => word.textContent);
    expect(words).toEqual(['Changes a file, old copy kept', 'Irreversible']);
    // Its risk is drawn as before: three bars.
    expect(container.querySelector('[data-bars]')?.getAttribute('data-bars')).toBe('3');
  });
});

describe('the two stops', () => {
  it('the pause card says that all agents are stopped too, before and after it is lifted', async () => {
    const other = 'Lift it in the app: Trust, Emergency stop, disengage.';
    answers({
      'GET /api/ops/estop': { engaged: true, state: { reason: 'r', engaged_at: null }, other_stop: other },
      'POST /api/ops/estop/resume': { engaged: false, lifted: true, other_stop: other },
    });
    render(<AdminMode t={{ admin: 'ADMIN' }} />);
    expect(await screen.findByText(other)).toBeTruthy();
    fireEvent.click(screen.getByText('Resume autonomy'));
    await waitFor(() => expect(screen.getByText(/RELEASED/)).toBeTruthy());
    expect(screen.getByText(other)).toBeTruthy();
  });

  it('the kill switch says that the emergency stop is on, and only then', async () => {
    const armed = { global: false, any_halted: false, halted_count: 0 };
    answers({ 'GET /api/security/kill-switch': armed, 'GET /api/ops/estop': { engaged: true, state: null } });
    const page = render(<KillSwitchPanel />);
    expect((await screen.findByRole('note')).textContent).toContain('This switch does not lift it');
    page.unmount();
    answers({ 'GET /api/security/kill-switch': armed, 'GET /api/ops/estop': { engaged: false, state: null } });
    render(<KillSwitchPanel />);
    await screen.findByText(/ARMED/);
    expect(screen.queryByRole('note')).toBeNull();
  });
});
