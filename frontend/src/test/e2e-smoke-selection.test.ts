// @ts-nocheck
// @vitest-environment node
/* What `npm run e2e:smoke` runs, asked of Playwright itself. The set is short on purpose and is
   written out here: a test that joins or leaves it changes this list in the same commit. */
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { expect, it } from 'vitest';

const root = process.cwd();

function listed(config: string) {
  const cli = path.join(root, 'node_modules', '@playwright', 'test', 'cli.js');
  const out = execFileSync(process.execPath, [cli, 'test', '-c', config, '--list', '--reporter=json'],
    { cwd: root, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 });
  const found: { title: string; flow?: string }[] = [];
  const walk = (suite) => {
    for (const spec of suite.specs ?? []) {
      const flow = spec.tags.map((tag) => /^@?smoke:(\w+)$/.exec(tag)?.[1]).find(Boolean);
      found.push({ title: spec.title, flow });
    }
    for (const child of suite.suites ?? []) walk(child);
  };
  JSON.parse(out).suites.forEach(walk);
  return found;
}

it('the smoke set is a fixed short list with every named flow in it', () => {
  expect(listed('playwright.smoke.config.ts')).toEqual([
    { title: 'HUD v2 boots into Home — the day, the conversation and the docket — with no uncaught errors', flow: 'load' },
    { title: 'Settings open from the masthead and show the values the hub holds', flow: 'settings' },
    { title: 'nothing overlaps at 320px, in a conversation or in Settings', flow: 'phone' },
    { title: 'nothing overlaps at 390px, in a conversation or in Settings', flow: 'phone' },
    { title: 'a chat turn is answered by the hub and is still there after a reload', flow: 'chat' },
  ]);
}, 60_000);

it('the ordinary lane keeps the tests that need no model and leaves out the one that does', () => {
  const flows = listed('playwright.config.ts').map((test) => test.flow).filter(Boolean);
  expect(flows).toEqual(['load', 'settings', 'phone', 'phone']);
}, 60_000);
