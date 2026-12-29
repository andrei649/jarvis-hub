/* H138, H185: a terminal in the page of a real hub with real programs (support/terminal_hub.py). A line runs after the
   yes, its output comes as it is written, it learns the size of the window, and it is still there after another page, a
   reload and a lost connection. It serves the BUILT page (agents/web/v2): run `npm run build` first to check a change in
   src/. NERVA_TEST_BROWSER may name an installed Chrome.
     E2E_PYTHON=python npx playwright test -c playwright.terminal.config.ts */
import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.TERMINAL_PORT || 46138);
const PY = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');

export default defineConfig({
  testDir: './e2e',
  testMatch: 'terminal.spec.ts',
  outputDir: 'e2e/.results/terminal',
  timeout: 120_000,
  expect: { timeout: 15_000 },
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    actionTimeout: 15_000,
    baseURL: `http://127.0.0.1:${PORT}`,
    headless: true,
    launchOptions: { executablePath: process.env.NERVA_TEST_BROWSER },
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'terminal' }],
  webServer: {
    command: `${PY} frontend/e2e/support/terminal_hub.py ${PORT}`,
    cwd: '..',
    url: `http://127.0.0.1:${PORT}/readyz`,
    timeout: 120_000,
    reuseExistingServer: false,
    stdout: 'ignore',
    stderr: 'pipe',
    gracefulShutdown: { signal: 'SIGTERM', timeout: 20_000 },
  },
});
