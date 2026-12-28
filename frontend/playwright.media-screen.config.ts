/* A browser page as the screen of a room (H535): a real browser opens /screen, pairs with the code from the
   Media Director page, plays a file that was approved, is cut into by an urgent announcement and goes back to
   where it was, by the player's own word. The hub is the real one (support/screen_hub.py); it serves the BUILT
   page (agents/web/v2): run `npm run build` first to check a change in src/.

   Run: npx playwright test -c playwright.media-screen.config.ts */
import { defineConfig } from '@playwright/test';
import smoke from './playwright.smoke.config';

const PORT = Number(process.env.E2E_PORT || 8141);
const BASE = `http://127.0.0.1:${PORT}`;
const PY = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');

export default defineConfig({
  ...smoke,
  grep: undefined,
  repeatEach: 1,
  testMatch: ['media-screen.spec.ts'],
  outputDir: './e2e/.results/media-screen',
  use: { ...smoke.use, baseURL: BASE, launchOptions: { executablePath: process.env.NERVA_TEST_BROWSER } },
  projects: [{ name: 'media-screen' }],
  webServer: {
    command: `${PY} frontend/e2e/support/screen_hub.py ${PORT}`,
    cwd: '..',
    url: `${BASE}/readyz`,
    timeout: 120_000,
    reuseExistingServer: false,
    stdout: 'ignore',
    stderr: 'pipe',
    gracefulShutdown: { signal: 'SIGTERM', timeout: 20_000 },
  },
});
