/* H211: a page made by somebody else is reviewed, installed on a card and opened, and gets nowhere from
   its frame. The hub is the real one over a new empty profile, with a stand-in for GitHub and two sockets
   that stand for the internet (e2e/support/ui_plugin_hub.py). It serves the BUILT page (agents/web/v2):
   run `npm run build` first to check a change in src/. NERVA_TEST_BROWSER may name an installed Chrome.
     E2E_PYTHON=python npx playwright test -c playwright.ui-plugins.config.ts */
import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.UI_PLUGINS_PORT || 46211);
const PY = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');

export default defineConfig({
  testDir: './e2e',
  testMatch: 'ui-plugin-isolation.spec.ts',
  outputDir: 'e2e/.results/ui-plugins',
  timeout: 240_000,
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
    serviceWorkers: 'allow',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'ui-plugins' }],
  webServer: {
    command: `${PY} frontend/e2e/support/ui_plugin_hub.py ${PORT}`,
    cwd: '..',
    url: `http://127.0.0.1:${PORT}/readyz`,
    timeout: 120_000,
    reuseExistingServer: false,
    stdout: 'ignore',
    stderr: 'pipe',
    gracefulShutdown: { signal: 'SIGTERM', timeout: 20_000 },
  },
});
