// @ts-nocheck
/* `npm run typecheck:strict` stops a null or wrong-type mistake in the Workspace screens.
 *
 * Runs the real npm scripts and configs on a throwaway copy, so nothing is planted in the
 * checkout. The copied screens are judged only on the mistakes planted here: a strict error of
 * their own must not turn this suite into a merge gate for the strict check. */
import { execSync } from 'node:child_process';
import { appendFileSync, cpSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, expect, it } from 'vitest';

const FRONTEND = join(__dirname, '..', '..');
let project;

beforeEach(() => {
  project = mkdtempSync(join(tmpdir(), 'strict-typecheck-'));
  mkdirSync(join(project, 'src'));
  for (const file of ['package.json', 'tsconfig.json', 'tsconfig.strict.json', 'src/css.d.ts']) {
    cpSync(join(FRONTEND, file), join(project, file));
  }
  symlinkSync(join(FRONTEND, 'node_modules'), join(project, 'node_modules'), 'junction');
});
afterEach(() => rmSync(project, { recursive: true, force: true }));

// One core: test files run side by side, and the compiler would take every core from them.
const env = { ...process.env, GOMAXPROCS: '1' };

function check(script) {
  try {
    return { ok: true, out: execSync(`npm run --silent ${script}`, { cwd: project, env, encoding: 'utf8', stdio: 'pipe' }) };
  } catch (failure) {
    return { ok: false, out: `${failure.stdout}${failure.stderr}` };
  }
}

/** The compiler's error codes for one file, whatever else it reports. */
function errorsIn(out, file) {
  return out.split(/\r?\n/).filter((line) => line.startsWith(`${file}(`)).map((line) => /error (TS\d+)/.exec(line)?.[1]);
}

it('null and untyped mistakes in a real Workspace screen fail the strict check and pass the ordinary one', () => {
  for (const path of ['src/workspace', 'src/base-path.ts', 'src/markdown.tsx', 'src/api/page-origin.ts']) {
    cpSync(join(FRONTEND, path), join(project, path), { recursive: true });
  }
  const screen = 'src/workspace/pages/admin/UsageSection.tsx';
  appendFileSync(join(project, screen), [
    '',
    'export const planted = (stats: ReturnType<typeof useAsync<UsageStats>>) => stats.data.daily.length;',
    'export const label: string = null;',
    'export const untyped = (row) => row.name;',
    'export const missing = (stats: UsageStats) => stats.noSuchField;',
    '',
  ].join('\n'));

  // The ordinary check reports only the missing field, which also shows that it really ran.
  expect(errorsIn(check('typecheck').out, screen)).toEqual(['TS2339']);
  const strict = check('typecheck:strict');
  expect(strict.ok).toBe(false);
  expect(errorsIn(strict.out, screen)).toEqual(expect.arrayContaining(['TS18047', 'TS2322', 'TS7006', 'TS2339']));
}, 60_000);

it('the strict check covers a new Workspace folder, passes correct code and leaves the rest of src alone', () => {
  mkdirSync(join(project, 'src/workspace/pages/new'), { recursive: true });
  writeFileSync(join(project, 'src/hud.ts'), 'export const label: string = null;\n');
  writeFileSync(join(project, 'src/workspace/pages/new/new.css'), '');
  const page = join(project, 'src/workspace/pages/new/page.tsx');
  writeFileSync(page, "import './new.css';\nexport const Page = ({ name }: { name: string | null }) => <p>{name?.length ?? 0}</p>;\n");
  expect(check('typecheck:strict')).toEqual({ ok: true, out: '' });

  writeFileSync(page, 'export const Page = ({ name }: { name: string | null }) => <p>{name.length}</p>;\n');
  const strict = check('typecheck:strict');
  expect(strict.ok).toBe(false);
  expect(errorsIn(strict.out, 'src/workspace/pages/new/page.tsx')).toEqual(['TS18047']);
}, 60_000);
