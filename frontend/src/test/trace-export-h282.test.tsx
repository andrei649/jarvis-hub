// @ts-nocheck
/* H282 — the Usage page says where the traces of turns go when the owner exports them, and saves
   the turns of fourteen days as a file. */
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { ConsolePanel } from '../gap';

let monitoring, asked;
const record = (name, more = {}) => ({ name, status: 'ok', kept: 'disk', since: null, last: null, detail: '', ...more });

beforeEach(() => {
  asked = [];
  monitoring = { status: 'ok', exported: false, exported_to: '', records: [record('trace_history'), record('trace_export', { detail: 'Off. No trace is sent to a collector' })] };
  global.fetch = vi.fn(async (url) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const body = path.startsWith('/api/analytics/insights') ? { days: 30, from: '2026-11-28', to: '2026-12-27', missing: [], usage: null, by_model: null, by_day: null,
      chats: null, tools: null, activity: null, agents: [], skills: [], learned: null, tool_outcomes: null, monitoring } : {};
    return { ok: true, status: 200, headers: new Headers(), json: async () => body, clone() { return this; } };
  });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click() { asked.push(this.getAttribute('href')); });
});
afterEach(() => { vi.restoreAllMocks(); localStorage.clear(); });

it('says that nothing is sent as shipped, and saves the turns as a file', async () => {
  render(<ConsolePanel panelId="usage" />);
  const part = await screen.findByRole('region', { name: 'Monitoring' });
  expect(part.textContent).toContain('Nerva sends its measurements to no collector.');
  expect(part.textContent).toContain('History of turns: working');
  fireEvent.click(screen.getByRole('button', { name: 'download the traces of 14 days' }));
  expect((await screen.findByText(/The browser saves the file/)).textContent).toContain('Nothing was sent anywhere else.');
  expect(asked).toHaveLength(1);
  expect(asked[0]).toContain('/api/admin/traces/export?days=14');
});

it('names the collector while traces are sent, and no longer says that none is', async () => {
  monitoring = { ...monitoring, exported: true, exported_to: 'collector.example' };
  render(<ConsolePanel panelId="usage" />);
  const part = await screen.findByRole('region', { name: 'Monitoring' });
  expect(part.textContent).toContain('except the traces of turns. They go to collector.example');
  expect(part.textContent).not.toContain('to no collector');
});
