// @ts-nocheck
/* Howard's model (llm.howard_model): Settings offers the models Ollama has on this machine that
   can answer a message, and still takes a name typed by hand. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SettingsPanel } from '../gap';

let puts;
beforeEach(() => {
  try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'admin'); } catch { /* ignore */ }
  puts = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = String(url);
    if (init.method === 'PUT') puts.push({ url: u, body: JSON.parse(init.body) });
    const body = u.includes('/api/models/local') ? { models: [
      { id: 'qwen3:8b', provider: 'ollama', available: true },
      { id: 'gone:1b', provider: 'ollama', available: false },
      { id: 'big:cloud', provider: 'ollama', available: true, cloud: true },
      { id: 'nomic-embed-text:latest', provider: 'ollama', available: true, embedding: true },
      { id: 'lm-model', provider: 'lm-studio', available: true },
    ] } : u.includes('/api/admin/settings') && init.method !== 'PUT'
      ? { llm: [{ key: 'howard_model', label: "Howard's Ollama model", value: 'howard-lora-qwen-14b',
          default: 'howard-lora-qwen-14b', kind: 'text' }] }
      : u.includes('/api/help/docs') ? { docs: [] } : { ok: true, updated: 1 };
    return { ok: true, status: 200, json: async () => body };
  });
});

describe('SettingsPanel — the model that answers as Howard', () => {
  it('offers only installed local chat models of Ollama and saves the one picked', async () => {
    render(<SettingsPanel />);
    const choices = await screen.findByTestId('suggest-howard_model');
    expect([...choices.querySelectorAll('option')].map((o) => o.value)).toEqual(['qwen3:8b']);
    const box = screen.getByLabelText('value of howard_model');
    expect(box.value).toBe('howard-lora-qwen-14b');
    fireEvent.change(box, { target: { value: 'qwen3:8b' } });
    fireEvent.click(screen.getByText(/save 1 change/));
    await waitFor(() => expect(puts.length).toBe(1));
    expect(puts[0].url).toContain('/api/admin/settings/llm');
    expect(puts[0].body).toEqual({ values: { howard_model: 'qwen3:8b' } });
  });
});
