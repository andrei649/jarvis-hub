// @ts-nocheck
/* The agent's page as App opens it, from the roster: a live hub's row and no sample beside it, or the
   samples when the page is in Demo. The hub's answers go through the real loader; fetch is mocked. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));

import App from '../app';
import { V2 } from '../data';

const SAMPLE = V2.DOSSIER.athena;
let answers;
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.seen', '1');
  answers = {};
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
    return Response.json(answers[path] || { error: 'not here' }, { status: answers[path] ? 200 : 503 });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); history.replaceState(null, '', '/'); });

async function open(address) {
  history.replaceState(null, '', address);
  render(<App />);
  fireEvent.click(await waitFor(() => {
    const card = [...document.querySelectorAll('.acard')].find((one) => /Athena/.test(one.textContent));
    expect(card).toBeTruthy();
    return card;
  }, { timeout: 10_000 }));
  await screen.findByText(/The recent runs were not read/, {}, { timeout: 10_000 });
  return document.querySelector('.dossier').textContent;
}

it('shows no sample beside what a live hub says', async () => {
  answers['/api/agents'] = { agents: [{ id: 'athena', name: 'Athena', tier: 'BIZ', role: 'External Strategist', status: 'ready', enabled: true,
    model: '', channel: 'web-dashboard', heartbeat: '6h', heartbeat_file: null, policy: 'cloud', plugins: ['websearch'], skill_count: 2 }] };
  const page = await open('/v2/agents');
  for (const said of ['web-dashboard', '6h', 'websearch', 'The persona was not read']) expect(page).toContain(said);
  for (const sample of [SAMPLE.model, SAMPLE.personality, SAMPLE.soul, 'cloud-llm', 'Memory facts']) expect(page).not.toContain(sample);
}, 20_000);

it('shows the samples in Demo', async () => {
  const page = await open('/v2/agents?demo=1');
  for (const sample of [SAMPLE.model, SAMPLE.personality, SAMPLE.soul, 'cloud-llm', 'Memory facts']) expect(page).toContain(sample);
}, 20_000);
