/* H532: a voice conversation without a hand on the page. A real browser with its real recorder, a room
   between its loudspeaker and its microphone (support/voice-room.ts) and a real hub. Speech engines are not
   part of a checkout, so the transcript of a recording is given; what the page records and sends is real. */
import { test, expect, type Page } from '@playwright/test';
import { furnish, voiceWav, type Room } from './support/voice-room';

const PERSON = voiceWav(1.2, 210, 0.5, { seed: 9 });
const NERVA = voiceWav(1.5, 130, 0.3, { seed: 3 });
type Seen = { recordings: Buffer[]; asked: string[] };

async function open(page: Page, path: string, transcripts: any[]): Promise<Seen> {
  const seen: Seen = { recordings: [], asked: [] };
  await page.route('**/api/voice/capabilities', (route) => route.fulfill({ json: { stt: true, tts: true } }));
  await page.route('**/tts', (route) => route.fulfill({ body: NERVA, contentType: 'audio/wav' }));
  await page.route('**/api/voice/stt*', (route) => {
    seen.recordings.push(route.request().postDataBuffer()!);
    return route.fulfill({ json: transcripts[seen.recordings.length - 1] ?? { text: '[silence]' } });
  });
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/chat/stream')) seen.asked.push(request.postDataJSON().message);
  });
  await page.addInitScript(() => {
    localStorage.setItem('hud.firstrun.dismissed', '1');
    localStorage.setItem('hud.voice', JSON.stringify({ mode: 'hands-free', tts: 'server', lang: 'en', wake: 'off' }));
  });
  // The page of an earlier trial is gone and its lease on this computer's microphone is not yet.
  const { devices } = await (await page.request.get('/api/voice/mic')).json();
  for (const { holder } of devices) await page.request.post('/api/voice/mic/stop', { data: { surface: holder.surface } });
  const config = page.waitForResponse('**/api/voice/config');
  await page.goto(path, { waitUntil: 'domcontentloaded' });
  expect(await (await config).json()).toMatchObject({ talk_key: 'mod+shift+space', cues: true });      // the hub's own answer
  return seen;
}
const note = (page: Page) => page.locator('[data-talk-note]');
const tones = (page: Page) => page.evaluate(() => (window as any).__tones.map((tone: any) => tone.hz));
/** The share of a recording's loudest tenth of a second that is the pitch *hz*. */
const pitchIn = (page: Page, recording: Buffer, hz: number) => page.evaluate(async ({ bytes, hz }) => {
  const sound = await new OfflineAudioContext(1, 1, 48_000).decodeAudioData(new Uint8Array(bytes).buffer);
  const samples = sound.getChannelData(0), size = Math.round(sound.sampleRate / 25);
  let most = 0;
  for (let at = 0; at + size <= samples.length; at += size) {
    let real = 0, imaginary = 0, all = 0;
    for (let i = 0; i < size; i++) {
      const turn = 2 * Math.PI * hz * i / sound.sampleRate, value = samples[at + i];
      real += value * Math.cos(turn); imaginary += value * Math.sin(turn); all += value * value;
    }
    if (Math.sqrt(all / size) > 0.01) most = Math.max(most, 2 * (real * real + imaginary * imaginary) / size / all);
  }
  return most;
}, { bytes: [...recording], hz });

async function holdAndTalk(page: Page, room: Room) {
  await page.keyboard.down('Control'); await page.keyboard.down('Shift'); await page.keyboard.down('Space');
  await expect(note(page)).toContainText('Listening. Let go to send');
  await expect.poll(() => tones(page)).toEqual([660, 880]);      // "speak now"
  await page.waitForTimeout(500);
  await room.person(PERSON);
  await page.waitForTimeout(1500);
}
async function letGo(page: Page) { await page.keyboard.up('Space'); await page.keyboard.up('Shift'); await page.keyboard.up('Control'); }

test('one key talks from the Trust page and from the wall, and what was said is sent once', async ({ page }) => {
  test.setTimeout(180_000);                        // the answer is written slowly, and this waits until it has been read
  const room = await furnish(page);
  try {
    const seen = await open(page, '/v2/trust', [{ text: 'tell me about the harbour' }, { text: 'and the lighthouse' }]);
    await expect(page.locator('[data-composer]')).toHaveCount(0);
    await holdAndTalk(page, room);
    expect(seen.recordings).toHaveLength(0);
    await letGo(page);
    await expect.poll(() => seen.asked).toEqual(['tell me about the harbour']);
    const share = [await pitchIn(page, seen.recordings[0], 660), await pitchIn(page, seen.recordings[0], 880)];
    console.log(`the tone in the recording: ${share.map((one) => one.toFixed(2)).join(', ')} of a slice`);
    expect(Math.max(...share)).toBeLessThan(0.5);
    await expect.poll(() => page.evaluate(() => (window as any).__tones.length), { timeout: 40_000 }).toBeGreaterThanOrEqual(3);

    // Nothing is sent when Escape is pressed, also on the wall, which stays open.
    await expect(note(page)).toBeEmpty({ timeout: 60_000 });
    await page.keyboard.press('m'); await page.keyboard.press('b');
    await expect(page.locator('.wall')).toBeVisible();
    await expect(page.locator('.wl-ptt')).toHaveText('hold to talk');
    await page.evaluate(() => { (window as any).__tones.length = 0; });
    await holdAndTalk(page, room);
    await page.keyboard.press('Escape');
    await expect(note(page)).toHaveText('Thrown away. Nothing was sent.');
    await letGo(page);
    await expect(page.locator('.wall')).toBeVisible();
    await page.evaluate(() => { (window as any).__tones.length = 0; });
    await holdAndTalk(page, room);
    await letGo(page);
    await expect.poll(() => seen.asked).toEqual(['tell me about the harbour', 'and the lighthouse']);
    expect(seen.recordings).toHaveLength(2);
  } finally { room.close(); }
});

test('hands-free listening ends when somebody says only stop, and asks nothing', async ({ page }) => {
  const room = await furnish(page);
  try {
    const seen = await open(page, '/v2/trust', [{ text: 'Stop.', stop: true }]);
    await page.keyboard.press('Control+Shift+Space');            // a short press
    await expect(note(page)).toContainText('again to end');
    await expect.poll(() => tones(page)).toEqual([660, 880]);
    await page.waitForTimeout(500);
    await room.person(PERSON);
    await expect(note(page)).toHaveText('You said stop: the voice conversation is over.', { timeout: 10_000 });
    expect(await tones(page)).toEqual([660, 880, 520, 660, 440]);  // speak now, heard, over
    await page.waitForTimeout(3000);
    expect(seen.recordings).toHaveLength(1);
    expect(seen.asked).toEqual([]);
  } finally { room.close(); }
});
