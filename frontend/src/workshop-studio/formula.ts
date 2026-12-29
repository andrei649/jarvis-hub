/* The spreadsheet formulas a Nerva workbook and the in-app table accept. This is the interface's
   one copy of the grammar in agents/core/workbook_formulas.py; tests/fixtures/workbook_formula_vectors.json
   is checked on both sides, so change them together. No strings, names, external links, DDE items
   or functions outside FUNCTIONS. */

export type Cell = string | number;
type Reference = { kind: 'ref'; sheet: string | null; range: boolean; first: [number, number]; last: [number, number] };
type Node = Reference
  | { kind: 'number'; value: number }
  | { kind: 'signed'; negative: boolean; value: Node }
  | { kind: 'group'; value: Node }
  | { kind: 'chain'; first: Node; rest: [string, Node][] }
  | { kind: 'call'; name: string; args: Node[] };

const MAX_CHARS = 1024;
const MAX_DEPTH = 32;
const MAX_COLUMN = 16_384;
const MAX_ROW = 1_048_576;
// Fewest and most arguments.
const FUNCTIONS: Record<string, [number, number]> = {
  SUM: [1, 255], AVERAGE: [1, 255], MIN: [1, 255], MAX: [1, 255], MEDIAN: [1, 255],
  COUNT: [1, 255], COUNTA: [1, 255], ROUND: [1, 2], ABS: [1, 1],
  RANK: [2, 3], LARGE: [2, 2], SMALL: [2, 2], QUARTILE: [2, 2], IRR: [1, 1],
};
const LISTS = new Set(['SUM', 'AVERAGE', 'MIN', 'MAX', 'MEDIAN', 'COUNT', 'COUNTA']);
const RANGE_AT: Record<string, number> = { RANK: 1, LARGE: 0, SMALL: 0, QUARTILE: 0, IRR: 0 };
// COUNT and COUNTA count past these instead of showing them. #REF!, #LIMIT! and #CYCLE! are this table's own.
const COUNTED_ERRORS = new Set(['#DIV/0!', '#VALUE!', '#NUM!', '#N/A']);

const SPACE = /^[ \t\r\n]*/;
const CALL = /^([A-Za-z]+)[ \t\r\n]*\(/;
const SHEET = /^(?:'((?:[^'[\]:\\/?*|\x00-\x1f]|'')+)'|([\p{L}_][\p{L}\p{N}_.]*))!/u;
const CELL = String.raw`\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})(?![\p{L}\p{N}_.!([])`;
const REF = new RegExp('^' + CELL, 'u');
const RANGE_END = new RegExp(String.raw`^[ \t\r\n]*:[ \t\r\n]*` + CELL, 'u');
const NUMBER = /^((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)(?![\p{L}\p{N}_.])/u;

/** `[column, row]` from 1. */
function position(match: RegExpMatchArray): [number, number] {
  let column = 0;
  for (const letter of match[1].toUpperCase()) column = column * 26 + letter.charCodeAt(0) - 64;
  const row = Number(match[2]);
  if (column > MAX_COLUMN || row > MAX_ROW) throw new Error('#NAME?');
  return [column, row];
}

/** The parsed `=...` text; throws `#NAME?`, `#FORMULA!`, `#NUM!` or `#LIMIT!` when it is outside the grammar. */
export function parseFormula(text: string): Node {
  if (!text.startsWith('=')) throw new Error('#FORMULA!');
  if (text.length > MAX_CHARS) throw new Error('#LIMIT!');
  let rest = text.slice(1).replace(SPACE, '');
  let depth = 0;
  function take(pattern: RegExp, keepSpace = false) {
    const found = rest.match(pattern);
    if (found) {
      rest = rest.slice(found[0].length);
      if (!keepSpace) rest = rest.replace(SPACE, '');
    }
    return found;
  }
  function oneOf(chars: string): string {
    const char = rest[0];
    if (!char || !chars.includes(char)) return '';
    rest = rest.slice(1).replace(SPACE, '');
    return char;
  }
  function chain(operand: () => Node, operators: string): Node {
    const first = operand();
    const more: [string, Node][] = [];
    for (let op = oneOf(operators); op; op = oneOf(operators)) more.push([op, operand()]);
    return more.length ? { kind: 'chain', first, rest: more } : first;
  }
  function expression(): Node {
    if (++depth > MAX_DEPTH) throw new Error('#LIMIT!');
    const node = chain(() => chain(() => chain(signed, '^'), '*/'), '+-');
    depth--;
    return node;
  }
  function signed(): Node {
    let any = false, negative = false;
    for (let sign = oneOf('+-'); sign; sign = oneOf('+-')) { any = true; if (sign === '-') negative = !negative; }
    const value = primary();
    return any ? { kind: 'signed', negative, value } : value;
  }
  function primary(): Node {
    if (oneOf('(')) {
      const value = expression();
      close();
      return { kind: 'group', value };
    }
    const fn = take(CALL);
    if (fn) return call(fn[1].toUpperCase());
    const node = reference();
    if (node) {
      if (node.range) throw new Error('#FORMULA!');  // a range is only a function's argument
      return node;
    }
    const literal = take(NUMBER);
    if (literal) {
      if (!Number.isFinite(Number(literal[1]))) throw new Error('#NUM!');
      return { kind: 'number', value: Number(literal[1]) };
    }
    throw new Error(/^\p{L}/u.test(rest) ? '#NAME?' : '#FORMULA!');
  }
  function close() { if (!oneOf(')')) throw new Error('#FORMULA!'); }
  function call(name: string): Node {
    const limits = Object.prototype.hasOwnProperty.call(FUNCTIONS, name) ? FUNCTIONS[name] : null;
    if (!limits) throw new Error('#NAME?');
    const args: Node[] = [];
    do {
      const before = rest;
      const needsRange = RANGE_AT[name] === args.length;
      let node: Node | null = LISTS.has(name) || needsRange ? reference() : null;
      if (node && !/^[,)]/.test(rest)) { rest = before; node = null; }  // the start of a longer expression
      if (!node && needsRange) throw new Error('#FORMULA!');
      args.push(node || expression());
    } while (oneOf(','));
    close();
    if (args.length < limits[0] || args.length > limits[1]) throw new Error('#FORMULA!');
    return { kind: 'call', name, args };
  }
  function reference(): Reference | null {
    const before = rest;
    const sheet = take(SHEET, true);
    const first = take(REF, true);
    if (!first) { rest = before; return null; }
    const last = take(RANGE_END, true);
    rest = rest.replace(SPACE, '');
    return { kind: 'ref', sheet: sheet ? sheet[1]?.replace(/''/g, "'") ?? sheet[2] : null, range: Boolean(last),
      first: position(first), last: position(last || first) };
  }
  const node = expression();
  if (rest) throw new Error('#FORMULA!');
  return node;
}

function namesSheet(node: Node): boolean {
  if (node.kind === 'ref') return node.sheet !== null;
  if (node.kind === 'signed' || node.kind === 'group') return namesSheet(node.value);
  if (node.kind === 'chain') return namesSheet(node.first) || node.rest.some(([, item]) => namesSheet(item));
  return node.kind === 'call' && node.args.some(namesSheet);
}

/** True when the hub writes `text` as a formula. It also refuses a sheet the workbook does not have;
    `oneSheet` leaves out every reference to another sheet, for a workbook made of one table. */
export function isSafeFormula(text: string, oneSheet = false): boolean {
  try {
    const node = parseFormula(text);
    return !(oneSheet && namesSheet(node));
  } catch { return false; }
}

function asNumber(cell: Cell): number {
  if (typeof cell === 'number') return cell;
  throw new Error(cell.startsWith('#') ? cell : '#VALUE!');
}

function finite(value: number): number {
  if (!Number.isFinite(value)) throw new Error('#NUM!');
  return value + 0;  // no minus zero
}

function add(left: number, right: number): number {
  const total = left + right;
  // Excel shows 0 when a sum cancels out to rounding noise, so a balance check reads 0.
  return Math.abs(total) < 2 ** -48 * Math.max(Math.abs(left), Math.abs(right)) ? 0 : total;
}

function power(base: number, exponent: number): number {
  if (base === 0 && exponent <= 0) throw new Error(exponent === 0 ? '#NUM!' : '#DIV/0!');
  return base ** exponent;
}

function round(value: number, digits: number): number {
  const places = Math.max(-400, Math.min(400, Math.trunc(digits)));
  // Half away from zero on the 15 digits a spreadsheet keeps, so 1.005 rounds to 1.01.
  const [mantissa, exponent] = Math.abs(value).toExponential(14).split('e');
  if (Number(exponent) + places >= 15) return value;
  const whole = Math.round(Number(`${mantissa}e${Number(exponent) + places}`));
  return Math.sign(value) * Number(`${whole}e${-places}`);
}

function quartile(numbers: number[], quart: number): number {
  const q = Math.trunc(quart);
  if (!numbers.length || !(q >= 0 && q <= 4)) throw new Error('#NUM!');
  const ordered = [...numbers].sort((a, b) => a - b);
  const at = (ordered.length - 1) * q, whole = Math.floor(at / 4), part = at % 4;
  return part ? ordered[whole] + (ordered[whole + 1] - ordered[whole]) * part / 4 : ordered[whole];
}

function irr(flows: number[]): number {
  if (!flows.some(flow => flow > 0) || !flows.some(flow => flow < 0)) throw new Error('#NUM!');
  let rate = 0.1;  // Excel's own first guess
  for (let attempt = 0; attempt < 100; attempt++) {
    let value = 0, slope = 0;
    flows.forEach((flow, year) => {
      value += flow / (1 + rate) ** year;
      slope -= year * flow / (1 + rate) ** (year + 1);
    });
    let next = rate - value / slope;
    if (!Number.isFinite(next)) break;
    if (next <= -1) next = (rate - 1) / 2;
    if (Math.abs(next - rate) < 1e-12) return next;
    rate = next;
  }
  throw new Error('#NUM!');
}

function statistic(name: string, numbers: number[]): number {
  if (name === 'SUM') return numbers.reduce(add, 0);
  if (!numbers.length) {
    if (name === 'MIN' || name === 'MAX') return 0;
    throw new Error(name === 'AVERAGE' ? '#DIV/0!' : '#NUM!');
  }
  if (name === 'AVERAGE') return numbers.reduce(add, 0) / numbers.length;
  if (name === 'MEDIAN') return quartile(numbers, 2);
  return numbers.reduce((a, b) => name === 'MIN' ? Math.min(a, b) : Math.max(a, b));
}

/** The formula's value; throws the error a spreadsheet shows. `valueAt` takes a column and row from 1. */
export function evaluateFormula(text: string, valueAt: (column: number, row: number) => Cell): Cell {
  function cells(ref: Reference, counting = false): Cell[] {
    if (ref.sheet !== null) throw new Error('#REF!');  // this table has no other sheets
    const [c0, c1] = [ref.first[0], ref.last[0]].sort((a, b) => a - b);
    const [r0, r1] = [ref.first[1], ref.last[1]].sort((a, b) => a - b);
    if ((c1 - c0 + 1) * (r1 - r0 + 1) > 16000) throw new Error('#REF!');
    const out: Cell[] = [];
    for (let row = r0; row <= r1; row++) for (let column = c0; column <= c1; column++) {
      const value = valueAt(column, row);
      if (typeof value === 'string' && value.startsWith('#') && !(counting && COUNTED_ERRORS.has(value))) throw new Error(value);
      out.push(value);
    }
    return out;
  }
  const numbersIn = (values: Cell[]) => values.filter((value): value is number => typeof value === 'number');
  function number(node: Node): number {
    if (node.kind === 'number') return node.value;
    if (node.kind === 'ref') return asNumber(cells(node)[0]);
    if (node.kind === 'signed') return node.negative ? -number(node.value) : number(node.value);
    if (node.kind === 'group') return number(node.value);
    if (node.kind === 'call') return finite(call(node.name, node.args));
    let total = number(node.first);
    for (const [op, item] of node.rest) {
      const value = number(item);
      if (op === '/' && value === 0) throw new Error('#DIV/0!');
      total = finite(op === '+' ? add(total, value) : op === '-' ? add(total, -value)
        : op === '*' ? total * value : op === '/' ? total / value : power(total, value));
    }
    return total;
  }
  function call(name: string, args: Node[]): number {
    if (LISTS.has(name)) {
      const numbers: number[] = [];
      let filled = 0;
      const counting = name === 'COUNT' || name === 'COUNTA';
      for (const arg of args) {
        if (arg.kind === 'ref') {
          const found = cells(arg, counting).filter(value => typeof value === 'number' || value.trim() !== '');
          filled += found.length;
          numbers.push(...numbersIn(found));
        } else {
          filled++;
          try { numbers.push(number(arg)); } catch (error) {
            if (!counting || !COUNTED_ERRORS.has((error as Error).message)) throw error;
          }
        }
      }
      return name === 'COUNTA' ? filled : name === 'COUNT' ? numbers.length : statistic(name, numbers);
    }
    const at = RANGE_AT[name];
    if (at === undefined) {
      const value = number(args[0]);
      return name === 'ABS' ? Math.abs(value) : round(value, args[1] ? number(args[1]) : 0);
    }
    const given = args.filter((_, index) => index !== at).map(number);
    const table = numbersIn(cells(args[at] as Reference));
    if (name === 'IRR') return irr(table);
    if (name === 'QUARTILE') return quartile(table, given[0]);
    if (name === 'RANK') {
      if (!table.includes(given[0])) throw new Error('#N/A');
      return 1 + table.filter(value => given[1] ? value < given[0] : value > given[0]).length;
    }
    if (!Number.isInteger(given[0]) || given[0] < 1 || given[0] > table.length) throw new Error('#NUM!');
    return [...table].sort((a, b) => name === 'LARGE' ? b - a : a - b)[given[0] - 1];
  }
  const node = parseFormula(text);
  return node.kind === 'ref' && !node.range ? cells(node)[0] : number(node);  // a link shows what the other cell shows
}
