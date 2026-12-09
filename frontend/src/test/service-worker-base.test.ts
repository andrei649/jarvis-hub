// @vitest-environment node
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { expect, it, vi } from 'vitest';

function worker(prefix: string) {
  const handlers: Record<string, Function> = {};
  const names = ['another-app', 'nerva-hud-v2:other:1'];
  const deleted: string[] = [];
  const opened: string[] = [];
  const put = vi.fn();
  const caches = { keys: async () => names, delete: async (key: string) => deleted.push(key),
    open: async (key: string) => { opened.push(key); return {add: vi.fn(), put, match: vi.fn()}; }, match: vi.fn() };
  runInNewContext(readFileSync(new URL('../../public/sw-v2.js', import.meta.url), 'utf8'), {
    URL, Response, ReadableStream, setTimeout, clearTimeout, fetch: vi.fn().mockResolvedValue(new Response('ok')), caches,
    self: {location: {origin:'https://example.test'}, registration: {scope:`https://example.test${prefix}/`},
      clients:{claim:vi.fn()}, skipWaiting:vi.fn(), addEventListener:(name:string, fn:Function) => handlers[name] = fn },
  });
  return {handlers, deleted, opened, caches, put};
}
it('hands a private download to one local frame only and never caches it', async () => {
  const w = worker('/nerva');
  const id = 'a'.repeat(32);
  const postMessage = vi.fn();
  const stream = new Response('synthetic archive').body;
  const message = {origin:'https://example.test', source:{url:'https://example.test/nerva/v2/console/backup'},
    ports:[{postMessage, close:vi.fn()}], data:{type:'backup-save', id, stream, filename:'archive.tar.gz'}};
  w.handlers.message({...message, origin:'https://other.test'});
  w.handlers.message({...message, source:{url:'https://example.test/other/v2/'}});
  expect(postMessage).not.toHaveBeenCalled();
  w.handlers.message(message);
  expect(postMessage).toHaveBeenCalledWith('ready');
  const request = (key: string, path='/nerva/_backup-save') => {
    const respondWith = vi.fn();
    w.handlers.fetch({request:{method:'POST', mode:'navigate', destination:'iframe',
      url:'https://example.test'+path, headers:new Headers({'Content-Type':'application/x-www-form-urlencoded'}),
      text:async () => 'id='+key}, respondWith});
    return respondWith.mock.calls[0]?.[0];
  };
  expect(request(id, '/other/_backup-save')).toBeUndefined();
  expect(request(id, '/nerva/api/admin/backup')).toBeUndefined();
  expect((await request('b'.repeat(32))).ok).toBe(false);
  expect((await request(id+'extra')).ok).toBe(false);
  const response = await request(id);
  expect(response.headers.get('cache-control')).toBe('no-store');
  expect(response.headers.get('content-disposition')).toContain('archive.tar.gz');
  expect(await response.text()).toBe('synthetic archive');
  expect(postMessage).toHaveBeenCalledWith('started');
  expect((await request(id)).ok).toBe(false);
  expect(w.opened).toEqual([]);
});

it('cancels a transfer the browser never claimed', async () => {
  vi.useFakeTimers();
  try {
    const w = worker('/nerva');
    const cancel = vi.fn(), close = vi.fn();
    const stream = new ReadableStream({cancel});
    w.handlers.message({origin:'https://example.test', source:{url:'https://example.test/nerva/'},
      ports:[{postMessage:vi.fn(), close}], data:{type:'backup-save', id:'c'.repeat(32), stream, filename:'a.enc'}});
    await vi.advanceTimersByTimeAsync(16000);
    expect(cancel).toHaveBeenCalledOnce();
    expect(close).toHaveBeenCalledOnce();
  } finally { vi.useRealTimers(); }
});

it('keeps unrelated origin caches during activation', async () => {
  const w = worker('/nerva'); let pending: Promise<unknown> = Promise.resolve();
  w.handlers.activate({waitUntil:(p:Promise<unknown>) => pending=p}); await pending;
  expect(w.deleted).toEqual([]);
});
it('uses distinct caches and shell URLs for two deployment prefixes', async () => {
  const one = worker('/one'), two = worker('/two');
  for (const w of [one,two]) {let p: Promise<unknown> = Promise.resolve(); w.handlers.install({waitUntil:(v:Promise<unknown>) => p=v}); await p;}
  expect(one.opened[0]).not.toBe(two.opened[0]);
});
it('intercepts only its prefixed HUD assets and navigation, never APIs or another app', () => {
  const w = worker('/nerva');
  for (const path of ['/api/private','/nerva/api/private','/v2/assets/x.js','/other/v2/chat']) {
    const respondWith = vi.fn();
    w.handlers.fetch({request:{method:'GET',url:'https://example.test'+path,mode:'navigate'},respondWith,waitUntil:vi.fn()});
    expect(respondWith).not.toHaveBeenCalled();
  }
  const respondWith = vi.fn();
  w.handlers.fetch({request:{method:'GET',url:'https://example.test/nerva/v2/assets/x.js',mode:'cors'},respondWith,waitUntil:vi.fn()});
  expect(respondWith).toHaveBeenCalledOnce();
});
it('keeps a successful asset cache write alive after returning the response', async () => {
  const w = worker('/nerva');
  let releasePut!: () => void;
  const write = new Promise<void>((resolve) => { releasePut = resolve; });
  w.put.mockImplementation(() => write);
  const lifetimes: Promise<unknown>[] = [];
  let response!: Promise<Response>;
  w.handlers.fetch({
    request: new Request('https://example.test/nerva/v2/assets/index-hash.js'),
    waitUntil: (promise: Promise<unknown>) => lifetimes.push(promise),
    respondWith: (promise: Promise<Response>) => { response = promise; },
  });
  expect((await response).ok).toBe(true);
  expect(w.put).toHaveBeenCalledOnce();
  expect(lifetimes).toHaveLength(1);
  let finished = false;
  void lifetimes[0].then(() => { finished = true; });
  await Promise.resolve();
  expect(finished).toBe(false);
  releasePut();
  await lifetimes[0];
  expect(finished).toBe(true);
});
