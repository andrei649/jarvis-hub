import { afterEach, describe, expect, it, vi } from 'vitest';
import { isNetworkedOrigin } from './owner-session';

afterEach(() => vi.unstubAllGlobals());

describe('profile loopback origins', () => {
  it('treats only the exact installation host as local', () => {
    const host = `nerva-${'a'.repeat(32)}.localhost`;
    for (const local of ['localhost', '127.0.0.1', host]) {
      vi.stubGlobal('window', { location: { hostname: local } });
      expect(isNetworkedOrigin()).toBe(false);
    }
    for (const networked of ['example.com', `other.${host}`, `nerva-${'g'.repeat(32)}.localhost`,
      `nerva-${'a'.repeat(31)}.localhost`]) {
      vi.stubGlobal('window', { location: { hostname: networked } });
      expect(isNetworkedOrigin()).toBe(true);
    }
  });
});
