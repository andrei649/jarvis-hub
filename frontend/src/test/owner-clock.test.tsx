/* H284 — one clock for the page: the hub's time zone and the page's language, on a computer that is
   set to another zone, across the two nights on which the clock in Bucharest changes. */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { knownZones, momentOn, onOwnerClock, ownerZone, resetClock, sameDay, setClockLanguage, setOwnerZone, show, showDate, showDateTime,
  showHour, showOffset, showStamp } from '../clock';
import { formatWhen } from '../docket/text';
import { clockTime } from '../frame/kit/strings';
import { AuditAnchorsPanel, DecisionInboxPanel } from '../gap';
import { dayTitle } from '../home/Home';
import { dayTitle as registerTitle } from '../home/day/DayRegister';
import { scheduleOf, untilWords } from '../home/day/schedule';
import { JobsPanel, JobsWorkspace, onceAt } from '../panels/jobs';
import { PaymentsPanel } from '../panels/payments';
import { ToolCardsInbox, answerLine, expiryLine } from '../panels/tool-cards';
import { fmtDate, fmtTime } from '../primitives';
import { sinceStamp } from '../signals/trust-signals';
import { RecordTable } from '../pages/RecordTable';
import { stamp } from '../pages/common';
import { wallClock } from '../wall';

const HOUR = 3_600_000;
/** 25 October 2026: at 04:00 the clock goes back to 03:00. */
const SECOND_HALF_THREE = Date.parse('2026-10-25T01:30:00Z');
/** 28 March 2027: at 03:00 the clock goes on to 04:00. */
const AFTER_THE_JUMP = Date.parse('2027-03-28T01:30:00Z');

beforeEach(() => { resetClock(); setOwnerZone('Europe/Bucharest'); });
afterEach(() => { cleanup(); resetClock(); document.documentElement.lang = 'en'; vi.unstubAllGlobals(); });

describe('the owner\'s clock', () => {
  it('shows half past three twice in autumn and never in spring', () => {
    expect([showHour(SECOND_HALF_THREE - HOUR), showHour(SECOND_HALF_THREE)]).toEqual(['03:30', '03:30']);
    expect([showHour(AFTER_THE_JUMP - HOUR), showHour(AFTER_THE_JUMP)]).toEqual(['02:30', '04:30']);
    expect(onOwnerClock(Date.parse('2026-10-24T21:15:09Z'))).toEqual({ year: 2026, month: 10, day: 25, hour: 0, minute: 15, second: 9, weekday: 0 });
  });

  it('finds the moment of an hour: the first of two, and the next one for an hour that is skipped', () => {
    const autumn = Date.parse('2026-10-25T10:00:00Z');
    expect(momentOn(autumn, 3, 30)).toBe(SECOND_HALF_THREE - HOUR);
    expect(momentOn(autumn, 9, 0)).toBe(Date.parse('2026-10-25T07:00:00Z'));
    const spring = Date.parse('2027-03-28T10:00:00Z');
    expect(momentOn(spring, 3, 30)).toBe(AFTER_THE_JUMP);
    expect(momentOn(spring, 9, 0)).toBe(Date.parse('2027-03-28T06:00:00Z'));
    expect(momentOn(spring, 0, 30)).toBe(Date.parse('2027-03-27T22:30:00Z'));
  });

  it('puts an evening in London on the next day in Bucharest', () => {
    const late = Date.parse('2026-10-24T22:30:00Z');
    expect(sameDay(late, SECOND_HALF_THREE)).toBe(true);
    expect(sameDay(late, late - 2 * HOUR)).toBe(false);
    expect(showDate(late, 'ro')).toBe('25.10.2026');
  });

  it('keeps the last good zone, and is the browser\'s own without one', () => {
    setOwnerZone('Mars/Base');
    setOwnerZone(undefined);
    expect(ownerZone()).toBe('Europe/Bucharest');
    resetClock();
    expect(showHour(SECOND_HALF_THREE)).toBe(`${String(new Date(SECOND_HALF_THREE).getHours()).padStart(2, '0')}:30`);
    expect(show('no time', { hour: 'numeric' })).toBe('');
    expect(knownZones()).toContain('Europe/Bucharest');
  });
});

describe('what a person reads, in Romanian, in the night the clock goes back', () => {
  beforeEach(() => { setClockLanguage('ro'); document.documentElement.lang = 'ro'; });
  const now = new Date(SECOND_HALF_THREE);

  it('is the same day and hour on every page', () => {
    expect(dayTitle(now, 'ro')).toBe('duminică, 25 octombrie');
    expect(registerTitle(now, 'ro')).toBe('duminică, 25 octombrie');
    expect(fmtDate(now, 'ro')).toBe('DUM 25 OCT 2026');
    expect([fmtTime(now), wallClock(now), clockTime(now)]).toEqual(['03:30:00', '03:30:00', '03:30']);
    const before = Date.parse('2026-10-24T20:59:00Z');                        // 23:59 the evening before
    expect(stamp(before, now.getTime(), 'ro')).toBe('24 oct.');
    expect(formatWhen(before, 'ro', { now: now.getTime(), withTime: true })).toBe('24 oct., 23:59');
    expect(sinceStamp(before, now.getTime(), 'ro')).toBe('24 oct. 23:59');
    expect([showOffset(now), showOffset(SECOND_HALF_THREE - HOUR)]).toEqual(['UTC+02:00', 'UTC+03:00']);
    expect(formatWhen(before + 2 * 60_000, 'ro', { now: now.getTime() })).toBe('00:01');
    expect(showDateTime(now)).toBe('25.10.2026, 03:30:00');
    expect(expiryLine('2026-10-25T02:00:00Z')).toBe('expiră 25.10.2026, 04:00:00 · fără răspuns, nu rulează');
    expect(onceAt({ run_at: '2026-10-25T07:00:00+00:00' })).toBe('o dată, pe 25.10.2026 la 09:00');
    expect(onceAt({ run_at: '2026-10-25T07:00:00+00:00' }, false)).toBe('once at 2026-10-25 09:00');
  });

  it('counts the hours to an event after the change', () => {
    const [mass, call] = scheduleOf([{ ti: 'Slujba', tm: '09:00' }, { ti: 'Apel', ts: '2026-10-25T10:00:00+02:00' }], now);
    expect([mass.time, mass.at, call.time, call.minutes]).toEqual(['09:00', Date.parse('2026-10-25T07:00:00Z'), '10:00', 600]);
    expect(untilWords(mass.minutes, now, 'ro')).toBe('în 5 h 30 min');
  });

  it('writes the record\'s times on that clock', () => {
    render(<RecordTable entries={[{ seq: 1, at: SECOND_HALF_THREE - 4 * HOUR, actor: null, action: 'x', why: null, tier: null, hash: 'ab' }] as never}
      chainOk={null} now={SECOND_HALF_THREE} lang="ro" />);
    const cell = screen.getByText('00:30');
    expect(cell.getAttribute('title')).toBe('25.10.2026, 00:30:00');
  });
});

it('is the clock of the pages that used to write UTC', async () => {
  setClockLanguage('ro');
  const answers: Record<string, unknown> = {
    '/api/payments/mandates': { mandates: [{ id: 'M1', payees: [], expires_at: SECOND_HALF_THREE / 1000, spent: 0 }] },
    '/api/security/audit/anchors': { anchors: [{ seq: 1, ts: SECOND_HALF_THREE / 1000, head: 'ab' }], verify: { ok: true, n: 1 } },
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(answers[String(url).split('?')[0]] ?? {}),
    { status: 200, headers: { 'Content-Type': 'application/json' } })));
  render(<><PaymentsPanel /><AuditAnchorsPanel /></>);
  await waitFor(() => expect(screen.getAllByText(/25\.10\.2026, 03:30:00/).length).toBeGreaterThanOrEqual(2), { timeout: 10_000 });
  vi.unstubAllGlobals();
});

const answer = (answers: Record<string, unknown>) => vi.stubGlobal('fetch', vi.fn(async (url: string) =>
  new Response(JSON.stringify(answers[String(url).split('?')[0].replace(/^https?:\/\/[^/]+/, '')] ?? {}), { status: 200, headers: { 'Content-Type': 'application/json' } })));

describe('a page in Romanian on the morning after the change', () => {
  const stamp = '2026-10-25T07:00:00+00:00';                                  // 09:00 in Bucharest, winter time
  beforeEach(() => { setClockLanguage('ro'); document.documentElement.lang = 'ro'; localStorage.setItem('jarvis.adminToken', 'admin'); });

  it('reads a stored timestamp on that clock, with or without a zone, and leaves other text alone', () => {
    for (const at of [stamp, '2026-10-25T07:00:00', '2026-10-25 07:00:00.123456', '2026-10-25T08:00:00+01:00']) expect(showStamp(at)).toBe('25.10.2026, 09:00:00');
    expect([showStamp('live'), showStamp('2026-10-25'), showStamp(null), showStamp('')]).toEqual(['live', '2026-10-25', '', '']);
  });

  it('tells on the Jobs page, in Romanian, when a reminder is due and when it ran', async () => {
    const run = { id: 4, job_id: 'j1', status: 'ok', started_at: stamp, finished_at: '2026-10-25T07:00:02+00:00', summary: 'reminder delivered to telegram' };
    answer({
      '/api/jobs': { jobs: [{ id: 'j1', name: 'sună la bancă', enabled: true, one_shot: true, run_at: stamp, attempts: 1, runnable: true,
        schedule_text: 'mâine la 9', cron: '@at x', action: { type: 'remind', message: 'm' }, last_status: 'ok', last_run_at: stamp, last_summary: run.summary }],
      scheduler: { alive: true, timezone: 'Europe/Bucharest', next_runs: { j1: '2026-10-25T01:30:00+00:00' },
        pulse: { state: 'fresh', observed_at: stamp, last_at: '2026-10-25T01:30:00+00:00' }, wake: { trigger: 'file', at: stamp },
        recovery: { scan: 'complete', checked_at: stamp, recent: [{ job_id: 'j1', slot: stamp, action: 'missed' }] } } },
      '/api/jobs/j1/runs': { runs: [run] }, '/api/jobs/doctor': { checked_at: stamp, problems: [] },
      '/api/jobs/blueprints': { blueprints: [{ id: 'reminder', title: 'Reminder', description: 'A fixed message', schedule_text: 'every day at 9:00', params: ['message'] }] },
      '/api/jobs/inbox': { items: [{ run_id: 9, job_name: 'x', recorded_at: stamp, unread: true, summary: 'gata' }] },
      '/api/jobs/deliveries': { deliveries: [{ id: 5, job_id: 'j1', run_id: 4, target: 'telegram', status: 'unsent', created_at: stamp, attempts: 1 }] },
    });
    render(<JobsWorkspace />);
    fireEvent.click(await screen.findByTitle('rulări'));
    fireEvent.click(screen.getByText('livrări'));
    fireEvent.click(screen.getByText(/rezultate necitite/));
    fireEvent.change(screen.getByLabelText('automatizare'), { target: { value: 'reminder' } });
    await waitFor(() => expect(document.body.textContent).toContain('#4 · reușită · 25.10.2026, 09:00:00 → 25.10.2026, 09:00:02 · memento trimis pe telegram'));
    await screen.findByText(/25\.10\.2026, 09:00:00 · 1 încercări/);
    await screen.findByText('necitit');
    const said = document.body.textContent!;
    expect(said).toContain('mâine la 9 · o dată, pe 25.10.2026 la 09:00');
    expect(said).toContain('ultima rulare: reușită · 25.10.2026, 09:00:00 · memento trimis pe telegram');
    expect(said).toContain('Programată la ultima citire 25.10.2026, 03:30:00 UTC+02:00 · Europe/Bucharest');
    expect(said).toContain('PROGRAMEAZĂ O SARCINĂ');
    expect(said).toContain('Un mesaj fix către tine');
    expect(said).not.toMatch(/T07:00|T01:30|\+00:00/);
    for (const english of ['SCHEDULED JOBS', 'ARM A JOB', 'once at', 'last ok', 'delivered', 'recent runs', 'custom job', 'Every few minutes', 'use schedule',
      'Attempts include', 'Maximum attempts', 'Reasoning effort', 'Manage recurring', 'A fixed message', 'Next scheduled', 'crosses the approval']) expect(said).not.toContain(english);
  });

  it('asks for a decision in Romanian: the words around it change, the phrase and what is sent do not', async () => {
    const card = { ref: '0123456789ab', source: 'mcp', tool: 'mcp.sampling', agent: 'mcp:notes', title: 'cere un text', tier: 2, scope: ['prompt: salut'],
      scope_partial: null, review_elsewhere: null, expires_at: '2026-10-25T02:00:00Z', response: null };
    const sent = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ ok: true, action: { response: { answer: 'approved', surface: 'web' } } }),
      { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', sent);
    render(<ToolCardsInbox reply={{ tool_cards: [card], answered: [{ ...card, ref: 'old', response: { answer: 'expired' } }] }} />);
    const said = () => document.body.textContent!;
    expect(said()).toContain('CERERI DE INSTRUMENTE · 1 te așteaptă');
    expect(said()).toContain('expiră 25.10.2026, 04:00:00 · fără răspuns, nu rulează');
    expect(said()).toContain('a expirat fără răspuns · nu a rulat');
    fireEvent.click(screen.getByRole('button', { name: 'aprobă 0123456789ab' }));
    expect(said()).toContain('scrie APPROVE ca să confirmi');
    fireEvent.change(screen.getByLabelText('scrie APPROVE ca să aprobi 0123456789ab'), { target: { value: 'APROB' } });
    fireEvent.click(screen.getByText('confirmă aprobarea'));
    expect(sent).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('scrie APPROVE ca să aprobi 0123456789ab'), { target: { value: 'APPROVE' } });
    for (const english of ['approve once', 'deny', 'awaiting', 'TOOL REQUESTS', 'unanswered', 'to confirm', 'cancel', 'LAST ANSWERS']) expect(said()).not.toContain(english);
    fireEvent.click(screen.getByText('confirmă aprobarea'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('aprobată · din web'));
    expect(JSON.parse(String(sent.mock.calls[0][1]?.body))).toEqual({ approved: true });
    expect(answerLine({ answer: 'rejected', reason: 'nu' })).toBe('refuzată · “nu”');
  });

  it('shows a waiting task and its time limit in Romanian in the Decision Inbox', async () => {
    answer({ '/autonomy/tasks': { tasks: [{ id: 7, title: 'șterge un fișier', kind: 'fs.delete', risk_tier: 1, payload: {}, approval_deadline_at: '2026-10-25T02:00:00Z' }] } });
    render(<DecisionInboxPanel />);
    await screen.findByText('șterge un fișier');
    const said = document.body.textContent!;
    expect(said).toContain('Expiră fără răspuns: 25.10.2026, 04:00:00');
    expect(screen.getByPlaceholderText('Motivul hotărârii tale (opțional)')).toBeTruthy();
    for (const title of ['aprobă', 'refuză', 'amână', 'editează']) expect(screen.getByTitle(title)).toBeTruthy();
    for (const english of ['awaiting you', 'Expires', 'defer', 'preview', 'DECISION INBOX']) expect(said).not.toContain(english);
  });
});

it('follows a change of language without being opened again', async () => {
  answer({});
  render(<JobsPanel />);
  expect(screen.getByText('ARM A JOB')).toBeTruthy();
  document.documentElement.lang = 'ro';
  expect(await screen.findByText('PROGRAMEAZĂ O SARCINĂ')).toBeTruthy();
});

/** A date written past the clock follows the computer that shows the page. Numbers may still use toLocaleString. */
const PAST_THE_CLOCK = /toLocale(?:Date|Time)String\(|Intl\.DateTimeFormat|\.get(?:Hours|Minutes|Date|Day|Month|FullYear)\(\)|\.to(?:Date|Time)String\(\)|new Date\([^\n]*?\)\.toLocaleString\(|toISOString\(\)\.(?:slice|replace)|\b(?:at|when|date|day|now|clock)\.toLocaleString\(/;

/** A timestamp of the hub (`…_at`, `.timestamp`, `.slot`) written as it is stored, in UTC: put into the page or a text without
    a function that tells it, or cut to its first characters. A key, `dateTime` and a prop hand it on and are not read. */
const TELLS = /\b(?:show\w*|when|day|ago|time|span|age\w*|published|stamp|formatWhen|\w*Line|parse|isFinite|new Date|fmt\w*)\((?:[^()]|\([^()]*\))*\)/g;
const HANDED_ON = /\b(?:key|dateTime|data-[\w-]+|\w+At)=\{(?:[^{}]|\{[^{}]*\})*\}/g;
const CUT = /(?:_at|\bat|\bts|timestamp)\b[^;{}]{0,24}\.(?:slice\((?:0|5|11),|replace\('T')/;
const STAMP = /\.(?:\w*_at|timestamp|slot)\b(?!\s*(?:[=!<>&?:]|\)?\s*(?:&&|\?|[=!]==|[<>])))/;
function printsAStamp(line: string): boolean {
  if (/^\s*(?:\/\/|\*|\/\*)/.test(line)) return false;
  if (CUT.test(line.replace(/\.sort\(\([^)]*\) => [^)]*\)/g, ''))) return true;      // a place in a text, not a moment
  return [...line.replace(HANDED_ON, '').replace(TELLS, '').matchAll(/\{([^{}]*)\}/g)]
    .some(([, inside]) => STAMP.test(inside) && !/^\s*['"\w]+\??\s*:/.test(inside) && !/=>|;/.test(inside));
}

/** The clock itself, and the coach's cards, whose day is a number of days and not a moment. */
const ITS_OWN = ['clock.ts', 'panels/coach.tsx', 'api/schema.gen.ts',
  'signals/wire.ts',              // reads an answer into fields; what draws them tells the time
  'panels/system-update.tsx'];    // `interrupted_at` is the name of a step, not a moment

it('has no date that goes past it', () => {
  const root = join(__dirname, '..');
  const files = (folder: string): string[] => readdirSync(folder).flatMap((name) => {
    const path = join(folder, name);
    return statSync(path).isDirectory() ? (['test', 'workspace'].includes(name) ? [] : files(path)) : /\.tsx?$/.test(name) && !/\.test\./.test(name) ? [path] : [];
  });
  const found = files(root).filter((path) => !ITS_OWN.includes(relative(root, path))).flatMap((path) => readFileSync(path, 'utf-8').split('\n')
    .flatMap((line, n) => (PAST_THE_CLOCK.test(line) || printsAStamp(line) ? [`${relative(root, path)}:${n + 1} ${line.trim().slice(0, 100)}`] : [])));
  expect(found).toEqual([]);
});

it('knows a stored timestamp put straight into the page', () => {
  for (const raw of ['{job.last_run_at ? ` · ${job.last_run_at}` : \'\'}', '<time dateTime={row.slot}>{row.slot}</time>', "<Tag>{(meta && meta.generated_at) || '—'}</Tag>",
    "{String(doc.updated_at || '').slice(0, 16).replace('T', ' ')}", 'title={`pinned ${s.pinned_at}`}', "const when = (at: any) => at.slice(0, 16).replace('T', ' ');"]) expect(printsAStamp(raw), raw).toBe(true);
  for (const told of ['{showStamp(job.last_run_at)}', '<time dateTime={row.slot}>{showStamp(row.slot)}</time>', 'key={`${row.job_id}-${row.slot}`}', 'type Run = { started_at: string };',
    '{s.ended_at && <Tag>{showStamp(s.ended_at)}</Tag>}']) expect(printsAStamp(told), told).toBe(false);
});
