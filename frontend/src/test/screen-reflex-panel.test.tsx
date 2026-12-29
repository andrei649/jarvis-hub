// @ts-nocheck
/* DRA-06 — the 0.65 screen reflex had no product surface at all: the
   capture-to-answer core (agents/core/screen_reflex.py) had zero non-test
   importers and no route. `ScreenReflexPanel` drives the new
   POST /api/screen/reflex with screenshot BYTES the console can really produce
   (file pick, paste, or getDisplayMedia). The OS-level grab + the 0.64 global
   hotkey stay host-gated, and the panel says so rather than faking them.
   T-0.65 — one rebindable shortcut does the same from any HUD page: the second half of this file
   presses it in the running App. */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { act, render, screen, waitFor, fireEvent, within } from '@testing-library/react';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {}, status: 'idle' }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({
  loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }),
}));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));

import App from '../app';
import { ScreenReflexPanel } from '../gap';
import { navigateHud } from '../hud-routing';
import { STORAGE_KEY } from '../shortcuts';
import { resetPolling } from '../signals/poll';

const vlmStatus = { configured: true, backend: 'custom', base_url: 'http://localhost:1234/v1', default_model: 'qwen2.5-vl', local: true, reachable: null };
const retryNotice = 'May retry once with the same images and model after an empty response (at most two model calls).';

let reflex = { ok: true, generated: true, mode: 'answer', model: 'qwen2.5-vl', answer: 'A settings window is open.', question: 'what is open?' };
let reflexStatus = 200;

function response(payload, ok = true, status = 200) {
  return Promise.resolve({ ok, status, json: async () => payload });
}

beforeEach(() => {
  try { localStorage.clear(); } catch { /* ignore */ }
  reflexStatus = 200;
  reflex = { ok: true, generated: true, mode: 'answer', model: 'qwen2.5-vl', answer: 'A settings window is open.', question: 'what is open?' };
  global.fetch = vi.fn((url) => (String(url).includes('/api/screen/reflex')
    ? response(reflex, reflexStatus === 200, reflexStatus)
    : response(vlmStatus)));
});

afterEach(() => {
  if (Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')) {
    // @ts-ignore — remove the per-test stub
    delete navigator.mediaDevices;
  }
});

async function pickAFile() {
  const input = screen.getByLabelText('screenshot image file');
  fireEvent.change(input, { target: { files: [new File(['\x89PNG\r\n'], 'shot.png', { type: 'image/png' })] } });
  await waitFor(() => expect(screen.getByRole('button', { name: /observe screen/i }).disabled).toBe(false));
}

describe('ScreenReflexPanel (DRA-06)', () => {
  it('renders without getDisplayMedia and offers the file/paste input instead', async () => {
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByLabelText('screenshot image file')).toBeTruthy());
    expect(screen.queryByRole('button', { name: /capture screen/i })).toBeNull();
    // the honest posture is stated, not implied
    expect(screen.getByText(/held in memory and sent to the local VLM on the Nerva server/i)).toBeTruthy();
    expect(screen.getByText(/global hotkey/i)).toBeTruthy();
  });

  it('POSTs the screenshot bytes and renders the answer', async () => {
    reflex = { ...reflex, retry_notice: retryNotice };
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByLabelText('screenshot image file')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('reflex question'), { target: { value: 'what is open?' } });
    await pickAFile();
    fireEvent.click(screen.getByRole('button', { name: /observe screen/i }));

    await waitFor(() => expect(screen.getByText(/A settings window is open\./)).toBeTruthy());
    expect(screen.getByText(retryNotice)).toBeTruthy();
    const call = vi.mocked(global.fetch).mock.calls.find(([u]) => String(u) === '/api/screen/reflex');
    expect(call[1].method).toBe('POST');
    const body = JSON.parse(call[1].body);
    expect(body.question).toBe('what is open?');
    expect(body.mode).toBe('answer');
    expect(typeof body.image_base64).toBe('string');
    expect(body.image_base64.length).toBeGreaterThan(0);
    expect(body.image_base64).not.toContain('data:');   // bytes only, no data URI prefix
  });

  it('renders a 200 ok:false reason verbatim and no answer', async () => {
    reflex = { ok: false, generated: false, mode: 'answer', reason: 'no local VLM configured (set JARVIS_VLM_URL)' };
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByLabelText('screenshot image file')).toBeTruthy());
    await pickAFile();
    fireEvent.click(screen.getByRole('button', { name: /observe screen/i }));

    await waitFor(() => expect(screen.getByText('no local VLM configured (set JARVIS_VLM_URL)')).toBeTruthy());
    expect(screen.queryByText(/A settings window is open/)).toBeNull();
  });

  it('renders a 503 refusal instead of reading as success', async () => {
    reflexStatus = 503;
    reflex = { ok: false, generated: false, reason: 'screen reflex refuses a non-loopback VLM' };
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByLabelText('screenshot image file')).toBeTruthy());
    await pickAFile();
    fireEvent.click(screen.getByRole('button', { name: /observe screen/i }));

    await waitFor(() => expect(screen.getByText(/refused ·.*503/)).toBeTruthy());
    expect(screen.queryByText(/A settings window is open/)).toBeNull();
  });

  it('lists grounded elements in ground mode', async () => {
    reflex = { ok: true, generated: true, mode: 'ground', model: 'qwen2.5-vl', answer: 'Save at (12, 34)\nCancel at (90, 34)',
      elements: [{ label: 'Save', x: 12, y: 34, source: 'vlm' }, { label: 'Cancel', x: 90, y: 34, source: 'vlm' }] };
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByLabelText('screenshot image file')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('reflex mode'), { target: { value: 'ground' } });
    await pickAFile();
    fireEvent.click(screen.getByRole('button', { name: /observe screen/i }));

    await waitFor(() => expect(screen.getByText(/Save · \(12, 34\)/)).toBeTruthy());
    expect(screen.getByText(/Cancel · \(90, 34\)/)).toBeTruthy();
    expect(JSON.parse(vi.mocked(global.fetch).mock.calls.find(([u]) => String(u) === '/api/screen/reflex')[1].body).mode).toBe('ground');
  });

  it('warns when the configured VLM is not loopback — the route will refuse', async () => {
    global.fetch = vi.fn((url) => (String(url).includes('/api/screen/reflex')
      ? response(reflex)
      : response({ ...vlmStatus, local: false, base_url: 'http://gpu-box.lan:8000/v1' })));
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByText(/not loopback/i)).toBeTruthy());
  });

  it('shows policy warnings before observe and keeps success response warnings', async () => {
    global.fetch = vi.fn((url) => String(url).includes('/api/screen/reflex')
      ? response({ ...reflex, warning: 'This observation used an unknown-policy model.' })
      : response({ ...vlmStatus, data_policy: 'unknown', data_policy_note: 'Custom VLM policy is unknown.', warning: 'Review screenshot contents.', retry_notice: retryNotice }));
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByText('Review screenshot contents.')).toBeTruthy());
    expect(screen.getByText('Custom VLM policy is unknown.')).toBeTruthy();
    expect(screen.getByText(retryNotice)).toBeTruthy();
    await pickAFile();
    fireEvent.click(screen.getByRole('button', { name: /observe screen/i }));
    await waitFor(() => expect(screen.getByText('A settings window is open.')).toBeTruthy());
    expect(screen.getByText('This observation used an unknown-policy model.')).toBeTruthy();
    expect(screen.getByText('Review screenshot contents.')).toBeTruthy();
  });

  it('never POSTs screenshot bytes to a non-loopback destination', async () => {
    global.fetch = vi.fn((url) => String(url).includes('/api/screen/reflex')
      ? response(reflex)
      : response({ ...vlmStatus, local: false, base_url: 'http://gpu-box.lan:8000' }));
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByText(/not loopback/i)).toBeTruthy());
    fireEvent.change(screen.getByLabelText('screenshot image file'), { target: { files: [new File(['image'], 'shot.png', {type:'image/png'})] } });
    await waitFor(() => expect(screen.getByText('loaded · shot.png')).toBeTruthy());
    const submit = screen.getByRole('button', { name: /observe screen/i });
    expect(submit.disabled).toBe(true);
    fireEvent.click(submit);
    expect(vi.mocked(global.fetch).mock.calls.filter(([u]) => String(u).includes('/api/screen/reflex'))).toHaveLength(0);
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('renders an ok:true generated:false result as no answer instead of silent success', async () => {
    reflex = { ok: true, generated: false, reason: 'inference did not complete', answer: 'must not appear' };
    render(<ScreenReflexPanel />);
    await pickAFile();
    fireEvent.click(screen.getByRole('button', { name: /observe screen/i }));
    await waitFor(() => expect(screen.getByText('inference did not complete')).toBeTruthy());
    expect(screen.queryByText('must not appear')).toBeNull();
  });

  it('offers capture screen when getDisplayMedia exists and surfaces a denial', async () => {
    const getDisplayMedia = vi.fn().mockRejectedValue(new Error('Permission denied'));
    Object.defineProperty(navigator, 'mediaDevices', { value: { getDisplayMedia }, configurable: true });
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getByRole('button', { name: /capture screen/i })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /capture screen/i }));
    await waitFor(() => expect(getDisplayMedia).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText(/refused · screen capture/i)).toBeTruthy());
  });
});

/** A browser whose picker gives one frame: what happened to the stream and the canvas is recorded. */
function browserWithAPicker({ pick = null, bytes = [3] } = {}) {
  const stopped = vi.fn();
  const stream = { getTracks: () => [{ stop: stopped }] };
  const atPick = [];
  const getDisplayMedia = vi.fn(() => {
    atPick.push(document.querySelector('[data-screen-ask]'));      // what a picture of this page would hold
    return pick ? pick(stream) : Promise.resolve(stream);
  });
  Object.defineProperty(navigator, 'mediaDevices', { value: { getDisplayMedia }, configurable: true });
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: () => {} });
  const widths = [];
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(function (done) {
    const size = bytes[Math.min(widths.length, bytes.length - 1)];
    widths.push(this.width);
    done(new Blob([new Uint8Array(size)], { type: 'image/png' }));
  });
  return { getDisplayMedia, stopped, widths, atPick };
}

const named = (name, message) => Object.assign(new Error(message), { name });
const posts = () => vi.mocked(global.fetch).mock.calls.filter(([, init]) => init?.method === 'POST')
  .filter(([url]) => /reflex|vlm/.test(String(url)));
const statusReads = () => vi.mocked(global.fetch).mock.calls.filter(([url]) => String(url).endsWith('/api/vlm/status'));
const press = (target = window, init = {}) => fireEvent.keyDown(target, { key: 'X', ctrlKey: true, shiftKey: true, ...init });
const answerBox = () => screen.queryByRole('dialog', { name: 'Answer about the screen' });
const settle = () => act(async () => { await new Promise((done) => setTimeout(done, 30)); });

describe('the screen shortcut, from any HUD page (T-0.65)', () => {
  let vlm;
  beforeAll(() => {
    HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
    HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
  });
  beforeEach(() => {
    resetPolling();
    localStorage.setItem('hud.seen', '1');
    vlm = vlmStatus;
    global.fetch = vi.fn((url) => {
      if (String(url).endsWith('/api/screen/reflex')) return response(reflex, reflexStatus === 200, reflexStatus);
      if (String(url).endsWith('/api/vlm/status')) return vlm ? response(vlm) : Promise.reject(new TypeError('offline'));
      return response({ error: 'not initialized' }, false, 503);
    });
  });
  afterEach(() => { resetPolling(); vi.restoreAllMocks(); history.replaceState(null, '', '/'); });

  async function open(path = '/v2/cockpit') {
    history.replaceState(null, '', path);
    const view = render(<App />);
    await waitFor(() => expect(document.querySelector('.hud-root')).not.toBeNull());
    return view;
  }

  it('one press leads to one capture, one POST and the answer over the page', async () => {
    const browser = browserWithAPicker();
    await open('/v2/work');
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1);
    expect(posts()).toHaveLength(1);
    const [url, init] = posts()[0];
    expect(String(url)).toBe('/api/screen/reflex');
    expect(JSON.parse(init.body)).toEqual({ image_base64: 'AAAA', question: '', mode: 'answer' });
    expect(browser.stopped).toHaveBeenCalledTimes(1);              // the browser stops sharing
    expect(location.pathname).toBe('/v2/work');                    // the page is still there, beneath
    expect(document.querySelector('[data-frame="page"]')).not.toBeNull();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(answerBox()).toBeNull();
  });

  it.each(['/v2/cockpit', '/v2/chat', '/v2/glance', '/v2/admin', '/v2/console/logs'])('answers on %s', async (path) => {
    browserWithAPicker();
    await open(path);
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    expect(posts()).toHaveLength(1);
  });

  it('answers over Cinema, and Escape closes the answer before Cinema', async () => {
    browserWithAPicker();
    await open();
    fireEvent.keyDown(window, { key: 'm' });
    await waitFor(() => expect(document.querySelector('.cinema')).not.toBeNull());
    press();
    await waitFor(() => expect(answerBox()).not.toBeNull());
    const layer = Number(answerBox().style.zIndex);
    expect(layer).toBeGreaterThan(90);                              // .cinema and .wall are 90 in styles.css
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(answerBox()).toBeNull();
    expect(document.querySelector('.cinema')).not.toBeNull();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(document.querySelector('.cinema')).toBeNull();
  });

  it('answers above an open modal dialog, which paints over every z-index', async () => {
    browserWithAPicker();
    const shownOnTop = [];
    const had = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'showPopover');
    Object.defineProperty(HTMLElement.prototype, 'showPopover', { configurable: true, writable: true,
      value() { shownOnTop.push([this.getAttribute('aria-label'), this.getAttribute('popover')]); } });
    try {
      await open();
      press();
      await waitFor(() => expect(document.querySelector('[data-screen-ask="answer"]')).not.toBeNull());
      expect(shownOnTop).toEqual([['Answer about the screen', 'manual']]);
    } finally {
      if (had) Object.defineProperty(HTMLElement.prototype, 'showPopover', had);
      else delete HTMLElement.prototype.showPopover;
    }
  });

  it('answers while the message box or the conversation has the focus, and types nothing', async () => {
    const browser = browserWithAPicker();
    await open();
    const box = document.querySelector('[data-composer]');
    expect(press(box)).toBe(false);                                  // the key is the HUD's: the default is prevented
    await waitFor(() => expect(answerBox()).not.toBeNull());
    press(document.querySelector('[role="log"]') || document.body);
    await waitFor(() => expect(posts()).toHaveLength(2));
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(2);
  });

  it('a cancelled picker makes no POST and says that nothing was sent', async () => {
    const browser = browserWithAPicker({ pick: () => Promise.reject(named('NotAllowedError', 'Permission denied')) });
    await open();
    press();
    await waitFor(() => expect(answerBox()?.textContent).toMatch(/Nothing was sent.*Permission denied/));
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1);
    await settle();
    expect(posts()).toHaveLength(0);
  });

  it.each([
    ['missing', { configured: false, backend: 'off', reason: 'vlm_not_configured' }, 'no VLM configured · vlm_not_configured — the reflex will refuse rather than guess'],
    ['remote', { ...vlmStatus, local: false, base_url: 'http://gpu-box.lan:8000' }, 'http://gpu-box.lan:8000 is not loopback — the route refuses it (a local VLM on the Nerva server is required)'],
    ['one that does not say it is local', { ...vlmStatus, local: undefined }, 'http://localhost:1234/v1 is not loopback — the route refuses it (a local VLM on the Nerva server is required)'],
  ])('a %s vision model gives the panel\'s own refusal before the picker opens', async (_name, status, sentence) => {
    const browser = browserWithAPicker();
    vlm = status;
    await open();
    press();
    await waitFor(() => expect(within(answerBox()).getByRole('alert').textContent).toContain(sentence));
    expect(browser.getDisplayMedia).not.toHaveBeenCalled();
    expect(posts()).toHaveLength(0);
    expect(within(answerBox()).getByRole('link').getAttribute('href')).toBe('/v2/console/screen-reflex');
    // the panel says it with the same words
    render(<ScreenReflexPanel />);
    await waitFor(() => expect(screen.getAllByText(sentence, { exact: false }).length).toBeGreaterThan(1));
  });

  it('opens no picker when the hub does not say which vision model it has', async () => {
    const browser = browserWithAPicker();
    vlm = null;
    await open();
    press();
    await waitFor(() => expect(within(answerBox()).getByRole('alert').textContent).toMatch(/vision model.*Nothing was captured/i));
    expect(browser.getDisplayMedia).not.toHaveBeenCalled();
  });

  it('asks the hub again on each press, so a model that moved off this machine is refused', async () => {
    const browser = browserWithAPicker();
    await open();
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    const reads = statusReads().length;
    vlm = { ...vlmStatus, local: false, base_url: 'http://gpu-box.lan:8000' };
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('is not loopback'));
    expect(statusReads().length).toBe(reads + 1);
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1);
    expect(posts()).toHaveLength(1);
  });

  it('a held key and a second press while the picker is open open no second picker', async () => {
    let choose;
    const browser = browserWithAPicker({ pick: (stream) => new Promise((done) => { choose = () => done(stream); }) });
    await open();
    press();
    press(window, { repeat: true });
    await waitFor(() => expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1));
    press();
    press(window, { repeat: true });
    await settle();
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1);
    await act(async () => { choose(); });
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    expect(posts()).toHaveLength(1);
    press(window, { repeat: true });                                 // still held after the answer
    await settle();
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1);
  });

  it('keeps its own box out of the picture', async () => {
    const browser = browserWithAPicker();
    await open();
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    press();
    await waitFor(() => expect(posts()).toHaveLength(2));
    expect(browser.atPick).toEqual([null, null]);
  });

  it('sends nothing when the HUD closes while the picker is open', async () => {
    let choose;
    const browser = browserWithAPicker({ pick: (stream) => new Promise((done) => { choose = () => done(stream); }) });
    const view = await open();
    press();
    await waitFor(() => expect(browser.getDisplayMedia).toHaveBeenCalledTimes(1));
    view.unmount();
    await act(async () => { choose(); });
    await settle();
    expect(browser.stopped).toHaveBeenCalled();
    expect(posts()).toHaveLength(0);
  });

  it('closing the box while the model reads drops that answer, and the next press works', async () => {
    browserWithAPicker();
    await open();
    let answer;
    const served = global.fetch;
    global.fetch = vi.fn((url, init) => (String(url).endsWith('/api/screen/reflex') && !answer
      ? new Promise((done) => { answer = () => done({ ok: true, status: 200, json: async () => ({ ...reflex, answer: 'the old answer' }) }); })
      : served(url, init)));
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('Reading the picture'));
    fireEvent.click(within(answerBox()).getByRole('button', { name: 'Close' }));
    expect(answerBox()).toBeNull();
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    await act(async () => { answer(); });
    await settle();
    expect(answerBox().textContent).not.toContain('the old answer');
  });

  it('when the browser wants a click first, the box offers one and the click opens the picker', async () => {
    let first = true;
    const browser = browserWithAPicker({ pick: (stream) => {
      if (!first) return Promise.resolve(stream);
      first = false;
      return Promise.reject(named('InvalidStateError', 'requires transient activation'));
    } });
    await open();
    press();
    await waitFor(() => expect(answerBox()).not.toBeNull());
    expect(posts()).toHaveLength(0);
    fireEvent.click(within(answerBox()).getByRole('button', { name: 'Choose what to capture' }));
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    expect(browser.getDisplayMedia).toHaveBeenCalledTimes(2);
    expect(browser.atPick[1]).toBeNull();
    expect(posts()).toHaveLength(1);
  });

  it('says so in a browser with no screen picker, and points at the panel', async () => {
    await open();
    press();
    await waitFor(() => expect(within(answerBox()).getByRole('alert').textContent).toMatch(/no screen picker/));
    expect(within(answerBox()).getByRole('link').getAttribute('href')).toBe('/v2/console/screen-reflex');
    expect(posts()).toHaveLength(0);
  });

  it('shows the hub\'s own refusal, and an empty result is no answer', async () => {
    browserWithAPicker();
    await open();
    reflexStatus = 503;
    reflex = { ok: false, generated: false, reason: 'screen reflex refuses a non-loopback VLM' };
    press();
    await waitFor(() => expect(within(answerBox()).getByRole('alert').textContent).toContain('screen reflex refuses a non-loopback VLM (503)'));
    reflexStatus = 200;
    reflex = { ok: true, generated: false, reason: 'inference did not complete', answer: 'must not appear' };
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('inference did not complete'));
    expect(answerBox().textContent).not.toContain('must not appear');
  });

  it('shows what a screen says as text, with the model\'s data warnings beside it', async () => {
    browserWithAPicker();
    vlm = { ...vlmStatus, warning: 'Vision data handling is unknown.', retry_notice: retryNotice };
    reflex = { ...reflex, answer: '<img src=x onerror=alert(1)>', warning: 'Vision data handling is unknown.' };
    await open();
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('<img src=x onerror=alert(1)>'));
    expect(answerBox().querySelector('img')).toBeNull();
    expect(within(answerBox()).getAllByText('Vision data handling is unknown.')).toHaveLength(1);
    expect(within(answerBox()).getByText(retryNotice)).toBeTruthy();
  });

  it('scales a picture over the hub\'s 8 MB cap down before it is sent', async () => {
    const browser = browserWithAPicker({ bytes: [(8 << 20) + 1, 6] });
    await open();
    press();
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(browser.widths).toEqual([1280, 640]);
    expect(JSON.parse(posts()[0][1].body).image_base64).toBe('AAAAAAAA');
  });

  it('the demo sample sends nothing and says why', async () => {
    const browser = browserWithAPicker();
    await open('/v2/cockpit?demo=1');
    press();
    await waitFor(() => expect(answerBox()?.textContent).toMatch(/demo sample/i));
    expect(browser.getDisplayMedia).not.toHaveBeenCalled();
    expect(statusReads()).toHaveLength(0);
    expect(posts()).toHaveLength(0);
  });

  it('the person can change the key in the Keyboard Shortcuts panel, and the panel names it', async () => {
    const browser = browserWithAPicker();
    const view = await open();
    fireEvent.keyDown(window, { key: '/', ctrlKey: true });
    fireEvent.click(await screen.findByRole('button', { name: 'Rebind Ask about the screen' }));
    fireEvent.keyDown(window, { key: 'y' });                         // a bare letter would eat what is typed: not taken
    fireEvent.keyDown(window, { key: 'y', altKey: true });
    fireEvent.keyDown(window, { key: 'Escape' });
    press();
    await settle();
    expect(browser.getDisplayMedia).not.toHaveBeenCalled();          // the old key is free again
    fireEvent.keyDown(window, { key: 'y', altKey: true });
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY))).toEqual({ 'session.screen': 'alt+y' });
    view.unmount();
    render(<ScreenReflexPanel />);
    expect(await screen.findByText(/Alt\+Y/)).toBeTruthy();
  });

  it('a page reached by a link still answers', async () => {
    browserWithAPicker();
    await open();
    act(() => navigateHud('/v2/trust'));
    press();
    await waitFor(() => expect(answerBox()?.textContent).toContain('A settings window is open.'));
  });
});
