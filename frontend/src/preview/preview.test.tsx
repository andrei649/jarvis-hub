/* H308, H541, H216 — the preview beside the conversation, on the page a person uses, with a hub that is played: what is
   drawn, what is asked of the hub, and what is said when there is nothing to draw. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { V2 } from '../data';
import { initialHubSnapshot } from '../frame/types';
import { ChatPage } from '../home/ChatPage';
import type { TalkInput } from '../home/talk/types';
import { pageForRoute } from '../nav/routes';
import { OperatorPanel } from '../operator-panel';
import { anchorRect } from '../pointer';
import { pollSnapshot, resetPolling } from '../signals/poll';
import { addressToOpen, PREVIEW_PATH } from './pages';

const talk = {
  messages: [], thinking: null, onStop: () => {}, onProv: () => {}, lang: 'en', t: V2.I18N.en, onSubmit: () => true,
  onSelectAgent: () => {}, agent: 'jarvis', agents: [{ id: 'jarvis', name: 'Jarvis', rosterSource: 'api', chat_routing: 'orchestrated', enabled: true, role: 'Prime' }],
  recipientStatus: 'ready', sessionId: '', selectedTurn: true,
} as unknown as TalkInput;
const SID = 'a'.repeat(32);
const TASK = 41;

type Call = { method: string; path: string; body: any; admin: boolean };
/** The hub: its preview answer, one picture for each number, and the cards that were asked for. */
class PlayedHub {
  calls: Call[] = [];
  silent = false;
  answer: any = { available: true, reason: '', sites: ['example.com'], hub_run: 'run-one', pages: [] };
  task: any = { found: true, status: 'blocked' };
  asked: { status: number; body: any } = { status: 202, body: { task_id: TASK } };
  other: (call: Call) => { status: number; body?: any } | undefined = () => undefined;

  page(more: object = {}) {
    return { id: SID, kind: 'session', agent: 'thor', title: 'Water bill', address: 'https://example.com/bill', address_cut: true, picture: true,
      number: 1, taken_at: 1_800_000_000, seen_generation: 3, text_chars: 9, ended: '', generation: 3, active: false, paused: false, dialog: null,
      expires_in: 200, hosts: ['example.com'], refs: [{ ref: '@e1', role: 'button', name: 'Pay' }, { ref: '@e2', role: 'input', name: 'Note' }], ...more };
  }

  reply(call: Call): { status: number; body?: any; blob?: Blob } {
    const own = this.other(call);
    if (own) return own;
    if (call.path === PREVIEW_PATH) return { status: 200, body: this.answer };
    if (call.path.endsWith('/picture')) return { status: 200, blob: new Blob([`picture ${this.answer.pages[0]?.number}`]) };
    if (call.path.includes('/text')) return { status: 200, body: { text: 'Water: 90', next_offset: null, truncated: false } };
    if (call.path === `/api/browser/tasks/${TASK}`) return { status: 200, body: this.task };
    if (call.path === '/api/toolrpc/call') return { status: 422, body: { ok: false, reason: 'approval_required', task_id: TASK } };
    if (call.path.endsWith('/steps')) return this.asked;
    if (call.path.endsWith('/handoff') || call.path.endsWith('/close')) return { status: 200, body: { closed: true, paused: true, generation: 4 } };
    return { status: 503, body: {} };
  }

  fetch = async (input: any, init: any = {}) => {
    const url = new URL(String(input), 'http://localhost');
    const call = { method: init.method || 'GET', path: url.pathname + url.search, admin: !!init.headers?.['X-Admin-Token'],
      body: typeof init.body === 'string' ? JSON.parse(init.body) : undefined };
    this.calls.push(call);
    if (this.silent) throw new TypeError('Failed to fetch');
    const { status, body, blob } = this.reply(call);
    return { ok: status < 400, status, headers: new Headers(), json: async () => structuredClone(body), blob: async () => blob ?? new Blob([]), clone() { return this; } } as any;
  };

  of(method: string, path: string) { return this.calls.filter((call) => call.method === method && call.path.startsWith(path)); }
}

let hub: PlayedHub;
let urls: string[];
beforeEach(() => {
  resetPolling();
  sessionStorage.clear();
  localStorage.setItem('hud.admin_token', 'owner');
  hub = new PlayedHub();
  urls = [];
  vi.stubGlobal('fetch', hub.fetch);
  URL.createObjectURL = vi.fn((blob: Blob) => { urls.push(`blob:${urls.length + 1}`); void blob; return urls[urls.length - 1]; }) as any;
  URL.revokeObjectURL = vi.fn((url: string) => { urls = urls.map((known) => (known === url ? '' : known)); });
  vi.useFakeTimers({ shouldAdvanceTime: true });
});
afterEach(() => { cleanup(); vi.useRealTimers(); resetPolling(); vi.unstubAllGlobals(); localStorage.clear(); });

const chat = (demo = false) => render(<ChatPage variant="chat" page={pageForRoute({ mode: 'chat', panel: null })} attention={{}} onFind={() => {}}
  talk={talk} turns={[]} hub={initialHubSnapshot()} lang="en" demo={demo} navigate={() => {}} />);
const pane = () => screen.getByRole('complementary', { name: 'Preview' });
const later = (ms = 3_100) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
async function opened() {
  chat();
  fireEvent.click(await screen.findByRole('button', { name: /^Preview/ }));
  return within(pane());
}
/** Each asked plan ends by reading the page again, so that the next step can name what is on it. */
const READ = { action: 'snapshot' };

describe('the preview of a page', () => {
  it('opens a page on a site the hub lists, with one card, and shows it once it is open', async () => {
    const at = await opened();
    fireEvent.change(await at.findByLabelText('Open a page'), { target: { value: 'elsewhere.org' } });
    fireEvent.click(at.getByRole('button', { name: 'Ask to open' }));
    expect(at.getByRole('alert').textContent).toMatch(/may not open this site/);
    expect(hub.of('POST', '/')).toHaveLength(0);

    fireEvent.change(at.getByLabelText('Open a page'), { target: { value: 'www.example.com/bill?key=1#pay' } });
    fireEvent.click(at.getByRole('button', { name: 'Ask to open' }));
    expect(await at.findByRole('link', { name: /Decisions/ })).toBeTruthy();
    expect(hub.of('POST', '/').map((call) => [call.path, call.body])).toEqual([['/api/toolrpc/call', { tool: 'browser_run',
      args: { mode: 'start', steps: [{ action: 'navigate', url: 'https://www.example.com/bill?key=1' }, READ] } }]]);
    expect(at.queryByRole('img')).toBeNull();                 // nothing is shown as done before it is
    expect((at.getByRole('button', { name: 'Ask to open' }) as HTMLButtonElement).disabled).toBe(true);

    hub.task = { found: true, status: 'running' };
    await later();
    expect(at.getByText(/^Approved\./)).toBeTruthy();
    hub.task = { found: true, status: 'done', ok: true };
    hub.answer.pages = [hub.page()];
    await later();
    expect((await at.findByRole('img', { name: 'The visible part of “Water bill”' })).getAttribute('src')).toBe('blob:1');
    expect(at.queryByText(/^Approved\./)).toBeNull();
    expect(at.getByText('https://example.com/bill?…')).toBeTruthy();
    expect(at.getByText(/Opened by thor/)).toBeTruthy();
    expect(hub.calls.filter((call) => call.path.startsWith(PREVIEW_PATH)).every((call) => call.admin)).toBe(true);
    expect(pane().querySelector('a[href^="https:"]')).toBeNull();
  });

  it('reads the page and asks for a click, a text and a scroll on what is on it', async () => {
    hub.answer.pages = [hub.page()];
    const at = await opened();
    fireEvent.click(await at.findByRole('button', { name: 'Read the words' }));
    expect(await at.findByText('Water: 90')).toBeTruthy();

    const ask = async (press: () => void) => {
      const before = hub.of('POST', '/api/browser/sessions').length;
      hub.task = { found: true, status: 'blocked' };
      press();
      await waitFor(() => expect(hub.of('POST', '/api/browser/sessions')).toHaveLength(before + 1));
      hub.task = { found: true, status: 'done', ok: true };
      await later();
      const call = hub.of('POST', '/api/browser/sessions')[before];
      expect([call.path, call.admin, call.body.expected_generation]).toEqual([`/api/browser/sessions/${SID}/steps`, true, 3]);
      return call.body.steps;
    };
    const choose = (ref: string) => fireEvent.change(at.getByLabelText('Element'), { target: { value: ref } });
    choose('@e1');
    expect(await ask(() => fireEvent.click(at.getByRole('button', { name: 'Click it' })))).toEqual([{ action: 'click', ref: '@e1' }, READ]);
    choose('@e2');
    fireEvent.change(at.getByLabelText('Text for it'), { target: { value: 'for May' } });
    fireEvent.click(at.getByLabelText('then press Enter'));
    expect(await ask(() => fireEvent.click(at.getByRole('button', { name: 'Type it' })))).toEqual([
      { action: 'type', ref: '@e2', text: 'for May' }, { action: 'press', ref: '@e2', key: 'Enter' }, READ]);
    expect(await ask(() => fireEvent.click(at.getByRole('button', { name: 'Scroll down' })))).toEqual([
      { action: 'scroll', ref: '@e2', direction: 'down', pixels: 600 }, READ]);
    expect(await ask(() => fireEvent.click(at.getByRole('button', { name: 'Read again' })))).toEqual([READ]);
  });

  it('fetches a picture once, takes the newer one, and drops an element that was chosen on the older', async () => {
    hub.answer.pages = [hub.page()];
    const at = await opened();
    await at.findByRole('img');
    await later(9_500);
    expect(hub.of('GET', PREVIEW_PATH + '/').length).toBe(1);
    fireEvent.change(at.getByLabelText('Element'), { target: { value: '@e1' } });
    hub.answer = { ...hub.answer, pages: [hub.page({ number: 2, generation: 4, seen_generation: 4 })] };
    await later();
    await waitFor(() => expect(at.getByRole('img').getAttribute('src')).toBe('blob:2'));
    expect(urls).toEqual(['', 'blob:2']);
    expect((at.getByLabelText('Element') as HTMLSelectElement).value).toBe('');
    fireEvent.click(at.getByRole('button', { name: 'Hide the preview' }));
    expect(urls).toEqual(['', '']);                          // and nothing of it stays in the tab
    const before = hub.of('GET', PREVIEW_PATH).length;
    await later(9_000);
    expect(hub.of('GET', PREVIEW_PATH).length).toBeLessThanOrEqual(before + 1);
  });

  it('says a refusal in words, and does not lose what a card came to', async () => {
    hub.answer.pages = [hub.page()];
    const at = await opened();
    hub.asked = { status: 409, body: { reason: 'browser_session_changed', detail: '' } };
    fireEvent.click(await at.findByRole('button', { name: 'Go back' }));
    expect((await at.findByRole('alert')).textContent).toMatch(/has changed since/);
    hub.asked = { status: 202, body: { task_id: TASK } };
    fireEvent.click(at.getByRole('button', { name: 'Go back' }));
    await at.findByRole('link', { name: /Decisions/ });
    hub.task = { found: true, status: 'done', ok: false, reason: 'browser_timeout' };
    await later();
    expect(at.getByText(/It was not done: browser_timeout/)).toBeTruthy();
    fireEvent.click(at.getByRole('button', { name: 'All right' }));
    expect(at.queryByText(/It was not done/)).toBeNull();
    // An open page keeps to its site: another one is not even asked for.
    hub.answer = { ...hub.answer, sites: ['example.com', 'other.org'] };
    await later();
    const before = hub.of('POST', '/').length;
    fireEvent.change(at.getByLabelText('Open a page'), { target: { value: 'other.org' } });
    fireEvent.click(at.getByRole('button', { name: 'Ask to open' }));
    expect(at.getByRole('alert').textContent).toMatch(/Close this page first/);
    expect(hub.of('POST', '/')).toHaveLength(before);
  });

  it('holds, goes on with and closes the page, and answers its dialog with a card', async () => {
    hub.answer.pages = [hub.page({ dialog: { kind: 'confirm', message: 'Delete it?', message_truncated: false, offered_text: '' } })];
    const at = await opened();
    fireEvent.click(await at.findByRole('button', { name: 'Ask to answer Cancel' }));
    await waitFor(() => expect(hub.of('POST', '/api/browser/sessions')[0]?.body.steps).toEqual([
      { action: 'dialog', kind: 'confirm', message: 'Delete it?', answer: 'dismiss' }, READ]));
    fireEvent.click(at.getByRole('button', { name: 'Pause the page' }));
    await waitFor(() => expect(hub.of('POST', `/api/browser/sessions/${SID}/handoff`)[0]?.body).toEqual({ paused: true, expected_generation: 3 }));
    hub.answer = { ...hub.answer, pages: [] };
    fireEvent.click(at.getByRole('button', { name: 'Close the page' }));
    await waitFor(() => expect(hub.of('POST', `/api/browser/sessions/${SID}/close`)).toHaveLength(1));
    await waitFor(() => expect(at.queryByRole('img')).toBeNull());
    expect(at.queryByText('Water bill')).toBeNull();
    expect(at.queryByRole('button', { name: 'Ask to open it again' })).toBeNull();     // it was closed on purpose
  });

  it('says why no page can be opened, and that only the owner may look', async () => {
    hub.answer = { available: false, reason: 'browser_switched_off', sites: [], hub_run: 'run-one', pages: [] };
    let at = await opened();
    expect(await at.findByText(/NERVA_PLAYWRIGHT_HOST=1/)).toBeTruthy();
    expect(at.queryByLabelText('Open a page')).toBeNull();
    cleanup(); resetPolling(); sessionStorage.clear();
    hub.other = (call) => (call.path === PREVIEW_PATH ? { status: 403, body: {} } : undefined);
    at = await opened();
    expect(await at.findByText(/Only the owner sees/)).toBeTruthy();
    cleanup(); resetPolling(); sessionStorage.clear();
    hub.calls = [];
    chat(true);
    fireEvent.click(await screen.findByRole('button', { name: 'Preview' }));
    expect(hub.of('GET', PREVIEW_PATH)).toHaveLength(0);
    expect(within(pane()).getByText(/demo has no browser/)).toBeTruthy();
  });

  it('is put away with Escape, is where a tip of the agent can point, and says on its button that a page is open', async () => {
    hub.answer.pages = [hub.page()];
    chat();
    const button = await screen.findByRole('button', { name: 'Preview · a page is open' });
    expect(button.getAttribute('aria-expanded')).toBe('false');
    const box = { left: 1, top: 1, width: 10, height: 10, right: 11, bottom: 11 } as DOMRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(box);
    expect(anchorRect('preview')).toBe(box);
    fireEvent.click(button);
    expect(document.querySelectorAll('[data-anchor="preview"]')).toHaveLength(1);
    expect(document.activeElement?.textContent).toBe('Preview');
    fireEvent.keyDown(pane(), { key: 'Escape' });
    expect(screen.queryByRole('complementary', { name: 'Preview' })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /^Preview/ }));
  });

  it('is opened from the Operator page on the page that is open there', async () => {
    hub.answer.pages = [hub.page()];
    hub.other = (call) => (call.path === '/api/browser/sessions' ? { status: 200, body: { available: true,
      sessions: [{ id: SID, origin: 'https://example.com', generation: 3, refs: [], active: false, expires_in: 200 }] } } : undefined);
    render(<OperatorPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'See the page beside the conversation' }));
    expect(window.location.pathname).toBe('/v2/chat');
    cleanup();
    chat();
    expect(await within(pane()).findByRole('img', { name: /Water bill/ })).toBeTruthy();
  });

  it('asks a hub without a browser once, not for as long as the conversation is open', async () => {
    hub.answer = { available: false, reason: 'browser_switched_off', sites: [], hub_run: 'run-one', pages: [] };
    chat();
    await waitFor(() => expect(hub.of('GET', PREVIEW_PATH)).toHaveLength(1));
    await later(60_000);
    expect(hub.of('GET', PREVIEW_PATH)).toHaveLength(1);
  });
});

describe('after the hub was started again', () => {
  it('waits for the hub, says what became of the page, and opens it again with one card', async () => {
    hub.answer.pages = [hub.page()];
    const at = await opened();
    await at.findByRole('img');
    hub.silent = true;
    await later();
    expect(at.getByText(/Nerva does not answer\..*asks again by itself/)).toBeTruthy();
    expect(at.getByRole('img').closest('figure')?.hasAttribute('data-old')).toBe(true);

    hub.silent = false;
    hub.answer = { ...hub.answer, hub_run: 'run-two', pages: [] };
    await later();
    expect(at.getByText(/Nerva was started again, and the page it had open was closed/)).toBeTruthy();
    expect(at.getByRole('img')).toBeTruthy();                 // the last picture stays, and is said to be old
    expect(at.getByText(/is not kept, so the page may look different/)).toBeTruthy();
    // A refresh of the tab in between changes nothing but the picture, which is kept nowhere.
    cleanup(); resetPolling();
    chat();
    const again = within(await screen.findByRole('complementary', { name: 'Preview' }));
    fireEvent.click(await again.findByRole('button', { name: 'Ask to open it again' }));
    await waitFor(() => expect(hub.of('POST', '/api/toolrpc/call')[0]?.body.args).toEqual({
      mode: 'start', steps: [{ action: 'navigate', url: 'https://example.com/bill' }, READ] }));
    expect(JSON.stringify(sessionStorage)).not.toContain('picture');
  });

  it('does not blame a restart for a page that was only closed', async () => {
    hub.answer.pages = [hub.page()];
    const at = await opened();
    await at.findByRole('img');
    hub.answer = { ...hub.answer, pages: [] };
    await later();
    expect(at.getByText(/This page is closed, and its picture is no longer kept/)).toBeTruthy();
    expect(at.queryByText(/started again/)).toBeNull();
    await waitFor(() => expect(at.queryByRole('img')).toBeNull());      // nor is it kept here
    expect(urls).toEqual(['']);
    fireEvent.click(at.getByRole('button', { name: 'All right' }));
    expect(at.queryByText(/This page is closed/)).toBeNull();
    expect(sessionStorage.getItem('nerva.preview')).not.toContain('Water bill');
  });
});

it('reads an address as a person types it, and takes no other kind', () => {
  const sites = ['example.com'];
  expect(addressToOpen(' example.com/a ', sites)).toEqual({ url: 'https://example.com/a', host: 'example.com' });
  expect(addressToOpen('example.com:8080/a', sites)).toEqual({ url: 'https://example.com:8080/a', host: 'example.com' });
  expect(addressToOpen('http://WWW.Example.com', sites)).toEqual({ url: 'http://www.example.com/', host: 'www.example.com' });
  for (const typed of ['javascript:alert(1)', 'file:///etc/passwd', 'https://a:b@example.com/', '', 'https://']) expect(addressToOpen(typed, sites)).toBe('unreadable');
  for (const typed of ['notexample.com', 'example.com.evil.org', 'https://evil.org/example.com']) expect(addressToOpen(typed, sites)).toBe('not-listed');
  expect(pollSnapshot(PREVIEW_PATH, { admin: true }).outcome).toBe('none');
});
