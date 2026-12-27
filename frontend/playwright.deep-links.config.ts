/* Every page and one conversation opened from their own address (H129), and the press on a
   notification that comes back to one (H181), and what Ctrl K finds and opens (H189), on the real hub: the smoke lane's hub, with a new
   empty home and a loopback model (support/smoke_hub.py). It serves the BUILT page
   (agents/web/v2): run `npm run build` first to check a change in src/.

   Run: npx playwright test -c playwright.deep-links.config.ts */
import { defineConfig } from '@playwright/test';
import smoke from './playwright.smoke.config';

const PORT = Number(process.env.E2E_PORT || 8129);
const BASE = `http://127.0.0.1:${PORT}`;
const PY = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');

export default defineConfig({
  ...smoke,
  grep: undefined,
  repeatEach: 1,
  testMatch: ['deep-links.spec.ts', 'notifications.spec.ts', 'palette.spec.ts'],
  outputDir: './e2e/.results/deep-links',
  use: { ...smoke.use, baseURL: BASE },
  projects: [{ name: 'deep-links' }],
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
