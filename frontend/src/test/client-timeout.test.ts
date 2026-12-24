import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiGet, apiGetBlob, apiPost, READ_LIMIT_MS, readLimit } from '../api/client';
import { loadJarvisData } from '../api/loaders';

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
      '/api/acquisition/ledger/export?limit=5', '/api/pets/a/export']) expect(readLimit(path), path).toBeGreaterThan(READ_LIMIT_MS);
    for (const path of ['/status', '/api/models/localised', '/api/doctors', '/api/exports-list']) expect(readLimit(path), path).toBe(READ_LIMIT_MS);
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
