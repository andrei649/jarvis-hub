// Vitest setup — jsdom + testing-library matchers/cleanup.
import { afterEach, vi } from 'vitest';
import { cleanup } from '@testing-library/react';
import { loadRomanian } from '../romanian/words';

await loadRomanian();   // as main.tsx does before a page in Romanian

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
