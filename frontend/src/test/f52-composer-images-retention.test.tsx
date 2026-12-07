import React from 'react';
import {webcrypto} from 'node:crypto';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import {InputBar} from '../cockpit';
import {openComposerMenu} from '../home/talk/test-support';

const t = {channel: 'NERVA', placeholder: 'Ask Nerva', transmit: 'Send'};
const status = {
  configured: true,
  destination: 'http://127.0.0.1:11434',
  binding: 'a'.repeat(64),
  review_token: 'r'.repeat(43),
  model: 'llava',
  backend: 'ollama',
  local: true,
  selected_turn: true,
  selection_source: 'auto:main',
  session_id: 'session_durable',
};

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto);
  localStorage.setItem('hud.admin_token', 'owner-f52');
});

afterEach(() => {
  cleanup();
  localStorage.removeItem('hud.admin_token');
  vi.unstubAllGlobals();
});

it('displays persisted badge and deletes a single retained image in English', async () => {
  const h1 = 'h'.repeat(32);
  const h2 = 'k'.repeat(32);
  const calls: {url: string; method: string}[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || 'GET').toUpperCase();
      calls.push({url, method});
      if (url.includes('/active-images') && method === 'GET') {
        return new Response(
          JSON.stringify({
            session_id: 'session_durable',
            images: [
              {
                handle: h1,
                count: 1,
                question: 'Invoice top',
                persisted: true,
                byte_size: 1200,
                retained_until: '2026-12-14T00:00:00+00:00',
              },
              {
                handle: h2,
                count: 1,
                question: 'Invoice footer',
                persisted: true,
                byte_size: 980,
                retained_until: '2026-12-14T00:00:00+00:00',
              },
            ],
          }),
        );
      }
      if (url.includes(`/active-images/${h1}`) && method === 'DELETE') {
        return new Response(
          JSON.stringify({ok: true, deleted: true, handle: h1, session_id: 'session_durable'}),
        );
      }
      return new Response(JSON.stringify({...status, active_image_count: 1}));
    }),
  );

  render(<InputBar t={t} onSubmit={vi.fn()} sessionId="session_durable" />);
  openComposerMenu('options');
  fireEvent.click(screen.getByRole('button', {name: 'Use previous image'}));

  const firstCheckbox = await screen.findByRole('checkbox', {name: /Use previous image · Invoice top/});
  expect(screen.getAllByText('Saved locally')).toHaveLength(2);
  fireEvent.click(firstCheckbox);
  expect((firstCheckbox as HTMLInputElement).checked).toBe(true);

  fireEvent.click(screen.getByRole('button', {name: 'Delete saved image #1'}));
  await waitFor(() =>
    expect(screen.queryByRole('checkbox', {name: /Use previous image · Invoice top/})).toBeNull(),
  );
  expect(screen.getByRole('checkbox', {name: /Use previous image · Invoice footer/})).toBeTruthy();
  expect(
    calls.some(
      (call) =>
        call.method === 'DELETE' &&
        call.url.includes(`/api/vlm/composer/active-images/${h1}`) &&
        call.url.includes('session_id=session_durable'),
    ),
  ).toBe(true);
});

it('clears all retained session images in Romanian and transitions to unavailable state', async () => {
  const h1 = 'm'.repeat(32);
  const calls: {url: string; method: string}[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || 'GET').toUpperCase();
      calls.push({url, method});
      if (url.includes('/active-images') && method === 'GET') {
        return new Response(
          JSON.stringify({
            session_id: 'session_durable',
            images: [{handle: h1, count: 1, question: 'Captură ecran', persisted: true, byte_size: 512}],
          }),
        );
      }
      if (url.includes('/active-images') && method === 'DELETE') {
        return new Response(
          JSON.stringify({ok: true, deleted_count: 1, session_id: 'session_durable'}),
        );
      }
      return new Response(JSON.stringify(status));
    }),
  );

  render(<InputBar t={t} lang="ro" onSubmit={vi.fn()} sessionId="session_durable" />);
  openComposerMenu('options');
  fireEvent.click(screen.getByRole('button', {name: 'Folosește imaginea anterioară'}));

  expect(await screen.findByText('Salvat local')).toBeTruthy();
  expect(screen.getByRole('button', {name: 'Șterge imaginea salvată #1'})).toBeTruthy();

  fireEvent.click(screen.getByRole('button', {name: 'Șterge imaginile salvate'}));
  expect(await screen.findByText(/Imaginile anterioare nu mai sunt disponibile aici/)).toBeTruthy();
  expect(
    calls.some(
      (call) =>
        call.method === 'DELETE' &&
        call.url.includes('/api/vlm/composer/active-images?agent=jarvis&session_id=session_durable'),
    ),
  ).toBe(true);
});
