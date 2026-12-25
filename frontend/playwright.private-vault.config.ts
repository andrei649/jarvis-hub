/* The text of a private note stays on the local map (SW-04), in a real browser over a real hub: not in
   what the model gets, the chat, the log, the support bundle, the exports or the backup. The spec
   starts and stops its own hub in a disposable clone of this checkout, so this lane has no webServer.
   The clone serves the BUILT page (agents/web/v2): run `npm run build` first to check a change in src/.
     E2E_PYTHON=python npx playwright test -c playwright.private-vault.config.ts */
import { defineConfig, devices } from '@playwright/test';

export const PORT = Number(process.env.PRIVATE_VAULT_PORT || 46971);

export default defineConfig({
  testDir: './e2e',
  testMatch: 'private-vault.spec.ts',
  outputDir: 'e2e/.results/private-vault',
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
  projects: [{ name: 'private-vault' }],
});
