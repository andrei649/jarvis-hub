// @ts-nocheck
/* H286 — the Usage page shows what one answer may spend, as the hub enforces it. */
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { ConsolePanel } from '../gap';

const row = (id, scope, label, unit, value, more = {}) => ({ id, scope, label, unit, value, none: '', then: 'The answer ends.', source: 'default', setting: `x.${id}`, set_to: null, ...more });
let limits;
beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner');
  limits = [
    row('time', 'answer', 'Time for one answer', 'seconds', 3600, { source: 'setting', set_to: 99999 }),
    row('cost', 'answer', 'Money for one answer on cloud models', 'USD', 0, { none: 'only the daily limit' }),
    row('retries', 'answer', 'Times a failed cloud request is sent again', 'tries', 2, { source: 'fixed', setting: null }),
    row('sub_agent_time', 'sub_agent', 'Time for one sub-agent', 'seconds', null, { source: 'unknown' }),
    row('cost_today', 'day', 'Money for cloud models in one UTC day', 'USD', 1.5),
  ];
  global.fetch = vi.fn(async (url) => {
    const body = String(url).includes('/api/analytics/turn-limits') ? { limits } : {};
    return { ok: true, status: 200, headers: new Headers(), json: async () => body, clone() { return this; } };
  });
});
afterEach(() => { document.documentElement.lang = 'en'; });

it('shows each limit with its value, where it comes from and what happens at it', async () => {
  render(<ConsolePanel panelId="usage" />);
  const answer = await screen.findByRole('region', { name: 'One answer' });
  const text = (id) => document.querySelector(`[data-limit="${id}"]`).textContent;
  expect(text('time')).toContain('3,600 seconds');
  expect(text('time')).toContain('x.time, set by you (set to 99,999)');
  expect(text('cost')).toContain('only the daily limit');
  expect(text('retries')).toContain('2 tries');
  expect(text('retries')).not.toContain('as shipped');
  expect(text('cost_today')).toContain('$1.50');
  expect(within(answer).queryByText('Time for one sub-agent')).toBeNull();
});

it('names a limit it could not read, and never as no limit', async () => {
  render(<ConsolePanel panelId="usage" />);
  await screen.findByRole('region', { name: 'Its sub-agents' });
  const text = document.querySelector('[data-limit="sub_agent_time"]').textContent;
  expect(text).toContain('unknown: it could not be read');
  expect(text).not.toContain('no limit');
});
