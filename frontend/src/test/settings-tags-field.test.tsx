// @ts-nocheck
/* H035 — a list setting is typed key by key. Its text used to be rebuilt from the list on each
   keystroke, which dropped every space just typed, so a key could not be bound from here. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SettingsPanel } from '../gap';

let puts;
beforeEach(() => {
  try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'admin'); } catch { /* ignore */ }
  puts = [];
  let saved = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = String(url);
    if (init.method === 'PUT') { puts.push({ url: u, body: JSON.parse(init.body) }); saved = puts.at(-1).body.values.credential_bindings; }
    const body = u.includes('/api/admin/settings') && init.method !== 'PUT'
      ? { security: [{ key: 'credential_bindings', label: 'Keys a script may use', value: saved, default: [], kind: 'tags' }] }
      : u.includes('/api/help/docs') ? { docs: [] } : { ok: true, updated: 1 };
    return { ok: true, status: 200, json: async () => body };
  });
});

const type = (box, text) => { for (const ch of text) fireEvent.change(box, { target: { value: box.value + ch } }); };

describe('SettingsPanel — a list setting', () => {
  it('keeps the spaces and commas the owner types and saves one entry per comma', async () => {
    render(<SettingsPanel />);
    const box = await screen.findByLabelText('value of credential_bindings');
    const typed = 'WEATHER_API_KEY https://api.weather.example header=X-API-Key, REPO_TOKEN https://api.repo.example methods=GET+POST';
    type(box, typed);
    expect(box.value).toBe(typed);
    fireEvent.click(screen.getByText(/save 1 change/));
    await waitFor(() => expect(puts.length).toBe(1));
    expect(puts[0].url).toContain('/api/admin/settings/security');
    expect(puts[0].body).toEqual({ values: { credential_bindings: [
      'WEATHER_API_KEY https://api.weather.example header=X-API-Key',
      'REPO_TOKEN https://api.repo.example methods=GET+POST',
    ] } });
    await waitFor(() => expect(screen.queryByText(/save 1 change/)).toBeNull());
    expect(screen.getByLabelText('value of credential_bindings').value).toBe(typed);
  });

  it('shows the default again when the owner puts it back', async () => {
    render(<SettingsPanel />);
    const box = await screen.findByLabelText('value of credential_bindings');
    type(box, 'A_KEY https://a.example');
    fireEvent.click(screen.getByLabelText('put security.credential_bindings back to its default'));
    expect(screen.getByLabelText('value of credential_bindings').value).toBe('');
  });
});
