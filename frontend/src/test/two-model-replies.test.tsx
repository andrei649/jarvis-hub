// @ts-nocheck
/* The saved replies of a conversation in which the owner changed the model, as the chat page
 * draws them after it is opened again. The rows are what the hub serves after a restart:
 * tests/test_provider_selection_journey.py reads the same file (tests/_fixtures/two_model_replies.json)
 * and compares it with a real hub's answer. */
import React from 'react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import App from '../app';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const saved = JSON.parse(readFileSync(
  join(__dirname, '..', '..', '..', 'tests', '_fixtures', 'two_model_replies.json'), 'utf8'));

afterEach(() => { cleanup(); localStorage.clear(); sessionStorage.clear(); vi.unstubAllGlobals(); });

it('shows under each reply of a reopened conversation the model that wrote it', async () => {
  localStorage.setItem('hud.seen', '1');
  history.replaceState(null, '', '/v2/chat');
  vi.stubGlobal('fetch', vi.fn(async (path: string) => new Response(JSON.stringify(
    path === '/memory' ? { session: 'reopened', session_instance: 'one', turns: saved.turns } : {}), { status: 200 })));
  render(<App />);
  const replies = saved.turns.filter((turn) => turn.role === 'assistant');
  const models = replies.map((turn) => turn.model_calls[0].model);
  expect(models).toEqual(['pocket:1b', 'harbor:7b']);
  for (const [index, reply] of replies.entries()) {
    const shown = (await screen.findByText(reply.content)).closest('[data-turn]')?.querySelector('[data-footnote]');
    expect(shown?.textContent).toContain(`Sent to Ollama on this computer · ${models[index]}`);
    expect(shown?.textContent).not.toContain(models[1 - index]);
  }
});
