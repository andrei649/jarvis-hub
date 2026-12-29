#!/usr/bin/env node
/* Marketing footage capture for the HUD v2 (T-0.52).
 *
 * Runs `frontend/e2e/footage.spec.ts` through Playwright's `footage` project and
 * leaves one .webm per shot in `frontend/e2e/artifacts/footage/`, plus a
 * `manifest.json` describing what was filmed, from which source, and when.
 *
 * Everything about WHAT is filmed lives in the spec — the shot list, the way to
 * each page, and the honesty assertions that make `--source demo` show its notice
 * and `--source live` prove it isn't secretly demo. This file is the thin part: it
 * sets FOOTAGE=1 (without which the `footage` project does not exist at all),
 * forwards the two knobs, and turns the per-shot sidecars into one manifest a human
 * or a producer can read. See docs/marketing/FOOTAGE_RUNBOOK.md.
 *
 *   node scripts/hud_footage.mjs                     # real data, 6s per shot
 *   node scripts/hud_footage.mjs --source demo       # seeded corpus, notice in frame
 *   node scripts/hud_footage.mjs --seconds 12        # longer takes
 *   node scripts/hud_footage.mjs --shot trust-center # just one
 *   node scripts/hud_footage.mjs --shot approved-action
 *                                 # one real action: asked, signed, run, on the record
 *   node scripts/hud_footage.mjs --still             # the README picture, docs/brand/readme-hero.png
 *
 * The backend is booted by Playwright's own webServer (serve.py on E2E_PORT), so
 * this needs no running hub — but it does need the v2 bundle built into
 * agents/web/v2/, because that is the thing being filmed.
 *
 * A demo run, the still and `approved-action` (which deletes a file for real) have their own
 * hub: a new profile in a temporary folder, on a free port, removed after the take. They never
 * open your data. Only the live page shots film your own hub's data.
 * `approved-action` has no demo version. A live run without --shot records it after the page shots.
 */
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const FRONTEND = join(REPO, 'frontend');
const OUT = join(FRONTEND, 'e2e', 'artifacts', 'footage');

const SOURCES = ['live', 'demo'];
/* The one shot that acts (footage.spec.ts films it when it is given a throwaway profile). */
const ACTION = 'approved-action';

function parseArgs(argv) {
  const out = { source: null, seconds: null, shot: null, still: false, help: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--help' || a === '-h') out.help = true;
    else if (a === '--still') out.still = true;
    else if (a === '--source') out.source = String(argv[++i] ?? '');
    else if (a === '--seconds') out.seconds = String(argv[++i] ?? '');
    else if (a === '--shot') out.shot = String(argv[++i] ?? '');
    else { console.error(`unknown argument: ${a}`); process.exit(2); }
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
if (args.help) {
  console.log(readFileSync(fileURLToPath(import.meta.url), 'utf8')
    .split('\n').filter((l) => l.startsWith(' *') || l.startsWith('/*'))
    .map((l) => l.replace(/^\/?\s?\*\/?/, '')).join('\n').trim());
  process.exit(0);
}

if (args.still && (args.shot !== null || args.seconds !== null || (args.source ?? 'demo') !== 'demo')) {
  console.error('--still is one picture of the demo sample: it takes no --shot, no --seconds and no --source live.');
  process.exit(2);
}
args.source ??= args.still ? 'demo' : 'live';
if (!SOURCES.includes(args.source)) {
  // Same closed set the spec enforces; caught here too so the failure arrives in one
  // second instead of after a backend boot.
  console.error(`--source must be one of ${SOURCES.join(' | ')} — got "${args.source}".`);
  console.error('TEASER_PACK.md §6: "never stage fake data for a shot. Demo mode is clearly');
  console.error('badged; use it, or use real data." There is no third source.');
  process.exit(2);
}
if (args.shot === ACTION && args.source === 'demo') {
  console.error(`${ACTION} has no demo version: the demo sample cannot be signed. Run it without --source demo.`);
  process.exit(2);
}
if (args.seconds !== null && !(Number(args.seconds) >= 1)) {
  console.error(`--seconds must be a number >= 1 — got "${args.seconds}".`);
  process.exit(2);
}

/* The fix, one command to a line: PowerShell 5 has no `&&`, and it may refuse to run npm.ps1
   and npx.ps1, which is what plain `npm` and `npx` are there. */
function fix(...commands) {
  const cmd = process.platform === 'win32' ? '.cmd' : '';
  return ['cd frontend', ...commands.map((c) => c.replace(/^(np[mx]) /, `$1${cmd} `)), 'cd ..'].map((c) => `  ${c}`).join('\n');
}

// The bundle is what gets filmed. Fail with the fix rather than recording clips
// of the "HUD v2 not built" page, which would look plausible in a file listing.
const BUNDLE = join(REPO, 'agents', 'web', 'v2', 'index.html');
if (!existsSync(BUNDLE)) {
  console.error(`the v2 bundle is missing (${BUNDLE}) — there is nothing to film.`);
  console.error(`build it first:\n${fix('npm ci', 'npm run build')}`);
  process.exit(1);
}

const env = { ...process.env, FOOTAGE: '1', FOOTAGE_SOURCE: args.source };
if (args.seconds !== null) env.FOOTAGE_SECONDS = args.seconds;

// Playwright's own entry file, run with this Node: on Windows `npx` is `npx.cmd`, which
// Node does not start without a shell.
const CLI = join(FRONTEND, 'node_modules', '@playwright', 'test', 'cli.js');
if (!existsSync(CLI)) {
  console.error('Playwright is not installed in frontend/.');
  console.error(`install it first:\n${fix('npm ci', 'npx playwright install chromium')}`);
  process.exit(1);
}

// The demo run and the still show the shipped sample, so they have no use for the owner's data.
const DEMO = args.source === 'demo';

console.log(`▶ footage · source=${args.source}${args.seconds ? ` seconds=${args.seconds}` : ''}`
  + `${args.shot ? ` shot=${args.shot}` : ''}`);

function film(shot, extra = {}) {
  const cmd = [CLI, 'test', '--project=footage'];
  if (shot) cmd.push('-g', shot);
  const done = spawnSync(process.execPath, cmd, { cwd: FRONTEND, env: { ...env, ...extra }, stdio: 'inherit' });
  if (done.error) {
    console.error(`could not launch Playwright: ${done.error.message}`);
    return 1;
  }
  return done.status === null ? 1 : done.status;
}

function freePort() {
  return new Promise((found, failed) => {
    const probe = createServer().once('error', failed);
    probe.listen(0, '127.0.0.1', () => { const { port } = probe.address(); probe.close(() => found(port)); });
  });
}

/* One run against a hub of its own. footage_hub.py fills the new folder and starts there. */
async function filmApart(shot, extra = {}) {
  // Ctrl+C reaches Playwright too. Outlive it, so that the profile is removed then as well.
  const wait = () => {};
  process.on('SIGINT', wait);
  const profile = mkdtempSync(join(realpathSync(tmpdir()), 'nerva-footage-'));
  try {
    return film(shot, { ...extra, FOOTAGE_RUN_DIR: profile, E2E_PORT: String(await freePort()) });
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    process.off('SIGINT', wait);
  }
}

if (args.still) {
  const done = await filmApart(null, { FOOTAGE_STILL: '1' });
  if (done === 0) console.log('\nthe README picture is docs/brand/readme-hero.png. Look at it before you publish it.');
  process.exit(done);
}

let status = 0;
let acted = null; // how the action's take ended, when there was one
if (args.shot !== ACTION) status = DEMO ? await filmApart(args.shot) : film(args.shot);
if (args.shot === ACTION || (!args.shot && !DEMO)) {
  acted = await filmApart(ACTION);
  status = acted || status;
}

/* Collect whatever actually landed. This runs even on a non-zero exit: a run where
   some shots recorded and one failed should still leave a manifest describing those
   that did, and the exit code below still reports the failure. A manifest that quietly
   claimed them all would be worse than none. */
const shots = [];
if (existsSync(OUT)) {
  for (const f of readdirSync(OUT).sort()) {
    if (!f.endsWith('.json') || f === 'manifest.json') continue;
    try { shots.push(JSON.parse(readFileSync(join(OUT, f), 'utf8'))); }
    catch (e) { console.error(`skipping unreadable sidecar ${f}: ${e.message}`); }
  }
}

if (shots.length) {
  // Clips of an earlier run stay in the folder, and the guide films some shots live and some
  // in demo: each clip keeps its own source, and the folder is called by one only when all agree.
  const sources = [...new Set(shots.map((s) => s.source))];
  writeFileSync(join(OUT, 'manifest.json'), JSON.stringify({
    // Not a repo artifact: e2e/artifacts/ is gitignored, so this stamp records when a
    // particular producer's clips were made, for their own bookkeeping.
    captured_at: new Date().toISOString(),
    source: sources.length === 1 ? sources[0] : 'mixed',
    exit_code: status,
    shots,
  }, null, 2) + '\n');
  console.log(`\n${shots.length} clip(s) in ${OUT}`);
  for (const s of shots) {
    console.log(`  ${s.id.padEnd(20)} ${String(Math.round(s.bytes / 1024)).padStart(6)} KB  ${String(s.source).padEnd(4)}  ${s.title}`);
  }
  console.log('\nReuse rule (TEASER_PACK.md §6): never stage fake data for a shot.');
  const demo = 'keep the "Demo sample on screen" notice in frame when you cut.';
  if (sources.length > 1) console.log(`This folder holds live and demo clips. In the demo ones, ${demo}`);
  else if (sources[0] === 'demo') console.log(`These are DEMO clips — ${demo}`);
  else console.log('These are LIVE clips — they show this machine\'s real state, empty surfaces included.');
  if (shots.some((s) => s.profile === 'throwaway')) {
    console.log(`${ACTION} is live too: a real action, in a new profile made for the take and removed after it.`);
  }
} else {
  console.error('\nno clips were produced.');
}

if (acted) {
  console.error(`\n${ACTION} was not recorded this time. A clip of it in this folder is from an earlier take.`);
}

process.exit(status);
