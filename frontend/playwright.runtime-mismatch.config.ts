/* An old tab in front of an updated checkout, a stopped hub and a restarted one, in a real browser
   over a real hub (SW-01). The spec starts, updates, stops and restarts its own hub in a disposable
   clone of this checkout, so this lane has no webServer. The clone serves the BUILT page
   (agents/web/v2): run `npm run build` first to check a change in src/.
     E2E_PYTHON=python npx playwright test -c playwright.runtime-mismatch.config.ts */
import { defineConfig, devices } from '@playwright/test';

export const PORT = Number(process.env.RUNTIME_MISMATCH_PORT || 46937);

export default defineConfig({
  testDir: './e2e',
  testMatch: 'runtime-mismatch.spec.ts',
  outputDir: 'e2e/.results/runtime-mismatch',
  timeout: 240_000,
  expect: { timeout: 20_000 },
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    actionTimeout: 15_000,
    baseURL: `http://127.0.0.1:${PORT}`,
    headless: true,
    launchOptions: { executablePath: process.env.NERVA_TEST_BROWSER },
    // The page's own worker stays on: it keeps a copy of the old page, and a reload has to get past it.
    serviceWorkers: 'allow',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'runtime-mismatch' }],
});
