/* H641 / H203 — export a profile, preview a file and import exactly what was previewed. */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { clearActionFailures } from '../api/client';
import { CONSOLE_PANELS } from '../console-routes';
import { ProfileBundlesPanel } from './profile-bundles';

const DIGEST = 'sha256:' + 'c'.repeat(64);
const plan = (more = {}) => ({
  digest: DIGEST, name: 'studio', target: 'new', free_name: null, can_import: true, conflicts: [],
  holds: { settings: ['general.timezone'], agents: ['scribe'], personas: ['scribe'], skills: ['minutes'], jobs: ['Weekly review'], projects: ['site'], boards: ['launch'], denials: [] },
  personas: [{ agent: 'scribe', text: 'You are Scribe.' }], jobs: [{ name: 'Weekly review', schedule: 'every day at 7:00', action: { type: 'remind' } }],
  settings: [{ setting: 'general.timezone', from: '', to: 'UTC' }], warnings: [], problems: [],
  not_applied: [], left_out: [{ item: 'llm.kanban', reason: 'needs your consent', value: true }], ...more,
});
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
let calls: { method: string; url: string; body: unknown; type: string | undefined }[] = [];

function hub(answer: (url: string) => Response) {
  calls = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ method: init?.method || 'GET', url: String(url), body: init?.body, type: (init?.headers as Record<string, string>)?.['Content-Type'] });
    return answer(String(url));
  }));
}
const choose = () => {
  const file = new File(['zip'], 'studio.nerva-profile.zip', { type: 'application/zip' });
  fireEvent.change(screen.getByLabelText('Profile file'), { target: { files: [file] } });
  return file;
};

beforeEach(() => { document.documentElement.lang = 'en'; });
afterEach(() => { vi.unstubAllGlobals(); clearActionFailures(); document.documentElement.lang = ''; });

describe('ProfileBundlesPanel', () => {
  it('is a page under Settings', () => {
    expect(CONSOLE_PANELS.find((p) => p.component === 'ProfileBundlesPanel')).toMatchObject({ id: 'profile-files', group: 'Admin' });
  });

  it('shows everything the file brings before it can be imported, then imports that file and no other', async () => {
    hub((url) => reply(url.includes('/preview') ? plan() : { ok: true, name: 'studio' }));
    render(<ProfileBundlesPanel />);
    const file = choose();
    fireEvent.click(screen.getByRole('button', { name: 'preview' }));
    expect(await screen.findByDisplayValue('You are Scribe.')).toBeTruthy();
    expect(screen.getByText('general.timezone: "" → "UTC"')).toBeTruthy();
    expect(screen.getByText('llm.kanban: needs your consent (was true)')).toBeTruthy();
    expect(calls).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'import as studio' }));
    expect(calls).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'make profile studio' }));
    await screen.findByText(/Made profile studio/);
    expect(calls[1]).toMatchObject({ method: 'POST', type: 'application/zip',
      url: `/api/admin/profile-bundle/import?name=studio&digest=${encodeURIComponent(DIGEST)}` });
    expect(calls[1].body).toBe(file);
  });

  it('lists the conflicts of a name in use and offers a free one, with no way to import over it', async () => {
    hub((url) => reply(url.includes('name=studio-2') ? plan({ name: 'studio-2' })
      : plan({ target: 'in_use', free_name: 'studio-2', can_import: false, conflicts: [{ kind: 'board', item: 'launch', detail: 'exists there and differs' }] })));
    render(<ProfileBundlesPanel />);
    choose();
    fireEvent.click(screen.getByRole('button', { name: 'preview' }));
    expect(await screen.findByText('board launch: exists there and differs')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^import as/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'use studio-2' }));
    expect(await screen.findByRole('button', { name: 'import as studio-2' })).toBeTruthy();
  });

  it('drops the preview when the file or the name changes', async () => {
    hub(() => reply(plan()));
    render(<ProfileBundlesPanel />);
    choose();
    fireEvent.click(screen.getByRole('button', { name: 'preview' }));
    await screen.findByRole('button', { name: 'import as studio' });
    fireEvent.change(screen.getByLabelText('New profile name'), { target: { value: 'other' } });
    expect(screen.queryByRole('button', { name: /^import as/ })).toBeNull();
  });

  it('shows the hub\u2019s reason for each refused setting', async () => {
    hub(() => reply({ error: 'invalid_profile', detail: 'nothing was imported', problems: ['general.timezone: expected text'] }, 422));
    render(<ProfileBundlesPanel />);
    choose();
    fireEvent.click(screen.getByRole('button', { name: 'preview' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('general.timezone: expected text'));
  });

  it('downloads the export and names what stayed, in Romanian too', async () => {
    document.documentElement.lang = 'ro';
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} }));
    hub(() => reply({ filename: 'studio.nerva-profile.zip', data: btoa('zip'), left_out: [{ item: 'llm.lm_studio_url', reason: 'an address' }] }));
    render(<ProfileBundlesPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'exportă acest profil' }));
    expect(await screen.findByText('llm.lm_studio_url: an address')).toBeTruthy();
    expect(calls[0]).toMatchObject({ method: 'GET', url: '/api/admin/profile-bundle' });
  });
});
