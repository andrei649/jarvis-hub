/** The page Heartbeats shows when each agent's round runs next, and what the checks of the last one, or of one that
    the owner runs now, said, and why nothing was said or sent. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { resetClock, setClockLanguage, setOwnerZone } from '../clock';
import { ConsolePanel } from '../gap';

let answer: Record<string, unknown>;
let beats: Record<string, unknown>[];
let rounds: { status: number; body: unknown };
let asked: { url: string; token: string | null }[];
const reply = (url: string) => {
  if (url.endsWith('/heartbeat/jarvis/run')) return { agent_id: 'jarvis', ...answer };
  return url.endsWith('/heartbeat/last') ? rounds.body : { scheduler_running: true, heartbeats: beats.filter((beat) => beat.next_run), stopped: beats.filter((beat) => !beat.next_run), blocked: [] };
};
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.admin_token', 'adm');
  beats = [{ agent_id: 'jarvis', next_run: null, trigger: 'cron:0 7 * * *' }];
  rounds = { status: 200, body: { rounds: {} } };
  asked = [];
  setOwnerZone('Europe/Bucharest');
  setClockLanguage('en');
  vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    asked.push({ url: String(url), token: new Headers(init?.headers).get('X-Admin-Token') });
    return new Response(JSON.stringify(reply(String(url))), {
      status: String(url).endsWith('/heartbeat/last') ? rounds.status : 200, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); resetClock(); });

it.each([
  [{ status: 'executed', result: 'Jarvis heartbeat: [OK] Run security scan: Security status: OK' }, /Security status: OK/],
  [{ status: 'executed', result: '' }, /nothing to check, or it is turned off/],
  [{ status: 'skipped', result: '' }, /stopped or paused/],
  [{ status: 'failed', result: '' }, /did not finish/],
])('shows what a round said: %o', async (said, shown) => {
  answer = said;
  render(<ConsolePanel panelId="heartbeat" />);
  fireEvent.click(await screen.findByTitle('run once now'));
  expect((await screen.findByRole('status')).textContent).toMatch(shown);
});

it('shows a scheduled heartbeat with its next run and not as stopped, and each of them', async () => {
  beats = [{ agent_id: 'jarvis', next_run: '2026-12-29T05:00:12+00:00', trigger: 'cron[hour=\'7\', minute=\'0\']' },
    { agent_id: 'steve', next_run: null, trigger: 'cron:0 */2 * * *' },
    ...Array.from({ length: 12 }, (_, i) => ({ agent_id: `extra-${i}`, next_run: '2026-12-29T05:00:12+00:00', trigger: 'interval' }))];
  render(<ConsolePanel panelId="heartbeat" />);
  const row = (await screen.findByText('jarvis')).parentElement as HTMLElement;
  expect(row.textContent).toContain('scheduled');
  expect(row.textContent).not.toContain('stopped');
  expect(row.textContent).toContain('next 29/12/2026, 07:00:12');
  expect(within(row).getByTitle('stop schedule')).toBeTruthy();
  const stopped = screen.getByText('steve').parentElement as HTMLElement;
  expect(stopped.textContent).toContain('stopped');
  expect(stopped.textContent).toContain('cron:0 */2 * * *');
  expect(within(stopped).getByTitle('start schedule')).toBeTruthy();
  expect(screen.getByText('extra-11')).toBeTruthy();
});

it.each([
  [{ status: 'executed', delivery: 'sent', result: 'Jarvis heartbeat: [OK] Fetch today calendar agenda: Dentist' }, 'sent to you', /Dentist/],
  [{ status: 'executed', delivery: 'quiet', result: 'Jarvis heartbeat: [OK] x: Dentist' }, 'not sent: quiet hours', /Dentist/],
  [{ status: 'executed', delivery: 'stopped', result: 'Jarvis heartbeat: [OK] x: Dentist' }, 'not sent: the emergency stop is on', /Dentist/],
  [{ status: 'executed', delivery: 'failed', result: 'Jarvis heartbeat: [OK] x: y', problems: ['telegram: no owner chat is configured'] },
    'not sent everywhere: telegram: no owner chat is configured', /x: y/],
  [{ status: 'skipped', delivery: '', result: '' }, 'last 28/12/2026, 07:00:20', /stopped or paused/],
])('shows what the last round said and what became of it: %o', async (round, became, said) => {
  rounds.body = { rounds: { jarvis: { at: '2026-12-28T05:00:20+00:00', problems: [], ...round } } };
  render(<ConsolePanel panelId="heartbeat" />);
  const summary = await screen.findByText(/^last 28\/12\/2026/);
  expect(summary.textContent).toContain(became);
  expect(summary.parentElement?.textContent).toMatch(said);
  expect(asked.find((call) => call.url.endsWith('/heartbeat/last'))?.token).toBe('adm');
});

it('says when the last rounds are not for this reader, and when there was none', async () => {
  render(<ConsolePanel panelId="heartbeat" />);
  expect(await screen.findByText('No round was made since Nerva started.')).toBeTruthy();
  cleanup();
  rounds = { status: 403, body: { detail: 'admin only' } };
  render(<ConsolePanel panelId="heartbeat" />);
  expect(await screen.findByText('What the last rounds said is shown to the owner only.')).toBeTruthy();
  expect(await screen.findByText('jarvis')).toBeTruthy();
});
