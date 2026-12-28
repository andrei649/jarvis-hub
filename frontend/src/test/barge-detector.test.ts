/* H527: Nerva's own voice in the microphone does not interrupt it; a person over it does. The same
   cases hold the hub's twin (tests/test_h527_echo_guard.py). */
import { describe, expect, it } from 'vitest';
import { BargeDetector } from '../barge-detector';
import shared from './barge-cases.json';

const bargeAt = (row: { mic: number[]; own: number[] | null }, detector = new BargeDetector(), from = 0) => {
  for (let i = 0; i < row.mic.length; i++) {
    if (detector.hear(from + i * shared.step_ms, row.mic[i], row.own ? row.own[i] : null) === 'barge') return from + i * shared.step_ms;
  }
  return null;
};

describe('BargeDetector', () => {
  it.each(shared.cases.map(row => [row.name, row] as const))('%s', (_name, row) => {
    const at = bargeAt(row);
    expect(at).toBe(row.barge_at);
    if (row.somebody_from === undefined) expect(at).toBeNull();
    else { expect(at! - row.somebody_from).toBeGreaterThan(0); expect(at! - row.somebody_from).toBeLessThanOrEqual(row.within!); }
  });

  it('says how late and how loud its own voice comes back', () => {
    const detector = new BargeDetector();
    bargeAt(shared.cases[0], detector);
    expect(detector.delayMs).toBe(120);
    expect(detector.echo).toBeGreaterThan(0.4);
    expect(detector.echo).toBeLessThan(0.8);
  });

  it('keeps what it learned of the room: a person who talks from the first word of the next reply is heard', () => {
    const [alone, , , , over] = shared.cases;
    const next = { mic: over.mic.slice(75, 110), own: over.own!.slice(75, 110) };
    const detector = new BargeDetector();
    expect(bargeAt(alone, detector)).toBeNull();
    detector.rest();
    expect(bargeAt(next, detector, 60_000)).toBeLessThanOrEqual(60_800);
    expect(bargeAt(next)).toBeNull();          // without the first reply there is nothing to compare with yet
  });
});
