/* The strings convention for Phase B (PHASE_B_PLAN.md §9.2.2), and the one place where a catalogue is made (H136).

   What a module says in more than one language is one catalogue: a table of texts for each language.
   `defineStrings` makes a flat one, `defineCatalog` one with tables or functions inside, or with more languages.
   A text that a language lacks, or has blank, is the English one, wherever the table is read. The gate
   (test/i18n-completeness.test.ts) checks every catalogue that is made here, as it is written, and fails on a
   table in several languages that is made elsewhere.

   Every user-visible string of a Phase B module comes from one {en, ro} pair of tables that
   the module defines and exports, and that module's test asserts the pair is complete:

     // docket/strings.ts (or at the top of the module)
     export const DOCKET_STRINGS = defineStrings({
       en: { empty: 'Nothing is waiting for you.', entries: { one: '{n} entry', few: '{n} entries', other: '{n} entries' } },
       ro: { empty: 'Nimic nu te așteaptă.', entries: { one: '{n} intrare', few: '{n} intrări', other: '{n} de intrări' } },
     });
     // in the component
     const s = pick(DOCKET_STRINGS, lang);
     s.empty;                              // 'Nothing is waiting for you.'
     plural(lang, s.entries, 21);          // '21 entries' · '21 de intrări'
     fmt(s.checked, { time: '10:50' });    // a '{time}' placeholder filled in
     // in the module's test
     expect(stringProblems(DOCKET_STRINGS)).toEqual([]);

   Rules the completeness check enforces:
     - both languages define exactly the same keys, and each key has the same kind
       (a plain string, or a plural with `one`, `few` and `other` forms);
     - no blank value;
     - the same {placeholders} in both languages (for a plural, across its forms);
     - Romanian uses the comma-below letters ș ț Ș Ț, never the cedilla look-alikes ş ţ Ş Ţ.

   Plural forms follow Intl.PluralRules: English uses `one` and `other` (write `few` equal to
   `other`); Romanian `one` (1), `few` (0, 2–19, and 101–119 …) and `other` (20 and up, which
   takes "de": "20 de intrări"). Never build a sentence by concatenating translated pieces;
   write the whole sentence with placeholders. */

export type Lang = 'en' | 'ro';
export const LANGS: readonly Lang[] = ['en', 'ro'];

/** A count-dependent string: pick it with plural(). `{n}` is the count. */
export interface Plural { readonly one: string; readonly few: string; readonly other: string }
export type Entry = string | Plural;
/** One language's table: a flat map of keys to strings or plurals. */
export type Table = { readonly [key: string]: Entry };
/** The Romanian table mirrors the English one: the same keys, the same kinds. */
export type Translation<T extends Table> = { readonly [K in keyof T]: T[K] extends string ? string : Plural };
/** A module's strings: the English table and its Romanian mirror. */
export interface Strings<T extends Table> { readonly en: Translation<T>; readonly ro: Translation<T> }

/** The tables of one catalogue, by language, as they are written. */
export type Tables = { readonly en: object } & { readonly [lang: string]: object };
const WRITTEN = new WeakMap<object, Tables>();
const MADE: Tables[] = [];

/** *other*, with the English text wherever it has none; *other* itself when it has them all. */
function filled(en: unknown, other: unknown): unknown {
  if (typeof en === 'string') return typeof other === 'string' && other.trim() ? other : en;
  if (!en || typeof en !== 'object') return typeof other === typeof en ? other : en;
  if (!other || typeof other !== 'object' || Array.isArray(en) !== Array.isArray(other)) return en;
  const has = other as Record<string, unknown>;
  const whole = Object.entries(en).map(([key, text]) => [key, filled(text, Object.prototype.hasOwnProperty.call(has, key) ? has[key] : undefined)] as const);
  if (whole.every(([key, text]) => has[key] === text)) return other;
  return Array.isArray(en) ? whole.map(([, text]) => text) : { ...has, ...Object.fromEntries(whole) };
}

/** Declare what a module says, in English and in the other languages it has. */
export function defineCatalog<T extends object, L extends string>(
  tables: { readonly en: T } & { readonly [lang in L]: NoInfer<T> }): { readonly [lang in L | 'en']: T } {
  const written = tables as unknown as Tables;
  const made = Object.fromEntries(Object.entries(written).map(([lang, table]) => [lang, lang === 'en' ? table : filled(written.en, table)]));
  WRITTEN.set(made, written);
  MADE.push(written);
  return made as { readonly [lang in L | 'en']: T };
}

/** Every catalogue made since the program started, as written: with the gaps that English fills. */
export const catalogs = (): readonly Tables[] => MADE;

/** Declare a module's strings. Typing makes Romanian mirror English; the test makes it complete. */
export function defineStrings<T extends Table>(strings: { en: T; ro: Translation<T> }): Strings<T> {
  return defineCatalog<Translation<T>, 'en' | 'ro'>(strings as unknown as Strings<T>);
}

/** The language a value names: 'ro' only for exactly 'ro', everything else English. */
export function langOf(value: unknown): Lang {
  return value === 'ro' ? 'ro' : 'en';
}

/** The table for a language (anything that is not 'ro' reads English). */
export function pick<T>(strings: { readonly en: T; readonly ro: T }, lang: unknown): T {
  return strings[langOf(lang)];
}

/** Fill `{name}` placeholders. A placeholder with no value is left as written, so a missing
 *  value shows up in review instead of becoming an empty gap. */
export function fmt(template: string, values: { readonly [name: string]: string | number } = {}): string {
  return template.replace(/\{(\w+)\}/g, (whole, name: string) =>
    Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : whole);
}

const RULES: Partial<Record<Lang, Intl.PluralRules>> = {};

/** The plural form a count takes in a language (Intl.PluralRules, with a fallback). */
export function pluralForm(lang: Lang, n: number): keyof Plural {
  try {
    const rules = RULES[lang] ?? (RULES[lang] = new Intl.PluralRules(lang));
    const category = rules.select(n);
    return category === 'one' ? 'one' : category === 'few' ? 'few' : 'other';
  } catch {
    if (n === 1) return 'one';
    if (lang === 'ro' && Number.isInteger(n) && (n === 0 || (n % 100 >= 1 && n % 100 <= 19))) return 'few';
    return 'other';
  }
}

/** A count-dependent string, with `{n}` and any other placeholders filled. */
export function plural(lang: unknown, forms: Plural, n: number, values: { readonly [name: string]: string | number } = {}): string {
  return fmt(forms[pluralForm(langOf(lang), n)], { n, ...values });
}

function placeholders(text: string): string[] {
  return [...new Set(Array.from(text.matchAll(/\{(\w+)\}/g), (m) => m[1]))].sort();
}

function isPlural(value: unknown): value is Plural {
  return !!value && typeof value === 'object'
    && typeof (value as Plural).one === 'string'
    && typeof (value as Plural).few === 'string'
    && typeof (value as Plural).other === 'string';
}

const CEDILLA = /[ŞşŢţ]/;   // Ş ş Ţ ţ — the wrong Romanian letters

type Problem = (text: string) => void;

/** What a function says when it is given marks for its values; null when it wants more than a word. */
function said(say: (...values: unknown[]) => unknown, marks: string[]): string | null {
  try {
    const text = say(...marks);
    return typeof text === 'string' ? text : null;
  } catch { return null; }
}

function compare(lang: string, path: string, en: unknown, other: unknown, problem: Problem): void {
  const kind = (value: unknown) => typeof value === 'string' ? 'string' : isPlural(value) ? 'plural' : Array.isArray(value) ? 'list' : typeof value === 'object' && value ? 'table' : typeof value;
  if (kind(en) !== kind(other)) { problem(`"${path}" is a ${kind(en)} in en but not in ${lang}`); return; }
  const same = (a: string[], b: string[]) => {
    const [pa, pb] = [a.join(','), b.join(',')];
    if (pa !== pb) problem(`"${path}" has placeholders {${pa}} in en but {${pb}} in ${lang}`);
  };
  if (typeof en === 'string') same(placeholders(en), placeholders(other as string));
  else if (isPlural(en)) {
    const all = (value: Plural) => [...new Set([value.one, value.few, value.other].flatMap(placeholders))].sort();
    same(all(en), all(other as Plural));
  } else if (typeof en === 'function') {
    const marks = Array.from({ length: Math.max(en.length, (other as typeof en).length) }, (_, i) => `⟦${i}⟧`);
    const [a, b] = [said(en as never, marks), said(other as never, marks)];
    if (b !== null && !b.trim()) problem(`${lang}.${path} is blank`);
    if (a !== null && b !== null) same(marks.filter((m) => a.includes(m)), marks.filter((m) => b.includes(m)));
  } else if (en && typeof en === 'object') {
    const at = (key: string) => (path ? `${path}.${key}` : key);
    for (const key of Object.keys(other as object)) if (!(key in en)) problem(`${lang} has "${at(key)}", which en does not`);
    for (const [key, text] of Object.entries(en)) {
      if (!(key in (other as object))) problem(`${lang} is missing "${at(key)}"`);
      else compare(lang, at(key), text, (other as Record<string, unknown>)[key], problem);
    }
  }
}

/** The texts of a table, with where they stand. */
export function textsOf(table: unknown, path = ''): [path: string, text: string][] {
  if (typeof table === 'string') return [[path, table]];
  if (!table || typeof table !== 'object') return [];
  return Object.entries(table).flatMap(([key, value]) => textsOf(value, path ? `${path}.${key}` : key));
}

/** Everything wrong with a catalogue as it is written, one sentence per problem; [] when it is complete. */
export function catalogProblems(catalog: Tables | object): string[] {
  const tables = WRITTEN.get(catalog) ?? catalog as Tables;
  const problems: string[] = [];
  for (const [lang, table] of Object.entries(tables)) {
    if (lang !== 'en') compare(lang, '', tables.en, table, (text) => problems.push(text));
    const blank = new Set<string>();
    for (const [at, text] of textsOf(table)) {
      const path = at.replace(/\.(?:one|few|other)$/, '');
      if (!text.trim() && !blank.has(path)) { blank.add(path); problems.push(`${lang}.${path} is blank`); }
      if (lang === 'ro' && CEDILLA.test(text)) problems.push(`ro.${path} uses a cedilla ş or ţ; Romanian takes ș and ț`);
    }
  }
  return problems;
}

/** The same for a flat table, whose entries are strings and plurals.
 *  Use it in the module's test: `expect(stringProblems(MY_STRINGS)).toEqual([])`. */
export function stringProblems(strings: { en: Table; ro: Table } | Strings<Table>): string[] {
  const written = WRITTEN.get(strings) ?? strings as Tables;
  const odd = Object.entries(written).flatMap(([lang, table]) => Object.entries(table)
    .filter(([, value]) => typeof value !== 'string' && !isPlural(value))
    .map(([key]) => `${lang}.${key} is neither a string nor a plural with one, few and other`));
  return [...odd, ...catalogProblems(strings)];
}
