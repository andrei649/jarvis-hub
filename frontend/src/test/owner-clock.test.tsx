/* H284 — one clock for the page: the hub's time zone and the page's language, on a computer that is
   set to another zone, across the two nights on which the clock in Bucharest changes. */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import React from 'react';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { knownZones, momentOn, onOwnerClock, ownerZone, resetClock, sameDay, setClockLanguage, setOwnerZone, show, showDate, showDateTime,
  showHour } from '../clock';
import { formatWhen } from '../docket/text';
import { clockTime } from '../frame/kit/strings';
import { AuditAnchorsPanel } from '../gap';
import { dayTitle } from '../home/Home';
import { dayTitle as registerTitle } from '../home/day/DayRegister';
import { scheduleOf, untilWords } from '../home/day/schedule';
import { onceAt } from '../panels/jobs';
import { PaymentsPanel } from '../panels/payments';
import { expiryLine } from '../panels/tool-cards';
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
afterEach(() => { cleanup(); resetClock(); });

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
  beforeEach(() => setClockLanguage('ro'));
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
    expect(formatWhen(before + 2 * 60_000, 'ro', { now: now.getTime() })).toBe('00:01');
    expect(showDateTime(now)).toBe('25.10.2026, 03:30:00');
    expect(expiryLine('2026-10-25T02:00:00Z')).toBe('expires 25.10.2026, 04:00:00 · unanswered, it does not run');
    expect(onceAt({ run_at: '2026-10-25T07:00:00+00:00' })).toBe('once at 2026-10-25 09:00');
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

/** A date written past the clock follows the computer that shows the page. Numbers may still use toLocaleString. */
const PAST_THE_CLOCK = /toLocale(?:Date|Time)String\(|Intl\.DateTimeFormat|\.get(?:Hours|Minutes|Date|Day|Month|FullYear)\(\)|\.to(?:Date|Time)String\(\)|new Date\([^\n]*?\)\.toLocaleString\(|toISOString\(\)\.(?:slice|replace)|\b(?:at|when|date|day|now|clock)\.toLocaleString\(/;

/** The clock itself, and the coach's cards, whose day is a number of days and not a moment. */
const ITS_OWN = ['clock.ts', 'panels/coach.tsx'];

it('has no date that goes past it', () => {
  const root = join(__dirname, '..');
  const files = (folder: string): string[] => readdirSync(folder).flatMap((name) => {
    const path = join(folder, name);
    return statSync(path).isDirectory() ? (['test', 'workspace'].includes(name) ? [] : files(path)) : /\.tsx?$/.test(name) && !/\.test\./.test(name) ? [path] : [];
  });
  const found = files(root).filter((path) => !ITS_OWN.includes(relative(root, path))).flatMap((path) => readFileSync(path, 'utf-8').split('\n')
    .flatMap((line, n) => (PAST_THE_CLOCK.test(line) ? [`${relative(root, path)}:${n + 1} ${line.trim().slice(0, 100)}`] : [])));
  expect(found).toEqual([]);
});
