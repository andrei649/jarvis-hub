/* AUD-15: the server stops answering while a Workspace page is read. The page says so after 30 seconds
   and has a button that asks again; it neither loads for ever nor claims that there is nothing. */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { READ_LIMIT_MS } from '../api/read-limit';
import { renderApp } from './test/render';
import { DEPARTMENTS, makeUser, mockFetch, shellRoutes, signedIn, type RouteHandler } from './test/mockApi';

const LATE = 'Serverul nu a răspuns la timp. Încearcă din nou.';
const AGAIN = 'Încearcă din nou';
const NOW = Date.now() / 1000;
const REPORT = {
  id: 3, department_id: 1, name: 'Raport lunar', instructions: 'Rezumă contractele.', document_ids: [5],
  schedule_kind: 'manual', schedule_time: null, schedule_weekday: null, timezone: 'Europe/Bucharest',
  delivery_emails: [], delivery_status: 'none', owner_id: 1, active: true, next_run_at: null, last_run_at: null,
  created_at: NOW, updated_at: NOW, last_run: null, can_edit: true, can_run: true,
};
const DOC = {
  id: 5, title: 'Contract cadru', filename: 'c.pdf', mime: 'application/pdf', size_bytes: 1, department_id: 1, visibility: 'department',
  status: 'ready', error: null, page_count: 1, chunk_count: 1, uploader: null, created_at: NOW, can_delete: false, can_reindex: false, can_publish: false,
};

/** The routes named in `mute` never answer until `speak()`. */
function boot(path: string, mute: string[], routes: Record<string, RouteHandler> = {}) {
  let silent = true;
  const all: Record<string, RouteHandler> = {
    'GET /api/workspace/session': signedIn(makeUser({ role: 'member' })), ...shellRoutes(),
    'GET /api/workspace/reports': { reports: [REPORT] }, 'GET /api/workspace/reports/3': REPORT, 'GET /api/workspace/reports/3/runs': { runs: [] },
    'GET /api/workspace/documents': { documents: [DOC] }, 'GET /api/workspace/approvals/eligible': { count: 1, smtp_configured: true }, ...routes,
  };
  for (const route of mute) { const told = all[route]; all[route] = () => (silent ? new Promise(() => {}) : told); }
  mockFetch(all);
  renderApp(path);
  return () => { silent = false; };
}
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }); });
afterEach(() => { vi.useRealTimers(); });

it('the first read of all brings the screen that asks again', async () => {
  const speak = boot('/workspace/reports', ['GET /api/workspace/session']);
  await pass(READ_LIMIT_MS);
  const again = await screen.findByRole('button', { name: AGAIN });
  speak();
  fireEvent.click(again);
  expect(await screen.findByText('Raport lunar')).toBeTruthy();
});

it('a list says it, and arrives when asked again', async () => {
  const speak = boot('/workspace/reports', ['GET /api/workspace/reports']);
  await screen.findByRole('heading', { level: 1 });
  expect(screen.queryByText(LATE)).toBeNull();
  await pass(READ_LIMIT_MS);
  const notice = (await screen.findByText(LATE)).closest('.ws-notice') as HTMLElement;
  speak();
  fireEvent.click(within(notice).getByRole('button', { name: AGAIN }));
  expect(await screen.findByText('Raport lunar')).toBeTruthy();
  expect(screen.queryByText(LATE)).toBeNull();
});

it('the documents of a report say it in their own place', async () => {
  const speak = boot('/workspace/reports/3', ['GET /api/workspace/documents']);
  await screen.findByRole('heading', { level: 1, name: 'Raport lunar' });
  await pass(READ_LIMIT_MS);
  const alert = await screen.findByText(LATE);
  speak();
  fireEvent.click(within(alert.parentElement!).getByRole('button', { name: AGAIN }));
  expect(await screen.findByText('Contract cadru')).toBeTruthy();
});

it('departments that did not arrive are not "no department"', async () => {
  const session = { ...signedIn(makeUser({ role: 'member' })), departments: [] };
  const speak = boot('/workspace/assistant', ['GET /api/workspace/departments'], { 'GET /api/workspace/session': session, 'GET /api/workspace/conversations': { conversations: [] } });
  await screen.findByRole('navigation', { name: /./ }).catch(() => null);
  await pass(READ_LIMIT_MS);
  expect((await screen.findAllByText(LATE)).length).toBeGreaterThan(1);
  expect(screen.queryByText(/niciun departament/i)).toBeNull();
  speak();
  fireEvent.click(screen.getAllByRole('button', { name: AGAIN })[0]);
  await waitFor(() => expect(screen.queryByText(LATE)).toBeNull());
  expect((await screen.findAllByText(DEPARTMENTS[0].name)).length).toBeGreaterThan(0);
});
