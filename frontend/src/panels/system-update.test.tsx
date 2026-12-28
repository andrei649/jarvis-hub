// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SystemUpdatePanel, ago, restartWords } from './system-update';
import { CONSOLE_PANELS } from '../console-routes';

const CHECK = { version: '1.0.0', install: 'git', restart: 'self', branch: 'main', commit: 'abc123def456',
  upstream: 'origin/main', behind: 2, ahead: 0, fetched_seconds_ago: 7200, dirty: true, can_apply: false,
  apply_refused: ['no signature or pinned-ref check exists', 'the working tree has uncommitted changes'],
  manual_steps: 'docs/UPGRADE.md' };

/** The hub's action stream: each entry is a frame, or a promise the next frames wait for. */
function sse(frames) {
  return new ReadableStream({
    async start(controller) {
      for (const frame of frames) {
        if (frame instanceof Promise) await frame;
        else controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ type: 'ops_action', ...frame })}\n\n`));
      }
      controller.close();
    },
  });
}
const forever = new Promise(() => {});
const STREAM = '/api/admin/ops/actions/stream';

function hub(routes) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    const answer = routes(String(url), method, body, calls);
    if (answer.frames) return { ok: true, status: 200, body: sse(answer.frames) };
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Restart / Update panel', () => {
  it('is registered as an admin console panel', () => {
    expect(CONSOLE_PANELS).toContainEqual({ id: 'restart-update', label: 'Restart / Update', group: 'Admin', component: 'SystemUpdatePanel' });
  });

  it('shows a copy that is no git checkout the commands of its own way, and what an update would delete (H623)', async () => {
    const how = { method: 'homebrew', evidence: 'x', root: '/opt/homebrew/Caskroom/nerva/1.0.0', scope: 'user', services: [{ name: 'ai.nerva.hub' }],
      data_at_risk: ['/opt/homebrew/Caskroom/nerva/1.0.0/memory_logs'], before_update: ['stop Nerva', 'cp -Rp memory_logs away'],
      update: ['brew upgrade --cask nerva'], repair: ['python3 scripts/update_repair.py --files'], note: 'stop it first' };
    hub(() => ({ status: 200, body: { ...CHECK, install: 'not_git', branch: null, commit: null, upstream: null, install_method: how } }));
    const { rerender } = render(<SystemUpdatePanel />);
    const region = await screen.findByRole('region', { name: 'how to update this copy' });
    expect(screen.getByText('Homebrew · /opt/homebrew/Caskroom/nerva/1.0.0 · started by ai.nerva.hub')).toBeTruthy();
    expect(region.textContent).toContain('with your data in it: /opt/homebrew/Caskroom/nerva/1.0.0/memory_logs');
    const order = ['First take your data out', 'To update', 'To repair'].map((name) => screen.getByRole('list', { name }));
    expect(order.map((list) => list.textContent)).toEqual(['stop Nervacp -Rp memory_logs away', 'brew upgrade --cask nerva', 'python3 scripts/update_repair.py --files']);
    expect(screen.getByText('check now').disabled).toBe(true);
    hub(() => ({ status: 200, body: { ...CHECK, install_method: { ...how, method: 'git', data_at_risk: [], before_update: [] } } }));
    rerender(<SystemUpdatePanel key="git" />);
    expect(await screen.findByText(/^git checkout · /)).toBeTruthy();       // it moves forward from here: no steps to type
    expect(screen.queryByRole('region', { name: 'how to update this copy' })).toBeNull();
  });

  it('labels the local comparison when an interrupted fetch left no timestamp', async () => {
    hub(() => ({ status: 200, body: { ...CHECK, behind: 0, fetched_seconds_ago: null } }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/0 commit\(s\) · local comparison, fetch time unknown/)).toBeTruthy();
    expect(screen.queryByText(/never fetched/)).toBeNull();
  });

  it('shows the behind count with its age, the dirty tree, and why updating here is not offered', async () => {
    hub(() => ({ status: 200, body: CHECK }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/2 commit\(s\) · as of the last fetch, 2 h ago/)).toBeTruthy();
    expect(screen.getByText('uncommitted changes')).toBeTruthy();
    expect(screen.getByText(/Updating from here is not available: no signature/)).toBeTruthy();
    expect(screen.queryByText(/apply/i)).toBeNull();
  });

  it('checks now and shows the fetch log as it runs', async () => {
    const act = { id: 'a1b2c3d4e5f60718', kind: 'fetch', status: 'running' };
    let begin; const asked = new Promise((r) => { begin = r; });
    let finish; const over = new Promise((r) => { finish = r; });
    const calls = hub((url) => {
      if (url.includes('/api/admin/ops/update/fetch')) { begin(); return { status: 202, body: act }; }
      if (url.includes(STREAM)) return { frames: [{ action: null, from: 0, lines: [] }, asked,
        { action: act, from: 0, lines: ['$ git fetch --prune origin'] }, over,
        { action: { ...act, status: 'ok' }, from: 1, lines: ['behind 2 · ahead 0 · upstream origin/main'] }, forever] };
      return { status: 200, body: CHECK };
    });
    render(<SystemUpdatePanel retryMs={5} />);
    await screen.findByText(/as of the last fetch/);
    fireEvent.click(screen.getByText('check now'));
    await waitFor(() => expect(screen.getByRole('log').textContent).toBe('$ git fetch --prune origin'));
    expect(screen.getByText(/Update check in progress/)).toBeTruthy();
    const reads = () => calls.filter((c) => c.url.endsWith('/api/admin/ops/update')).length;
    const before = reads();
    finish();
    expect(await screen.findByText(/Update check finished/)).toBeTruthy();
    expect(screen.getByRole('log').textContent).toContain('behind 2 · ahead 0');
    await waitFor(() => expect(reads()).toBeGreaterThan(before));     // and the facts are read again
    expect(calls.find((c) => c.method === 'POST').body).toEqual({});
  });

  it('asks before restarting, then follows the log until the hub that started says it is ready (H160)', async () => {
    const act = { id: 'f0e1d2c3b4a59687', kind: 'restart', status: 'running', phase: 'restarting' };
    let begin; const asked = new Promise((r) => { begin = r; });
    let streams = 0;
    const calls = hub((url) => {
      if (url.includes('/api/admin/ops/restart')) { begin(); return { status: 202, body: { ...act, restart: 'requested' } }; }
      if (url.includes(STREAM)) {
        streams += 1;
        if (streams === 1) return { frames: [asked, { action: act, from: 0, lines: ['restart requested'] }] };
        if (streams === 2) throw new TypeError('connection refused');
        return { frames: [{ action: act, from: 0, lines: ['restart requested', 'Nerva started again 4 s later'] },
          { action: { ...act, status: 'ok' }, from: 2, lines: ['ready: Nerva is back'] }, forever] };
      }
      return { status: 200, body: CHECK };
    });
    render(<SystemUpdatePanel retryMs={30} />);
    await screen.findByText(/as of the last fetch/);
    fireEvent.click(screen.getByText('restart…'));
    expect(calls.some((c) => c.url.includes('/restart'))).toBe(false);
    fireEvent.click(screen.getByText('restart now'));
    expect(await screen.findByText(/not answering right now; this log goes on when it is back/)).toBeTruthy();
    expect(screen.getByRole('log').textContent).toBe('restart requested');
    expect(screen.getByText('restart…').disabled).toBe(true);
    expect(await screen.findByText(/Restart finished/)).toBeTruthy();
    expect(screen.getByRole('log').textContent).toBe('restart requested\nNerva started again 4 s later\nready: Nerva is back');
    expect(calls.find((c) => c.url.includes('/api/admin/ops/restart')).body).toEqual({ confirm: 'restart' });
  });

  it('says where the restart went when the approval mode asks first, or when the gate denies it (H160)', async () => {
    const answers = [{ status: 202, body: { status: 'pending_approval', task_id: 12 } },
      { status: 403, body: { error: 'kernel_denied', detail: 'the control gate refused it (host locked); restart it the way it was started' } }];
    hub((url) => {
      if (url.includes('/api/admin/ops/restart')) return answers.shift();
      if (url.includes(STREAM)) return { frames: [{ action: null, from: 0, lines: [] }, forever] };
      return { status: 200, body: CHECK };
    });
    render(<SystemUpdatePanel />);
    await screen.findByText(/as of the last fetch/);
    fireEvent.click(screen.getByText('restart…'));
    fireEvent.click(screen.getByText('restart now'));
    expect(await screen.findByText(/approval card #12 queued: your approval mode asks before Nerva restarts/)).toBeTruthy();
    fireEvent.click(screen.getByText('restart…'));
    fireEvent.click(screen.getByText('restart now'));
    expect(await screen.findByText(/not restarted · the control gate refused it \(host locked\)/)).toBeTruthy();
    expect(screen.queryByRole('log')).toBeNull();
  });

  it('lets the owner restart while the log only reports on the last update (H160)', async () => {
    const act = { id: 'a1b2c3d4e5f60718', kind: 'update', status: 'running', phase: 'verifying', reporting: true };
    hub((url) => (url.includes(STREAM) ? { frames: [{ action: act, from: 0, lines: ['automatic rollback held (estop_engaged)'] }, forever] }
      : { status: 200, body: CHECK }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/Update in progress · verifying/)).toBeTruthy();
    expect(screen.getByText('restart…').disabled).toBe(false);
  });

  it('shows who holds the install, and what the last restart really did (H013)', async () => {
    const before = { pid: 41, start: 'aaaa1111bbbb', started_at: 1700000000, commit: 'a'.repeat(40) };
    const after = { pid: 41, start: 'cccc2222dddd', started_at: 1700000060, commit: 'b'.repeat(40) };
    const evidence = { requested_at: 1700000050, by: 'nerva', manager: 'systemd', before, after, new_process: true, ready_at: 1700000070 };
    let body = { ...CHECK, lock: { held: true, says: 'process 77 is updating this install since 2026-12-27 10:00:00' },
      last_receipt: { id: 'r1', kind: 'update', from: before.commit, to: after.commit, result: 'verified', restart_evidence: evidence } };
    hub((url) => (url.includes(STREAM) ? { frames: [{ action: null, from: 0, lines: [] }, forever] } : { status: 200, body }));
    const shown = render(<SystemUpdatePanel />);
    expect(await screen.findByText(/process 77 is updating this install since/)).toBeTruthy();
    expect(screen.getByText(/by process 41 \(start aaaa1111bbbb\) under systemd; process 41 \(start cccc2222dddd\) started .* from bbbbbbbbbbbb, ready /)).toBeTruthy();
    shown.unmount();
    body = { ...CHECK, in_progress: { ...body.last_receipt, result: null, phase: 'restarting', restart_evidence: { ...evidence, after: null, ready_at: null } } };
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/no new process has answered yet/)).toBeTruthy();
    // the release before this record asked for its restart without writing it down
    expect(restartWords({ ...evidence, requested_at: null, by: null, before: null })).toMatch(/^who asked for it is not on record; process 41 /);
  });

  it('shows where updates come from and asks for another branch with a card (H173)', async () => {
    const own = { source: 'owner', label: 'origin/beta', set_at: 1700000000 };
    let body = { ...CHECK, behind: null, ahead: 0, newer: true, shallow: true, follows: { source: 'checkout', label: 'origin/main' } };
    const calls = hub((url) => (url.includes(STREAM) ? { frames: [{ action: null, from: 0, lines: [] }, forever] }
      : url.endsWith('/update/channel') ? { status: 202, body: { task_id: 9 } } : { status: 200, body }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/the branch this checkout follows/)).toBeTruthy();
    expect(screen.getByText(/behind by an unknown number \(this clone does not hold the whole history\)/)).toBeTruthy();
    expect(screen.queryByText('follow the checkout again')).toBeNull();
    const field = screen.getByLabelText('update channel');
    fireEvent.change(field, { target: { value: 'beta' } });
    fireEvent.click(screen.getByText('request channel'));
    expect(await screen.findByText(/write it as remote\/branch/)).toBeTruthy();
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    body = { ...body, follows: own };
    fireEvent.change(field, { target: { value: 'origin/feature/beta' } });
    fireEvent.click(screen.getByText('request channel'));
    expect(await screen.findByText(/approval card #9 queued: take updates from origin\/feature\/beta/)).toBeTruthy();
    expect(calls.find((c) => c.method === 'POST').body).toEqual({ remote: 'origin', branch: 'feature/beta' });
    fireEvent.click(await screen.findByText('follow the checkout again'));
    await waitFor(() => expect(calls.filter((c) => c.method === 'POST')[1]?.body).toEqual({ branch: null }));
  });

  it('says when the hub cannot restart itself', async () => {
    hub((url) => (url.includes('/api/admin/ops/update') ? { status: 200, body: { ...CHECK, restart: 'manual' } } : { status: 404, body: {} }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText('restart it the way it was started')).toBeTruthy();
    expect((screen.getByText('restart…') as HTMLButtonElement).disabled).toBe(true);
  });

  it('with trust pinned, plans the update and queues an approval card (H624)', async () => {
    const READY = { ...CHECK, dirty: false, can_apply: true, apply_refused: [],
      trust: { configured: true, mode: 'gpg', fingerprints: ['ABCDEF'] }, in_progress: null, last_receipt: null };
    const PLAN = { can_apply: true, refused: [], from: 'a'.repeat(40), to: 'b'.repeat(40), from_version: '1.0.0', to_version: '1.1.0',
      commit_count: 1, file_count: 2, migrations: [], dependencies: { changed: false, command: null },
      commits: [{ sha: 'b'.repeat(40), subject: 'release 1.1.0' }] };
    const calls = hub((url, method) => {
      if (url.includes('/api/admin/ops/update/plan')) return { status: 200, body: PLAN };
      if (url.includes('/api/admin/ops/update/apply')) return { status: 202, body: { task_id: 7, status: 'pending_approval' } };
      return { status: 200, body: READY };
    });
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/gpg · ABCDEF/)).toBeTruthy();
    expect(screen.getByText('update available')).toBeTruthy();
    fireEvent.click(screen.getByText('plan'));
    expect(await screen.findByText(/release 1.1.0/)).toBeTruthy();
    fireEvent.click(screen.getByText('request update'));
    expect(await screen.findByText(/approval card #7 queued/)).toBeTruthy();
    expect(calls.find((c) => c.url.includes('/update/apply')).body).toEqual({});
  });

  it('shows the target signature and plans a typed tag even when the upstream is not ahead (H624 review)', async () => {
    const PINNED = { ...CHECK, dirty: false, behind: 0, can_apply: false, apply_refused: ['nothing to apply'],
      trust: { configured: true, mode: 'ssh', fingerprints: ['SHA256:abc'] },
      target: { ref: '@{u}', commit: 'c'.repeat(40), signature: 'unverified', reason: 'signature_not_trusted' },
      in_progress: null, last_receipt: null };
    const PLAN = { can_apply: true, refused: [], from: 'a'.repeat(40), to: 'd'.repeat(40), from_version: '1.0.0', to_version: '1.2.0',
      commit_count: 2, file_count: 3, migrations: ['agents/core/security/audit.py'], dependencies: { changed: false, command: null },
      commits: [], verdict: { trusted: true, how: 'signed_tag', signer: 'SHA256:abc' } };
    const calls = hub((url) => {
      if (url.includes('/api/admin/ops/update/plan')) return { status: 200, body: PLAN };
      if (url.includes('/api/admin/ops/update/apply')) return { status: 202, body: { task_id: 8 } };
      return { status: 200, body: PINNED };
    });
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/unverified: signature_not_trusted/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('update target'), { target: { value: 'v1.2.0' } });
    fireEvent.click(screen.getByText('plan'));
    expect(await screen.findByText(/possible data migration in: agents\/core\/security\/audit.py/)).toBeTruthy();
    expect(screen.getByText(/verified \(signed_tag · SHA256:abc\)/)).toBeTruthy();
    expect(calls.find((c) => c.url.includes('/update/plan')).url).toContain('ref=v1.2.0');
    fireEvent.click(screen.getByText('request update'));
    expect(await screen.findByText(/approval card #8 queued/)).toBeTruthy();
    expect(calls.find((c) => c.url.includes('/update/apply')).body).toEqual({ ref: 'v1.2.0' });
  });

  it('offers a rollback card after a verified update and shows one in flight', async () => {
    const DONE = { ...CHECK, dirty: false, behind: 0, trust: { configured: true, mode: 'pinned', commit: 'c'.repeat(40) },
      in_progress: null, last_receipt: { id: 'r1', kind: 'update', from: 'a'.repeat(40), to: 'b'.repeat(40), result: 'verified' } };
    const calls = hub((url) => (url.includes('/update/rollback') ? { status: 202, body: { task_id: 9 } } : { status: 200, body: DONE }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/update aaaaaaaaaaaa → bbbbbbbbbbbb · verified/)).toBeTruthy();
    fireEvent.click(screen.getByText('request rollback'));
    expect(await screen.findByText(/approval card #9 queued: roll back to aaaaaaaaaaaa/)).toBeTruthy();
    expect(calls.some((c) => c.url.includes('/update/rollback') && c.method === 'POST')).toBe(true);
  });

  it('says that a stop holds the automatic rollback of a failed update (H084)', async () => {
    const HELD = { ...CHECK, dirty: false, behind: 0, last_receipt: null,
      in_progress: { id: 'r3', kind: 'update', from: 'a'.repeat(40), to: 'b'.repeat(40), phase: 'verifying',
        action_needed: 'the automatic rollback is held: the emergency stop is engaged' } };
    hub(() => ({ status: 200, body: HELD }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/action needed: the automatic rollback is held: the emergency stop is engaged/)).toBeTruthy();
  });

  it('names the step an update was cut off at, in progress and afterwards (H695)', async () => {
    const CUT = { ...CHECK, dirty: false, behind: 0,
      in_progress: { id: 'r4', kind: 'update', from: 'a'.repeat(40), to: 'b'.repeat(40), phase: 'fast_forwarded',
        interrupted_at: 'installing packages', action_needed: 'run `nerva update repair` with Nerva stopped' },
      last_receipt: { id: 'r3', kind: 'update', from: 'c'.repeat(40), to: 'd'.repeat(40), result: 'rolled_back',
        interrupted_at: 'writing the new files' } };
    hub(() => ({ status: 200, body: CUT }));
    render(<SystemUpdatePanel />);
    expect(await screen.findByText(/cut off while installing packages · action needed: run `nerva update repair`/)).toBeTruthy();
    expect(screen.getByText(/rolled_back · cut off while writing the new files/)).toBeTruthy();
  });

  it('formats ages', () => {
    expect(ago(null)).toBe('fetch time unknown');
    expect(ago(30)).toBe('30s ago');
    expect(ago(600)).toBe('10 min ago');
  });

  it('lazily loads update receipt history on demand and surfaces restoration markers', async () => {
    const calls = hub((url) => {
      if (url.includes('/api/admin/ops/update/receipts')) {
        return {
          status: 200,
          body: {
            receipts: [
              { id: 'r1', kind: 'update', from: '1'.repeat(40), to: '2'.repeat(40), result: 'verified', stash_restored: true },
              { id: 'r2', kind: 'rollback', from: '2'.repeat(40), to: '1'.repeat(40), result: 'rolled_back', data_restored: true, action_needed: 'check plugins' },
            ],
          },
        };
      }
      return { status: 200, body: CHECK };
    });

    render(<SystemUpdatePanel />);
    await screen.findByText(/as of the last fetch/);
    expect(calls.some((c) => c.url.includes('/api/admin/ops/update/receipts'))).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'receipt history' }));
    expect(await screen.findByText(/rolled_back · data restored · action needed: check plugins/)).toBeTruthy();
    expect(screen.getByText(/verified · stash restored/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'refresh receipts' }));
    await waitFor(() => {
      expect(calls.filter((c) => c.url.includes('/api/admin/ops/update/receipts'))).toHaveLength(2);
    });
  });
});
