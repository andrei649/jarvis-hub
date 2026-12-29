// @ts-nocheck
/* H347 / H604 — the Skill Curator panel: a pass is previewed with the reason for each
   retirement, applied only through its own approval card, and undone from its report. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { SkillCuratorPanel } from '../panels/skill-curator';

const CURATOR = '/api/curator';

let calls;
let previewReply;
let decided;
let paused;
let cutShort;
const FP = 'a'.repeat(64);
const reply = (status, data) => ({ ok: status < 400, status, json: async () => data, text: async () => JSON.stringify(data) });

beforeEach(() => {
  cleanup();
  calls = [];
  paused = false;
  cutShort = null;
  previewReply = (body) => reply(200, { ok: true, status: 'preview', operation: body.operation, preview_fingerprint: FP,
    targets: body.operation === 'run'
      ? [{ name: 'old-notes', action: 'archive', reason: 'not used for 120 days; skills idle more than 90 days are retired' }]
      : [{ name: body.args.name || body.args.archive_id || body.args.ledger_id }],
    ...(body.operation === 'run' ? { kept: [{ name: 'kept-notes', code: 'pinned', reason: 'pinned by you' }], snapshot_first: true } : {}) });
  decided = { ok: true, status: 'applied', audited: true };
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = String(url).replace(/^https?:\/\/[^/]+/, '');
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: u, method: init.method || 'GET', body });
    if (u.endsWith('/preview')) return previewReply(body);
    if (u.endsWith('/request')) return reply(202, { ok: true, status: 'pending', card_id: 'card-1' });
    if (u.includes('/api/actions/')) return reply(200, { ok: decided.ok, action: { id: 'card-1', applied: body.approved ? decided : { ok: false, reason: 'approval_missing' } } });
    if (u.includes(`${CURATOR}/status`)) return reply(200, { ok: true, scheduled: !paused, paused, cut_short: cutShort, managed: 2, archives: 1, last_run: '2026-12-22T23:10:00+00:00' });
    if (u.includes(`${CURATOR}/usage`)) return reply(200, { ok: true, items: [
      { name: 'old-notes', origin: 'agent', managed: true, state: 'active', use_count: 3, view_count: 1, pinned: false },
      { name: 'kept-notes', origin: 'agent', managed: true, state: 'active', use_count: 0, view_count: 0, pinned: true },
      { name: 'mine', origin: 'unknown', managed: false, state: 'active', use_count: 0, view_count: 0, pinned: false },
      { name: 'Weather', origin: 'bundled', managed: false, state: 'active', use_count: 9, view_count: 0, pinned: false }] });
    if (u.includes(`${CURATOR}/list-archived`)) return reply(200, { ok: true, items: [{ id: 'arch-1', name: 'older', at: '2026-11-01T01:00:00+00:00', reason: 'not used for 95 days', damaged: false },
      { id: 'arch-2', name: 'cracked', at: '2026-10-01T01:00:00+00:00', reason: 'not used for 100 days', damaged: true }] });
    if (u.includes(`${CURATOR}/reports/run-1`)) return reply(200, { ok: true, report: {}, markdown: '# Skill curator run run-1\n\n- **older** — not used for 95 days' });
    if (u.includes(`${CURATOR}/reports`)) return reply(200, { ok: true, items: [
      { id: 'run-1', at: '2026-12-22T23:10:00+00:00', actor: 'curator', status: 'applied', snapshot_id: 'snap-1', rolled_back: null, undoable: true, retired: 1, stale: 0, kept: 3, renames: 0 },
      { id: 'run-0', at: '2026-12-21T23:10:00+00:00', actor: 'curator', status: 'applied', snapshot_id: 'snap-0', rolled_back: null, undoable: false, retired: 1, stale: 0, kept: 3, renames: 0 }] });
    if (u.includes(`${CURATOR}/ledger`)) return reply(200, { ok: true, items: [
      { id: 'led-1', at: '2026-12-20T10:00:00+00:00', operation: 'pin', targets: ['kept-notes'], status: 'applied', undoable: true },
      { id: 'led-3', at: '2026-12-20T09:00:00+00:00', operation: 'rollback', targets: [null], status: 'applied', undoable: false,
        reasons: [{ name: 'older-notes', reason: 'comes back from the archive' }] },
      { id: 'led-4', at: '2026-12-19T23:00:00+00:00', operation: 'run', targets: ['old-notes'], status: 'in_progress', undoable: true },
      { id: 'led-5', at: '2026-12-18T23:00:00+00:00', operation: 'rollback', targets: [null], status: 'refused', reason: 'hub_stopped', undoable: false },
      { id: 'led-2', at: '2026-12-20T10:00:00+00:00', operation: 'backup', targets: ['kept-notes'], status: 'applied', undoable: false }] });
    if (u.includes(`${CURATOR}/backups`)) return reply(200, { ok: true, items: [{ id: 'snap-1', at: '2026-12-22T23:10:00+00:00', reason: 'before the curator run run-1', skills: 2 }] });
    return reply(404, {});
  });
});

const posts = () => calls.filter((c) => c.method === 'POST');
const show = async () => { render(<SkillCuratorPanel />); await waitFor(() => expect(screen.getByLabelText('pin old-notes')).toBeTruthy()); };

describe('SkillCuratorPanel — H347 / H604', () => {
  it('previews a pass with the reason for each skill, and applies it only through its approval card', async () => {
    await show();
    fireEvent.click(screen.getByLabelText('run a pass'));
    await waitFor(() => expect(screen.getByTestId('curator-review')).toBeTruthy());
    expect(screen.getByText(/not used for 120 days/)).toBeTruthy();
    expect(screen.getByText('pinned by you')).toBeTruthy();
    expect(screen.getByText(/the managed skills are saved first/)).toBeTruthy();
    expect(posts().map((c) => c.url)).toEqual([`${CURATOR}/preview`]);

    fireEvent.click(screen.getByText('Ask for approval'));
    await waitFor(() => expect(screen.getByText('Approve')).toBeTruthy());
    expect(posts()[1].body).toEqual({ operation: 'run', args: {}, preview_fingerprint: FP });
    fireEvent.click(screen.getByText('Approve'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('run a pass · done'));
    expect(posts()[2]).toMatchObject({ url: '/api/actions/card-1/decide', body: { approved: true } });
  });

  it.each([
    ['pause the nightly pass', 'pause', {}],
    ['pin old-notes', 'pin', { name: 'old-notes' }],
    ['unpin kept-notes', 'unpin', { name: 'kept-notes' }],
    ['adopt mine', 'adopt', { name: 'mine' }],
    ['restore older', 'restore', { archive_id: 'arch-1' }],
    ['undo pass run-1', 'rollback', { ledger_id: 'run-1' }],
    ['undo pin led-1', 'rollback', { ledger_id: 'led-1' }],
    ['undo run led-4', 'rollback', { ledger_id: 'led-4' }],
    ['restore snapshot snap-1', 'rollback', { backup_id: 'snap-1' }],
  ])('%s asks the hub for that exact preview', async (label, operation, args) => {
    await show();
    await waitFor(() => expect(screen.getByLabelText(label)).toBeTruthy());
    fireEvent.click(screen.getByLabelText(label));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(posts()[0].body).toEqual({ operation, args });
  });

  it('purges only with an age the owner typed', async () => {
    await show();
    const purge = await waitFor(() => screen.getByLabelText('purge old archives'));
    expect(purge.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('purge age in days'), { target: { value: '0' } });
    expect(purge.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('purge age in days'), { target: { value: '30' } });
    fireEvent.click(screen.getByLabelText('purge old archives'));
    await waitFor(() => expect(posts()[0]?.body).toEqual({ operation: 'purge', args: { days: 30 } }));
  });

  it('marks a damaged archive, offers its deletion instead of a restore, and says when the hub stopped half way', async () => {
    await show();
    expect(screen.getByText('damaged')).toBeTruthy();
    expect(screen.queryByLabelText('restore cracked')).toBeNull();
    expect(screen.getByLabelText('restore older')).toBeTruthy();
    expect(screen.getByText(/the hub stopped half way, so the library was put back/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('delete the damaged archive of cracked'));
    await waitFor(() => expect(posts().at(-1)!.body).toEqual({ operation: 'purge', args: { archive_ids: ['arch-2'], days: 1 } }));
  });

  it('names what a change left alone and why', async () => {
    await show();
    decided = { ok: true, status: 'applied', audited: true, kept: [{ name: 'old-notes', reason: 'its folder could not be moved' }] };
    fireEvent.click(screen.getByLabelText('run a pass'));
    fireEvent.click(await waitFor(() => screen.getByText('Ask for approval')));
    fireEvent.click(await waitFor(() => screen.getByText('Approve')));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('done · old-notes left alone: its folder could not be moved'));
  });

  it('opens the report of a pass and offers no undo where the hub has none', async () => {
    await show();
    fireEvent.click(await waitFor(() => screen.getByLabelText('report run-1')));
    await waitFor(() => expect(screen.getByTestId('curator-report').textContent).toContain('not used for 95 days'));
    expect(screen.queryByLabelText('undo backup led-2')).toBeNull();
    expect(screen.queryByLabelText('undo rollback led-3')).toBeNull();
    expect(screen.queryByLabelText('undo pass run-0')).toBeNull();
    expect(screen.getByText('older-notes')).toBeTruthy();
    expect(screen.queryByText('Weather')).toBeNull();
    expect(screen.getByLabelText('retire kept-notes').disabled).toBe(true);
  });

  it('says why the hub refused, and that a rejected or failed change did not happen', async () => {
    await show();
    previewReply = () => reply(409, { ok: false, status: 'refused', reason: 'source_referenced' });
    fireEvent.click(screen.getByLabelText('retire old-notes'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('still uses it'));

    previewReply = () => reply(200, { ok: true, targets: [{ name: 'old-notes' }], preview_fingerprint: FP });
    decided = { ok: false, reason: 'snapshot_failed' };
    for (const [press, said] of [['Reject', 'rejected, nothing changed'], ['Approve', 'could not be saved first']]) {
      fireEvent.click(screen.getByLabelText('run a pass'));
      fireEvent.click(await waitFor(() => screen.getByText('Ask for approval')));
      fireEvent.click(await waitFor(() => screen.getByText(press)));
      await waitFor(() => expect(screen.getByRole('status').textContent).toContain(said));
    }
  });

  it('says a pass was cut short, offers its undo there, and shows what an undo changes before asking', async () => {
    cutShort = { id: 'led-4', at: '2026-12-19T23:00:00+00:00', operation: 'run' };
    await show();
    previewReply = () => reply(200, { ok: true, preview_fingerprint: FP, targets: [{ id: 'led-4', changes: [
      { name: 'gone-notes', reason: 'comes back from the archive' }, { name: 'idle-notes', reason: 'is no longer marked stale' }] }] });
    fireEvent.click(screen.getByLabelText('undo the pass that was cut short'));
    await waitFor(() => expect(screen.getByText('gone-notes')).toBeTruthy());
    expect(posts()[0].body).toEqual({ operation: 'rollback', args: { ledger_id: 'led-4' } });
    expect(screen.getByText('is no longer marked stale')).toBeTruthy();
  });

  it.each([
    ['destination_occupied', 'retire it first'], ['undo_is_final', 'retire the skill again'], ['folder_in_use', 'close what has it open'],
    ['folder_in_the_way', 'move it away first'], ['rollback_failed', 'nothing changed'],
  ])('says %s in words', async (reason, said) => {
    await show();
    previewReply = () => reply(409, { ok: false, status: 'refused', reason });
    fireEvent.click(screen.getByLabelText('undo pass run-1'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain(said));
  });

  it('offers resume while paused and says the nightly pass is paused', async () => {
    paused = true;
    await show();
    expect(screen.getByText('paused')).toBeTruthy();
    expect(screen.getByLabelText('resume the nightly pass')).toBeTruthy();
  });
});
