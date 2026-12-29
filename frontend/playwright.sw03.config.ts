/* One piece of work from a chat with a file to an exported card, through a Stop, a hub that is killed
   and a model that is gone, in a real browser over a real hub (SW-03). The spec starts, kills and
   restarts its own hub in a disposable clone of this checkout, so this lane has no webServer. The
   clone serves the BUILT page (agents/web/v2): run `npm run build` first to check a change in src/.
     E2E_PYTHON=python npx playwright test -c playwright.sw03.config.ts */
import { defineConfig, devices } from '@playwright/test';

export const PORT = Number(process.env.SW03_PORT || 46939);

export default defineConfig({
  testDir: './e2e',
  testMatch: 'sw03-finish-and-resume.spec.ts',
  outputDir: 'e2e/.results/sw03',
  timeout: 300_000,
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
    serviceWorkers: 'allow',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'sw03' }],
});
