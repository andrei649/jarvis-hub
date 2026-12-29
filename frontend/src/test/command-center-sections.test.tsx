/* H190 — one Command Center for sessions, system, usage and maintenance, opened by its address. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConsolePanel } from '../gap';
import { navigatePage, routeHref } from '../hud-routing';
import { OPERATIONS, WORDS } from '../panels/maintenance';

type Asked = { url: string; method: string; body: any };
let asked: Asked[];
const FINGERPRINT = 'a'.repeat(64);

function hub(answers: Record<string, unknown | [number, unknown]>) {
  asked = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    asked.push({ url: String(url), method: init?.method || 'GET', body: init?.body ? JSON.parse(String(init.body)) : null });
    const hit = Object.entries(answers).find(([path]) => String(url).split('?')[0].endsWith(path))?.[1];
    const [status, body] = Array.isArray(hit) ? hit : [200, hit ?? {}];
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
  }));
}
const read = (part: string) => asked.filter((r) => r.url.includes(part)).length;
const OWN = { sessions: '/sessions/page', system: '/api/onboarding/command-center', usage: '/api/admin/apm', maintenance: '/api/curator/status' };
const row = (id: string) => document.querySelector(`[data-operation="${id}"]`) as HTMLElement;
const openPage = (hash = '') => {
  history.replaceState(null, '', `/v2/console/command-center${hash}`);
  return render(<ConsolePanel panelId="command-center" />);
};

beforeEach(() => { localStorage.clear(); document.documentElement.lang = 'en'; hub({}); });
afterEach(() => { cleanup(); document.documentElement.lang = 'en'; vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('the Command Center', () => {
  it('serves sessions, system, usage and maintenance, and reads each only when it is opened', async () => {
    openPage();
    const tabs = within(screen.getByRole('tablist')).getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent)).toEqual(['Sessions', 'System', 'Usage', 'Maintenance']);
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('System');
    await waitFor(() => expect(read(OWN.system)).toBe(1));
    expect(read(OWN.sessions) + read(OWN.usage) + read('/api/curator') + read('/api/admin/backup')).toBe(0);

    fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }));
    await waitFor(() => expect(read(OWN.sessions)).toBeGreaterThan(0));
    expect(read(OWN.usage)).toBe(0);

    fireEvent.click(screen.getByRole('tab', { name: 'Usage' }));
    await waitFor(() => expect(read(OWN.usage)).toBe(1));
    expect(read('/api/analytics/insights')).toBe(1);
    expect(screen.getAllByRole('tabpanel')).toHaveLength(1);

    const before = asked.length;
    fireEvent.click(screen.getByRole('tab', { name: 'Maintenance' }));
    expect(screen.getByText('Skill curator')).toBeTruthy();
    expect(asked).toHaveLength(before);      // the list itself asks the hub nothing
  });

  it('keeps the section in the address: a link opens it, Back returns, another page drops it', async () => {
    openPage('#section=maintenance');
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('Maintenance');
    fireEvent.click(screen.getByRole('tab', { name: 'Usage' }));
    expect(location.hash).toBe('#section=usage');
    history.back();
    await waitFor(() => expect(screen.getByRole('tab', { selected: true }).textContent).toBe('Maintenance'));
    expect(routeHref('/v2/console/backup')).not.toContain('section');
    navigatePage('/v2/console/backup');
    expect(location.hash).toBe('');
  });

  it('opens System for an address that names no section it has', () => {
    openPage('#section=__proto__');
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('System');
  });

  it('moves between sections with the keyboard, one stop for the whole list', () => {
    openPage();
    fireEvent.keyDown(screen.getByRole('tab', { selected: true }), { key: 'End' });
    expect(document.activeElement?.textContent).toBe('Maintenance');
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
    expect(document.activeElement?.textContent).toBe('Sessions');
    expect(within(screen.getByRole('tablist', { name: 'Command Center sections' })).getAllByRole('tab').map((tab) => tab.tabIndex)).toEqual([0, -1, -1, -1]);
  });

  it('opens the rest of the system only on request, and links to its own page', async () => {
    openPage();
    expect(read('/api/admin/logs')).toBe(0);
    const logs = screen.getByRole('region', { name: 'Logs' });
    expect(within(logs).getByRole('link').getAttribute('href')).toBe('/v2/console/logs');
    fireEvent.click(within(logs).getByRole('button', { name: /Logs/ }));
    await waitFor(() => expect(read('/api/admin/logs')).toBeGreaterThan(0));
  });
});

describe('Maintenance', () => {
  it('says of every operation what it does and whether it can be undone before anything can be pressed', () => {
    openPage('#section=maintenance');
    expect(OPERATIONS.map((op) => op.id).sort()).toEqual(Object.keys(WORDS).sort());
    for (const op of OPERATIONS) {
      const text = row(op.id).textContent!;
      for (const words of [WORDS[op.id].name.en, WORDS[op.id].does.en, WORDS[op.id].back.en]) expect(text, op.id).toContain(words);
      expect(text, op.id).toMatch(/can be undone|cannot be undone|nothing to undo/);
      expect(within(row(op.id)).getAllByRole('button').length, op.id).toBeGreaterThan(0);
    }
    expect(row('memory_reset').textContent).toContain('cannot be undone');
    // A named profile and a container keep them in the data folder, and a forget empties that.
    expect(row('forget').textContent).toContain('In a named profile or a container, the skills you added and your own texts for the agents are erased too.');
  });

  it('is in Romanian on a Romanian page', () => {
    document.documentElement.lang = 'ro';
    openPage('#section=maintenance');
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('Întreținere');
    for (const op of OPERATIONS) expect(row(op.id).textContent, op.id).toContain(WORDS[op.id].does.ro);
  });

  it('retires a skill only through the preview, its fingerprint and an approval card', async () => {
    hub({
      '/api/curator/status': { ok: true, managed: 1, archives: 0, scheduled: true },
      '/api/curator/usage': { ok: true, items: [{ name: 'tidy-notes', managed: true, origin: 'agent', use_count: 0, view_count: 0 }] },
      '/api/curator/preview': { ok: true, status: 'preview', preview_fingerprint: FINGERPRINT, targets: [{ name: 'tidy-notes' }] },
      '/api/curator/request': [202, { ok: true, status: 'pending', card_id: '41' }],
    });
    openPage('#section=maintenance');
    fireEvent.click(screen.getByRole('button', { name: 'Open: Retire, restore or pin skills' }));
    fireEvent.click(await screen.findByRole('button', { name: 'retire tidy-notes' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Ask for approval' }));
    expect(await screen.findByText(/card 41 also waits/)).toBeTruthy();
    expect(asked.filter((r) => r.method === 'POST').map((r) => [r.url.split('/').pop(), r.body])).toEqual([
      ['preview', { operation: 'archive', args: { name: 'tidy-notes' } }],
      ['request', { operation: 'archive', args: { name: 'tidy-notes' }, preview_fingerprint: FINGERPRINT }]]);
    expect(screen.queryByText(/· done/)).toBeNull();
  });

  it('closes the open conversations only after the word, and shows the hub’s refusal', async () => {
    hub({ '/api/admin/memory/clear': [403, { error: 'kernel denied: halted', reason: 'kernel_denied' }] });
    openPage('#section=maintenance');
    const clear = within(row('memory_clear'));
    fireEvent.click(clear.getByRole('button', { name: 'Close them…' }));
    const confirm = clear.getByRole('button', { name: 'confirm' }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(clear.getByRole('textbox'), { target: { value: 'CLEAR' } });
    fireEvent.click(confirm);
    expect((await clear.findByRole('alert')).textContent).toBe('not closed · kernel denied: halted (403)');
    hub({ '/api/admin/memory/clear': { ok: true, closed: 3, left_open: 1 } });
    fireEvent.click(clear.getByRole('button', { name: 'confirm' }));
    expect((await clear.findByRole('status')).textContent).toBe('closed: 3 · left open (with pictures, imported, taken back to an earlier message, or not saved whole): 1');
  });

  it('rebuilds the code index in its row', async () => {
    hub({ '/api/codeintel/reindex': { ok: true, files_indexed: 12, symbol_count: 340 } });
    openPage('#section=maintenance');
    fireEvent.click(within(row('code_reindex')).getByRole('button', { name: 'Rebuild now' }));
    expect((await within(row('code_reindex')).findByRole('status')).textContent).toBe('rebuilt · 12 files · 340 symbols');
  });

  it('downloads the support bundle and says why a forget was refused, inside the page', async () => {
    hub({ '/api/admin/backup': { backups: [] }, '/api/admin/forget': [403, { error: 'kernel denied: halted' }],
      '/api/support/bundle': { meta: { version: '1.0', generated_at: '2026-12-27T00:00:00Z' } } });
    openPage('#section=maintenance');
    fireEvent.click(screen.getByRole('button', { name: 'Open: Support bundle' }));
    expect(await screen.findByRole('button', { name: /download/i })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Open: Forget everything about me' }));
    fireEvent.click(await screen.findByText('forget me…'));
    fireEvent.change(screen.getByPlaceholderText('FORGET'), { target: { value: 'FORGET' } });
    fireEvent.click(screen.getByText('confirm erase'));
    expect(await screen.findByText('forget failed · kernel denied: halted (403)')).toBeTruthy();
  });
});
