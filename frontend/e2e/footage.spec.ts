/* HUD v2 · marketing footage capture (T-0.52). One .webm per shot in the
 * `docs/marketing/TEASER_PACK.md` §6 shot list, recorded off the REAL running HUD.
 *
 * This is a capture tool that happens to be a test, and it is a test on purpose:
 * the shot list's own rule is
 *
 *     "never stage fake data for a shot. Demo mode is clearly badged; use it, or
 *      use real data. The honesty *is* the marketing."
 *
 * A rule like that survives exactly as long as something checks it. So the two
 * sources are the only two this file can be run with — `FOOTAGE_SOURCE=live`
 * (default) drives the real backend and ASSERTS the demo notice is absent;
 * `FOOTAGE_SOURCE=demo` appends the `?demo=1` the HUD itself uses and ASSERTS the
 * notice is on screen. Anything else fails at collection with a message naming both.
 * There is no third mode, and in particular there is no seam here for injecting a
 * prettier corpus: the page shots never write app state, they only navigate and wait.
 * `approved-action` is the one shot that acts. It films one governed action from request to
 * record, through the same buttons the owner presses, in a throwaway profile
 * (e2e/support/footage_hub.py), and it leaves a clip only when the hub's own audit chain
 * says that the approved task ran after the approval.
 * A demo take runs in such a profile too, so it never opens the data of the person who films. The
 * README picture is one: `FOOTAGE_STILL` makes this file hold that single picture and no clip.
 * (The search sheet keeps its five recent rows in the test browser's own storage,
 * which dies with the test's browser context; nothing reaches the hub.)
 *
 * What that means for whoever produces the visuals: a surface with nothing in it
 * films as an empty state. That is not a bug in this script, it is the product
 * telling the truth about the machine it was filmed on. Fill the surface with real
 * work, or film it in demo mode with the notice in frame. Both are honest; a
 * hand-fed screenshot is not. `docs/marketing/FOOTAGE_RUNBOOK.md` carries the rest.
 *
 * Since the Phase B cutover (PHASE_B_PLAN.md §9.3 stage 4) the HUD is the Ledger frame:
 * a shot is reached through the search sheet (the masthead's Find, Ctrl K), the badge is
 * the frame's demo notice ("Demo sample on screen — seeded data, not your live hub."), and
 * the Neural Mesh lives only in Cinema (§2.4), so the hero films Today's registers.
 *
 * Gated behind FOOTAGE=1 — `playwright.config.ts` registers the `footage` project
 * only when that is set, and every other project ignores this file. It is never
 * part of `npm run e2e`, the PR lane, or the nightly soak: recording video for the
 * shots is minutes of wall clock and tens of MB of artifacts, and it gates nothing.
 */
import { test, expect, type Page, type TestInfo, type Video } from '@playwright/test';
import { existsSync, mkdirSync, writeFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

const OUT = 'e2e/artifacts/footage';

/* Two sources, and only two — see the header. Read once, at module scope, so an
   unknown value fails the whole file loudly instead of per-test. */
const SOURCE = (() => {
  const raw = (process.env.FOOTAGE_SOURCE || 'live').trim().toLowerCase();
  if (raw !== 'live' && raw !== 'demo') {
    throw new Error(
      `FOOTAGE_SOURCE must be "live" (real data, no demo notice) or "demo" (seeded corpus, `
      + `notice in frame) — got "${raw}". TEASER_PACK.md §6 allows no third source.`,
    );
  }
  return raw as 'live' | 'demo';
})();

/* How long each shot rolls. Long enough for an editor to cut a usable take; short
   enough that the shots are a coffee, not a lunch. The Ledger frame animates nothing
   by itself (no mesh, no ticker on Home): what changes on screen is the hub's own. */
const SECONDS = (() => {
  const n = Number(process.env.FOOTAGE_SECONDS);
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : 6;
})();

/* Set by the runner: the new folder the throwaway hub lives in. A live run with it holds
   `approved-action` alone and one without it the page shots, so a run without a throwaway
   profile has nothing in it that could act on a real one. A demo run always has one
   (playwright.config.ts refuses it otherwise) and holds the page shots: it cannot act, because
   the sample cannot be signed. */
const RUN_DIR = (process.env.FOOTAGE_RUN_DIR || '').trim();
const ACTS = Boolean(RUN_DIR) && SOURCE === 'live';

/* The README picture instead of the clips. The sample's conversation starts at 08:02, so the
   browser's clock is set there: the picture does not depend on the hour it is taken. */
const STILL = process.env.FOOTAGE_STILL === '1';
const STILL_FILE = '../docs/brand/readme-hero.png';
const TAGLINE = 'The AI that works while you sleep.';
if (STILL && SOURCE !== 'demo') throw new Error('The README picture is taken from the demo sample. Start it with: node scripts/hud_footage.mjs --still');
if (STILL) test.use({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1.5, video: 'off' });

const URL_FOR = SOURCE === 'demo' ? '/v2?demo=1' : '/v2';

/** The shot's way in through the search sheet: the words typed, and the row run, named by
 *  its command id (nav/commands.ts: 'area:<id>', 'page:mode:<id>'). Ids are the same in
 *  every language and search reads both languages' labels and the old names, so this
 *  survives a language toggle. `path`, `area` and `mode` are where that row must land. */
type Way = { query: string; command: string; path: string; area: string; mode: string };

/** The §6 list. `find: null` means the shot is the boot surface (Today) and needs no
 *  navigation. */
const SHOTS: Array<{ id: string; find: Way | null; title: string; teaser: string }> = [
  { id: 'hero', find: null, title: 'Today at rest',
    teaser: '§6.1 Hero — Today at rest: the day, the conversation and the docket side by side. '
      + '(The agent network brain is Cinema\'s alone since the Ledger cutover.)' },
  { id: 'trust-center', find: { query: 'Trust', command: 'area:trust', path: '/v2/trust', area: 'trust', mode: 'trust' },
    title: 'Trust · the record',
    teaser: '§6.2 the record\'s verdict + how many runs went to local runners, a count with its basis '
      + '(the Ledger retired the "no tampering detected" line and the %-local meter).' },
  { id: 'governed-autonomy', find: { query: 'Autonomy', command: 'page:mode:autonomy', path: '/v2/autonomy', area: 'work', mode: 'autonomy' },
    title: 'Autonomy · morning brief + observer log',
    teaser: '§6.3 the brief, the log and the approval mode. No approval queue is on this page: the '
      + 'approval is its own shot, `approved-action`, at the end of this file.' },
  { id: 'morning-brief', find: { query: 'Knowledge', command: 'page:mode:knowledge', path: '/v2/knowledge', area: 'agents', mode: 'knowledge' },
    title: 'Vision · Knowledge · research queue + daily digest',
    teaser: '§6.4 Vision\'s research. The morning brief itself is on Autonomy (§6.3).' },
  { id: 'strict-local', find: { query: 'Family', command: 'page:mode:family', path: '/v2/family', area: 'agents', mode: 'family' },
    title: 'Frigga · Family · local-only',
    teaser: '§6.5 the strict-local / Frigga badge — the privacy proof point.' },
  { id: 'agents', find: { query: 'Agents', command: 'area:agents', path: '/v2/agents', area: 'agents', mode: 'agents' },
    title: 'Roster · the agents by name',
    teaser: '§6.6 every agent by name, with what it does.' },
];

/* Both languages: in `live` the owner's synced appearance may say Romanian. */
const FIND_NAME = /^(?:Search or run a command|Caută sau rulează o comandă)/;
const DEMO_WORDS = /Demo sample on screen|Mostră demo pe ecran/;

/** Open the search sheet from the masthead's Find button and run one row by its id. */
async function findRow(page: Page, query: string, command: string): Promise<void> {
  await page.locator('[data-frame="masthead"]').getByRole('button', { name: FIND_NAME }).click();
  const sheet = page.getByRole('dialog', { name: FIND_NAME });
  await expect(sheet).toBeVisible({ timeout: 10_000 });
  await sheet.getByRole('combobox').fill(query);
  const row = sheet.locator(`[role="option"][data-command="${command}"]`);
  await expect(row, `no sheet row "${command}" for "${query}"`).toBeVisible({ timeout: 10_000 });
  await row.click();
  await expect(sheet).toHaveCount(0, { timeout: 10_000 });
}

/** The page a shot is filming, drawn: the area page of its area with that mode's body in it,
 *  or the area page's honest empty state when the mode's source has not answered (a live
 *  machine with nothing in that surface films as that). An error page in its place is not it. */
async function expectDrawn(page: Page, way: Way, message: string, timeout = 20_000): Promise<void> {
  const areaPage = page.locator(`main[data-frame="page"] [data-areapage][data-area="${way.area}"]`);
  await expect(areaPage, message).toBeVisible({ timeout });
  await expect(areaPage.locator(`[data-mode="${way.mode}"], [data-empty]`).first(), message).toBeVisible({ timeout });
}

/** Today's registers at this width (1920: the day, the conversation, the docket; the fourth
 *  starts at 2200px). */
const HOME_REGISTERS = ['day', 'talk', 'docket'] as const;

/* The honesty assertion. The demo notice is what tells a viewer the data on screen is
   seeded — so in demo it must be ON SCREEN, in words, inside the frame (it will be in the
   clip, which is the point), and in live it must be absent (footage of real data must not
   be quietly demo footage). If the notice is ever made subtler, dismissable or
   conditional, this goes red and someone gets to make that call deliberately.
   The contract being defended is legibility, so demo is matched by the words a VIEWER
   reads. Live is matched twice, by the words and by the notice's own hook, and only once
   the frame that draws the notices is on screen: rewording the notice, or a page that never
   mounted, cannot make "absent" pass by matching nothing. It is checked when the shot
   starts and again after it rolled, because the clip is the whole window, not its first
   frame. */
async function demoBadge(page: Page, when: string): Promise<void> {
  await expect(page.locator('[data-frame="masthead"]'), `the HUD frame is not on screen ${when}`).toBeVisible({ timeout: 20_000 });
  const notices = page.locator('[data-frame="notices"]');
  await expect(notices, `the frame draws no notices region ${when}`).toBeAttached();
  const notice = notices.locator('[data-notice="demo"]');
  if (SOURCE === 'demo') {
    await expect(notice, `demo footage must carry the demo notice in frame ${when}`).toBeVisible({ timeout: 10_000 });
    await expect(notice, `the demo notice must say so in words ${when}`).toContainText(DEMO_WORDS);
    await expect(notice.getByText(DEMO_WORDS), `the demo notice must be inside the frame ${when}`).toBeInViewport();
  } else {
    await expect(notice, `live footage must not secretly be demo footage ${when}`).toHaveCount(0);
    await expect(page.getByText(DEMO_WORDS), `live footage must not secretly be demo footage ${when}`).toHaveCount(0);
  }
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    try { localStorage.setItem('hud.firstrun.dismissed', '1'); } catch { /* ignore */ }
  });
});

/** Open the HUD with the recorder running, and prove which source is on screen. */
async function start(page: Page): Promise<{ video: Video; pageErrors: string[] }> {
  const video = page.video();
  expect(video, 'no video recorder — run this through the `footage` project (FOOTAGE=1)')
    .not.toBeNull();

  const pageErrors: string[] = [];
  page.on('pageerror', (e) => pageErrors.push(String(e?.stack || e)));

  await page.goto(URL_FOR, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#root')).not.toBeEmpty({ timeout: 20_000 });

  await demoBadge(page, 'when the shot starts');
  return { video: video!, pageErrors };
}

/** Save the clip and its sidecar. `proof` is what a shot found out while it was filmed. */
async function save(page: Page, video: Video, pageErrors: string[], testInfo: TestInfo,
  shot: { id: string; title: string; teaser: string }, proof: Record<string, unknown> = {}): Promise<void> {
  expect(pageErrors, `uncaught page errors during the shot:\n${pageErrors.join('\n')}`).toEqual([]);

  /* Save the clip under a stable, human-meaningful name. Playwright finalises the
     video when the page closes, so close first and save after — otherwise saveAs
     races the encoder and can land a truncated file. */
  mkdirSync(OUT, { recursive: true });
  const webm = join(OUT, `${shot.id}.webm`);
  await page.close();
  await video.saveAs(webm);

  const bytes = statSync(webm).size;
  expect(bytes, `${webm} is empty — the recorder produced no frames`).toBeGreaterThan(1024);

  writeFileSync(join(OUT, `${shot.id}.json`), JSON.stringify({
    id: shot.id,
    title: shot.title,
    teaser: shot.teaser,
    source: SOURCE,
    seconds: SECONDS,
    viewport: testInfo.project.use.viewport || null,
    file: `${shot.id}.webm`,
    bytes,
    ...proof,
  }, null, 2) + '\n');
}

for (const shot of ACTS || STILL ? [] : SHOTS) {
  test(`footage · ${shot.id}`, async ({ page }, testInfo) => {
    const { video, pageErrors } = await start(page);

    if (shot.find) {
      const way = shot.find;
      await findRow(page, way.query, way.command);
      // Proof that the right page is on screen, without pinning the masthead's order: the
      // address the row opens, and that page drawn in its area.
      await expect
        .poll(() => new URL(page.url()).pathname, { timeout: 10_000, message: 'the page never changed' })
        .toBe(way.path);
      await expectDrawn(page, way, `${way.path} is not drawn in ${way.area}`);
    } else {
      // The hero is the boot surface: Today with its registers side by side. Its content
      // proof used to be the Neural Mesh canvas; the mesh is Cinema's alone now, and /v2 is
      // proved by Today's registers instead (PHASE_B_PLAN.md §8.2 row 31).
      for (const register of HOME_REGISTERS) {
        await expect(page.locator(`main[data-frame="page"] [data-register="${register}"]`), `Today shows no ${register} register`)
          .toBeVisible({ timeout: 20_000 });
      }
    }

    // Roll. Nothing is driven during this window — whatever moves, moves on its own.
    await page.waitForTimeout(SECONDS * 1000);

    // What the clip ends on is still the shot: the same page, and the same honesty.
    if (shot.find) {
      expect(new URL(page.url()).pathname, 'the page changed during the take').toBe(shot.find.path);
      await expectDrawn(page, shot.find, 'the filmed page did not last the take', 5_000);
    } else {
      for (const register of HOME_REGISTERS) {
        await expect(page.locator(`main[data-frame="page"] [data-register="${register}"]`), `Today lost its ${register} register during the take`)
          .toBeVisible();
      }
    }
    await demoBadge(page, 'after the shot rolled');

    await save(page, video, pageErrors, testInfo, shot);
  });
}

/* One governed action, from request to record. Every step is the owner's own, on the page
   where the owner does it, and nothing here answers for the hub: the request is the Files
   page's, the card is the one the hub's policy raised, the signature is typed into it, and
   the hub's worker runs it in its own time (once a minute, so up to a minute of the clip is
   the wait; cut it). */
const ACTION = {
  id: 'approved-action',
  title: 'One approved action, from request to record',
  teaser: '§6.7 a file delete is requested, its card waits on Home, the owner signs it, the hub runs it, '
    + 'and Trust shows both the approval and the finished action.',
};
const FOLDER = 'nerva-footage';
const NOTE = 'old-notes.txt';
/** How long the take rests on each step, so that a viewer can read it. */
const BEAT = 3_000;

type Sealed = { seq: number; ts: number; action: string; why: string; entry_hash: string; metadata?: { task_id?: number } };

/** What the hub's audit chain holds about one task, oldest first, with the chain checked. */
async function chainOf(page: Page, task: number): Promise<Sealed[]> {
  const answer = await page.request.get('/api/security/audit/intent?limit=1000');
  expect(answer.ok(), `the audit chain did not answer (${answer.status()})`).toBe(true);
  const { verify, entries } = await answer.json() as { verify: { ok: boolean }; entries: Sealed[] };
  expect(verify.ok, 'the audit chain does not verify').toBe(true);
  return entries.filter((e) => e.metadata?.task_id === task).sort((a, b) => a.seq - b.seq);
}

async function statusOf(page: Page, task: number): Promise<string> {
  const answer = await page.request.get('/autonomy/tasks?limit=200');
  expect(answer.ok(), `the task list did not answer (${answer.status()})`).toBe(true);
  const { tasks } = await answer.json() as { tasks: Array<{ id: number; status: string }> };
  return tasks.find((t) => t.id === task)?.status ?? 'missing';
}

if (STILL) {
  /* BRAND_BOOK.md §9: Today in Carbon (Ledger), the conversation and the docket, with the wordmark
     (the masthead's) and the tagline. At this width the frame draws those two registers alone. */
  test('footage · readme-hero', async ({ page }) => {
    await page.clock.setFixedTime(new Date(new Date().setHours(8, 4, 0, 0)));
    await page.goto(URL_FOR, { waitUntil: 'domcontentloaded' });
    await demoBadge(page, 'in the picture');
    const root = page.locator('html');
    await expect(root, 'the picture shows the Ledger look').toHaveAttribute('data-look', 'ledger');
    await expect(root, 'the picture shows the dark scheme').toHaveAttribute('data-scheme', 'dark');
    for (const register of ['talk', 'docket']) {
      await expect(page.locator(`main[data-frame="page"] [data-register="${register}"]`)).toBeInViewport({ ratio: 0.9 });
    }
    await expect(page.locator('[data-register="docket"] [data-docket-entry][data-entry-state="open"]')).toBeInViewport();
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(1_000);
    const shown = (await page.screenshot({ animations: 'disabled' })).toString('base64');
    // The tagline goes above the page, not over it: nothing the page draws is covered or cut.
    await page.evaluate(async ({ png, tagline }) => {
      const body = document.body;
      const ground = getComputedStyle(body).backgroundColor;
      const ink = getComputedStyle(document.querySelector('[data-frame="masthead"]')!).color;
      const serif = getComputedStyle(document.querySelector('[data-register="docket"] h2')!).fontFamily;
      const line = document.createElement('p');
      line.textContent = tagline;
      Object.assign(line.style, { margin: '0', padding: '30px 0 28px', textAlign: 'center', color: ink,
        font: `500 34px/1.2 ${serif}` });
      const picture = new Image();
      picture.src = `data:image/png;base64,${png}`;
      Object.assign(picture.style, { display: 'block', width: '100%', borderTop: `1px solid ${ink}` });
      const plate = document.createElement('div');
      plate.id = 'plate';
      Object.assign(plate.style, { position: 'fixed', inset: '0 0 auto 0', zIndex: '2147483647', background: ground });
      plate.append(line, picture);
      body.append(plate);
      await picture.decode();
    }, { png: shown, tagline: TAGLINE });
    const plate = await page.locator('#plate').boundingBox();
    await page.setViewportSize({ width: 1440, height: Math.ceil(plate!.height) });
    await page.locator('#plate').screenshot({ path: STILL_FILE, animations: 'disabled' });
  });
}

if (ACTS) {
  test(`footage · ${ACTION.id}`, async ({ page }, testInfo) => {
    test.setTimeout(240_000 + SECONDS * 1000);
    const onDisk = join(RUN_DIR, FOLDER, NOTE);
    expect(existsSync(onDisk), `${onDisk} was not made for the take`).toBe(true);
    const { video, pageErrors } = await start(page);

    const files = page.getByRole('list', { name: 'files', exact: true });
    const row = files.getByRole('listitem').filter({ hasText: NOTE });
    const openFiles = () => findRow(page, 'Files', 'page:panel:files');

    // 1. The request, from the page that lists the file.
    await openFiles();
    await expect(row).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(BEAT);
    const asked = page.waitForResponse((r) => r.url().endsWith('/api/files/delete') && r.request().method() === 'POST');
    await row.getByRole('button', { name: 'delete…' }).click();
    const task = Number((await (await asked).json() as { pending?: number }).pending);
    expect(task, 'the delete raised no task').toBeGreaterThan(0);
    await expect(page.getByText(`delete ${NOTE} waits for your decision · card #${task}`)).toBeVisible();
    await page.waitForTimeout(BEAT);

    // 2. The card, raised by the hub, on Home.
    await findRow(page, 'Home', 'area:home');
    const card = page.locator(`[data-register="docket"] [data-docket-entry="${task}"]`);
    await expect(card, `the docket shows no card for task ${task}`).toBeVisible({ timeout: 45_000 }); // the docket reads its feed every 30 s
    await expect(card).toContainText(`Delete ${NOTE} in ${FOLDER}`);
    if (await card.getAttribute('data-entry-state') !== 'open') {
      await card.getByRole('button', { name: /^Open to sign/ }).click();
    }
    const line = card.getByRole('textbox');
    await expect(line).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    await page.waitForTimeout(BEAT);

    // Nothing has run while the card waits: this is what makes the approval worth filming.
    expect(await statusOf(page, task), 'the task did not wait for the signature').toBe('blocked');
    expect(await chainOf(page, task), 'the record already holds the task before it was signed').toEqual([]);
    expect(existsSync(onDisk), 'the file went before the signature').toBe(true);

    // 3. The signature.
    await line.pressSequentially('delete', { delay: 120 });
    const decided = page.waitForResponse((r) => r.url().endsWith(`/autonomy/tasks/${task}/decision`) && r.request().method() === 'POST');
    await page.waitForTimeout(1_000);
    await card.locator('.n-signline__sign').click();
    expect((await decided).ok(), 'the hub refused the signature').toBe(true);
    await expect(page.locator(`[data-outcome="done"][data-outcome-request="${task}"]`).first()).toContainText('Signed.');
    await page.waitForTimeout(BEAT);

    // 4. The hub's worker runs it. The list on screen is read again once it has.
    await openFiles();
    await expect(files).toBeVisible({ timeout: 20_000 });
    await expect
      .poll(() => statusOf(page, task), { timeout: 150_000, intervals: [1_000], message: `the approved task ${task} never finished` })
      .toBe('done');
    expect(existsSync(onDisk), 'the hub says done and the file is still there').toBe(false);
    await page.getByRole('button', { name: /reload/i }).first().click();
    await expect(row).toHaveCount(0);
    await expect(files).toContainText('empty');
    await page.waitForTimeout(BEAT);

    // 5. The record: the approval, then the finished action, in the chain and on screen.
    await expect
      .poll(async () => (await chainOf(page, task)).map((e) => e.action),
        { timeout: 10_000, message: 'the record does not hold one approval and then one finished action' })
      .toEqual(['autonomy.decision.accept', 'autonomy.done']);
    const record = await chainOf(page, task);
    await findRow(page, 'Trust', 'area:trust');
    const sealed = record.map((e) => ({ entry: e, row: page.locator(`[data-record-table] [data-record-seq="${e.seq}"]`) }));
    for (const { entry, row: shown } of sealed) {
      await expect(shown, `Trust does not show ${entry.action}`).toContainText(entry.action, { timeout: 20_000 });
    }
    await sealed[0].row.scrollIntoViewIfNeeded();
    for (const { row: shown } of sealed) await expect(shown).toBeInViewport({ ratio: 1 });
    await page.waitForTimeout(SECONDS * 1000);
    for (const { row: shown } of sealed) await expect(shown).toBeInViewport({ ratio: 1 });
    await demoBadge(page, 'after the shot rolled');

    const [approved, done] = record.map((e) => ({ seq: e.seq, action: e.action, at: new Date(e.ts * 1000).toISOString(), hash: e.entry_hash }));
    await save(page, video, pageErrors, testInfo, ACTION, { profile: 'throwaway', proof: { task, approved, done } });
  });
}
