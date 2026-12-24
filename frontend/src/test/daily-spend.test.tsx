import React from 'react';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DailySpend } from '../panels/daily-spend';

const today = { ok: true, today: '2026-12-09', day: '2026-12-09', days: ['2026-12-09', '2026-12-08'],
  recorded: true, cost_usd: 2.5, legacy_usd: 0.5, unpriced_calls: 1, unmeasured_calls: 2,
  rows: [{ route: 'chat', model: 'gpt-test', locality: 'cloud', calls: 2, input_tokens: 100,
    output_tokens: 30, cost_usd: 2, unpriced_calls: 1, provider_usage_calls: 1,
    estimated_calls: 1, usage_source_unknown_calls: 0 }], cap_usd: 5, today_usd: 2.5,
  cap_reached: false };

beforeEach(() => {
  document.documentElement.lang = 'en';
  global.fetch = vi.fn(async (url) => ({ ok: true, status: 200,
    json: async () => String(url).includes('day=2026-12-08')
      ? { ...today, day: '2026-12-08', recorded: false, cost_usd: 0, legacy_usd: 0,
          unpriced_calls: 0, unmeasured_calls: 0, rows: [] } : today } as Response));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('DailySpend', () => {
  it('shows UTC estimates, gaps, cap meaning, and a private comparison', async () => {
    render(<DailySpend />);
    await screen.findByText('$2.50');
    const region = screen.getByRole('region', { name: 'Daily spend' });
    expect(region.textContent).toContain('Estimated total $2.50');
    expect(region.textContent).toContain('1 call without a price');
    expect(region.textContent).toContain('2 calls without measured usage');
    expect(region.textContent).toContain('Older recorded spend without route details $0.50');
    expect(region.textContent).toContain('Daily cap $5.00');
    expect(region.textContent).toContain('recorded estimates before supported routing');
    expect(region.textContent).toContain('1 provider reported · 1 estimated · 0 unknown');
    fireEvent.change(screen.getByRole('spinbutton', { name: /Actual amount/ }), { target: { value: '3' } });
    expect(screen.getByText(/Actual amount is \$0\.50 above the selected estimate/)).toBeTruthy();
    fireEvent.change(screen.getByRole('combobox', { name: /Compare with/ }), {
      target: { value: screen.getByRole('option', { name: 'chat · gpt-test · Cloud' }).getAttribute('value') },
    });
    expect(screen.getByRole('spinbutton', { name: /Actual amount/ })).toHaveProperty('value', '');
    fireEvent.change(screen.getByRole('spinbutton', { name: /Actual amount/ }), { target: { value: '3' } });
    expect(screen.getByText(/Actual amount is \$1\.00 above the selected estimate/)).toBeTruthy();
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });

  it('shows what the provider read from its cache, and nothing about a cache where it reported none', async () => {
    const counts = { cache_read_tokens: 60, cache_write_tokens: 25 };
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ...today,
      rows: [{ ...today.rows[0], model: 'claude-test', ...counts }, today.rows[0]] }) } as Response));
    render(<DailySpend />);
    const [, claude, other] = await screen.findAllByRole('row');
    expect(claude.textContent).toContain('100 / 30of the tokens in: 60 read from the provider’s cache · 25 written to it');
    expect(other.textContent).not.toContain('cache');
  });

  it('resets comparison on UTC day change and reports an unrecorded day', async () => {
    render(<DailySpend />);
    await screen.findByText('$2.50');
    fireEvent.change(screen.getByRole('spinbutton', { name: /Actual amount/ }), { target: { value: '3' } });
    fireEvent.change(screen.getByRole('combobox', { name: /UTC day/ }), { target: { value: '2026-12-08' } });
    await waitFor(() => expect(screen.getByText(/No recorded spend for this UTC day/)).toBeTruthy());
    fireEvent.change(screen.getByRole('combobox', { name: /UTC day/ }), { target: { value: '' } });
    await screen.findByText('$2.50');
    expect(screen.getByRole('spinbutton', { name: /Actual amount/ })).toHaveProperty('value', '');
    expect(vi.mocked(global.fetch).mock.calls[1][0]).toContain('/api/llm/daily-spend?day=2026-12-08');
  });

  it('reports an unavailable ledger and follows the active language', async () => {
    global.fetch = vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) } as Response));
    document.documentElement.lang = 'ro';
    render(<DailySpend />);
    expect(await screen.findByText(/Cheltuielile zilnice nu sunt disponibile/)).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Zi UTC' })).toBeTruthy();
  });

  it('explains a hold for missing prices even when looking at an earlier day', async () => {
    global.fetch = vi.fn(async () => ({ ok: true, status: 200,
      json: async () => ({ ...today, today_unpriced_calls: 1 }) } as Response));
    render(<DailySpend />);
    expect(await screen.findByText(/holds further cloud requests/)).toBeTruthy();
    expect(screen.getByRole('link', {name:'Change in Settings'}).getAttribute('href')).toContain('#daily-cloud-limit');
  });

  it('distinguishes a disabled cap and an unknown runtime cap', async () => {
    global.fetch = vi.fn(async () => ({ ok: true, status: 200,
      json: async () => ({ ...today, cap_usd: 0 }) } as Response));
    const view = render(<DailySpend />);
    expect(await screen.findByText(/The daily cap is disabled/)).toBeTruthy();
    view.unmount();
    global.fetch = vi.fn(async () => ({ ok: true, status: 200,
      json: async () => ({ ...today, cap_usd: null }) } as Response));
    render(<DailySpend />);
    expect(await screen.findByText(/The daily cap is unavailable from the runtime/)).toBeTruthy();
  });

  it('keeps a comparison on its route and model when rows reorder, then clears it if that scope disappears', async () => {
    const another = { ...today.rows[0], route: 'review', model: 'model-b', locality: 'local', cost_usd: 0.0045, unpriced_calls: 0 };
    let response = { ...today, rows: [today.rows[0], another] };
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => response } as Response));
    render(<DailySpend />);
    await screen.findByRole('option', { name: 'review · model-b · Local' });
    const scope = screen.getByRole('combobox', { name: 'Compare with' });
    const choice = screen.getByRole('option', { name: 'review · model-b · Local' }).getAttribute('value');
    fireEvent.change(scope, { target: { value: choice } });
    expect(screen.getByRole('region', { name: 'Daily spend' }).textContent).toContain('$0.0045');
    fireEvent.change(screen.getByRole('spinbutton', { name: /Actual amount/ }), { target: { value: '0.005' } });
    expect(screen.getByRole('status').textContent).toContain('$0.0005 above');
    response = { ...response, rows: [another, today.rows[0]] };
    fireEvent.click(screen.getByRole('button', { name: 'Refresh spend' }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Compare with' })).toHaveProperty('value', choice));
    expect(screen.getByRole('status').textContent).toContain('$0.0005 above');
    response = { ...response, rows: [today.rows[0]] };
    fireEvent.click(screen.getByRole('button', { name: 'Refresh spend' }));
    await waitFor(() => expect(scope).toHaveProperty('value', 'all'));
    expect(screen.getByRole('spinbutton', { name: /Actual amount/ })).toHaveProperty('value', '');
  });

  it('clears entered amount when today rolls over on refresh', async () => {
    let response = today;
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => response } as Response));
    render(<DailySpend />);
    await screen.findByText('$2.50');
    fireEvent.change(screen.getByRole('spinbutton', { name: /Actual amount/ }), { target: { value: '3' } });
    response = { ...today, today: '2026-12-10', day: '2026-12-10', days: ['2026-12-10', '2026-12-09'] };
    fireEvent.click(screen.getByRole('button', { name: 'Refresh spend' }));
    await waitFor(() => expect(screen.getByRole('option', { name: /2026-12-10/ })).toBeTruthy());
    expect(screen.getByRole('spinbutton', { name: /Actual amount/ })).toHaveProperty('value', '');
    expect(screen.queryByText(/Actual amount is/)).toBeNull();
  });

  it('updates spend labels and locality when the HUD language changes', async () => {
    render(<DailySpend />);
    await screen.findByText('$2.50');
    document.documentElement.lang = 'ro';
    await waitFor(() => expect(screen.getByRole('region', { name: 'Cheltuieli zilnice' })).toBeTruthy());
    expect(screen.getByRole('combobox', { name: 'Zi UTC' })).toBeTruthy();
    expect(screen.getByText('În cloud')).toBeTruthy();
    expect(screen.getByText(/Total estimat/)).toBeTruthy();
  });
});
