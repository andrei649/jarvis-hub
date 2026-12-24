import { afterEach, expect, it, vi } from 'vitest';
import { postReconnectStream } from '../api/client';

const frame = (id: number, event: object) => `id: ${id}\ndata: ${JSON.stringify(event)}\n\n`;
const accepted = (body: BodyInit) => new Response(body, { headers: { 'X-Nerva-Reconnect': '1' } });
const stop = () => new DOMException('Aborted', 'AbortError');

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('resumes a split stream with one original send, an exact cursor, and one delivery per event', async () => {
  const events: any[] = [];
  const calls: Array<{ path: string; init: RequestInit }> = [];
  const fetcher = vi.fn(async (path: string, init: RequestInit) => {
    calls.push({ path, init });
    if (path === '/chat/stream') return accepted(new ReadableStream<Uint8Array>({
      start(controller) {
        const bytes = new TextEncoder().encode(frame(1, { type: 'start' }) + ': ping\n\n' + frame(2, { type: 'token', text: 'Hel' }) + 'id: 3\ndata: {"type":"token","text":"lo"}');
        controller.enqueue(bytes.slice(0, 9)); controller.enqueue(bytes.slice(9)); controller.close();
      },
    }));
    if (path === '/chat/stream/resume') return accepted('\n' + frame(3, { type: 'token', text: 'lo' }) + frame(4, { type: 'end', text: 'Hello' }));
    return new Response(null, { status: 204 });
  });
  vi.stubGlobal('fetch', fetcher);
  await postReconnectStream('/chat/stream', { message: 'hi' }, e => events.push(e), {
    turnId: 'a'.repeat(32), isCurrent: () => true,
  });
  expect(events.map(e => e.type)).toEqual(['start', 'token', 'token', 'end']);
  expect(calls.map(c => c.path)).toEqual(['/chat/stream', '/chat/stream/resume', '/chat/stream/discard']);
  expect(calls[0].init.body).toBe(JSON.stringify({ message: 'hi' }));
  expect(calls[1].init.body).toBeUndefined();
  expect(calls[1].init.headers).toMatchObject({ 'Last-Event-ID': '2', 'X-Nerva-Turn-Id': 'a'.repeat(32) });
  expect(calls[2].init.headers).not.toHaveProperty('Last-Event-ID');
  const secret = (calls[0].init.headers as Record<string, string>)['X-Nerva-Reconnect'];
  expect(secret).toMatch(/^[a-f0-9]{64}$/);
  expect(calls[1].init.headers).toMatchObject({ 'X-Nerva-Reconnect': secret });
  expect(calls[2].init.headers).toMatchObject({ 'X-Nerva-Reconnect': secret });
  expect(calls.every(c => c.init.redirect === 'error')).toBe(true);
  expect(calls.every(c => !c.path.includes(secret))).toBe(true);
});

it('uses legacy events when the initial response does not accept reconnection', async () => {
  const events: any[] = [];
  const fetcher = vi.fn(async () => new Response('data: {"type":"end","text":"old"}\n\n'));
  vi.stubGlobal('fetch', fetcher);
  await postReconnectStream('/chat/stream', { message: 'hi' }, e => events.push(e), { turnId: 'b'.repeat(32), isCurrent: () => true });
  expect(events).toEqual([{ type: 'end', text: 'old' }]);
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('can resume at cursor zero after a transport failure before headers', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    paths.push(path);
    if (path === '/chat/stream') throw new TypeError('connection lost');
    if (path === '/chat/stream/resume') {
      expect((init.headers as Record<string, string>)['Last-Event-ID']).toBe('0');
      return accepted(frame(1, { type: 'start' }) + frame(2, { type: 'end', text: 'done' }));
    }
    return new Response(null, { status: 204 });
  }));
  await postReconnectStream('/chat/stream', { message: 'hi' }, () => {}, { turnId: 'c'.repeat(32), isCurrent: () => true });
  expect(paths).toEqual(['/chat/stream', '/chat/stream/resume', '/chat/stream/discard']);
});

it('resumes a reader transport drop without resending the prompt', async () => {
  const paths: string[] = [];
  const events: any[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    paths.push(path);
    if (path === '/chat/stream') return accepted(new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(frame(1, { type: 'start' })));
        setTimeout(() => controller.error(new TypeError('connection lost')), 0);
      },
    }));
    if (path === '/chat/stream/resume') {
      expect((init.headers as Record<string, string>)['Last-Event-ID']).toBe('1');
      return accepted(frame(2, { type: 'end', text: 'done' }));
    }
    return new Response(null, { status: 204 });
  }));
  await postReconnectStream('/chat/stream', { message: 'hi' }, e => events.push(e), { turnId: '4'.repeat(32), isCurrent: () => true });
  expect(events.map(e => e.type)).toEqual(['start', 'end']);
  expect(paths).toEqual(['/chat/stream', '/chat/stream/resume', '/chat/stream/discard']);
});

it('reconnects after seven seconds of silence while leaving the turn alive', async () => {
  vi.useFakeTimers();
  const paths: string[] = [];
  let started!: () => void;
  const firstFrame = new Promise<void>(resolve => { started = resolve; });
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    if (path === '/chat/stream') return accepted(new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(new TextEncoder().encode(frame(1, { type: 'start' }))); },
    }));
    if (path === '/chat/stream/resume') return accepted(frame(2, { type: 'end', text: 'done' }));
    return new Response(null, { status: 204 });
  }));
  const run = postReconnectStream('/chat/stream', {}, event => { if (event.type === 'start') started(); },
    { turnId: '5'.repeat(32), isCurrent: () => true });
  await firstFrame;
  await vi.advanceTimersByTimeAsync(7001);
  await run;
  expect(paths).toEqual(['/chat/stream', '/chat/stream/resume', '/chat/stream/discard']);
});

it.each([frame(2, { type: 'start' }), 'data: {"type":"start"}\n\n',
  'data: {"type":"start"}\nid: 1\n\n', frame(1, { type: 'start' }) + frame(3, { type: 'end' })])(
  'rejects missing or noncontiguous event ids', async (body) => {
    const events: any[] = [];
    const fetcher = vi.fn(async (path: string) => path === '/chat/stream' ? accepted(body) : new Response(null, { status: 204 }));
    vi.stubGlobal('fetch', fetcher);
    await expect(postReconnectStream('/chat/stream', {}, e => events.push(e), { turnId: 'd'.repeat(32), isCurrent: () => true }))
      .rejects.toThrow();
    expect(fetcher.mock.calls.map(call => call[0])).toEqual(['/chat/stream', '/chat/stream/discard']);
    expect(events.some(e => e.type === 'end')).toBe(false);
  },
);

it('discards an accepted relay after malformed JSON without resending the prompt', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    return path === '/chat/stream' ? accepted('id: 1\ndata: {bad}\n\n') : new Response(null, { status: 204 });
  }));
  await expect(postReconnectStream('/chat/stream', {}, () => {}, { turnId: '7'.repeat(32), isCurrent: () => true }))
    .rejects.toThrow();
  expect(paths).toEqual(['/chat/stream', '/chat/stream/discard']);
});

it('waits out a temporary gateway failure and resumes each break from the last delivered token', async () => {
  vi.useFakeTimers();
  const cursors: string[] = [];
  const words: string[] = [];
  const fetcher = vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/chat/stream') return accepted(frame(1, {type:'token', text:'one'}));
    if (path === '/chat/stream/discard') return new Response(null, {status:204});
    expect(init.body).toBeUndefined();
    cursors.push(new Headers(init.headers).get('Last-Event-ID')!);
    if (cursors.length === 1) return new Response(null, {status:503, headers:{'Retry-After':'5'}});
    if (cursors.length === 2) return accepted(new ReadableStream({
      start(controller) {
        setTimeout(() => {
          controller.enqueue(new TextEncoder().encode(frame(2, {type:'token', text:'two'})));
          controller.close();
        }, 6000);
      },
    }));
    return accepted(frame(3, {type:'end'}));
  });
  vi.stubGlobal('fetch', fetcher);
  const run = expect(postReconnectStream('/chat/stream', {}, e => { if (e.text) words.push(e.text); },
    {turnId:'c'.repeat(32), isCurrent:() => true})).resolves.toBeUndefined();
  await vi.advanceTimersByTimeAsync(4999);
  expect(cursors).toEqual(['1']);
  await vi.advanceTimersByTimeAsync(12000);
  await run;
  expect(cursors).toEqual(['1', '1', '2']);
  expect(words).toEqual(['one', 'two']);
  expect(fetcher.mock.calls.filter(([path]) => path === '/chat/stream')).toHaveLength(1);
});

it('gives a second drop its own time although the reply said nothing since the first', async () => {
  vi.useFakeTimers();
  const events: any[] = [];
  const paths: string[] = [];
  let resumed = 0;
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    if (path === '/chat/stream') return accepted(frame(1, { type: 'token', text: 'one' }));
    if (path === '/chat/stream/discard') return new Response(null, { status: 204 });
    resumed += 1;
    // A long tool: only the hub's sign of life for 20 seconds, twice the time a drop gets here.
    if (resumed === 1) return accepted(new ReadableStream({
      start(controller) {
        for (let at = 2000; at <= 20_000; at += 2000)
          setTimeout(() => controller.enqueue(new TextEncoder().encode(': ping\n\n')), at);
        setTimeout(() => controller.close(), 20_500);
      },
    }));
    if (resumed < 5) throw new TypeError('network down');
    return accepted(frame(2, { type: 'end', text: 'one' }));
  }));
  const run = expect(postReconnectStream('/chat/stream', {}, event => events.push(event),
    { turnId: '6'.repeat(32), isCurrent: () => true })).resolves.toBeUndefined();
  await vi.advanceTimersByTimeAsync(40_000);
  await run;
  expect(events.map(event => event.type)).toEqual(['token', 'end']);
  expect(paths.filter(path => path === '/chat/stream')).toHaveLength(1);
});

it.each([502, 504])('bounds resume retries on HTTP %i even if no frame arrives', async status => {
  vi.useFakeTimers();
  const paths: string[] = [];
  vi.stubGlobal('fetch', async (path:string) => {
    paths.push(path);
    return path === '/chat/stream' ? accepted('') : new Response(null, {status});
  });
  const run = expect(postReconnectStream('/chat/stream', {}, () => {},
    {turnId:'d'.repeat(32), isCurrent:() => true})).rejects.toMatchObject({reconnectUncertain:true, reconnectExpired:true});
  await vi.advanceTimersByTimeAsync(10001);
  await run;
  expect(paths.filter(path => path === '/chat/stream')).toHaveLength(1);
  expect(paths.filter(path => path.endsWith('/resume')).length).toBeGreaterThan(1);
  expect(paths.length).toBeLessThan(20);
  expect(paths[paths.length - 1]).toBe('/chat/stream/discard');
});

it('checks for an existing reply after a gateway timeout without submitting the question twice', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', async (path:string, init:RequestInit) => {
    paths.push(path);
    if (path === '/chat/stream') return new Response(null, {status:504});
    if (path === '/chat/stream/discard') return new Response(null, {status:204});
    expect(init.body).toBeUndefined();
    expect(new Headers(init.headers).get('Last-Event-ID')).toBe('0');
    return accepted(frame(1, {type:'end', text:'done'}));
  });
  const events: string[] = [];
  await postReconnectStream('/chat/stream', {}, e => events.push(e.text),
    {turnId:'e'.repeat(32), isCurrent:() => true});
  expect(events).toEqual(['done']);
  expect(paths).toEqual(['/chat/stream','/chat/stream/resume','/chat/stream/discard']);
});

it('honours Stop during a dated retry delay', async () => {
  vi.useFakeTimers();
  const ctl = new AbortController();
  const paths: string[] = [];
  vi.stubGlobal('fetch', async (path:string) => {
    paths.push(path);
    return path === '/chat/stream' ? accepted('') : new Response(null, {
      status:503, headers:{'Retry-After':new Date(Date.now()+8000).toUTCString()},
    });
  });
  const run = expect(postReconnectStream('/chat/stream', {}, () => {},
    {turnId:'e'.repeat(32), isCurrent:() => true, signal:ctl.signal})).rejects.toMatchObject({name:'AbortError'});
  await vi.advanceTimersByTimeAsync(1500);
  ctl.abort();
  await run;
  expect(paths).toEqual(['/chat/stream','/chat/stream/resume','/chat/stream/discard']);
});

it('does not resume after HTTP refusal or identity change', async () => {
  const fetcher = vi.fn(async () => new Response('{}', { status: 403 }));
  vi.stubGlobal('fetch', fetcher);
  await expect(postReconnectStream('/chat/stream', {}, () => {}, { turnId: 'e'.repeat(32), isCurrent: () => true })).rejects.toMatchObject({ status: 403 });
  expect(fetcher).toHaveBeenCalledTimes(1);
  fetcher.mockImplementationOnce(async () => accepted(frame(1, { type: 'start' })));
  await expect(postReconnectStream('/chat/stream', {}, () => {}, { turnId: 'f'.repeat(32), isCurrent: () => false })).rejects.toThrow();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('stops after identity changes during a streamed turn', async () => {
  let current = true;
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    return accepted(frame(1, { type: 'start' }));
  }));
  await expect(postReconnectStream('/chat/stream', {}, () => { current = false; },
    { turnId: '2'.repeat(32), isCurrent: () => current })).rejects.toThrow(/identity changed/);
  expect(paths).toEqual(['/chat/stream']);
});

it('aborts without retry and discards with the same secret', async () => {
  const ctl = new AbortController();
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    if (path === '/chat/stream') { ctl.abort(); throw stop(); }
    return new Response(null, { status: 204 });
  }));
  await expect(postReconnectStream('/chat/stream', {}, () => {}, { turnId: '1'.repeat(32), isCurrent: () => true, signal: ctl.signal }))
    .rejects.toMatchObject({ name: 'AbortError' });
  expect(paths).toEqual(['/chat/stream', '/chat/stream/discard']);
});

it('cancels a stalled response and discards on an explicit stop', async () => {
  const ctl = new AbortController();
  const paths: string[] = [];
  const cancel = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    if (path === '/chat/stream') return accepted(new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(new TextEncoder().encode(frame(1, { type: 'start' }))); },
      cancel,
    }));
    return new Response(null, { status: 204 });
  }));
  const run = postReconnectStream('/chat/stream', {}, () => ctl.abort(),
    { turnId: '6'.repeat(32), isCurrent: () => true, signal: ctl.signal });
  await expect(run).rejects.toMatchObject({ name: 'AbortError' });
  expect(paths).toEqual(['/chat/stream', '/chat/stream/discard']);
  expect(cancel).toHaveBeenCalled();
});
