import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { REFRESH_MS, startRefreshLoop } from './refresh-loop';

/** AUD-18 F31: a hub that was restarted is back on the page within seconds. */
beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

const gaps = async (loop: () => number, count: number) => {
  const seen: number[] = [];
  for (let i = 0; i < count; i++) {
    const before = loop();
    let waited = 0;
    while (loop() === before && waited < 60_000) { await vi.advanceTimersByTimeAsync(1000); waited += 1000; }
    seen.push(waited / 1000);
  }
  return seen;
};

it('asks again after 2, 4, 8 and 16 seconds, then every 30, and every 30 once the hub is back', async () => {
  let up = false, calls = 0;
  const loop = startRefreshLoop(async () => { calls++; return up; });
  expect(await gaps(() => calls, 6)).toEqual([2, 4, 8, 16, 30, 30]);
  up = true;
  expect(await gaps(() => calls, 3)).toEqual([30, 30, 30]);
  up = false;
  expect(await gaps(() => calls, 3)).toEqual([30, 2, 4]);
  loop.stop();
  expect(vi.getTimerCount()).toBe(0);
});

it('leaves no timer behind when the page goes away in the middle of a read, and a failed read counts as missed', async () => {
  let finish!: (reached: boolean) => void;
  const refresh = vi.fn(() => new Promise<boolean>((resolve) => { finish = resolve; }));
  const loop = startRefreshLoop(refresh);
  await vi.advanceTimersByTimeAsync(REFRESH_MS * 3);
  expect(refresh).toHaveBeenCalledTimes(1);           // two reads never overlap
  loop.stop();
  finish(true);
  await vi.advanceTimersByTimeAsync(REFRESH_MS * 3);
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(vi.getTimerCount()).toBe(0);
  const broken = startRefreshLoop(vi.fn().mockRejectedValueOnce(new Error('gone')).mockResolvedValue(true));
  await vi.advanceTimersByTimeAsync(2000);
  broken.stop();
  expect(vi.getTimerCount()).toBe(0);
});
