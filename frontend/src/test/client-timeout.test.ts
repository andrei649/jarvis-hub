import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiDownload, apiFetchOnce, apiFollow, apiGet, apiGetBlob, apiPost, ownerTokenWorks, READ_LIMIT_MS, readLimit, tokenRefused } from '../api/client';
import { loadJarvisData } from '../api/loaders';
import { _resetOwnerSessionForTests, loadOwnerSession, outsideProvider, ownerSession, signIn } from '../api/owner-session';
import { downloadAttachment, uploadAttachment } from '../panels/kanban/api';

/** AUD-15: a hub that stops answering shows as an error, not as a page that loads for ever. */
const never = () => new Promise<never>(() => {});
const ends = async (work: Promise<unknown>) => {
  let how = 'open';
  work.then(() => { how = 'answered'; }, (err) => { how = err?.name || String(err); });
  return { at: async (ms: number) => { await vi.advanceTimersByTimeAsync(ms); return how; } };
};

describe('reads give up', () => {
  let signals: (AbortSignal | null | undefined)[];
  beforeEach(() => { vi.useFakeTimers(); signals = []; });
  afterEach(() => { vi.useRealTimers(); });
  const hub = (answer: () => unknown) => {
    global.fetch = vi.fn((_url: string, init: RequestInit) => { signals.push(init.signal); return answer(); }) as any;
  };

  it('when no answer comes', async () => {
    hub(never);
    const read = await ends(apiGet('/status'));
    expect(await read.at(READ_LIMIT_MS - 1)).toBe('open');
    expect(await read.at(1)).toBe('TimeoutError');
    expect(signals[0]!.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('when the answer begins and never ends', async () => {
    hub(async () => ({ ok: true, status: 200, json: never }));
    const read = await ends(apiGet('/status'));
    expect(await read.at(READ_LIMIT_MS - 1)).toBe('open');
    expect(await read.at(1)).toBe('TimeoutError');
  });

  it('after the caller\'s own time, or never when it says so', async () => {
    hub(never);
    const short = await ends(apiGet('/status', { timeoutMs: 500 }));
    expect(await short.at(500)).toBe('TimeoutError');
    const none = await ends(apiGet('/status', { timeoutMs: 0 }));
    expect(await none.at(READ_LIMIT_MS * 100)).toBe('open');
  });

  it('later where the hub may honestly take long', async () => {
    for (const path of ['/api/jobs/doctor', '/api/security/audit/verify', '/api/models/local', '/api/llm/local-fallback?include_models=true',
      '/api/acquisition/ledger/export?limit=5', '/api/pets/a/export', '/api/artifacts/ba-1/text', '/nerva/api/workspace/admin/audit/verify']) expect(readLimit(path), path).toBeGreaterThan(READ_LIMIT_MS);
    for (const path of ['/status', '/api/artifacts/ba-1/blob', '/nerva/api/workspace/admin/audit?limit=5', '/api/models/localised', '/api/doctors', '/api/exports-list']) expect(readLimit(path), path).toBe(READ_LIMIT_MS);
  });

  it('but a write waits: it may be done already', async () => {
    hub(never);
    const write = await ends(apiPost('/api/jobs', {}));
    expect(await write.at(READ_LIMIT_MS * 100)).toBe('open');
    expect(signals[0]).toBeUndefined();
  });

  it('and a file may take its time once it has begun to arrive', async () => {
    let arrive!: (blob: Blob) => void;
    hub(async () => ({ ok: true, status: 200, blob: () => new Promise((resolve) => { arrive = resolve; }) }));
    const file = await ends(apiGetBlob('/api/files/download'));
    expect(await file.at(READ_LIMIT_MS * 10)).toBe('open');
    arrive(new Blob(['x']));
    expect(await file.at(0)).toBe('answered');
    hub(never);
    const silent = await ends(apiGetBlob('/api/files/download'));
    expect(signals[1]!.aborted).toBe(false);
    await silent.at(READ_LIMIT_MS);
    expect(signals[1]!.aborted).toBe(true);
  });

  it('and the first read without an answer speaks for the whole boot', async () => {
    hub(never);
    const boot = loadJarvisData(false);
    await vi.advanceTimersByTimeAsync(READ_LIMIT_MS);
    expect((await boot).serverUp).toBe(false);
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });
});

/** What a browser does with a request it stops: the answer, or the part of it still to come, fails as an abort. */
const stopped = (signal?: AbortSignal | null) => new Promise<never>((_, reject) => {
  signal?.addEventListener('abort', () => reject(new DOMException('BodyStreamBuffer was aborted', 'AbortError')));
});
const headers = new Headers({ 'Content-Type': 'application/json' });

describe('a one-attempt read, and the direct reads', () => {
  let asked: { url: string; init: RequestInit }[];
  beforeEach(() => { vi.useFakeTimers(); asked = []; _resetOwnerSessionForTests(); localStorage.clear(); });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); _resetOwnerSessionForTests(); localStorage.clear(); });
  const hub = (answer: (init: RequestInit, url: string) => unknown) => vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit = {}) => {
    asked.push({ url: String(url), init }); return answer(init, String(url));
  }));
  const silent = (init: RequestInit) => stopped(init.signal);
  const half = async (init: RequestInit) => ({ ok: true, status: 200, headers, json: () => stopped(init.signal), text: () => stopped(init.signal), blob: () => stopped(init.signal) });

  it.each([['without an answer', silent], ['whose answer never ends', half]])('%s ends after 30 seconds, and says why', async (_, answer) => {
    hub(answer);
    const read = await ends(apiFetchOnce('/api/os/status').then((response) => response.json()));
    expect(await read.at(READ_LIMIT_MS - 1)).toBe('open');
    expect(await read.at(1)).toBe('TimeoutError');
    expect(asked[0].init.signal!.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('leaves no clock running once the answer was read', async () => {
    hub(async () => new Response('{"ok":true}', { headers }));
    const response = await apiFetchOnce('/api/os/status');
    expect([response.status, response.headers.get('Content-Type'), await response.json()]).toEqual([200, 'application/json', { ok: true }]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('follows its caller, before the answer and in the middle of it', async () => {
    for (const answer of [silent, half]) {
      hub(answer);
      const own = new AbortController();
      const read = await ends(apiFetchOnce('/api/os/status', { signal: own.signal }).then((response) => response.json()));
      expect(await read.at(1000)).toBe('open');
      own.abort();
      expect(await read.at(0)).toBe('AbortError');
      expect(vi.getTimerCount()).toBe(0);
    }
  });

  it('but a one-attempt write waits', async () => {
    hub(silent);
    for (const method of ['POST', 'PATCH', 'DELETE'] as const) {
      const write = await ends(apiFetchOnce('/api/jobs/1', { method }));
      expect(await write.at(READ_LIMIT_MS * 100)).toBe('open');
    }
    expect(asked.map(({ init }) => init.signal)).toEqual([undefined, undefined, undefined]);
  });

  it('and an event stream stays open: before its first event, and between two', async () => {
    let say!: (text: string) => void;
    const heard: unknown[] = [];
    hub(async () => new Response(new ReadableStream({ start: (out) => { say = (text) => out.enqueue(new TextEncoder().encode(text)); } })));
    const stream = await ends(apiFollow('/api/ops/stream', (event) => heard.push(event)));
    expect(await stream.at(READ_LIMIT_MS * 100)).toBe('open');
    say('data: {"n":1}\n\n');
    expect(await stream.at(READ_LIMIT_MS * 100)).toBe('open');
    expect(heard).toEqual([{ n: 1 }]);
    hub(silent);
    const slow = await ends(apiFetchOnce('/api/voice/listening/stream', { accept: 'text/event-stream' }));
    expect(await slow.at(READ_LIMIT_MS * 100)).toBe('open');
  });

  it.each([['silence', silent], ['half an answer', half]])('the owner session: %s is not "signed out", and the next need asks again', async (_, answer) => {
    hub(answer);
    const read = loadOwnerSession();
    let known: unknown;
    void read.then((session) => { known = session; });
    await vi.advanceTimersByTimeAsync(READ_LIMIT_MS - 1);
    expect(known).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(known).toEqual({ signed_in: false, unread: true });
    expect(ownerSession()).toBeNull();
    hub(async () => new Response('{"signed_in":true,"csrf":"c"}', { headers }));
    expect(await loadOwnerSession()).toEqual({ signed_in: true, csrf: 'c' });
    expect(ownerSession()?.csrf).toBe('c');
  });

  it('a session read that gives up late does not undo a sign-in made meanwhile', async () => {
    hub((init, url) => (url.endsWith('/login') ? Promise.resolve(new Response('{"signed_in":true,"csrf":"c"}', { headers })) : silent(init)));
    void loadOwnerSession();
    expect(await signIn('owner-secret')).toEqual({ ok: true });
    await vi.advanceTimersByTimeAsync(READ_LIMIT_MS * 2);
    expect(ownerSession()?.signed_in).toBe(true);
  });

  it('nor does one that is answered late, with what was true before the sign-in', async () => {
    let answer!: (response: Response) => void;
    hub((_init, url) => (url.endsWith('/login') ? Promise.resolve(new Response('{"signed_in":true,"csrf":"c"}', { headers })) : new Promise((done) => { answer = done; })));
    const read = loadOwnerSession();
    expect(await signIn('owner-secret')).toEqual({ ok: true });
    answer(new Response('{"signed_in":false}', { headers }));
    expect((await read).signed_in).toBe(true);
    expect(ownerSession()?.csrf).toBe('c');
  });

  it.each([['silence', silent], ['half an answer', half]])('the sign-in providers: %s is an error, not "none"', async (_, answer) => {
    hub(answer);
    const read = await ends(outsideProvider());
    expect(await read.at(READ_LIMIT_MS - 1)).toBe('open');
    expect(await read.at(1)).toBe('TimeoutError');
    hub(async () => new Response('{}', { status: 404, headers }));
    expect(await outsideProvider()).toBeNull();
  });

  it('the questions about a kept token end too', async () => {
    hub(silent);
    let user: unknown, owner: unknown;
    void tokenRefused('guest-token').then((refused) => { user = refused; });
    vi.stubGlobal('location', { hostname: 'nerva.lan', origin: 'http://nerva.lan', protocol: 'http:' });
    localStorage.setItem('hud.admin_token', 'owner-token');
    void ownerTokenWorks().then((works) => { owner = works; });
    await vi.advanceTimersByTimeAsync(READ_LIMIT_MS);
    expect([asked.length, user, owner]).toEqual([2, false, false]);
  });

  it('a board attachment has to begin in time, and may then take long; its refusal may not', async () => {
    hub(silent);
    const mute = await ends(downloadAttachment('main', 3));
    expect(await mute.at(READ_LIMIT_MS - 1)).toBe('open');
    expect(await mute.at(1)).toBe('TimeoutError');
    hub(half);
    const begun = await ends(downloadAttachment('main', 3));
    expect(await begun.at(READ_LIMIT_MS * 100)).toBe('open');
    hub(async (init) => ({ ok: false, status: 500, headers, json: () => stopped(init.signal) }));
    const refused = await ends(downloadAttachment('main', 3));
    expect(await refused.at(READ_LIMIT_MS)).toBe('Error');
    hub(silent);
    const upload = await ends(uploadAttachment('main', 'T-1', new File(['x'], 'a.txt')));
    expect(await upload.at(READ_LIMIT_MS * 100)).toBe('open');
  });

  it('a file that is streamed to disk has to begin in time as well', async () => {
    localStorage.setItem('hud.admin_token', 'owner-token');
    vi.stubGlobal('showSaveFilePicker', vi.fn(async () => ({ createWritable: vi.fn() })));
    hub(silent);
    const download = await ends(apiDownload('/api/files/download?path=a', 'a', { admin: true }));
    expect(await download.at(READ_LIMIT_MS - 1)).toBe('open');
    expect(await download.at(1)).toBe('TimeoutError');
  });
});
