// @ts-nocheck
/* H047 — the Usage page says how often each tool failed, on which days, and whether the records
   the figures are read from are being kept. H143 — it shows tokens and cost by period, with where
   the counts come from and what is not certain. */
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConsolePanel } from '../gap';

let answer, asked;
afterEach(() => { document.documentElement.lang = 'en'; });
beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner');
  asked = [];
  global.fetch = vi.fn(async (url) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    if (path.startsWith('/api/analytics/insights')) asked.push(path);
    const body = path.startsWith('/api/analytics/insights') ? answer(Number(new URL(path, 'http://x').searchParams.get('days'))) : {};
    return { ok: true, status: 200, headers: new Headers(), json: async () => body, clone() { return this; } };
  });
});

const ended = (ok, failed, waiting = 0) => ({ calls: ok + failed, failed, waiting, repeated: 0, failure_rate: ok + failed ? failed / (ok + failed) : null });
const TOOLS = {
  ...ended(198, 2, 3), counted_since: '2026-12-20T08:00:00+00:00',
  by_tool: [
    { tool: 'file_read', ...ended(190, 1), last_failed: '2026-12-26', reasons: [{ reason: 'file_not_found', count: 1 }] },
    { tool: 'web_fetch', ...ended(8, 1), last_failed: '2026-12-27', reasons: [{ reason: 'tool_timeout', count: 1 }] },
    { tool: 'terminal_run', ...ended(0, 0, 3), last_failed: null, reasons: [] },
  ],
  by_day: [{ day: '2026-12-25', recorded: false, ...ended(0, 0) }, { day: '2026-12-26', recorded: true, ...ended(100, 1) }, { day: '2026-12-27', recorded: true, ...ended(98, 1) }],
};
const record = (name, more = {}) => ({ name, status: 'ok', kept: 'disk', since: null, last: null, detail: '', ...more });
const insights = (days, more = {}) => ({
  days, from: '2026-11-28', to: '2026-12-27', missing: [], usage: null, by_model: null, by_day: null, chats: null, tools: null, activity: null,
  agents: [], skills: [], learned: null, tool_outcomes: TOOLS, monitoring: { status: 'ok', exported: false, records: [record('cost_ledger'), record('tool_outcomes')] }, ...more,
});
const names = (table) => within(table).getAllByRole('row').slice(1).map((row) => row.querySelector('td').textContent);

it('shows how often each tool failed, why and on which day, and sorts by the failure rate', async () => {
  answer = (days) => insights(days);
  render(<ConsolePanel panelId="usage" />);
  const part = await screen.findByRole('region', { name: 'Tool failures' });
  expect(part.textContent).toContain('2 of 200 tool calls failed (1.0%). 3 more waited for your approval and count as neither.');
  expect(within(part).getByRole('img').getAttribute('aria-label')).toContain('Failed tool calls by day. Most: 2026-12-26, 1 of 101 calls failed');
  const table = within(part).getByRole('table', { name: 'How the calls of each tool ended' });
  expect(names(table)).toEqual(['file_read', 'web_fetch', 'terminal_run']);
  expect(table.textContent).toContain('0.5%');                   // not rounded to 0%
  expect(table.textContent).toContain('2026-12-27: tool_timeout (1)');
  expect(table.textContent).toContain('none ended');             // a held call has no failure rate
  const rate = within(table).getByRole('button', { name: /Failure rate/ });
  fireEvent.click(rate);
  expect(names(table)).toEqual(['web_fetch', 'file_read', 'terminal_run']);
  expect(rate.closest('th').getAttribute('aria-sort')).toBe('descending');
  fireEvent.click(rate);
  expect(names(table)).toEqual(['file_read', 'web_fetch', 'terminal_run']);   // what is not known stays last
  expect(rate.closest('th').getAttribute('aria-sort')).toBe('ascending');
});

it('says which record is not being kept and what to do, and shows no figure for it', async () => {
  answer = (days) => insights(days, { missing: ['tool_outcomes'], tool_outcomes: null, monitoring: { status: 'degraded', exported: false, records: [
    record('cost_ledger'), record('tool_outcomes', { status: 'degraded', detail: 'tool_stats.json in the data folder is damaged. Move it away and counting starts again' })] } });
  render(<ConsolePanel panelId="usage" />);
  const part = await screen.findByRole('region', { name: 'Monitoring' });
  expect(within(part).getByRole('alert').textContent).toBe('Needs a look: How tool calls ended.');
  expect(part.textContent).toContain('Move it away and counting starts again');
  expect(part.textContent).toContain('Cost ledger: working');
  expect(screen.getByText(/^Not read: how tool calls ended\./)).toBeTruthy();
  expect(screen.queryByRole('region', { name: 'Tool failures' })).toBeNull();
});

it('says that nothing was counted yet instead of a rate of zero', async () => {
  answer = (days) => insights(days, { tool_outcomes: { ...ended(0, 0), counted_since: null, by_tool: [], by_day: [] } });
  render(<ConsolePanel panelId="usage" />);
  const part = await screen.findByRole('region', { name: 'Tool failures' });
  expect(part.textContent).toContain('No tool call has ended since counting began.');
  expect(part.textContent).not.toContain('%');
});

const counted = (provider, estimated, unknown, input, output, cost, more = {}) => ({ calls: provider + estimated + unknown, provider_usage_calls: provider,
  estimated_calls: estimated, usage_source_unknown_calls: unknown, input_tokens: input, output_tokens: output, cost_usd: cost, unpriced_calls: 0, unmeasured_calls: 0, legacy_usd: 0, ...more });
const dated = (day, local, cloud, row, more = {}) => ({ day, recorded: true, tokens_recorded: true, tokens_by_place: { local, cloud, unknown: 0 }, ...row, ...more });
const PERIOD = {
  tool_outcomes: null,
  usage: counted(8, 1, 1, 9000, 900, 1.5, { unpriced_calls: 1, unmeasured_calls: 2, legacy_usd: 0.75, recorded_days: 4, days_without_tokens: 1 }),
  cloud_requests: { requests: 7, cost_usd: 0.5, unconfirmed_requests: 1, unconfirmed_usd: 0.25, unpriced_requests: 0, charged_requests: 2 },
  by_day: [
    dated('2026-12-20', 0, 0, counted(0, 0, 0, 0, 0, 0.75, { legacy_usd: 0.75 }), { tokens_recorded: false }),
    dated('2026-12-23', 0, 0, counted(0, 0, 0, 0, 0, 0), { recorded: false, tokens_recorded: false }),
    dated('2026-12-25', 100, 5000, counted(4, 0, 0, 5000, 100, 0.7)),
    dated('2026-12-26', 3000, 0, counted(0, 1, 1, 2700, 300, 0)),
    dated('2026-12-27', 1800, 0, counted(4, 0, 0, 1300, 500, 0.05, { unpriced_calls: 1 })),
  ],
  by_model: [
    { route: 'local', model: 'qwen', locality: 'local', ...counted(4, 1, 1, 4000, 800, 0) },
    { route: 'cloud-claude', model: 'claude-sonnet-5', locality: 'cloud', ...counted(4, 0, 0, 5000, 100, 0.75) },
  ],
};
const column = (table, index) => within(table).getAllByRole('row').slice(1).map((row) => row.querySelectorAll('td')[index].textContent);

it('switches between 7, 30 and 90 days and never shows one period under the name of another', async () => {
  let release;
  const waits = new Promise((done) => { release = done; });
  answer = (days) => insights(days, { ...PERIOD, usage: { ...PERIOD.usage, input_tokens: days * 1000 } });
  render(<ConsolePanel panelId="usage" />);
  const period = await screen.findByLabelText('period');
  expect([...period.options].map((option) => option.textContent)).toEqual(['last 7 days', 'last 30 days', 'last 90 days', 'last 365 days']);
  expect((await screen.findByRole('region', { name: 'Models and cost' })).textContent).toContain('30,000 in');
  const real = global.fetch;
  global.fetch = vi.fn(async (url) => { if (String(url).includes('days=90')) await waits; return real(url); });
  fireEvent.change(period, { target: { value: '90' } });
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Models and cost' })).toBeNull());   // still loading
  release();
  expect((await screen.findByRole('region', { name: 'Models and cost' })).textContent).toContain('90,000 in');
  expect(asked).toEqual(['/api/analytics/insights?days=30', '/api/analytics/insights?days=90']);
});

it('names where the counts come from and everything the figures do not cover', async () => {
  answer = (days) => insights(days, PERIOD);
  render(<ConsolePanel panelId="usage" />);
  const text = (await screen.findByRole('region', { name: 'How certain these figures are' })).textContent;
  expect(text).toContain('80% of the calls carry the provider’s own token count (8 of 10). Counted here instead, as an estimate: 1. Source not kept: 1.');
  expect(text).toContain('it is not an invoice');
  expect(text).toContain('1 call ran on a model without a known price; the cost does not cover them.');
  expect(text).toContain('2 calls ended before the provider said what they used.');
  expect(text).toContain('$0.75 of it is from days that were kept as an amount only.');
  expect(text).toContain('26 days of 30 have no record');
  expect(text).toContain('By the cloud providers’ own counts, request by request: $0.50 for 7 requests. For 2 the provider said the charge itself. 1 request is not confirmed and can add up to $0.25.');
});

it('lists each day and model with its source, sorts them, and never shows an unknown count as zero', async () => {
  answer = (days) => insights(days, PERIOD);
  render(<ConsolePanel panelId="usage" />);
  const byDay = await screen.findByRole('table', { name: 'Tokens and cost by day' });
  expect(column(byDay, 0)).toEqual(['2026-12-27', '2026-12-26', '2026-12-25', '2026-12-20']);      // the unrecorded day is no row of zeros
  expect(column(byDay, 2)).toEqual(['1,300 / 500', '2,700 / 300', '5,000 / 100', 'not recorded']);
  expect(column(byDay, 4)).toEqual(['provider’s own count', '1 estimated here · 1 source not known', 'provider’s own count', 'not recorded']);
  expect(column(byDay, 3)[0]).toBe('$0.05 · 1 unpriced');
  fireEvent.click(within(byDay).getByRole('button', { name: /Tokens in/ }));
  expect(column(byDay, 0)).toEqual(['2026-12-25', '2026-12-26', '2026-12-27', '2026-12-20']);
  fireEvent.click(within(byDay).getByRole('button', { name: /Tokens in/ }));
  expect(column(byDay, 0)).toEqual(['2026-12-27', '2026-12-26', '2026-12-25', '2026-12-20']);
  const byModel = screen.getByRole('table', { name: 'Tokens and cost by model' });
  expect(column(byModel, 0)).toEqual(['qwen', 'claude-sonnet-5']);
  fireEvent.click(within(byModel).getByRole('button', { name: /Cost/ }));
  expect(column(byModel, 0)).toEqual(['claude-sonnet-5', 'qwen']);
  const bars = screen.getByRole('img', { name: 'Tokens by day. Most: 2026-12-25, 5,100 tokens.' });
  expect([...bars.children].map((bar) => bar.getAttribute('title'))).toEqual(['2026-12-20: tokens not recorded', '2026-12-23: nothing recorded',
    '2026-12-25: 100 on this computer or your network, 5,000 in the cloud', '2026-12-26: 3,000 on this computer or your network', '2026-12-27: 1,800 on this computer or your network']);
});

it('says the figures, their certainty and the monitoring in Romanian on a Romanian page (H284)', async () => {
  document.documentElement.lang = 'ro';
  answer = (days) => insights(days, { ...PERIOD, tool_outcomes: TOOLS, monitoring: { status: 'degraded', exported: false,
    records: [record('cost_ledger'), record('tool_outcomes', { status: 'degraded' })] } });
  render(<ConsolePanel panelId="usage" />);
  const certain = (await screen.findByRole('region', { name: 'Cât de sigure sunt aceste cifre' })).textContent;
  expect(certain).toContain('80% din apeluri au jetoanele numărate chiar de furnizor (8 din 10). Numărate aici, ca estimare: 1.');
  expect(certain).toContain('26 de zile din 30 nu au înregistrări');
  expect(certain).toContain('$0.50 pentru 7 cereri. Pentru 2, furnizorul a spus chiar el suma. 1 cerere fără confirmare, care poate adăuga până la $0.25.');
  const byDay = screen.getByRole('table', { name: 'Jetoane și cost pe zile' });
  expect(column(byDay, 4)).toEqual(['numărate de furnizor', '1 estimate aici · 1 cu sursă necunoscută', 'numărate de furnizor', 'neînregistrat']);
  const failures = screen.getByRole('region', { name: 'Eșecuri ale uneltelor' });
  expect(failures.textContent).toContain('2 din 200 de apeluri de unelte au eșuat (1.0%). Încă 3 au așteptat aprobarea ta');
  expect(within(failures).getAllByRole('columnheader').map((head) => head.textContent.replace(/ [↓↑]$/, ''))).toEqual(['Unealtă', 'Apeluri', 'Eșuate', 'Rata de eșec', 'Ultimul eșec și motivul']);
  expect(within(screen.getByRole('region', { name: 'Monitorizare' })).getByRole('alert').textContent).toBe('De verificat: Cum s-au încheiat apelurile de unelte.');
});
