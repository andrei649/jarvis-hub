/* H527: the answer is heard before it is finished, and a microphone that hears it does not stop it; a
   person does. H611: their words are recorded from the first, the hub stops writing the old answer, and
   the new question is asked. Real page, real hub, a model that writes slowly (support/voice_hub.py). Speech engines are
   not part of a checkout, so /tts answers with made-up speech and the transcript of a recording is given;
   both see exactly what the page sends. */
import { test, expect, type Page } from '@playwright/test';
import { furnish, MARK_HZ, voiceWav, type Room } from './support/voice-room';

const NERVA = voiceWav(6, 130, 0.35, { seed: 3 });
const QUESTION = voiceWav(1.6, 210, 0.5, { mark: true, seed: 9 });

type Sound = { at: number; text: string };
type Heard = { sounds: Sound[]; recordings: Buffer[]; streamEnded: number | null; asked: string[]; stops: any[] };

async function talk(page: Page, transcripts: string[]): Promise<Heard> {
  const heard: Heard = { sounds: [], recordings: [], streamEnded: null, asked: [], stops: [] };
  await page.route('**/api/voice/capabilities', (route) => route.fulfill({ json: { stt: true, tts: true } }));
  await page.route('**/tts', (route) => {
    heard.sounds.push({ at: Date.now(), text: route.request().postDataJSON().text });
    return route.fulfill({ body: NERVA, contentType: 'audio/wav' });
  });
  await page.route('**/api/voice/stt*', (route) => {
    heard.recordings.push(route.request().postDataBuffer()!);
    return route.fulfill({ json: { text: transcripts[heard.recordings.length - 1] ?? '', lang: 'en' } });
  });
  page.on('request', (request) => {
    if (request.method() !== 'POST') return;
    if (request.url().endsWith('/chat/stream')) heard.asked.push(request.postDataJSON().message);
    if (request.url().endsWith('/chat/interrupt')) heard.stops.push(request.postDataJSON());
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
    HTMLMediaElement.prototype.play = function (this: HTMLMediaElement) { w.__clips.push(this); this.addEventListener('pause', () => { if (!this.ended) w.__cutAt = Date.now(); }); return play.call(this); };
  });
  return heard;
}

const sounding = (page: Page) => page.evaluate(() => (window as any).__clips.some((clip: HTMLMediaElement) => !clip.paused && !clip.ended));
/** How long after its beginning a recording has the clear tone that every made-up person starts with,
    and for how long, in milliseconds. The browser itself decodes what it recorded. */
const markIn = (page: Page, recording: Buffer) => page.evaluate(async ({ bytes, hz }) => {
  const sound = await new OfflineAudioContext(1, 1, 48_000).decodeAudioData(new Uint8Array(bytes).buffer);
  const samples = sound.getChannelData(0), size = Math.round(sound.sampleRate / 100);
  let from = -1, slices = 0;
  for (let at = 0; at + size <= samples.length; at += size) {
    let real = 0, imaginary = 0, all = 0;
    for (let i = 0; i < size; i++) {
      const turn = 2 * Math.PI * hz * i / sound.sampleRate, value = samples[at + i];
      real += value * Math.cos(turn); imaginary += value * Math.sin(turn); all += value * value;
    }
    const share = all > 0 ? 2 * (real * real + imaginary * imaginary) / size / all : 0;
    if (Math.sqrt(all / size) > 0.05 && share > 0.6) { if (from < 0) from = at / size * 10; slices++; }
  }
  return { from, lasts: slices * 10 };
}, { bytes: [...recording], hz: MARK_HZ });
/** When a clip was stopped before its end (epoch, ms), or null. */
const cutAt = (page: Page) => page.evaluate(() => ((window as any).__cutAt ?? null) as number | null);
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
  const heard = await talk(page, ['tell me about the harbour', 'only the last one please']);
  const room = await furnish(page);
  try {
    await ask(page, room, heard);
    await expect.poll(() => sounding(page), { timeout: 15_000 }).toBe(true);
    expect(heard.sounds[0].text).toBe('The harbour opened in the year of the long winter.');
    expect(heard.streamEnded).toBeNull();                      // the hub is still writing

    // Eleven seconds of its own voice in the microphone: the second clip plays, nothing was cut.
    await page.waitForTimeout(11_000);
    expect(await played(page)).toBeGreaterThanOrEqual(2);
    expect(await cutAt(page)).toBeNull();
    expect(heard.recordings).toHaveLength(1);

    // in the middle of a clip, not in the moment between two
    await expect.poll(() => page.evaluate(() => { const at = (window as any).__clips.at(-1).currentTime; return at > 1 && at < 4; }), { intervals: [100] }).toBe(true);
    const from = await room.person(voiceWav(2.5, 210, 0.9, { mark: true, seed: 21 }));
    await expect.poll(() => cutAt(page), { intervals: [50], timeout: 5_000 }).not.toBeNull();
    const quietAfter = (await cutAt(page))! - from;
    console.log(`quiet ${quietAfter} ms after a person began to talk`);
    expect(quietAfter).toBeLessThan(1_500);

    // The hub is told to stop writing exactly that answer, before the person has finished.
    await expect.poll(() => heard.stops.length).toBe(1);
    expect(heard.recordings).toHaveLength(1);
    await expect(page.locator('[data-turn="reply"]').first()).toContainText('The harbour opened in the year of the long winter.');

    // Their sentence is recorded from its first word (the tone lasts 250 ms) and asked as the next question.
    await expect.poll(() => heard.recordings.length, { timeout: 10_000 }).toBe(2);
    const mark = await markIn(page, heard.recordings[1]);
    console.log(`the recording has ${mark.lasts} ms of the first 250 ms, ${mark.from} ms in`);
    expect(mark.lasts).toBeGreaterThanOrEqual(50);
    await expect.poll(() => heard.asked, { timeout: 10_000 }).toEqual(['tell me about the harbour', 'only the last one please']);
    await expect.poll(() => heard.sounds[heard.sounds.length - 1].text, { timeout: 15_000 }).toBe('Only pier two is still in use.');
    // The conversation keeps what was written of the first answer, and that it was cut off.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.getByText('Saved interrupted text').first()).toBeVisible();
    await expect(page.locator('body')).toContainText('The harbour opened in the year of the long winter.');
  } finally { room.close(); }
});
