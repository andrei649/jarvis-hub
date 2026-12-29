/* H580: the files of an end frame stand under the reply they came with, and a job's run shows its own. */
import React from 'react';
import { webcrypto } from 'node:crypto';
import { render, screen, cleanup, fireEvent, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { composerField, composerSend } from '../home/talk/test-support';
import { JobsPanel } from '../panels/jobs';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const frame = (o: any) => `data: ${JSON.stringify(o)}\n\n`;
const PICTURE = { id: `at-${'1'.repeat(32)}`, name: 'chart.png', mime: 'image/png', size: 2048 };
const REPORT = { id: `at-${'2'.repeat(32)}`, name: 'report.pdf', mime: 'application/pdf', size: 45 };
const RUN = { id: 7, job_id: 'job_1', status: 'ok', started_at: '2026-12-01T09:00:00Z', summary: 'The weekly report.', attachments: [REPORT] };

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto);
  localStorage.clear(); sessionStorage.clear(); history.replaceState(null, '', '/v2/chat');
  URL.createObjectURL = vi.fn(() => 'blob:kept') as any; URL.revokeObjectURL = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/chat/stream') return new Response(frame({ type: 'start', agent: 'jarvis' })
      + frame({ type: 'token', text: 'Here is' })
      + frame({ type: 'end', text: 'Here is the chart.', agent: 'jarvis', attachments: [PICTURE, REPORT],
        notices: [{ code: 'attachment_refused', text: 'Attachment 3 was not sent: it does not exist.' }] }));
    if (path.startsWith('/api/chat/attachments/')) return new Response('bytes');
    if (path.startsWith('/autonomy/tasks')) return new Response(JSON.stringify({ tasks: [], groups: [] }));
    if (path.startsWith('/api/jobs/runs')) return new Response(JSON.stringify({ runs: [RUN], next_before: null }));
    if (path.startsWith('/api/jobs/inbox')) return new Response(JSON.stringify({ unread_count: 1, items: [{ ...RUN, run_id: 7, unread: true }] }));
    if (path.startsWith('/api/jobs')) return new Response(JSON.stringify({ jobs: [] }));
    return new Response(JSON.stringify({ configured: false, revision: '0', preferences: {} }));
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('shows the picture and the document of a reply under it, and why the third file is missing', async () => {
  render(<App />);
  await waitFor(() => expect(document.querySelector('[data-composer]')).toBeTruthy());
  fireEvent.change(composerField(), { target: { value: 'draw it' } });
  fireEvent.click(composerSend());
  const reply = (await screen.findByText('Here is the chart.')).closest('[data-turn="reply"]') as HTMLElement;
  expect((await within(reply).findByRole('img', { name: 'chart.png' })).getAttribute('src')).toBe('blob:kept');
  expect(within(reply).getByRole('button', { name: 'Save report.pdf' })).toBeTruthy();
  expect(document.body.textContent).toContain('Attachment 3 was not sent: it does not exist.');
});

it('offers the files of a scheduled run where the run is read', async () => {
  localStorage.setItem('hud.admin_token', 'owner');
  render(<JobsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'recent runs' }));
  const runs = await screen.findByRole('region', { name: 'cross-job recent runs' });
  expect(await within(runs).findByRole('button', { name: 'Save report.pdf' })).toBeTruthy();
});
