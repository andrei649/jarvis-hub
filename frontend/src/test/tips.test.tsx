/* H663 — a tip comes only while the owner is not busy, never takes the focus, never returns once
   closed, and never comes at all when tips are off. In the whole App, with the clock moved by hand.
   What an agent is told is tests/test_h663_tips.py; the same in a browser is e2e/tips.spec.ts. */
import React from 'react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { composerSend } from '../home/talk/test-support';
import { POINTER_ANCHORS, PointerOverlay, TIP_IDLE_MS } from '../pointer';
import { TIPS, TIP_COOLDOWN_MS } from '../tips';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const LEDGER = 'hud.tips.v1:/';
const json = (body: unknown) => new Response(JSON.stringify(body));
let preferences: Record<string, string>;
let pointers: object[];
let endTurn: ((answer: string) => void) | null;
let puts: Record<string, string>[];

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1');
  history.replaceState(null, '', '/v2/chat');
  preferences = { look: 'ledger', lang: 'en' }; pointers = []; endTurn = null; puts = [];
  vi.useFakeTimers({ shouldAdvanceTime: true });
  // jsdom lays nothing out: every element gets a place on the screen
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ left: 40, top: 40, right: 90, bottom: 60, width: 50, height: 20, x: 40, y: 40, toJSON: () => '' });
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    // a reply that is being written: a sign of life every two seconds until the test ends it
    if (path === '/chat/stream') return new Response(new ReadableStream({ start(out) {
      const send = (text: string) => out.enqueue(new TextEncoder().encode(text));
      send(': open\n\n');
      const beat = setInterval(() => send(': still here\n\n'), 2_000);
      endTurn = (answer) => { clearInterval(beat); send(`data: ${JSON.stringify({ type: 'end', text: answer })}\n\n`); out.close(); };
    } }));
    if (path === '/api/canvas/pointers') return json({ elements: pointers, now: 1000 });
    if (path === '/api/preferences/appearance') {
      if (init?.method === 'PUT') { const { _revision, ...patch } = JSON.parse(String(init.body)); puts.push(patch); preferences = { ...preferences, ...patch }; }
      return json({ revision: '1', configured: true, preferences });
    }
    return json({});
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

const settled = setImmediate;      // the real one: lets the reply's stream be read between two steps of the clock
const pass = (ms: number) => act(async () => {
  for (let left = ms; left > 0; left -= 1_000) {
    await vi.advanceTimersByTimeAsync(Math.min(left, 1_000));
    await new Promise((done) => settled(done));
  }
});
const bubble = () => document.querySelector<HTMLElement>('[data-pointer]');
const composer = () => document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
async function mount() {
  const view = render(<App />);
  await screen.findByLabelText('Attach images');
  return view;
}
const say = (text: string) => fireEvent.input(composer(), { target: { value: text } });
const agentTip = { id: 'a1', type: 'tip', agent: 'jarvis', created_at: 995, payload: { target: 'composer', caption: 'Answer here' } };

it('shows no tip during a reply or beside a draft, then one after the quiet time, without taking the focus', async () => {
  await mount();
  say('A question');
  fireEvent.click(composerSend());
  await waitFor(() => expect(endTurn).toBeTruthy());
  await pass(TIP_IDLE_MS + 5_000);
  expect(bubble()).toBeNull();
  await act(async () => { endTurn!('An answer'); });
  await screen.findByText('An answer');
  say('Half a sent');
  await pass(TIP_IDLE_MS + 5_000);
  expect(bubble()).toBeNull();
  say('');
  composer().focus();
  await pass(TIP_IDLE_MS - 2_000);
  expect(bubble()).toBeNull();
  await pass(3_000);
  const tip = screen.getByRole('region', { name: 'Tip from Nerva' });
  expect(tip.textContent).toContain(TIPS[0].text.en);
  expect(document.activeElement).toBe(composer());
  expect(document.querySelector('[data-pointer-said]')!.textContent).toBe(`Tip from Nerva: ${TIPS[0].text.en} Escape closes it.`);
  expect(document.querySelector('[data-pointer-said]')!.getAttribute('aria-live')).toBe('polite');
  // starting to write puts it away at once, and it is not closed for that: after a quiet time it is there again
  say('W');
  expect(bubble()).toBeNull();
  say('');
  await pass(TIP_IDLE_MS + 5_000);
  expect(bubble()!.dataset.pointer).toBe('tip:find');
  fireEvent.keyDown(composer(), { key: 'Escape' });
  expect(bubble()).toBeNull();
  expect(JSON.parse(localStorage.getItem(LEDGER)!).closed).toEqual(['find']);
});

it('keeps six hours between two tips, goes on from the last one, and never shows a closed one again', async () => {
  const page = <><button data-anchor="console">Find</button><div data-register="docket" /><textarea data-composer="" />
    {['work', 'memory', 'agents', 'trust', 'connect', 'settings'].map((area) => <a key={area} data-anchor={`area.${area}`} />)}<PointerOverlay /></>;
  let view = render(page);
  const seen: string[] = [];
  for (const tip of TIPS) {
    await pass(TIP_IDLE_MS + 1_000);
    seen.push(bubble()!.dataset.pointer!);
    expect(bubble()!.textContent).toContain(tip.text.en);
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(bubble()).toBeNull();
    // a reload, and most of the six hours, change nothing
    view.unmount();
    vi.setSystemTime(Date.now() + TIP_COOLDOWN_MS - 120_000);
    view = render(page);
    await pass(2 * TIP_IDLE_MS);
    expect(bubble()).toBeNull();
    vi.setSystemTime(Date.now() + 120_000);
  }
  expect(seen).toEqual(TIPS.map((tip) => `tip:${tip.id}`));
  await pass(2 * TIP_IDLE_MS);
  expect(bubble()).toBeNull();       // all closed: silence
  expect(JSON.parse(localStorage.getItem(LEDGER)!).closed).toHaveLength(TIPS.length);
}, 20_000);

it('passes over a tip whose place is not on the screen, and waits where there is none', async () => {
  const view = render(<><a data-anchor="area.memory" /><PointerOverlay /></>);
  await pass(TIP_IDLE_MS + 1_000);
  expect(bubble()!.dataset.pointer).toBe('tip:memory');
  view.rerender(<><p /><PointerOverlay /></>);
  await pass(1_000);
  expect(bubble()).toBeNull();                                      // its place went away with the page
  view.unmount(); localStorage.clear();
  render(<PointerOverlay />);
  await pass(2 * TIP_IDLE_MS);
  expect(bubble()).toBeNull();
  expect(localStorage.getItem(LEDGER)).toBeNull();                  // and no tip was used up
});

it('holds back the tip of an agent until the reply has ended and no dialog is open', async () => {
  await mount();
  say('Where do I answer?');
  fireEvent.click(composerSend());
  await waitFor(() => expect(endTurn).toBeTruthy());
  pointers = [agentTip];
  await pass(12_000);
  expect(bubble()).toBeNull();
  await act(async () => { endTurn!('See the tip'); });
  await pass(4_000);
  expect(screen.getByRole('dialog', { name: 'Tip' }).textContent).toContain('Answer here');
  fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
  await pass(100);
  expect(screen.getByRole('dialog', { name: 'Search or run a command' })).toBeTruthy();
  expect(bubble()).toBeNull();
});

it('turns every tip off from the bubble, for the owner everywhere, and gives the focus back', async () => {
  pointers = [agentTip];
  await mount();
  await pass(6_000);
  composer().focus();
  const off = within(bubble()!).getByRole('button', { name: 'Stop showing tips' });
  off.focus();
  fireEvent.click(off);
  expect(bubble()).toBeNull();
  expect(document.activeElement).toBe(composer());
  expect(document.querySelector('[data-pointer-said]')!.textContent).toContain('Settings → Personalisation turns them on again');
  await waitFor(() => expect(puts).toEqual([{ tips: 'off' }]));
  cleanup(); localStorage.clear(); localStorage.setItem('hud.seen', '1');       // another browser of the owner
  await mount();
  await pass(5 * TIP_IDLE_MS);
  expect(bubble()).toBeNull();
  expect(localStorage.getItem(LEDGER)).toBeNull();
});

it('speaks Romanian with the pages', async () => {
  preferences = { ...preferences, lang: 'ro' };
  await mount();
  await pass(TIP_IDLE_MS + 1_000);
  const tip = screen.getByRole('region', { name: 'Sfat de la Nerva' });
  expect(tip.textContent).toContain(TIPS[0].text.ro);
  expect(within(tip).getAllByRole('button').map((b) => b.getAttribute('aria-label') || b.textContent)).toEqual(['Închide', 'Nu mai arăta sfaturi']);
});

it('has a catalogue of named places and of pages that exist', () => {
  expect(new Set(TIPS.map((tip) => tip.id)).size).toBe(TIPS.length);
  const pages = readFileSync(join(process.cwd(), 'src', 'nav', 'areas.ts'), 'utf8');
  for (const { id, anchors, text } of TIPS) {
    expect(anchors.length, id).toBeGreaterThan(0);
    expect(anchors.every((anchor) => (POINTER_ANCHORS as readonly string[]).includes(anchor)), id).toBe(true);
    for (const words of [text.en, text.ro]) {
      expect(words.length, id).toBeLessThanOrEqual(160);
      for (const [, area, page] of words.matchAll(/([\p{L}]+) → ([\p{Lu}][\p{Ll}]+(?: (?:jobs|programate|de rezervă))?)/gu)) {
        expect(pages, `${id}: ${area}`).toContain(`'${area}'`);
        expect(pages, `${id}: ${page}`).toContain(`'${page}'`);
      }
    }
  }
});
