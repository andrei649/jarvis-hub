/* A file and a page in the preview beside the conversation, over a real hub that is killed and started again (H216,
   H308, H541). The spec starts its own hub in a disposable clone, which serves the BUILT page (agents/web/v2): run
   `npm run build` first to check a change in src/.
     E2E_PYTHON=python npx playwright test -c playwright.preview.config.ts */
import { defineConfig, devices } from '@playwright/test';

export const PORT = Number(process.env.PREVIEW_PORT || 46943);

export default defineConfig({
  testDir: './e2e',
  testMatch: 'preview-recovery.spec.ts',
  outputDir: 'e2e/.results/preview',
  timeout: 180_000,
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
    serviceWorkers: 'block',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'preview' }],
});
