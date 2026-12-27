/* H284 — what the pages say, in the owner's language. scripts/romanian-pages.mjs has every text a page writes
   itself asked here when it is drawn; catalogue.json holds the Romanian for each. A text that is not in it is
   shown in English, and in English every text is the one in the source. The catalogue is fetched only for an
   owner whose pages are in Romanian: main.tsx does it before the first page, usePageLanguage when they change it.

   `{0}` stands for what is filled in, and `{0:card|cards}` for one of two wordings the page chooses between:
   its Romanian says `{0:cerere|cereri}`, in the same order. */
import { useEffect, useState } from 'react';
import { pageIsRomanian } from '../page-lang';

let WORDS: Record<string, string> = {};
let read = false;
let reading: Promise<void> | undefined;

/** Fetches the catalogue once. A page that cannot have it stays usable, with its own words in English. */
export function loadRomanian(): Promise<void> {
  reading ??= import('./catalogue.json').then((file) => { WORDS = file.default as Record<string, string>; read = true; })
    .catch((problem) => { reading = undefined; console.warn('The Romanian words of the pages could not be loaded', problem); });
  return reading;
}

/** The language to draw the pages in: the chosen one, from the moment its words are here. It is put on the
 *  document before the pages below are drawn, since they ask it there. */
export function usePageLanguage(chosen: string): string {
  const [, drawAgain] = useState(0);
  const [without, setWithout] = useState(false);
  const waiting = chosen === 'ro' && !read && !without;
  useEffect(() => {
    if (!waiting) return undefined;
    let here = true;
    void loadRomanian().then(() => { if (here) { setWithout(!read); drawAgain((n) => n + 1); } });
    return () => { here = false; };
  }, [waiting]);
  const lang = waiting ? 'en' : chosen;
  if (document.documentElement.lang !== lang) document.documentElement.lang = lang;
  return lang;
}
const HOLE = /\{(\d+)(?::([^{}]*))?\}/g;

/** The Romanian of a whole text, or undefined: on an English page, and where there is none. */
export function romanian(text: string): string | undefined {
  if (typeof text !== 'string' || !pageIsRomanian()) return undefined;
  const key = text.trim().replace(/\s+/g, ' ');
  return (Object.prototype.hasOwnProperty.call(WORDS, key) && WORDS[key].trim() && WORDS[key]) || undefined;
}
/** Two texts that are put together keep the space between them. */
const spaced = (text: string, words: string) => text.slice(0, text.length - text.trimStart().length) + words + text.slice(text.trimEnd().length);

export function say(text: string): string {
  const words = romanian(text);
  return words === undefined ? text : spaced(text, words);
}

/** The wording at the place of the one the page chose. */
function chosen(from: string, to: string | undefined, value: unknown): string {
  const at = from.split('|').indexOf(String(value));
  return to === undefined || at < 0 ? String(value) : to.split('|')[at] ?? String(value);
}
const choices = (text: string) => new Map([...text.matchAll(HOLE)].map((m) => [m[1], m[2]]));

/** Twenty and more take "de": 25 de carduri. */
const de = (n: unknown): string => {
  const count = typeof n === 'number' || (typeof n === 'string' && /^\d+$/.test(n)) ? Number(n) : NaN;
  return Number.isInteger(count) && count > 0 && (count % 100 === 0 || count % 100 > 19) ? 'de ' : '';
};

/** `counted(3, 'session')`: "3 sessions", "3 conversații". *shown* is the number as the page writes it. */
export function counted(n: number, one: string, many = `${one}s`, shown = String(n)): string {
  const english = `{0} ${n === 1 ? one : many}`;
  const words = romanian(english);
  return words === undefined ? english.replace('{0}', () => shown) : words.replace('{0} ', () => `${shown} ${de(n)}`);
}

export function fill(text: string, values: unknown[]): string {
  const words = romanian(text);
  if (words === undefined) return text.replace(HOLE, (_, n) => String(values[Number(n)]));
  const from = choices(text);
  return spaced(text, words.replace(HOLE, (_, n, to, at) => {
    if (from.get(n) === undefined) return String(values[Number(n)]);
    const number = /\{(\d+)\} $/.exec(words.slice(0, at));
    return (number ? de(values[Number(number[1])]) : '') + chosen(from.get(n), to, values[Number(n)]);
  }));
}

/** What stands before, between or after the filled-in places of a text written between tags. */
export function part(text: string, n: number): string {
  const words = romanian(text);
  return (words === undefined ? text : spaced(text, words)).split(/\{\d+(?::[^{}]*)?\}/)[n] ?? '';
}
export function end(text: string, n: number, value: unknown, number?: unknown): unknown {
  const words = romanian(text);
  if (words === undefined) return value;
  return (words.includes(`} {${n}:`) ? de(number) : '') + chosen(choices(text).get(String(n)) ?? '', choices(words).get(String(n)), value);
}

/** Whether a message opens with one of these English words, or with what the catalogue makes of them: the panels
 *  colour a refusal by its first word. */
const OPENINGS: Record<string, string> = { refused: 'refuzat', failed: 'eșuat', not: 'nu', 'not ': 'nu ', 'describe failed': 'descrierea a eșuat',
  'steps must': 'pașii trebuie' };
export const opensWith = (text: string, ...english: string[]): boolean =>
  english.some((word) => text.startsWith(word) || (word in OPENINGS && text.startsWith(OPENINGS[word])));

/** A list made when the program starts, before the language is known: the texts at *at* are asked when read. */
export function row<T extends unknown[]>(list: T, at: number[]): T {
  for (const i of at) {
    const text = list[i] as string;
    Object.defineProperty(list, i, { enumerable: true, configurable: true, get: () => say(text) });
  }
  return list;
}
