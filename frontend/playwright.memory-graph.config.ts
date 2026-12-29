/* The memory map in a real browser over the real hub (H206, H445). The spec starts, stops and
   restarts its own hub on a disposable home, so this lane has no webServer:
     E2E_PYTHON=python npx playwright test -c playwright.memory-graph.config.ts */
import { defineConfig, devices } from '@playwright/test';

export const PORT = Number(process.env.MEMORY_GRAPH_PORT || 46931);

export default defineConfig({
  testDir: './e2e',
  testMatch: 'memory-graph.spec.ts',
  outputDir: 'e2e/.results/memory-graph',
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
    extraHTTPHeaders: { 'X-User-Token': 'memory-map-user', 'X-Admin-Token': 'memory-map-admin' },
  },
  projects: [{ name: 'memory-graph' }],
});
