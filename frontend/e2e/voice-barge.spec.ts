/* H527: the answer is heard before it is finished, and a microphone that hears it does not stop it; a
   person does. Real page, real hub, a model that writes slowly (support/voice_hub.py). Speech engines are
   not part of a checkout, so /tts answers with made-up speech and the transcript of a recording is given;
   both see exactly what the page sends. */
import { test, expect, type Page } from '@playwright/test';
import { furnish, voiceWav, type Room } from './support/voice-room';

const NERVA = voiceWav(6, 130, 0.35, { seed: 3 });
const QUESTION = voiceWav(1.6, 210, 0.5, { mark: true, seed: 9 });

type Sound = { at: number; text: string };
type Heard = { sounds: Sound[]; recordings: Buffer[]; streamEnded: number | null };

async function talk(page: Page, transcripts: string[]): Promise<Heard> {
  const heard: Heard = { sounds: [], recordings: [], streamEnded: null };
  await page.route('**/api/voice/capabilities', (route) => route.fulfill({ json: { stt: true, tts: true } }));
  await page.route('**/tts', (route) => {
    heard.sounds.push({ at: Date.now(), text: route.request().postDataJSON().text });
    return route.fulfill({ body: NERVA, contentType: 'audio/wav' });
  });
  await page.route('**/api/voice/stt*', (route) => {
    heard.recordings.push(route.request().postDataBuffer()!);
    return route.fulfill({ json: { text: transcripts[heard.recordings.length - 1] ?? '', lang: 'en' } });
  });
  page.on('requestfinished', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/chat/stream')) heard.streamEnded ??= Date.now();
  });
  await page.addInitScript(() => {
    localStorage.setItem('hud.firstrun.dismissed', '1');
    // every page saved this before talking over a reply was on: it is not a choice
    localStorage.setItem('hud.voice', JSON.stringify({ mode: 'hands-free', tts: 'server', lang: 'en', barge: 'off', wake: 'off' }));
    // the clips that play now
    const w = window as any, play = HTMLMediaElement.prototype.play;
    w.__clips = [];
    HTMLMediaElement.prototype.play = function (this: HTMLMediaElement) { w.__clips.push(this); return play.call(this); };
  });
  return heard;
}

const sounding = (page: Page) => page.evaluate(() => (window as any).__clips.some((clip: HTMLMediaElement) => !clip.paused && !clip.ended));
const played = (page: Page) => page.evaluate(() => (window as any).__clips.length);

async function ask(page: Page, room: Room, heard: Heard) {
  await page.goto('/v2', { waitUntil: 'domcontentloaded' });
  await page.locator('[data-composer]').first().waitFor();
  await page.getByRole('button', { name: /^Voice/ }).first().click();
  await expect(page.getByText('listening…').first()).toBeVisible();
  await room.person(QUESTION);
  await expect.poll(() => heard.recordings.length, { timeout: 10_000 }).toBe(1);
}

test('the answer is heard while it is written, over its own echo, until a person talks over it', async ({ page }) => {
  const heard = await talk(page, ['tell me about the harbour']);
  const room = await furnish(page);
  try {
    await ask(page, room, heard);
    await expect.poll(() => sounding(page), { timeout: 15_000 }).toBe(true);
    expect(heard.sounds[0].text).toBe('The harbour opened in the year of the long winter.');
    expect(heard.streamEnded).toBeNull();                      // the hub is still writing

    // Eleven seconds of its own voice in the microphone: the second clip plays, nothing was cut.
    await page.waitForTimeout(11_000);
    expect(await played(page)).toBeGreaterThanOrEqual(2);
    expect(await sounding(page)).toBe(true);
    expect(heard.recordings).toHaveLength(1);

    const from = Date.now();
    await room.person(voiceWav(2.5, 210, 0.9, { mark: true, seed: 21 }));
    await expect.poll(() => sounding(page), { intervals: [20], timeout: 5_000 }).toBe(false);
    const quietAfter = Date.now() - from;
    console.log(`quiet ${quietAfter} ms after a person began to talk`);
    expect(quietAfter).toBeLessThan(1_500);
  } finally { room.close(); }
});
