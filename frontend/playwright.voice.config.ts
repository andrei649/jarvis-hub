/* Talking with Nerva in a real browser whose microphone hears what the page plays (H527, H611): the
   answer is heard while it is still being written, Nerva's own voice does not interrupt it, and a person
   who talks over it stops it. With one key a person talks from any page and from the wall screen, and a stop
   phrase ends the conversation (H532). The hub is the real one with a model that writes slowly
   (support/voice_hub.py); it serves the BUILT page (agents/web/v2): run `npm run build` first to check a
   change in src/. No sound card is needed: the room between the loudspeaker and the microphone is made in
   the page (support/voice-room.ts), without an echo canceller.

   Run: npx playwright test -c playwright.voice.config.ts
   With NERVA_VOICE_ROOM=pulse (Linux with pulseaudio and pulseaudio-utils) the sound leaves the browser and
   comes back through the system's own playback and recording devices instead. */
import { defineConfig } from '@playwright/test';
import smoke from './playwright.smoke.config';

const PORT = Number(process.env.E2E_PORT || 8137);
const BASE = `http://127.0.0.1:${PORT}`;
const PY = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');
const PULSE = process.env.NERVA_VOICE_ROOM === 'pulse';

export default defineConfig({
  ...smoke,
  grep: undefined,
  repeatEach: 1,
  testMatch: ['voice-barge.spec.ts', 'voice-controls.spec.ts'],
  outputDir: './e2e/.results/voice',
  use: { ...smoke.use, baseURL: BASE, permissions: ['microphone'],
    launchOptions: { executablePath: process.env.NERVA_TEST_BROWSER,
      args: ['--autoplay-policy=no-user-gesture-required', ...(PULSE ? ['--use-fake-ui-for-media-stream'] : [])],
      ...(PULSE ? { ignoreDefaultArgs: ['--mute-audio'] } : {}),
    } },
  projects: [{ name: 'voice' }],
  webServer: {
    command: `${PY} frontend/e2e/support/voice_hub.py ${PORT}`,
    cwd: '..',
    url: `${BASE}/readyz`,
    timeout: 120_000,
    reuseExistingServer: false,
    stdout: 'ignore',
    stderr: 'pipe',
    gracefulShutdown: { signal: 'SIGTERM', timeout: 20_000 },
  },
});
