/* H284 — the pages in Romanian. scripts/romanian-pages.mjs is the build step that has every text a page writes
   itself asked of src/romanian/catalogue.json; here the same step runs on the pages the tests draw. */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import React from 'react';
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { inRomanianToo, isPage, visibleTexts } from '../../scripts/romanian-pages.mjs';
import { CONSOLE_PANELS } from '../console-routes';
import { ActionFailureBanner, ConsolePanel } from '../gap';
import catalogue from '../romanian/catalogue.json';
import { RemoveLearnedDialog } from '../panels/memory-learned-dialogs';
import { SavedFacts } from '../panels/saved-facts';
import { ShortcutsPanel } from '../shortcuts-panel';
import { end, fill, opensWith, part, say } from '../romanian/words';
import { TurnTools } from '../turn-tools';

const WORDS = catalogue as Record<string, string>;
const SRC = join(__dirname, '..');
const files = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  return statSync(path).isDirectory() ? files(path) : isPage(path) ? [path] : [];
});
type Site = { key: string | null; where?: string; line: number };
const pages = files(SRC).map((path) => {
  const { sites, compared } = visibleTexts(readFileSync(path, 'utf8'), path) as { sites: Site[]; compared: Set<string> };
  return { file: relative(SRC, path).replace(/\\/g, '/'), texts: sites.filter((s) => s.key) as (Site & { key: string })[], compared };
});
const HOLE = /\{(\d+)(?::([^{}]*))?\}/g;

beforeEach(() => { document.documentElement.lang = 'ro'; });
afterEach(() => { cleanup(); document.documentElement.lang = 'en'; vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('the catalogue', () => {
  it('has Romanian words for the texts of every page', () => {
    const texts = new Set(pages.flatMap((page) => page.texts.map((t) => t.key)));
    const without = pages.flatMap((page) => page.texts.filter((t) => !(t.key in WORDS)).map((t) => `${page.file}:${t.line} ${t.key}`));
    expect(texts.size).toBeGreaterThan(8000);
    // A page someone is adding on another branch may land before its words do; a page left in English may not.
    if (without.length) console.warn(`${without.length} texts have no Romanian words in src/romanian/catalogue.json:\n${without.join('\n')}`);
    expect(without.length, `Add these to src/romanian/catalogue.json:\n${without.join('\n')}`).toBeLessThan(texts.size / 100);
  });

  it('fills in the same places as the English text, and offers as many wordings', () => {
    const wrong: string[] = [];
    for (const page of pages) for (const text of page.texts) {
      const romanian = WORDS[text.key];
      if (romanian === undefined) continue;
      const [from, to] = [text.key, romanian].map((s) => [...s.matchAll(HOLE)].map((m) => ({ n: m[1], ways: m[2]?.split('|').length ?? 0 })));
      const same = JSON.stringify([...from].sort((a, b) => +a.n - +b.n)) === JSON.stringify([...to].sort((a, b) => +a.n - +b.n));
      // Between tags the filled-in places are elements of the page: they stay in their order.
      const ordered = text.where !== 'between' || JSON.stringify(from) === JSON.stringify(to);
      if (!same || !ordered) wrong.push(`${page.file}:${text.line} ${text.key} -> ${romanian}`);
    }
    expect(wrong).toEqual([]);
  });

  it('never translates a sentence that another page compares', () => {
    const states = new Map<string, string>();
    for (const page of pages) for (const word of page.compared) if (/ /.test(word)) states.set(word, page.file);
    const wrong = pages.flatMap((page) => page.texts.filter((t) => /^(?:kept|code|constant)/.test(t.where ?? '')
      && states.has(t.key) && states.get(t.key) !== page.file && (WORDS[t.key] ?? t.key) !== t.key)
      .map((t) => `${page.file}:${t.line} "${t.key}" is compared in ${states.get(t.key)}`));
    // Two of the same name that never meet: an error SessionPrune shows, and a state of SettingsScope.
    expect(wrong.filter((w) => !/^panels\/SessionPrune\.tsx:\d+ "invalid review"|^panels\/mcp\.tsx:\d+ "signed out"/.test(w))).toEqual([]);
  });
});

describe('the build step', () => {
  const made = (code: string) => inRomanianToo(code, '/frontend/src/panels/example.tsx') as string | null;

  it('leaves alone what the hub reads: requests, compared states, phrases to type, code and values', () => {
    for (const code of [
      "export const go = () => apiPost('/api/x', { mode: 'run it now', confirm: 'erase it all' }, { admin: true });",
      "export const A = () => <Confirm phrase=\"ERASE IT ALL\" name=\"the old name\" />;",
      "const PHRASE = 'ERASE IT ALL'; export const go = () => send({ confirm: PHRASE });",
      "export const f = (s: string) => (s === 'not here yet' ? 1 : 2);",
      "export const A = () => <code>nerva jobs list</code>;",
      "export const T = { ro: 'Da, chiar acum', en: 'Yes, right now' };",
    ]) expect(made(code), code).toBeNull();
  });

  it('keeps the value of an option that has none of its own, and the number of every line', () => {
    const code = "export const A = () => <select>\n  <option>none</option>\n</select>;\n// end\n";
    const out = made(code)!;
    expect(out).toContain('<option value="none">');
    expect(out.split('\n').length).toBe(code.split('\n').length);
  });

  it('asks for a word kept outside a function when it is drawn, not when the program starts', () => {
    expect(made("export const LABELS = { off: { label: 'Switched off' } };")).toContain('get label() { return __ro.say("Switched off"); }');
  });
});

describe('what is drawn', () => {
  it('is the English of the source on an English page', () => {
    document.documentElement.lang = 'en';
    expect(say(' Cancel ')).toBe(' Cancel ');
    expect(fill('{0} card{1:|s} due', [3, 's'])).toBe('3 cards due');
    expect([part('{0} card{1:|s} due', 1), end('{0} card{1:|s} due', 1, 's'), part('{0} card{1:|s} due', 2)]).toEqual([' card', 's', ' due']);
  });

  it('keeps what is filled in, and picks the Romanian form of a number', () => {
    const key = '{0} card{1:|s} · browser-local';
    expect(fill(key, [1, ''])).toBe('1 card · doar în browser');
    expect(fill(key, [2, 's'])).toBe('2 carduri · doar în browser');
    expect(fill('Not revoked: {0}', ['card {0} is $& gone'])).toBe('Nu s-a retras: card {0} is $& gone');
  });

  it('still knows a refusal by its first word', () => {
    expect(opensWith(fill('refused · {0}', ['x']), 'refused')).toBe(true);
    expect(opensWith('refused · said by the hub', 'refused')).toBe(true);
    expect(opensWith('salvat', 'refused', 'not ')).toBe(false);
  });

  it('draws in the old language until the words are here, then in the new one', async () => {
    document.documentElement.lang = 'en';
    const again = '../romanian/words?as-if-not-loaded';     // a page that opened in English has not fetched them
    const { usePageLanguage, say: ask } = await import(/* @vite-ignore */ again);
    const page = renderHook(({ chosen }) => usePageLanguage(chosen), { initialProps: { chosen: 'en' } });
    expect(page.result.current).toBe('en');
    page.rerender({ chosen: 'ro' });
    expect([page.result.current, document.documentElement.lang, ask('Cancel')]).toEqual(['en', 'en', 'Cancel']);
    await waitFor(() => expect(page.result.current).toBe('ro'));
    expect([document.documentElement.lang, ask('Cancel')]).toEqual(['ro', 'Renunță']);
    page.rerender({ chosen: 'en' });
    expect([page.result.current, ask('Cancel')]).toEqual(['en', 'Cancel']);
  });

  it('names a setting of the hub in Romanian, and finds it by either name', async () => {
    const items = [{ key: 'log_level', label: 'Log level', value: 'INFO', default: 'INFO', kind: 'text' },
      { key: 'tick', label: 'Poll interval (s)', value: 5, default: 5, kind: 'number' }];
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(/\/api\/admin\/settings$/.test(String(url)) ? { system: items } : {}),
      { status: 200, headers: { 'content-type': 'application/json' } })));
    render(<ConsolePanel panelId="settings" />);
    expect(await screen.findByText('Nivelul jurnalului')).toBeTruthy();
    expect(screen.getByText('SISTEM')).toBeTruthy();
    for (const asked of ['jurnalului', 'log level']) {
      fireEvent.change(screen.getByLabelText('caută setări'), { target: { value: asked } });
      expect(screen.getByText('Nivelul jurnalului')).toBeTruthy();
      expect(screen.queryByText('Interval de verificare (s)')).toBeNull();
    }
  });

  it('names the shortcuts in Romanian, those made when the program starts too', () => {
    const { container } = render(<ShortcutsPanel overrides={{}} onChange={() => {}} onClose={() => {}} />);
    expect(container.textContent).toContain('Mergi la Memorie');
    expect(container.textContent).toContain('NAVIGARE');
    expect(english(container)).toEqual([]);
  });

  it('says a failed action in Romanian', async () => {
    const { apiPost } = await import('../api/client');
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 503, headers: { 'content-type': 'application/json' } })));
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    await apiPost('/api/settings/system', {}, { admin: true }).catch(() => {});
    const { container } = render(<ActionFailureBanner />);
    expect(container.textContent).toMatch(/acțiune EȘUATĂ/);
    expect(english(container)).toEqual([]);
  });

  /** Texts and spoken names in *root* that are English though the catalogue has other words for them. */
  const english = (root: HTMLElement): string[] => {
    const found: string[] = [];
    const see = (text: string | null) => {
      const words = (text ?? '').trim().replace(/\s+/g, ' ');
      if (/\p{L}{3}/u.test(words) && Object.prototype.hasOwnProperty.call(WORDS, words) && WORDS[words] !== words) found.push(words);
    };
    const walk = (node: Node): void => {
      if (node.nodeType === 3) { see(node.textContent); return; }
      if (node.nodeType !== 1 || /^(?:CODE|PRE|KBD|SAMP)$/.test((node as Element).tagName)) return;
      for (const name of ['title', 'aria-label', 'placeholder', 'alt']) see((node as Element).getAttribute(name));
      node.childNodes.forEach(walk);
    };
    walk(root);
    return found;
  };

  /** A hub that answers every question with an empty record, or refuses it. */
  const hub = (status: number) => vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status, headers: { 'content-type': 'application/json' } })));
  const drawn = async (id: string, status: number) => {
    hub(status);
    const { container } = render(<ConsolePanel panelId={id} />);
    await act(async () => { await new Promise((done) => setTimeout(done, 0)); });
    return container;
  };

  it.each(CONSOLE_PANELS.map((panel) => panel.id))('has no English left on %s', async (id) => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let page: HTMLElement;
    try { page = await drawn(id, 200); } catch { cleanup(); page = await drawn(id, 503); }   // some pages rely on a field
    expect(page.textContent!.length).toBeGreaterThan(20);
    expect(english(page)).toEqual([]);
  });
});

describe('a state said in one word', () => {
  it('is Romanian beside its sentences, and stays as it is where the code reads it', () => {
    const word = (code: string) => (visibleTexts(code, '/frontend/src/panels/example.tsx') as { sites: Site[] }).sites.map((s) => s.key).filter(Boolean);
    expect(word("const LABEL = { running: 'running…', done: 'done', failed: 'it did not work' }; export const bad = (s: string) => s === 'done';"))
      .toEqual(['running…', 'done', 'it did not work']);
    expect(word("const TRUST = { yes: ['trusted', 'var(--green)'], no: ['not trusted', 'var(--amber)'] };")).toEqual(['trusted', 'not trusted']);
    // Rows of a list, a style and a table of the code's own words are no such table.
    expect(word("const ROWS = [{ label: 'Jobs now', component: 'JobsPanel' }]; const BOX = { padding: '2px 0', textAlign: 'left' }; const NEXT = { on: 'off', off: 'on' };"))
      .toEqual(['Jobs now']);
  });

  it('is Romanian on the tools under a reply and in the question before something learned is removed', () => {
    const { container } = render(<TurnTools tools={(['requested', 'running', 'done', 'failed'] as const).map((state, n) => ({ key: String(n), tool: 'web_search', state, event: '' }))} />);
    expect(container.textContent).toBe(['cerut', 'rulează…', 'gata', 'cu eșec'].map((word) => `⚙ web_search · ${word}`).join(''));
    render(<RemoveLearnedDialog target={{ id: 'user:a', store: 'user', name: 'Ceai' }} onClose={() => {}} onRemoved={() => {}} onRefresh={() => {}} />);
    expect(screen.getByRole('alertdialog').textContent).toContain('Uită Ceai?');
    expect(screen.getByRole('button', { name: 'Uită' })).toBeTruthy();
  });

  it('keeps the colour of a refusal when a fact is not saved', async () => {
    const record = { available: true, enabled: true, injected: true, entries: [] };
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => new Response(JSON.stringify(record),
      { status: init?.method === 'POST' ? 403 : 200, headers: { 'content-type': 'application/json' } })));
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    render(<SavedFacts />);
    fireEvent.change(await screen.findByLabelText('Fapt de salvat'), { target: { value: 'Preferă ceai' } });
    await waitFor(() => expect((screen.getByRole('button', { name: 'Salvează faptul' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Salvează faptul' }));
    expect((await screen.findByText(/refuzată/)).style.color).toBe('var(--amber)');
  });
});
