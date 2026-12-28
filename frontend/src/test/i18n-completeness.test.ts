// H23.17, H136 — i18n completeness gate: every catalogue of the two apps defines, in each of its languages, the
// same texts as English, with none blank. Fails CI on a missing/extra/blank translation so a half-localized string
// can't ship, and on a catalogue that this file would not see. The pages' own words (romanian/catalogue.json) are
// compared with the pages in romanian-pages.test.tsx.
import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { beforeAll, describe, it, expect } from 'vitest';
import { V2 } from '../data';
import { catalogProblems, catalogs, textsOf, type Tables } from '../frame/strings';
import pagesInRomanian from '../romanian/catalogue.json';
import { catalogsIn, named, sources, SRC, textOf } from './catalog-scan';

/** Romanian for what the hub names by a code or in English. A name that is not here is shown as the hub wrote it;
 *  tests/test_h136_hub_words.py compares these with the names the hub has, all but STATUS: the hub has no list of
 *  the states of a run. */
const HUB_WORDS: Record<string, string[]> = {
  'panels/job-words.ts': ['STATUS', 'SUMMARIES', 'BLUEPRINTS', 'FIELDS'],
  'panels/job-builder.tsx': ['ROUTES_RO'],
  'panels/search-memory.tsx': ['RO'],
  'turn-failure.tsx': ['FAILURE_RO', 'SIGN_IN_RO', 'PORTAL_RO'],
};
/** Rows with both wordings side by side, `[English, Romanian]`. */
const SIDE_BY_SIDE: Record<string, string[]> = {
  'docket/kinds.ts': ['SENTENCES'],
  'panels/jobs.tsx': ['OPERATIONS'],
  'panels/model-panel.tsx': ['TASK_LABELS'],
  'panels/processes.tsx': ['WHY'],
  'panels/skill-asks.tsx': ['WORDS'],
  'panels/task-models.tsx': ['LABELS', 'SOURCE_LABELS'],
  'panels/uninstall.tsx': ['MODES', 'NO_COPY', 'WHAT'],
  'nav/areas.ts': ['OVERVIEW'],
};
/** Not copy: how a Romanian message begins (for the colour of a refusal), and what each language calls itself. */
const NOT_COPY: Record<string, string[]> = { 'romanian/words.ts': ['OPENINGS'], 'data.ts': ['LANGUAGES'], 'voice-controls.ts': ['SHIPPED'] };
/** Sentences that are rightly the same in both languages. */
const SAME: string[] = [];

const CEDILLA = /[ŞşŢţ]/;
const files = sources().map((path) => ({ path, file: named(path), ...catalogsIn(textOf(path), path) }));

describe('every catalogue', () => {
  const makers = files.filter((f) => f.made);
  /** The file a catalogue stands in: the one with most of its English texts. */
  const whose = (tables: Tables) => {
    const texts = textsOf(tables.en).map(([, text]) => text).filter((text) => /^[\w ,.-]{4,}$/.test(text)).slice(0, 20);
    const [best] = makers.map((f) => ({ file: f.file, has: texts.filter((text) => textOf(f.path).includes(text)).length })).sort((x, y) => y.has - x.has);
    return best?.has ? best.file : `the catalogue with ${Object.keys(tables.en).slice(0, 3).join(', ')}`;
  };
  beforeAll(async () => { for (const f of makers) await import(/* @vite-ignore */ f.path); }, 120_000);

  it('is made with defineCatalog, defineStrings or defineMessages, where this gate finds it', () => {
    expect(files.length).toBeGreaterThan(300);
    expect(files.flatMap((f) => f.loose.map((line) => `${f.file}:${line}`)), 'A table in several languages has to be made with defineCatalog (frame/strings.ts)').toEqual([]);
    const reviewed = [HUB_WORDS, SIDE_BY_SIDE, NOT_COPY].flatMap((list) => Object.entries(list).flatMap(([file, names]) => names.map((name) => `${file} ${name}`)));
    expect(files.flatMap((f) => f.oneSided.map(({ name }) => `${f.file} ${name}`)).sort(), 'A table with Romanian only, or with both side by side').toEqual(reviewed.sort());
    expect(catalogs()).toHaveLength(makers.reduce((n, f) => n + f.made, 0));
  });

  it('has the same texts in each of its languages, none blank, with the same places to fill in', () => {
    expect(catalogs().flatMap((tables) => catalogProblems(tables).map((problem) => `${whose(tables)}: ${problem}`))).toEqual([]);
  });

  it('has no sentence that is still the English one', () => {
    const left = catalogs().flatMap((tables) => {
      const english = new Map(textsOf(tables.en));
      return Object.entries(tables).filter(([lang]) => lang !== 'en').flatMap(([lang, table]) => textsOf(table)
        .filter(([path, text]) => english.get(path) === text && /\p{Ll}{2,}\s+\p{Ll}{2,}\s+\p{Ll}{2,}/u.test(text) && !SAME.includes(text))
        .map(([path, text]) => `${whose(tables)}: ${lang}.${path} "${text}"`));
    });
    expect(left).toEqual([]);
  });

  it('has both wordings where a text stands beside its translation', () => {
    const pairs = files.flatMap((f) => f.pairs.map((pair) => ({ at: `${f.file}:${pair.line}`, texts: pair.texts })));
    expect(pairs.length).toBeGreaterThan(30);
    expect(pairs.filter(({ texts }) => !texts.en?.trim() || !texts.ro?.trim() || CEDILLA.test(texts.ro)).map((pair) => pair.at)).toEqual([]);
    for (const f of files) for (const table of f.oneSided.filter(({ name }) => SIDE_BY_SIDE[f.file]?.includes(name))) {
      expect(table.rows.length, `${f.file} ${table.name}`).toBeGreaterThan(0);
      expect(table.rows.filter((row) => row.length !== table.rows[0].length || row.some((text) => !text.trim() || CEDILLA.test(text))), `${f.file} ${table.name}`).toEqual([]);
    }
  });

  it('of the pages has a Romanian text on every line', () => {
    const lines = Object.entries(pagesInRomanian as Record<string, string>);
    expect(lines.length).toBeGreaterThan(8000);
    expect(lines.filter(([, romanian]) => typeof romanian !== 'string' || !romanian.trim() || CEDILLA.test(romanian)).map(([english]) => english)).toEqual([]);
  });
});

// The admin page with the older desktop, and the map of the notes, are plain scripts, without a build: each has one table.
describe('every catalogue of the plain scripts', () => {
  const ROOT = join(SRC, '../..');
  const TABLES: Record<string, string> = { 'agents/web/static/i18n.js': 'LOCALES', 'apps/jarvis-os/public/js/local-map.js': 'I18N' };

  it('is one of the two that this gate reads', () => {
    const scripts = ['agents/web/static', 'apps/jarvis-os/public/js'].flatMap((dir) => readdirSync(join(ROOT, dir)).filter((name) => /(?<!\.min)\.js$/.test(name)).map((name) => `${dir}/${name}`));
    expect(scripts.length).toBeGreaterThan(20);
    const found = scripts.flatMap((file) => { return catalogsIn(textOf(join(ROOT, file)), file).loose.map(() => file); });
    expect(found).toEqual(Object.keys(TABLES));
  });

  it.each(Object.entries(TABLES))('has the same texts in both languages, none blank: %s', (file, name) => {
    const written = new RegExp(`^const ${name} = (\\{.*?^\\});?\\r?$`, 'ms').exec(textOf(join(ROOT, file)))![1];
    const tables = new Function(`return ${written}`)() as Tables;
    expect(textsOf(tables.en).length).toBeGreaterThan(50);
    expect(catalogProblems(tables)).toEqual([]);
  });
});

describe('what finds the catalogues', () => {
  const found = (code: string) => { const { loose, oneSided, made } = catalogsIn(code); return { loose: loose.length, oneSided: oneSided.map((t) => t.name), made }; };
  it.each([
    ['a table for each language', "const copy = { en: { a: 'Open' }, ro: { a: 'Deschide' } };"],
    ['one in a function', "export const f = () => { const copy = { en: { a: 'Open' }, ro: { a: 'Deschide' } }; return copy; };"],
    ['one with only another language', "const copy = { en: { a: 'Open' }, de: { a: 'Auf' } };"],
    ['one made of functions', "const copy = { en: (n: number) => `${n} open`, ro: (n: number) => `${n} deschise` };"],
    ['a choice between two tables', "const words = (lang: string) => lang === 'ro' ? { a: 'Deschide', b: 'Gata' } : { a: 'Open', b: 'Done' };"],
    ['a choice looked up at once', "const word = (ro: boolean, s: 'a' | 'b') => ro ? { a: 'rulează', b: 'oprit' }[s] : s;"],
    ['a choice between two lists', "const days = (ro: boolean) => ro ? ['Luni', 'Vineri'] : ['Monday', 'Friday'];"],
    ['a choice looked up, or the name itself', "const word = (ro: boolean, s: string) => ro ? ({ a: 'pornit', b: 'oprit' } as Record<string, string>)[s] || s : s;"],
    ['a choice by the language of the page', "const f = () => pageIsRomanian() ? { a: 'Deschide', b: 'Gata' } : { a: 'Open', b: 'Done' };"],
    ['Romanian returned on its own', "function f(lang: string) { if (lang === 'ro') return { a: 'Șterge', b: 'Gata' }; return { a: 'Delete', b: 'Done' }; }"],
    ['Romanian inside a call', "const word = (kind: 'a' | 'b') => t(kind, { a: 'Adăugate', b: 'Eliminate' }[kind]);"],
    ['one that is made at each call', "const f = () => defineStrings({ en: { a: 'Open' }, ro: { a: 'Deschide' } });"],
  ])('sees %s', (_, code) => { expect(found(code)).toEqual({ loose: 1, oneSided: [], made: 0 }); });

  it('sees a table that has only Romanian words, and knows one that is handed over', () => {
    expect(found("const RO = { a: 'Închide', b: 'Șterge' };").oneSided).toEqual(['RO']);
    expect(found("function f() { const stages = { a: 'finalizată', b: 'oprit' }; return stages; }").oneSided).toEqual(['stages']);
    expect(found("const ro = { a: 'Închide', b: 'Șterge' }; export const S = defineStrings({ en: { a: 'Close', b: 'Delete' }, ro });")).toEqual({ loose: 0, oneSided: [], made: 1 });
  });

  it('leaves a style, a pair of texts and what is no copy alone', () => {
    for (const code of ["const box = (lang: string) => lang === 'ro' ? { width: 3, height: 4 } : { width: 1, height: 2 };",
      "const label = { en: 'Work', ro: 'Lucru' };", "const label = { en: spec.en, ro: spec.ro };"]) expect(found(code), code).toEqual({ loose: 0, oneSided: [], made: 0 });
  });
});

describe('i18n completeness', () => {
  const I18N = (V2 as any).I18N as Record<string, Record<string, unknown>>;
  const locales = Object.keys(I18N);
  const REF = 'en';

  it('has the reference locale plus at least one translation', () => {
    expect(locales).toContain(REF);
    expect(locales.length).toBeGreaterThanOrEqual(2);
  });

  const refKeys = new Set(Object.keys(I18N[REF]));

  for (const loc of locales) {
    it(`"${loc}" key set matches "${REF}" (no missing / extra)`, () => {
      const locKeys = new Set(Object.keys(I18N[loc]));
      const missing = [...refKeys].filter((k) => !locKeys.has(k));
      const extra = [...locKeys].filter((k) => !refKeys.has(k));
      // Surface the offending keys in the failure message.
      expect({ locale: loc, missing, extra }).toEqual({ locale: loc, missing: [], extra: [] });
    });

    it(`"${loc}" has no empty translations`, () => {
      const blanks = Object.entries(I18N[loc])
        .filter(([, v]) => typeof v === 'string' && (v as string).trim() === '')
        .map(([k]) => k);
      expect(blanks).toEqual([]);
    });
  }
});
