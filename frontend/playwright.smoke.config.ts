/* The short browser check: `npm run e2e:smoke` from frontend/.

   It runs the tests tagged @smoke:<flow>, in Chromium, once each: the page loads (`load`), a chat
   turn is answered (`chat`), settings open (`settings`) and nothing overlaps at phone width
   (`phone`). They are ordinary tests of the HUD specs; only e2e/smoke.spec.ts, the chat turn, needs
   this lane's model and is left out of `npm run e2e`. The list is written out in
   src/test/e2e-smoke-selection.test.ts.

   Server: the real hub through e2e/support/smoke_hub.py, on its own port with a new empty home and
   a loopback model, never a hub that already runs. It serves the BUILT page (agents/web/v2): run
   `npm run build` first to check a change in src/.

   E2E_PORT, E2E_PYTHON and E2E_SOAK_ITERATIONS mean what they mean in playwright.config.ts. */
import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.E2E_PORT || 8124);
const BASE = `http://127.0.0.1:${PORT}`;
const PY = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');
const REPEAT = Math.floor(Number(process.env.E2E_SOAK_ITERATIONS)) || 1;

export default defineConfig({
  testDir: './e2e',
  grep: /@smoke:/,
  forbidOnly: true,
  outputDir: './e2e/.results/smoke',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  repeatEach: Math.max(1, REPEAT),
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    // a page that does not start fails here in seconds, not at the end of each test's minute
    actionTimeout: 15_000,
    baseURL: BASE,
    headless: true,
    serviceWorkers: 'block',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'smoke' }],
  webServer: {
    command: `${PY} frontend/e2e/support/smoke_hub.py ${PORT}`,
    cwd: '..',
    url: `${BASE}/readyz`,
    timeout: 120_000,
    reuseExistingServer: false,
    stdout: 'ignore',
    stderr: 'pipe',
    gracefulShutdown: { signal: 'SIGTERM', timeout: 20_000 },
  },
});
