/* H302 — the page of the programs an approved command left running: what each one is doing, what it prints
   as it comes, its end, and the question that starts it again. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClock, setClockLanguage, setOwnerZone } from '../clock';
import { CONSOLE_PANELS } from '../console-routes';
import { ProcessesPanel, programWords, type Program } from './processes';

const BASE: Program = { id: 'proc_ab12cd34', status: 'running', why: '', command: 'npm run dev', cwd: '/srv/shop', agent: 'jarvis',
  exit_code: null, started_at: 1_790_000_000, ends_at: 1_790_003_600, ended_at: null, minutes: 60, ready_port: 3000, ready_at: null };
let programs: Program[];
let sent: [string, string][];
let output: (after: string | null) => { text: string; next: number; missed: number };
let refuse: { status: number; body: unknown } | null;

beforeEach(() => {
  programs = [{ ...BASE }];
  sent = [];
  refuse = null;
  output = () => ({ text: 'ready in 300 ms\n', next: 16, missed: 0 });
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(String(input), 'http://hub.test');
    sent.push([init?.method ?? 'GET', url.pathname + url.search]);
    if (refuse && init?.method === 'POST') return new Response(JSON.stringify(refuse.body), { status: refuse.status });
    const id = url.pathname.split('/')[3];
    let body: unknown = { processes: programs, most_at_once: 8 };
    if (url.pathname.endsWith('/output')) body = { ...programs.find((p) => p.id === id), output: output(url.searchParams.get('after')) };
    if (url.pathname.endsWith('/stop')) {
      programs = programs.map((p) => (p.id === id ? { ...p, status: 'stopped', why: 'owner', ended_at: p.started_at + 120 } : p));
      body = { ok: true, ...programs[0] };
    }
    if (url.pathname.endsWith('/restart')) body = { ok: true, task_id: 41 };
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); resetClock(); document.documentElement.lang = 'en'; });

describe('Background programs', () => {
  it('shows a program, reads its output from where it stopped, and ends it', async () => {
    render(<ProcessesPanel />);
    const row = await screen.findByTestId('program-proc_ab12cd34');
    expect(within(row).getByText('npm run dev')).toBeTruthy();
    expect(within(row).getByText(/does not answer on port 3000 yet/)).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: 'show the output of proc_ab12cd34' }));
    await waitFor(() => expect(screen.getByLabelText('output of proc_ab12cd34').textContent).toBe('ready in 300 ms\n'));
    output = (after) => (after === '16' ? { text: 'GET /\n', next: 22, missed: 0 } : { text: 'the whole again', next: 15, missed: 0 });
    await waitFor(() => expect(screen.getByLabelText('output of proc_ab12cd34').textContent).toBe('ready in 300 ms\nGET /\n'), { timeout: 6_000 });
    fireEvent.click(within(row).getByRole('button', { name: 'stop proc_ab12cd34' }));
    expect(await screen.findByText('proc_ab12cd34 is stopped, with everything it started.')).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/Ended after 2 min: you stopped it\./)).toBeTruthy());
    expect(within(row).queryByRole('button', { name: 'stop proc_ab12cd34' })).toBeNull();
  }, 15_000);

  it('asks for it again instead of starting it, and says where the request waits', async () => {
    programs = [{ ...BASE, status: 'exited', exit_code: 1, ended_at: BASE.started_at + 5 }];
    render(<ProcessesPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'ask again for proc_ab12cd34' }));
    expect(await screen.findByText('Request 41 waits in Approvals to start it again.')).toBeTruthy();
    expect(sent.filter(([method]) => method === 'POST')).toEqual([['POST', '/api/processes/proc_ab12cd34/restart']]);
  });

  it('says why the hub refused', async () => {
    refuse = { status: 409, body: { ok: false, reason: 'process_limit', detail: '8 background programs are running already. Stop one first.' } };
    render(<ProcessesPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'ask again for proc_ab12cd34' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/process_limit|8 background programs are running already/);
  });

  it('says that older output is gone, and what a program that printed nothing is', async () => {
    output = () => ({ text: '', next: 5, missed: 5 });
    render(<ProcessesPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'show the output of proc_ab12cd34' }));
    expect(await screen.findByText('Only the newest part is kept.')).toBeTruthy();
    expect(screen.getByText('(it printed nothing yet)')).toBeTruthy();
  });

  it('says that nothing is known of a program while its machine does not answer, also after a stop', async () => {
    const away = { target: 'pi', elsewhere: true, ready_port: null };
    programs = [{ ...BASE, ...away, unreachable: { since: BASE.started_at + 60, code: 'ssh_error', why: 'x', stopping: '' } }];
    const answered = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => (String(input).endsWith('/stop')
      ? new Response(JSON.stringify({ ok: true, ...programs[0], unreachable: { ...programs[0].unreachable, stopping: 'you stopped it' } }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      : answered(input, init))));
    render(<ProcessesPanel />);
    const row = await screen.findByTestId('program-proc_ab12cd34');
    expect(within(row).getByText('not known')).toBeTruthy();
    expect(within(row).getByText('pi:/srv/shop')).toBeTruthy();
    expect(within(row).getByText(/the machine does not answer\. If it still runs on pi, it ends there at .* at the latest\. The hub goes on asking\./)).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: 'stop proc_ab12cd34' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/It is ended as soon as pi answers\./);
    expect(screen.queryByText(/is stopped, with everything it started/)).toBeNull();
  });

  it('is in Romanian with the page, and says how a first one comes about', async () => {
    document.documentElement.lang = 'ro';
    programs = [];
    render(<ProcessesPanel />);
    expect(await screen.findByText(/iar tu o aprobi/)).toBeTruthy();
    expect(screen.getByText('PROGRAME ÎN FUNDAL')).toBeTruthy();
  });

  it('is a console page', () => {
    expect(CONSOLE_PANELS.find((panel) => panel.id === 'processes')).toMatchObject({ component: 'ProcessesPanel', group: 'Build' });
  });
});

it('puts each end in words, in both languages, on the owner\'s clock', () => {
  setOwnerZone('Europe/Bucharest');
  setClockLanguage('ro');
  const now = BASE.started_at + 7_260;
  expect(programWords({ ...BASE, ready_at: 1 }, now, true)).toBe('Rulează de 2 h 1 min, răspunde pe portul 3000; se oprește cel târziu la 21.09.2026, 18:13:20.');
  const ended = { ...BASE, ended_at: BASE.started_at + 65 };
  expect(programWords({ ...ended, status: 'exited', exit_code: 3 }, now, true)).toBe('S-a încheiat după 65 s, cu codul de ieșire 3.');
  expect(programWords({ ...ended, status: 'exited', exit_code: -9 }, now, false)).toBe('Ended after 65 s by signal 9.');
  for (const why of ['owner', 'agent', 'run', 'time_limit', 'estop', 'hub_stop', 'hub_lost']) {
    for (const ro of [true, false]) expect(programWords({ ...ended, status: 'stopped', why }, now, ro)).not.toContain(why.includes('_') ? why : 'undefined');
  }
  const there = { ...ended, elsewhere: true, target: 'pi', ready_port: null };
  expect(programWords({ ...there, status: 'running', ended_at: null }, now, true)).toMatch(/^Rulează pe pi de 2 h 1 min; se oprește cel târziu la /);
  expect(programWords({ ...there, status: 'stopped', why: 'output_limit', left: 2 }, now, false)).toBe(
    'Ended after 65 s: it printed more than its request allows. 2 of its processes could not be ended and still run on pi.');
  for (const why of ['never_began', 'watch_gone', 'not_heard']) {
    for (const ro of [true, false]) expect(programWords({ ...there, status: 'lost', why }, now, ro)).toMatch(/\bpi\b/);
  }
  for (const code of ['ssh_error', 'timeout', 'ssh_target_not_declared', 'other_machine', 'switched_off', 'answer_invalid']) {
    expect(programWords({ ...there, status: 'running', unreachable: { since: 1, code, why: 'in English', stopping: '' } }, now, true)).not.toContain('in English');
  }
  expect(programWords({ ...ended, status: 'lost' }, now, true)).toContain('nu i se știe codul de ieșire');
  const lost = { ...ended, status: 'lost' as const, pid: 4711 };
  expect(programWords({ ...lost, why: 'hub_lost_rest_ended' }, now, false)).toMatch(/not known\. What it had started still ran and was ended/);
  expect(programWords({ ...lost, why: 'hub_lost_rest_ended' }, now, true)).toMatch(/de ieșire\. Ce pornise el încă rula și a fost oprit/);
  expect(programWords({ ...lost, why: 'hub_lost_rest_left' }, now, false)).toMatch(/session 4711 still run\..* left them alone/);
  expect(programWords({ ...lost, why: 'hub_lost_rest_left' }, now, true)).toMatch(/sesiunea lui, 4711, încă rulează/);
});
