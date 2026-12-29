import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { NousPortalTools } from './nous-portal-tools';

const BASE = '/api/admin/nous-portal';
const part = { on: false, terms: ['What is sent: the words of every web search.'], revision: 'a'.repeat(64), terms_changed: false, why: '', calls: 0 };
const search = { ...part, id: 'web_search', title: 'Web search', partner: 'Firecrawl', offered: true, state: 'direct', uses: 'tavily' };
const page = { ...part, id: 'web_extract', title: 'Page reading', partner: 'Firecrawl', offered: true, state: 'direct', uses: 'this computer' };
const speech = { id: 'tts', title: 'Speech', partner: 'OpenAI', offered: false, state: 'not_offered', uses: 'your own keys or this computer' };
const proxy = { ...part, terms: ['Who can use it: programs on this computer.'], revision: 'b'.repeat(64), path: '/v1/nous', api_on: true, owner_keys: 1 };
const start = { page: 'https://portal.example/manage-subscription', tools: [search, page, speech], proxy };
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

function hub(first: any, answer: (path: string, body: any) => any) {
  const calls: Array<{ path: string; body: any }> = [];
  global.fetch = vi.fn(async (input, init = {}) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if ((init.method || 'GET') === 'GET') return reply(first);
    const body = JSON.parse(String(init.body));
    calls.push({ path, body });
    return answer(path, body);
  }) as unknown as typeof fetch;
  return calls;
}

beforeEach(() => { vi.restoreAllMocks(); localStorage.clear(); document.documentElement.lang = 'en'; });

describe('the hosted tools of Nous Portal', () => {
  it('turns a tool on only after its own text, with the text that was shown', async () => {
    const calls = hub(start, () => reply({ ...start, tools: [{ ...search, on: true, state: 'portal', calls: 0 }, page, speech] }));
    render(<NousPortalTools />);
    const row = await screen.findByRole('listitem', { name: 'Web search' });
    expect(within(row).getByText(/done by tavily/)).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: 'turn on Web search' }));
    expect(within(row).getByText(/the words of every web search/)).toBeTruthy();
    expect(calls).toEqual([]);
    fireEvent.click(within(row).getByRole('button', { name: 'I agree, turn it on' }));
    await waitFor(() => expect(calls).toEqual([{ path: `${BASE}/tools/web_search`, body: { on: true, revision: search.revision } }]));
    await within(row).findByText(/through Nous Portal and Firecrawl/);
    expect(screen.getByText(/does not send these there: Speech/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'open your Nous plan' }).getAttribute('href')).toBe(start.page);
  });

  it('says where programs ask, what is missing, why it is refused, and closes it', async () => {
    const open = { ...start, proxy: { ...proxy, on: true, owner_keys: 0, why: 'no Nous Portal model is chosen' } };
    const calls = hub(open, () => reply({ error: 'The audit log could not be written' }, 503));
    render(<NousPortalTools />);
    const row = await screen.findByRole('listitem', { name: 'Programs on this computer' });
    expect(within(row).getByText(/\/v1\/nous$/)).toBeTruthy();
    expect(within(row).getByText(/First issue a key of your own/)).toBeTruthy();
    expect(within(row).getByText(/Refused now: no Nous Portal model/)).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: 'turn off Programs on this computer' }));
    await screen.findByText('Not done: The audit log could not be written');
    expect(calls).toEqual([{ path: `${BASE}/proxy`, body: { on: false } }]);
  });
});
