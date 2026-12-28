/** The page Heartbeats shows what the checks of a round said when the owner runs one, and why nothing was said. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { ConsolePanel } from '../gap';

let answer: Record<string, unknown>;
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.admin_token', 'adm');
  vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL) => new Response(JSON.stringify(
    String(url).endsWith('/heartbeat/jarvis/run') ? { agent_id: 'jarvis', ...answer }
      : { scheduler_running: true, heartbeats: [{ agent_id: 'jarvis', next_run: null, trigger: 'cron' }], blocked: [] }),
  { status: 200, headers: { 'Content-Type': 'application/json' } })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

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
