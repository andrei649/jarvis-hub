// @ts-nocheck
/* The recent runs on an agent's page: read, none, or not read with the reason. fetch is mocked. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import React from 'react';
import { cleanup, render, screen } from '@testing-library/react';
import { Dossier } from '../modes';

let history;
beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const [status, body] = path === '/api/agents/friday/history' ? history()
      : path === '/api/agents/friday/soul' ? [200, { agent_id: 'friday', soul: 'You are Friday.' }] : [404, {}];
    return new Response(typeof body === 'string' ? body : JSON.stringify(body), { status });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const open = () => render(<Dossier id="friday" agents={[{ id: 'friday', name: 'Friday' }]} onClose={() => {}} onOpen={() => {}} />);
const NONE = 'No runs yet.';

it.each([
  ['the hub ran into an error', () => [500, { error: 'disk full' }], 'The recent runs were not read · disk full (500)'],
  ['an error page of a proxy', () => [502, '<html>Bad gateway</html>'], 'The recent runs were not read · refused by the hub (502)'],
  ['nothing answered', () => { throw new TypeError('Failed to fetch'); }, 'The recent runs were not read · no answer from the hub'],
  ['the answer holds no list', () => [200, { agent_id: 'friday' }], 'The recent runs were not read · the answer holds no list of runs'],
])('says that the runs were not read, and why, when %s', async (_when, answer, said) => {
  history = answer;
  open();
  expect((await screen.findByText(said)).getAttribute('role')).toBe('alert');
  expect(screen.queryByText(NONE)).toBeNull();
});

it('says that there are none when the hub lists none', async () => {
  history = () => [200, { agent_id: 'friday', runs: [] }];
  open();
  expect(screen.queryByText(NONE)).toBeNull();                 // not before the hub has answered
  await screen.findByText(NONE);
  expect(screen.queryByText(/were not read/)).toBeNull();
});

it('shows the rows that the hub lists', async () => {
  // agents/core/run_history.py
  history = () => [200, { agent_id: 'friday', runs: [{ ts: 2, ok: true, latency_ms: 412 }, { ts: 1, ok: false, latency_ms: 9 }] }];
  open();
  await screen.findByText('Recent runs · 2');
  expect(screen.getByText('ok · 412ms')).toBeTruthy();
  expect(screen.getByText('fail · 9ms')).toBeTruthy();
  expect(screen.queryByText(NONE)).toBeNull();
});
