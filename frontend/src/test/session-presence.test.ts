import {afterEach, expect, it, vi} from 'vitest';
import {chatIsMissing, watchChat} from '../session-presence';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it('reconnects after an outage and only announces a definite retirement', async () => {
  vi.useFakeTimers();
  const fetch = vi.fn()
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(Response.json({state:'present', instance:'one'}))
    .mockResolvedValueOnce(Response.json({state:'missing', instance:null}));
  vi.stubGlobal('fetch', fetch);
  const missing = vi.fn();
  const present = vi.fn();
  const stop = watchChat('selected', missing, present);
  await vi.advanceTimersByTimeAsync(30_000);
  expect(present).toHaveBeenCalledWith('one');
  expect(missing).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1000);
  expect(missing).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(fetch).toHaveBeenCalledTimes(3);
  stop();
});

it('does not interpret revoked access, an old hub or a malformed response as a deletion', async () => {
  const fetch = vi.fn();
  vi.stubGlobal('fetch', fetch);
  for (const status of [401, 403, 404, 503]) {
    fetch.mockResolvedValueOnce(Response.json({state:'missing', instance:null}, {status}));
    expect(await chatIsMissing('selected')).toBe(false);
  }
  fetch.mockResolvedValueOnce(Response.json({state:'missing', instance:'other'}));
  expect(await chatIsMissing('selected')).toBe(false);
  expect(await chatIsMissing('..')).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(5);
});
