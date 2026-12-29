// @ts-nocheck
/* H459 — a chosen value that is not on offer now (the trigger of a plugin that is missing) was drawn as the
   first choice, `off`, and could not be set to it: picking what is shown is no change. */
import { it, expect, vi } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SettingsPanel } from '../gap';

it('shows a chosen value that is not on offer any more and lets the owner leave it', async () => {
  localStorage.setItem('hud.admin_token', 'admin');
  const puts = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    if (init.method === 'PUT') puts.push(JSON.parse(init.body));
    const body = String(url).includes('/api/admin/settings') && init.method !== 'PUT'
      ? { jobs: [{ key: 'wake', label: 'Start the hub', value: 'gone_plugin', default: 'off', kind: 'select', opts: ['off', 'computer', 'file'] }] }
      : String(url).includes('/api/help/docs') ? { docs: [] } : { ok: true, updated: 1 };
    return { ok: true, status: 200, json: async () => body };
  });
  render(<SettingsPanel />);
  const box = (await screen.findByRole('option', { name: 'gone_plugin' })).closest('select');
  expect(box.value).toBe('gone_plugin');
  fireEvent.change(box, { target: { value: 'off' } });
  fireEvent.click(screen.getByText(/save 1 change/));
  await waitFor(() => expect(puts).toEqual([{ values: { wake: 'off' } }]));
});
