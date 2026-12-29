/* Pictures, files and a learning link in the composer, in a real browser over the real hub (H139,
   H522). The spec starts and restarts its own hub on a disposable home, so there is no webServer:
     E2E_PYTHON=python npx playwright test -c playwright.composer-live.config.ts */
import { defineConfig, devices } from '@playwright/test';

export const PORT = Number(process.env.COMPOSER_LIVE_PORT || 46939);

export default defineConfig({
  testDir: './e2e',
  testMatch: 'composer-live.spec.ts',
  outputDir: 'e2e/.results/composer-live',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    baseURL: `http://127.0.0.1:${PORT}`,
    headless: true,
    launchOptions: { executablePath: process.env.NERVA_TEST_BROWSER },
    serviceWorkers: 'block',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    extraHTTPHeaders: { 'X-User-Token': 'composer-user', 'X-Admin-Token': 'composer-owner' },
  },
  projects: [{ name: 'composer-live' }],
});
