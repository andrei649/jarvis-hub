/* H284 — the pages in Romanian. This build step finds the words a page writes itself (the text between tags,
   labels, tooltips, messages kept in constants or set after an action) and has each one asked of the catalogue
   in src/romanian/ when it is drawn. What comes from the hub or from a person is an expression, never a literal,
   so it is never translated; a literal the code compares, sends or uses as a key is left as it is.

   In English every text is exactly the one in the source. `src/test/romanian-pages.test.tsx` reads the same list
   and names the texts that have no Romanian words yet. */
import { parseSync } from 'vite';

const RUNTIME = '/src/romanian/words.ts';
/** The parts of the app that have both languages of their own, and what is not a page (appearance.ts keeps its
 *  sentences in English: the pages that show them know them by it). */
const OUT = /\/src\/(?:workspace|test|api|romanian|theme)\/|\/panels\/kanban\/i18n\.ts$|\/(?:test-support|testkit|demo|data)\.tsx?$|\.test\.tsx?$|\.gen\.ts$|\.d\.ts$|\/(?:page-lang|appearance)\.ts$/;
/** Files whose sentences are written in both languages side by side: only what stands between tags is looked at. */
const BOTH = /trings\.ts$|\/panels\/job-words\.ts$|\/docket\/(?:kinds|phrases|text)\.ts$|\/nav\/areas\.ts$/;

const VERBATIM = new Set(['code', 'kbd', 'pre', 'style', 'script', 'samp']);
const SPOKEN = new Set(['title', 'aria-label', 'placeholder', 'alt', 'label', 'aria-description', 'aria-roledescription', 'aria-valuetext']);
/** Properties of a component that name something instead of saying it. */
const NAMES = /^(?:id|key|path|className|style|type|kind|tone|c|value|name|href|src|method|role|lang|area|view|to|icon|variant|size|mode|status|live|as|d|k|viewBox|htmlFor|autoComplete|inputMode|data-.*|phrase|group|of|event|field|route|panel|slug|scope|testId|surface|tag|target|color|fill|stroke|transform|cls|textAlign|verticalAlign|aria-(?!label|description|roledescription|valuetext).*)$/;
/** Properties of an object that say something, even in one word. */
const SAID = /^(?:label|title|sub|subtitle|text|hint|desc|description|about|heading|empty|note|detail|summary|help|caption|message|placeholder|why|say|said|words|ti)$/;
/** Calls whose arguments are read by code, not by a person. */
const MACHINE = /^(?:apiGet|apiPost|apiPut|apiPatch|apiDelete|apiForm|apiUpload|api|act|actA|fetch|RegExp|URL|URLSearchParams|useApi|require|useRef|Symbol|CustomEvent|Event|matchMedia|createElement|getElementById|querySelector|querySelectorAll|closest|matches|getItem|setItem|removeItem|addEventListener|removeEventListener|dispatchEvent|getAttribute|setAttribute|hasAttribute|removeAttribute|setProperty|getPropertyValue|includes|startsWith|endsWith|indexOf|lastIndexOf|split|match|test|has|get|delete|append|debug|warn|log|info|getContext|execCommand|DateTimeFormat|NumberFormat|localeCompare|import|glob|Set|Map|postMessage|hasOwn|invoke|pick)$/;
const LANGUAGE = /\b(?:ro|isRo|RO|romanian|lang|LANG|language|locale|useRomanian|inTwo)\b/;
const ROMANIAN = /[ăâîșțşţĂÂÎȘȚ]/;

/** A word of two letters or more, beside what is filled in; an address, an id or a file name is not one. */
const letters = (s) => /\p{L}{2,}/u.test(s.replace(/\{\d+\}/g, ''));
const NAME = /^[\w@.-]*[:/.#=_](?:[\w@.:/#=_-]|\{\d+\})*$|^\{\d+\}[-_:.\/][\w-]+$|^[\w-]+-\{\d+\}(?:-[\w{}-]+)?$/;
const STYLE = /[?&]\w+=|var\(--|\b\d+(?:px|fr|em|rem|vh|vw|ms|s)\b(?! )|^(?:M|m)[\d. ]|rgba?\(|cubic-bezier|^[\w-]+\/[\w-]+$|^#|\bauto(?:-fill|-fit)\b|minmax\(|^\w+-\w+(?: \w+-\w+)*$|^(?:GET|POST|PUT|DELETE|PATCH) \/|^\/|^https?:|^(?:inherit|none|solid|flex|grid|auto|center|baseline|nowrap)\b/;
/** Two words or more, as in a sentence, or a word that goes on: `saving…`. */
const phrase = (s) => (/^\p{L}{3,}…$/u.test(s.trim()) || /\p{L}{2,}[^\p{L}]*\s[^\p{L}]*\p{L}{2,}|\{\d+(?::[^}]*)?\}.*\p{L}{3,}|\p{L}{3,}.*\{\d+(?::[^}]*)?\}/u.test(s)) && !STYLE.test(s.trim()) && !NAME.test(s.trim());

/** What JSX makes of the text between two tags. */
function between(text) {
  const lines = text.split(/\r\n|\n|\r/);
  const last = lines.reduce((at, line, i) => (/[^ \t]/.test(line) ? i : at), 0);
  let out = '';
  lines.forEach((line, i) => {
    let part = line.replace(/\t/g, ' ');
    if (i) part = part.replace(/^ +/, '');
    if (i !== lines.length - 1) part = part.replace(/ +$/, '');
    if (part) out += part + (i !== last ? ' ' : '');
  });
  return out;
}
/** The characters behind `&amp;` and its like. */
const NAMED = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0', ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’', mdash: '—', ndash: '–', rarr: '→', hellip: '…', times: '×', middot: '·' };
const entity = (text) => text.replace(/&(?:#x([\da-f]+)|#(\d+)|(\w+));/gi, (all, hex, dec, name) => {
  if (hex || dec) return String.fromCodePoint(parseInt(hex || dec, hex ? 16 : 10));
  if (!(name in NAMED)) throw new Error(`${all} is not known to romanian-pages.mjs`);
  return NAMED[name];
});
const isText = (node) => node?.type === 'Literal' && typeof node.value === 'string';
const plain = (node) => { while (/^(?:Parenthesized|TSAs|TSSatisfies|TSNonNull)Expression$/.test(node?.type)) node = node.expression; return node; };
/** `n === 1 ? '' : 's'` — both wordings are part of the sentence. */
function choice(node) {
  const e = plain(node);
  if (e?.type !== 'ConditionalExpression') return null;
  const two = [plain(e.consequent), plain(e.alternate)];
  return two.every((t) => isText(t) && !/[|{}]/.test(t.value)) && two[0].value !== two[1].value ? two.map((t) => t.value) : null;
}
/** The number behind `n === 1 ? …`, which Romanian writes with "de" from twenty on. */
const numberOf = (node) => { const t = plain(plain(node).test); return t?.type === 'BinaryExpression' && t.operator === '===' && t.right.value === 1 ? t.left : null; };
const hole = (n, node) => { const two = choice(node); return two ? `{${n}:${two.join('|')}}` : `{${n}}`; };
const templateKey = (node) => node.quasis.map((q, i) => q.value.cooked + (i < node.expressions.length ? hole(i, node.expressions[i]) : '')).join('');

/** Every text of a page: `{ start, end, key, write(source) }`, outermost first. */
export function visibleTexts(code, file = 'page.tsx') {
  const id = file.replace(/\\/g, '/');
  const parsed = parseSync(id, code);
  if (parsed.errors?.length) throw new Error(`${id} cannot be read: ${parsed.errors[0].message}`);
  const sites = [];
  const taken = new Set();
  const compared = new Set();
  const src = (node) => code.slice(node.start, node.end);
  const put = (node, key, write, at = {}) => {
    if (taken.has(node.start)) return;
    taken.add(node.start);
    sites.push({ start: node.start, end: node.end, key, write, line: code.slice(0, node.start).split('\n').length, ...at });
  };
  const inLanguage = (node) => LANGUAGE.test(src(node));

  /** A literal, a template or a choice between them, where a person reads the result. */
  function say(node, how, wanted) {
    const e = plain(node);
    if (!e) return;
    if (isText(e)) {
      if (letters(e.value) && wanted(e.value) && !ROMANIAN.test(e.value)) put(e, e.value.trim().replace(/\s+/g, ' '), () => how.text(e.value), { where: how.where });
    } else if (e.type === 'TemplateLiteral') {
      const key = templateKey(e);
      if (letters(e.quasis.map((q) => q.value.cooked).join('\u0001')) && wanted(key) && !ROMANIAN.test(key) && !e.expressions.some((x) => /^inTwo|^t\(/.test(src(x)))) {
        put(e, key.trim().replace(/\s+/g, ' '), (inner) => how.fill(key, e.expressions.map((x) => inner(x))), { where: how.where });
        for (const x of e.expressions) if (choice(x)) skip(x); else say(x, DRAWN, wanted);
      }
    } else if (e.type === 'ConditionalExpression') {
      if (inLanguage(e.test)) { skip(e.consequent); skip(e.alternate); return; }
      say(e.consequent, how, wanted); say(e.alternate, how, wanted);
    } else if (e.type === 'LogicalExpression') {
      say(e.right, how, wanted);
      if (e.operator !== '&&') say(e.left, how, wanted);
    } else if (e.type === 'BinaryExpression' && e.operator === '+') {
      say(e.left, how, wanted); say(e.right, how, wanted);
    }
  }
  const skip = (node) => walkAll(node, (x) => { if (isText(x) || x.type === 'TemplateLiteral') taken.add(x.start); });
  const quoted = JSON.stringify;
  const DRAWN = { where: 'drawn', text: (s) => `__ro.say(${quoted(s)})`, fill: (k, values) => `__ro.fill(${quoted(k)}, [${values.join(', ')}])` };
  const SPOKEN_AS = { ...DRAWN, text: (s) => `{${DRAWN.text(s)}}`, where: 'attribute' };
  const any = () => true;

  function children(node) {
    const list = node.children;
    const texts = list.map((c) => (c.type === 'JSXText' ? entity(between(c.raw)) : null));
    const has = texts.map((t) => t !== null && letters(t));
    // An ending beside the first or last word belongs to it: `{n} card{n === 1 ? '' : 's'}`.
    const ending = (c) => c?.type === 'JSXExpressionContainer' && !!choice(c.expression)?.includes('');
    let first = has.indexOf(true), lastAt = has.lastIndexOf(true);
    if (first >= 0 && ending(list[lastAt + 1]) && /\S$/.test(texts[lastAt])) lastAt += 1;
    if (first >= 0) {
      const parts = [];
      let key = '', n = 0, open = '';
      for (let i = first; i <= lastAt; i++) {
        const c = list[i];
        if (texts[i] !== null) { key += texts[i]; open += texts[i]; parts.push({ i, text: n }); }
        else if (c.type === 'JSXExpressionContainer' && c.expression.type === 'JSXEmptyExpression') continue;
        else if (c.type === 'JSXExpressionContainer' && isText(plain(c.expression)) && !letters(c.expression.value)) { key += c.expression.value; parts.push({ i, text: n, blank: true }); }
        else {
          key += c.type === 'JSXExpressionContainer' ? hole(n, c.expression) : `{${n}}`;
          if (c.type === 'JSXExpressionContainer' && choice(c.expression)) { parts.push({ i, hole: n }); skip(c.expression); }
          n += 1;
        }
      }
      // Two texts with nothing between them but a blank `{' '}` are one part, written once.
      const written = new Set();
      for (const p of parts) {
        const c = list[p.i];
        if (p.hole !== undefined) {
          const many = numberOf(c.expression);
          put(c, null, (inner) => `{__ro.end(${quoted(key)}, ${p.hole}, ${inner(c.expression)}${many ? `, ${inner(many)}` : ''})}`);
          continue;
        }
        const again = written.has(p.text);
        written.add(p.text);
        put(c, again ? null : key.trim().replace(/\s+/g, ' '), () => (again ? '{""}' : `{__ro.part(${quoted(key)}, ${p.text})}`), { where: 'between' });
      }
    }
    for (const c of list) if (c.type === 'JSXExpressionContainer') say(c.expression, DRAWN, any);
  }

  function walk(node, parent, inFunction) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) { for (const one of node) walk(one, parent, inFunction); return; }
    if (!node.type) return;
    if (/^(?:Import|ExportAll|TS(?!As|Satisfies|NonNull))/.test(node.type)) return;
    const down = /Function/.test(node.type) || inFunction;
    if (node.type === 'JSXElement') {
      const name = node.openingElement.name.name;
      if (VERBATIM.has(name)) { skip({ type: 'x', children: node.children }); }
      else {
        const options = node.openingElement.attributes;
        // Without a value of its own an <option> sends its text.
        if (name === 'option' && !options.some((a) => a.name?.name === 'value') && node.children.length === 1 && node.children[0].type === 'JSXText') {
          const raw = entity(between(node.children[0].raw)).trim();
          put({ start: node.openingElement.name.end, end: node.openingElement.name.end }, null, () => ` value=${quoted(raw)}`);
        } else if (name === 'option' && !options.some((a) => a.name?.name === 'value')) skip({ type: 'x', children: node.children });
        children(node);
      }
      const native = /^[a-z]/.test(name || 'X');
      for (const a of node.openingElement.attributes) {
        const n = a.name?.name;
        if (typeof n !== 'string' || !a.value) continue;
        if (native ? SPOKEN.has(n) : !NAMES.test(n) && !/^on[A-Z]/.test(n)) {
          const wanted = native || SAID.test(n) || /label|title|text|sub/i.test(n) ? any : phrase;
          if (isText(a.value)) say(a.value, SPOKEN_AS, wanted);
          else if (a.value.type === 'JSXExpressionContainer') say(a.value.expression, DRAWN, wanted);
        } else if (isText(a.value)) taken.add(a.value.start);
        else if (/^(?:className|style|key|id|value|href|src|d|viewBox|transform)$/.test(n)) skip(a.value);
      }
    } else if (node.type === 'JSXFragment') children(node);
    else if (node.type === 'BinaryExpression' && /^[!=]==?$/.test(node.operator)) {
      for (const side of [node.left, node.right]) {
        const e = plain(side);
        if (isText(e)) compared.add(e.value); else if (e.type === 'TemplateLiteral') compared.add(templateKey(e)); else continue;
        skip(side);
      }
    } else if (node.type === 'SwitchCase' && node.test) skip(node.test);
    else if (node.type === 'MemberExpression' && node.computed) skip(node.property);
    else if (node.type === 'CallExpression' || node.type === 'NewExpression') {
      const callee = plain(node.callee), name = callee.type === 'MemberExpression' ? callee.property.name : callee.name;
      const direct = node.arguments.filter((a) => a.type !== 'SpreadElement');
      if (name === 'counted') {
        const [one, many] = node.arguments.slice(1, 3);
        for (const word of [one, many]) if (isText(word)) put(word, `{0} ${word.value}`, () => src(word), { where: 'counted' });
        if (isText(one) && !many) put({ start: node.end, end: node.end }, `{0} ${one.value}s`, () => '', { where: 'counted' });
      } else if (/^(?:heading|button)$/.test(name || '')) { const text = direct[name === 'button' ? 3 : 0]; if (isText(text)) say(text, DRAWN, any); }
      else if (MACHINE.test(name || '')) for (const a of direct) { if (isText(plain(a))) compared.add(plain(a).value); if (!/Function/.test(a.type)) skip(a); }
      else if (direct.some((a) => isText(plain(a)) && ROMANIAN.test(plain(a).value)) || (/^(?:t|tr|say|label|word|two)$/.test(name || '') && direct.length > 1)) direct.forEach(skip);
    } else if (node.type === 'Property' || node.type === 'PropertyDefinition') {
      if (!node.computed && node.key) {
        taken.add(node.key.start);
        if (isText(node.key) && phrase(node.key.value)) compared.add(node.key.value);     // a table asked by a sentence
      }
    } else if (node.type === 'ConditionalExpression' && inLanguage(node.test)) { skip(node.consequent); skip(node.alternate); }
    else if (node.type === 'ObjectExpression') {
      const names = node.properties.map((p) => p.key?.name ?? p.key?.value);
      if (names.includes('ro') || names.includes('en')) node.properties.forEach((p) => skip(p));
    } else if (node.type === 'ArrayExpression' && node.elements.some((x) => isText(plain(x)) && ROMANIAN.test(plain(x).value))) skip(node);
    else if (node.type === 'VariableDeclarator' && /^(?:RO|EN)$|_(?:RO|EN)$|^(?:RO|EN)_/.test(node.id?.name || '')) skip(node.init);

    if (node.type === 'VariableDeclarator' && node.init && !inFunction) table(plain(node.init));
    if (!BOTH.test(id)) kept(node, parent, inFunction);
    for (const k in node) if (k !== 'type' && k !== 'parent' && node[k] && typeof node[k] === 'object') walk(node[k], node, down);
  }

  /** `const LABEL = { running: 'running…', done: 'done', stopped: 'stopped by the loop guard' }`, outside a function:
   *  beside a sentence, one word is said too. */
  const tables = new Set();
  function table(node) {
    const said = node.type === 'ObjectExpression' ? node.properties.map((p) => plain(p.value)) : [];
    if (said.every((v) => isText(v) && !STYLE.test(v.value)) && said.some((v) => phrase(v.value))) tables.add(node);
  }

  /** A sentence that is kept somewhere before it is drawn. */
  function kept(node, parent, inFunction) {
    if (node.type === 'Property' && !node.computed && node.value) {
      const name = String(node.key.name ?? node.key.value);
      const wanted = SAID.test(name) || (!NAMES.test(name) && tables.has(parent)) ? (s) => !STYLE.test(s.trim()) && !NAME.test(s.trim()) : NAMES.test(name) ? () => false : phrase;
      const e = plain(node.value);
      const fixed = isText(e) || (e?.type === 'TemplateLiteral');
      if (inFunction) say(node.value, { ...DRAWN, where: `kept:${name}` }, wanted);
      else if (fixed) {
        const before = sites.length;
        // A word of a table is reached through its key, so the state of the same name elsewhere is not it.
        say(node.value, { ...DRAWN, where: tables.has(parent) && !phrase(joined(e) ?? ' ') ? 'table' : `kept:${name}` }, wanted);
        // Outside a function the value is made when the program starts, before the language is known.
        if (sites.length > before) {
          const site = sites[before], inner = site.write;
          sites[before] = { ...site, start: node.start, end: node.end, write: (all) => `get ${code.slice(node.key.start, node.key.end)}() { return ${inner(all)}; }` };
        }
      } else if (/^(?:Conditional|Logical|Binary)/.test(e?.type)) skip(node.value);
    } else if (node.type === 'ArrayExpression' && !inFunction) {
      const at = [];
      const all = node.elements.map((x) => { const e = plain(x); return e && isText(e) ? e : null; });
      // The second of `['advanced', 'Advanced']`: the name to read, beside the one the code uses.
      const named = (e, i) => all.length === 2 && i === 1 && !!all[0] && /^[\p{Ll}_-]+$/u.test(all[0].value) && /^\p{Lu}\p{Ll}{2,}$/u.test(e.value);
      // A state and its colour: `['trusted', 'var(--green)']`.
      const coloured = (e, i) => all.length === 2 && /^\p{L}{3,}$/u.test(e.value) && /^(?:var\(--[\w-]+\))?$/.test(all[1 - i]?.value ?? 'x');
      all.forEach((e, i) => { if (e && (phrase(e.value) || named(e, i) || coloured(e, i)) && !taken.has(e.start)) at.push([i, e]); });
      if (at.length) {
        for (const [, e] of at) put(e, e.value.trim().replace(/\s+/g, ' '), () => quoted(e.value), { where: 'kept:list' });
        put({ start: node.start, end: node.start }, null, () => '__ro.row(');
        put({ start: node.end, end: node.end }, null, () => `, [${at.map(([i]) => i).join(', ')}])`);
      }
    } else if (isText(node) || node.type === 'TemplateLiteral') {
      if (parent?.type === 'TaggedTemplateExpression') return;
      if (inFunction) say(node, { ...DRAWN, where: `code:${parent?.type}` }, phrase);
    } else if (node.type === 'Identifier' && inFunction && late.has(node.name) && !taken.has(node.start)
      && !(parent?.type === 'MemberExpression' && parent.property === node && !parent.computed) && !/^(?:VariableDeclarator|Property)$/.test(parent?.type)) {
      put(node, null, () => `__ro.say(${node.name})`);
    }
  }
  /** `const NOTE = 'One. ' + 'Two.'` outside a function is made before the language is known: it is asked where it is used. */
  const joined = (node) => {
    const e = plain(node);
    if (isText(e)) return e.value;
    if (e?.type === 'TemplateLiteral' && !e.expressions.length) return e.quasis[0].value.cooked;
    if (e?.type !== 'BinaryExpression' || e.operator !== '+') return null;
    const [a, b] = [joined(e.left), joined(e.right)];
    return a === null || b === null ? null : a + b;
  };
  const late = new Set();
  for (const top of BOTH.test(id) ? [] : parsed.program.body) {
    const made = top.type === 'ExportNamedDeclaration' ? top.declaration : top;
    if (made?.type !== 'VariableDeclaration') continue;
    for (const d of made.declarations) {
      const text = joined(d.init);
      // One in capitals is what the owner types to confirm; the hub compares it.
      if (text === null || !phrase(text) || !/[a-z]/.test(text) || /[[\]{}]|&&/.test(text) && !/[a-z]{3,} [a-z]{3,} [a-z]{2,}/.test(text) || ROMANIAN.test(text)) continue;
      late.add(d.id.name);
      put(d.init, text.trim().replace(/\s+/g, ' '), (inner) => inner(d.init), { where: 'constant' });
      skip(d.init);
    }
  }
  walk(parsed.program, null, false);
  // A word that is kept and compared later is a state of the code ('install x'), not a sentence.
  const said = sites.filter((s) => !/^(?:kept|code)/.test(s.where || '') || !compared.has(s.key));
  return { sites: said.sort((a, b) => a.start - b.start || b.end - a.end), compared };
}
function walkAll(node, see) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) { node.forEach((one) => walkAll(one, see)); return; }
  if (node.type) see(node);
  for (const k in node) if (k !== 'parent' && node[k] && typeof node[k] === 'object') walkAll(node[k], see);
}

/** The page's source with every text asked of the catalogue; null when it has none. Lines keep their numbers. */
export function inRomanianToo(code, file, runtime = RUNTIME) {
  const sites = visibleTexts(code, file).sites.filter((s) => s.write);
  if (!sites.length) return null;
  const range = (from, to, skipAt) => {
    let out = '', at = from;
    for (const s of sites) {
      if (s === skipAt || s.start < at || s.end > to || s.start < from) continue;
      if (skipAt && s.start === skipAt.start && s.end === skipAt.end) continue;
      out += code.slice(at, s.start);
      const made = s.write((node) => range(node.start, node.end, s));
      const lost = '\n'.repeat(Math.max(0, code.slice(s.start, s.end).split('\n').length - made.split('\n').length));
      out += made.endsWith('}') ? `${made.slice(0, -1)}${lost}}` : made + lost;
      at = s.end;
    }
    return out + code.slice(at, to);
  };
  return `import * as __ro from ${JSON.stringify(runtime)}; ${range(0, code.length)}`;
}

export const isPage = (id) => { const file = id.split('?')[0].replace(/\\/g, '/'); return /\/frontend\/src\/.*\.tsx?$/.test(file) && !OUT.test(file); };

export function romanianPages() {
  return {
    name: 'nerva-romanian-pages',
    enforce: 'pre',
    transform(code, id) {
      if (!isPage(id)) return null;
      const made = inRomanianToo(code, id.split('?')[0]);
      return made === null ? null : { code: made, map: null };
    },
  };
}
