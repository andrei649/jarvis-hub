import React from 'react';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SessionsPanel, closePath, endedWords } from '../panels/sessions';

/* H236 — a row of Sessions says what the conversation used and how full it is, stops the reply being written in it
   from any device, and closes it: its work ends and it is put away. */

let calls: Array<{ path: string; method: string; body?: any }>;
let answers: Record<string, () => Response>;

beforeEach(() => {
  calls = [];
  answers = {};
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const method = init.method || 'GET';
    calls.push({ path, method, body: init.body ? JSON.parse(String(init.body)) : undefined });
    const known = Object.keys(answers).find(key => path === key);
    if (known) return answers[known]();
    if (path === '/sessions') return Response.json({ sessions: [
      { id: 's-busy', title: 'Busy', holder: { pid: 7, answering: true } }, { id: 's-idle', title: 'Idle' }] });
    return Response.json({}, { status: 404 });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('shows what a conversation used, with what nobody counted, and how full it is', async () => {
  const row = { calls: 2, requests: 5, input_tokens: 1200, output_tokens: 90, cost_usd: 0, unmeasured_calls: 1 };
  answers['/api/analytics/session-usage?session_id=s-idle'] = () => Response.json({ session_id: 's-idle', found: true,
    usage: { ...row, purposes: { turn: row, btw: { calls: 1, input_tokens: 5, output_tokens: 5 } } } });
  answers['/sessions/s-idle/context'] = () => Response.json({ used: 1500, window: 8000, percent: 18.8, model: 'local-model',
    categories: [{ name: 'history', tokens: 900 }, { name: 'tools', tokens: 600 }] });
  render(<SessionsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'usage of s-idle' }));
  const shown = await screen.findByRole('region', { name: 'usage of s-idle' });
  expect((await within(shown).findAllByText('5 calls · 1,200 in · 90 out · 1 unmeasured')).length).toBe(2);
  expect(within(shown).getByText('side questions')).toBeTruthy();
  expect((await within(shown).findByText(/Its next message starts with about/)).textContent).toContain('1,500 of 8,000 tokens (18.8%) · model local-model');
  expect(within(shown).getByText('history 900 · tools 600')).toBeTruthy();
});

it('says for each half that it could not be read, and never shows a zero instead', async () => {
  answers['/api/analytics/session-usage?session_id=s-idle'] = () => Response.json({ session_id: 's-idle', found: false, usage: null });
  answers['/sessions/s-idle/context'] = () => Response.json({ error: 'not measured' }, { status: 409 });
  render(<SessionsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'usage of s-idle' }));
  const shown = await screen.findByRole('region', { name: 'usage of s-idle' });
  expect(await within(shown).findByText(/No model use is recorded/)).toBeTruthy();
  expect((await within(shown).findByRole('alert')).textContent).toContain('How full it is could not be read');
});

it('stops the reply that is being written there, and offers it only then', async () => {
  answers['/chat/interrupt'] = () => Response.json({ ok: true, interrupted: 1, held: false });
  render(<SessionsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'stop the reply in s-busy' }));
  await screen.findByText('stopped the reply in s-busy');
  expect(calls.find(call => call.path === '/chat/interrupt')?.body).toEqual({ session_id: 's-busy' });
  expect(screen.queryByRole('button', { name: 'stop the reply in s-idle' })).toBeNull();
});

it('closes a conversation and says what ended with it, also when not all of it did', async () => {
  answers[closePath('s-busy')] = () => Response.json({ ok: true, archived: true, ended: { answers: 1, programs: 2 } });
  answers[closePath('s-idle')] = () => Response.json({ error: 'x', reason: 'still_running', ended: { recurring: 1 } }, { status: 409 });
  render(<SessionsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'close s-busy' }));
  await screen.findByText('closed s-busy · ended 1 answer, 2 programs · it is under archived');
  fireEvent.click(await screen.findByRole('button', { name: 'close s-idle' }));
  expect((await screen.findByText(/not closed/)).textContent).toContain('ended 1 recurring instruction');
  expect(endedWords({ sub_agents: 3, tasks: 0 })).toBe('3 sub-agents');
});
