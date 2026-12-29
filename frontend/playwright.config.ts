/* HUD v2 · Playwright E2E (H23.17 quality gate). Boots the REAL FastAPI backend
   (serve.py) on a loopback test port and drives the served /v2 bundle in a real
   Chromium by default, with an opt-in browser matrix for the scheduled soak —
   the one thing jsdom/vitest can't do: prove the canvas Neural Mesh actually
   paints pixels and the HUD mounts without an uncaught exception.

   The runner uses the browser revision selected by the installed Playwright package.
   Set PLAYWRIGHT_BROWSERS_PATH to use a shared installation. Run the opt-in lane
   with `npm run e2e`. */
import { defineConfig, devices } from '@playwright/test';
import { randomUUID } from 'node:crypto';

const PORT = Number(process.env.E2E_PORT || 8123);
const BASE = `http://127.0.0.1:${PORT}`;
// local dev runs the repo venv; CI installs into the system python → override with E2E_PYTHON
const DEFAULT_PY = process.platform === 'win32'
  ? '.venv\\Scripts\\python.exe'
  : '.venv/bin/python';
const PY = process.env.E2E_PYTHON || DEFAULT_PY;
const OFFICE_REAL = process.env.NERVA_OFFICE_REAL_MODEL === '1';
if (OFFICE_REAL) {
  if (!Number.isInteger(PORT) || PORT <= 1024 || PORT > 65535 || [8080, 11434].includes(PORT)) {
    throw new Error('Choose a separate loopback port for the Office model acceptance');
  }
  if (!process.env.NERVA_OFFICE_MODEL?.trim()) throw new Error('Set NERVA_OFFICE_MODEL to an installed local model');
  process.env.NERVA_OFFICE_FIXTURE_TOKEN ||= randomUUID();
}
const ENV_PREFIX = process.platform === 'win32'
  ? `set JARVIS_PORT=${PORT}&& set JARVIS_LOG_LEVEL=warning&& `
  : `JARVIS_PORT=${PORT} JARVIS_LOG_LEVEL=warning `;
const BROWSER_MATRIX = process.env.E2E_BROWSER_MATRIX === '1';
/* T-0.52 — the marketing-footage lane. `footage.spec.ts` records a .webm per shot in
   TEASER_PACK.md §6; it gates nothing, costs minutes of wall clock and tens of MB of
   artifacts, and is never wanted by `npm run e2e`, the PR lane or the nightly soak. So
   it is opt-in twice over: the `footage` project exists only under FOOTAGE=1, and every
   OTHER project ignores the file unconditionally (below) — a `testIgnore` rather than a
   naming convention, so switching the flag on cannot make the ordinary lane start
   recording video. Drive it through `node scripts/hud_footage.mjs`. */
const FOOTAGE = process.env.FOOTAGE === '1';
const FOOTAGE_SPEC = /footage\.spec\.ts$/;
/* The `approved-action` shot deletes a file for real, and a demo take shows only the shipped sample,
   so neither runs on the hub of the person who films: the runner names a new empty folder here,
   footage_hub.py starts the hub in it, and a hub already listening on the port is an error
   instead of being filmed. A demo take without that folder would open the person's own data, so it
   does not start. */
const FOOTAGE_PROFILE = FOOTAGE && Boolean(process.env.FOOTAGE_RUN_DIR);
if (FOOTAGE && !FOOTAGE_PROFILE && process.env.FOOTAGE_SOURCE?.trim().toLowerCase() === 'demo') {
  throw new Error('A demo take needs a throwaway profile. Start it with: node scripts/hud_footage.mjs --source demo');
}
/* Nerva Workspace — a separate app with its own lane (`playwright.workspace.config.ts`): it
   boots the hub with NERVA_WORKSPACE=1, a fake model server and an SMTP sink, none of which
   this HUD lane starts. Every HUD project ignores those specs, so `npm run e2e` never runs
   them against a server that has the workspace switched off. */
const WORKSPACE_SPECS = '**/workspace*.spec.ts';
/* The Home registers and routing consent lanes use separate isolated fixture hubs on their
   own ports. The latter runs real chat streams through two loopback model responders.
   smoke.spec.ts is the chat turn of the short check (playwright.smoke.config.ts), whose hub has a
   model. deep-links.spec.ts, notifications.spec.ts and palette.spec.ts run on that hub too (playwright.deep-links.config.ts).
   voice-barge.spec.ts and voice-controls.spec.ts have a hub whose model writes slowly (playwright.voice.config.ts).
   The memory map, runtime mismatch, composer, preview and SW-03 lanes start and restart their own hub from their spec. The ordinary HUD lane
   boots serve.py and does not collect any of these. */
const FIXTURE_LANE_SPECS = ['**/smoke.spec.ts', '**/deep-links.spec.ts', '**/notifications.spec.ts', '**/palette.spec.ts',
  '**/talk-recipient.spec.ts', '**/home-registers.spec.ts',
  '**/routing-consent.spec.ts', '**/memory-graph.spec.ts', '**/runtime-mismatch.spec.ts',
  '**/sw03-finish-and-resume.spec.ts', '**/private-vault.spec.ts',
  '**/composer-live.spec.ts', '**/preview-recovery.spec.ts', '**/voice-barge.spec.ts', '**/voice-controls.spec.ts',
  '**/ui-plugin-isolation.spec.ts', '**/terminal.spec.ts'];
// e2e.yml now exposes this as a dispatch input, so pin what a non-integer means here
// instead of leaving it to coercion. `Math.max(1, Number(x))` returns NaN for an
// unparseable x and passes it straight to `repeatEach`; measured on @playwright/test
// 1.62.1, `repeatEach: NaN` behaves as 1, so this is not a bug being fixed — it is
// undocumented behaviour being made explicit. It does change one case: a fractional
// value floors (2.7 -> 2) rather than reaching `repeatEach` as 2.7.
const SOAK_ITERATIONS = (() => {
  const n = Number(process.env.E2E_SOAK_ITERATIONS);
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : 1;
})();

export default defineConfig({
  testDir: './e2e',
  ...(OFFICE_REAL ? { testMatch: 'office-edit.spec.ts' } : {}),
  outputDir: './e2e/.results',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  repeatEach: SOAK_ITERATIONS,
  reporter: [['list']],
  use: {
    baseURL: BASE,
    headless: true,
    /* H663: as if a tip had just been shown, so none comes over a page that a spec looks at for
       longer than twenty seconds. tips.spec.ts starts without this. */
    storageState: { cookies: [], origins: [{ origin: BASE, localStorage: [
      { name: 'hud.tips.v1:/', value: JSON.stringify({ last: '', at: Date.now(), closed: [] }) }] }] },
    ...(OFFICE_REAL ? {
      extraHTTPHeaders: { 'X-Admin-Token': process.env.NERVA_OFFICE_FIXTURE_TOKEN!, 'X-User-Token': process.env.NERVA_OFFICE_FIXTURE_TOKEN! },
      launchOptions: {
        executablePath: process.env.NERVA_TEST_BROWSER,
        args: ['--disable-background-networking', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost'],
      },
    } : {}),
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    /* WebKit skips the page route when a service worker controls the HUD. Its
       Inspector checks the request's service-worker registration ID before the
       worker can decide how to handle the POST. Keep mocked chat traffic local
       to the test. pwa.spec.ts opts in when it needs to exercise the real worker.
       See the WebKit chat routing case in docs/benchmarks/2026-12-02-workshop-comparison.md. */
    serviceWorkers: 'block',
  },
  projects: [
    ...(BROWSER_MATRIX ? [
      { name: 'chromium', testIgnore: [FOOTAGE_SPEC, '**/base-path.spec.ts', '**/appearance.spec.ts', '**/appearance-fonts.spec.ts', '**/composer-images.spec.ts', '**/media-gallery.spec.ts', WORKSPACE_SPECS, ...FIXTURE_LANE_SPECS], use: { ...devices['Desktop Chrome'] } },
      { name: 'firefox', testIgnore: [FOOTAGE_SPEC, '**/base-path.spec.ts', '**/appearance.spec.ts', '**/appearance-fonts.spec.ts', '**/composer-images.spec.ts', '**/media-gallery.spec.ts', WORKSPACE_SPECS, ...FIXTURE_LANE_SPECS], use: { ...devices['Desktop Firefox'] } },
      { name: 'webkit', testIgnore: [FOOTAGE_SPEC, '**/base-path.spec.ts', '**/appearance.spec.ts', '**/appearance-fonts.spec.ts', '**/composer-images.spec.ts', '**/media-gallery.spec.ts', WORKSPACE_SPECS, ...FIXTURE_LANE_SPECS], use: { ...devices['Desktop Safari'] } },
      { name: 'mobile-chrome', testIgnore: [FOOTAGE_SPEC, '**/base-path.spec.ts', '**/appearance.spec.ts', '**/appearance-fonts.spec.ts', '**/composer-images.spec.ts', '**/media-gallery.spec.ts', WORKSPACE_SPECS, ...FIXTURE_LANE_SPECS], use: { ...devices['Pixel 5'] } },
    ] : [
      { name: 'chromium', testIgnore: [FOOTAGE_SPEC, '**/base-path.spec.ts', '**/appearance.spec.ts', '**/appearance-fonts.spec.ts', '**/composer-images.spec.ts', '**/media-gallery.spec.ts', WORKSPACE_SPECS, ...FIXTURE_LANE_SPECS], use: { ...devices['Desktop Chrome'] } },
    ]),
    // 1920x1080 because the output is footage, not a regression screenshot: the shot
    // list feeds a README hero and social previews, and upscaling a 1280-wide capture
    // shows. `repeatEach` is forced back to 1 — a soak knob meant for flake-hunting
    // would otherwise silently record N copies of every clip and overwrite them all.
    ...(FOOTAGE ? [{
      name: 'footage',
      testMatch: FOOTAGE_SPEC,
      repeatEach: 1,
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 1920, height: 1080 },
        video: { mode: 'on' as const, size: { width: 1920, height: 1080 } },
        // The shots film the worker-less HUD, same as every other spec in this lane;
        // pwa.spec.ts is the one file that opts back in. Stated rather than inherited
        // so a future change to the global default cannot quietly alter the footage.
        serviceWorkers: 'block' as const,
      },
    }] : []),
  ],
  // Boot the real backend from the repo root; /status flips ready once the
  // orchestrator + agents are loaded. Loopback bind → assert_safe_bind allows it.
  webServer: {
    // run from the repo root (cwd) — serve.py + config.py resolve agents/_system/
    // agents.yaml relative to CWD, not to this config's frontend/ dir.
    command: OFFICE_REAL ? `"${PY}" frontend/e2e/support/office_edit_hub.py ${PORT}`
      : FOOTAGE_PROFILE ? `"${PY}" frontend/e2e/support/footage_hub.py ${PORT}`
        : `${ENV_PREFIX}${PY} serve.py`,
    cwd: '..',
    url: `${BASE}/status`,
    timeout: 120_000,
    reuseExistingServer: !OFFICE_REAL && !FOOTAGE_PROFILE && !process.env.CI,
    stdout: 'pipe',
    stderr: 'pipe',
  },
});
