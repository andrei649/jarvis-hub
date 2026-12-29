/* H136 — finds the catalogues of the source tree: what a page can say, written once for each language. The gate
   (i18n-completeness.test.ts) uses it to be sure that none is made outside `defineCatalog`, where nobody checks it. */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { parseSync } from 'vite';

export const SRC = join(__dirname, '..');
/** What makes a catalogue; each of them ends in `defineCatalog` (frame/strings.ts). */
const MAKERS = new Set(['defineCatalog', 'defineStrings', 'defineMessages']);
const LOCALE = /^(?:en|ro|ja|zh|zh-hant|de|fr|es|it|pt|nl|pl|hu|ru|uk|tr|ar|he|ko)$/;
const LANGUAGE = /\b(?:ro|isRo|lang|language|locale)\b|romanian/i;
const ROMANIAN = /[ăâîșțşţĂÂÎȘȚŞŢ]/;

/** Source files of the two apps: no test, no generated file, no type file. */
export const sources = (dir = SRC): string[] => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  if (statSync(path).isDirectory()) return /^(?:test|__tests__|fixtures)$/.test(name) ? [] : sources(path);
  return /\.tsx?$/.test(name) && !/\.(?:test|gen|d)\.tsx?$|(?:^|\/)test-support\.tsx?$|testkit\.tsx?$/.test(name) ? [path] : [];
});
export const named = (path: string) => relative(SRC, path).replace(/\\/g, '/');
export const textOf = (path: string) => readFileSync(path, 'utf8');

type Node = { type: string; start: number; end: number; [key: string]: any };
const bare = (node: Node | null): Node | null => {
  let at = node;
  while (at && /^(?:Parenthesized|TSAs|TSSatisfies|TSNonNull)Expression$/.test(at.type)) at = at.expression;
  return at;
};
const keyOf = (p: Node): string => (p.type === 'Property' && !p.computed ? String(p.key.name ?? p.key.value) : '');
const literal = (node: Node | null): string | null => {
  const at = bare(node);
  if (at?.type === 'Literal' && typeof at.value === 'string') return at.value;
  return at?.type === 'TemplateLiteral' ? at.quasis.map((q: Node, i: number) => (i ? '{}' : '') + q.value.cooked).join('') : null;
};
/** The table that a side of a choice reads: `{…}`, `[…]`, `{…}[state]` or `{…}[state] || state`. */
const read = (node: Node | null): Node | null => {
  const at = bare(node);
  if (at?.type === 'LogicalExpression') return read(at.left);
  return at?.type === 'MemberExpression' ? bare(at.object) : at;
};
const isTable = (node: Node | null) => /^(?:Object|Array)Expression$/.test(bare(node)?.type ?? '');

export interface Found {
  /** Calls of a maker outside a function: each has to be among the catalogues the gate checks. */
  made: number;
  /** Tables in several languages that no maker knows, as `line`. */
  loose: number[];
  /** `{ en: 'Work', ro: 'Lucru' }`: one text in both languages. */
  pairs: { line: number; texts: Record<string, string> }[];
  /** Tables with Romanian words that no maker knows, by name, with the rows of texts in them. */
  oneSided: { name: string; rows: string[][] }[];
}

/** Reads one file. */
export function catalogsIn(code: string, file = 'page.tsx'): Found {
  const parsed = parseSync(file, code);
  const handed = new Set<string>();   // names of tables that are handed to a maker
  if (parsed.errors?.length) throw new Error(`${file}: ${parsed.errors[0].message}`);
  const found: Found = { made: 0, loose: [], pairs: [], oneSided: [] };
  const line = (node: Node) => code.slice(0, node.start).split('\n').length;
  const romanianIn = (node: Node): number => {
    let n = 0;
    each(node, (x) => { if (ROMANIAN.test(literal(x) ?? '')) n += 1; });
    return n;
  };

  let inMaker = false;   // defineStrings calls defineCatalog
  let inNamed = false;   // within a table that is listed by its name
  /** `{ done: 'gata', failed: 'eșuat' }`: in a function, what is put together from values is no catalogue. */
  const onlyTexts = (node: Node | null) => bare(node)?.type === 'ObjectExpression' && bare(node)!.properties.every((p: Node) => literal(p.value ?? null) !== null);
  /** Texts, not a style or a set of options. */
  const isWords = (node: Node) => {
    let texts = 0, words = 0;
    each(node, (x) => { const text = literal(x); if (text !== null) { texts += 1; if (/\p{L}{3}/u.test(text)) words += 1; } });
    return texts > 1 && words * 2 >= texts;
  };
  function see(node: any, inFunction: boolean, name: string): void {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) { node.forEach((one) => see(one, inFunction, name)); return; }
    if (!node.type || /^(?:Import|TSType|TSInterface)/.test(node.type)) return;
    if (node.type === 'VariableDeclarator') name = node.id?.name ?? name;
    if (node.type === 'FunctionDeclaration' && MAKERS.has(node.id?.name)) {
      inMaker = true; see(node.body, true, name); inMaker = false;
      return;
    }
    if (node.type === 'CallExpression' && MAKERS.has(bare(node.callee)?.name)) {
      if (!inFunction) found.made += 1;
      else if (!inMaker) found.loose.push(line(node));   // made anew at each call, and not when the program starts
      each(node.arguments, (x) => { if (x.type === 'Identifier') handed.add(x.name); });
      return;
    }
    if (node.type === 'ObjectExpression') {
      const locales = (node.properties as Node[]).filter((p) => LOCALE.test(keyOf(p)));
      const languages = locales.map(keyOf);
      if (languages.includes('en') || languages.includes('ro')) {
        const texts = locales.map((p) => [keyOf(p), literal(p.value)] as const);
        if (texts.every(([, text]) => text !== null)) {
          found.pairs.push({ line: line(node), texts: Object.fromEntries(texts) as Record<string, string> });
          return;
        }
        if (locales.some((p) => isTable(p.value)) || (locales.length > 1 && locales.some((p) => /Function/.test(bare(p.value)?.type ?? '')))) {
          found.loose.push(line(node));
          return;
        }
      }
    }
    if (node.type === 'ConditionalExpression' && LANGUAGE.test(code.slice(node.test.start, node.test.end))
      && [node.consequent, node.alternate].map(read).some((side) => (side?.type === 'ObjectExpression' && side.properties.length > 1 && isWords(side))
        || (side?.type === 'ArrayExpression' && side.elements.length > 1 && side.elements.every((x: Node) => literal(x) !== null) && isWords(side)))) {
      found.loose.push(line(node));
      return;
    }
    if (node.type === 'VariableDeclarator' && (!inFunction || onlyTexts(node.init)) && isTable(node.init) && (romanianIn(node.init) > 0 || (/(?:^|_)RO$|^ro$/.test(name) && isWords(node.init)))
      && !(bare(node.init)!.type === 'ObjectExpression' && bare(node.init)!.properties.some((p: Node) => LOCALE.test(keyOf(p))))) {
      const pairsBefore = found.pairs.length;
      inNamed = true; see(node.init, inFunction, name); inNamed = false;
      if (found.pairs.length === pairsBefore) {
        const rows: string[][] = [];
        each(node.init, (x) => {
          const row = x.type === 'ArrayExpression' ? x.elements.map(literal) : [];
          if (row.length > 1 && row.every((text: string | null) => text !== null)) rows.push(row);
        });
        found.oneSided.push({ name, rows });
      }
      return;
    }
    // Romanian words by name in the middle of an expression: `t(kind, { added: 'Adăugate', removed: 'Eliminate' }[kind])`.
    if (!inNamed && node.type === 'ObjectExpression' && node.properties.length > 1 && onlyTexts(node) && romanianIn(node) > 0 && isWords(node)) {
      found.loose.push(line(node));
      return;
    }
    const down = inFunction || /Function|^MethodDefinition/.test(node.type);
    for (const key in node) if (key !== 'type' && key !== 'parent') see(node[key], down, name);
  }
  see(parsed.program, false, '');
  found.oneSided = found.oneSided.filter(({ name }) => !handed.has(name));
  return found;
}

function each(node: any, look: (node: Node) => void): void {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) { node.forEach((one) => each(one, look)); return; }
  if (node.type) look(node);
  for (const key in node) if (key !== 'type' && key !== 'parent') each(node[key], look);
}
