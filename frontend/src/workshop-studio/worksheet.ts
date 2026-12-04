type Cell = string | number;

export function columnName(index: number): string {
  let name = '';
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) {
    name = String.fromCharCode(65 + (n - 1) % 26) + name;
  }
  return name;
}

const numeric = /^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:e[+-]?\d+)?$/i;
const numericToken = /^(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?/i;
const refToken = /^\$?([A-Z]+)\$?([1-9]\d*)/i;

function coordinate(match: RegExpMatchArray): [number, number] {
  let col = 0;
  for (const letter of match[1].toUpperCase()) col = col * 26 + letter.charCodeAt(0) - 64;
  return [Number(match[2]) - 2, col - 1];  // Row 1 contains headers.
}

function requireNumber(cell: Cell): number {
  if (typeof cell === 'number') return cell;
  throw new Error(cell.startsWith('#') ? cell : '#VALUE!');
}

// Deliberately limited to arithmetic, cell references and rectangular SUM/AVERAGE ranges.
function calculate(source: string, valueAt: (r: number, c: number) => Cell): number {
  let rest = source.trimStart();
  function take(pattern: RegExp) {
    const found = rest.match(pattern);
    if (found) rest = rest.slice(found[0].length).trimStart();
    return found;
  }
  function primary(): number {
    if (take(/^-/)) return -primary();
    if (take(/^\+/)) return primary();
    if (take(/^\(/)) {
      const result = expression();
      if (!take(/^\)/)) throw new Error('#FORMULA!');
      return result;
    }
    const fn = take(/^(SUM|AVERAGE)\s*\(/i);
    if (fn) {
      const begin = take(refToken);
      const end = begin && take(/^:/) && take(refToken);
      if (!begin || !end || !take(/^\)/)) throw new Error('#FORMULA!');
      const [r0, c0] = coordinate(begin), [r1, c1] = coordinate(end);
      if (r1 < r0 || c1 < c0 || (r1-r0+1)*(c1-c0+1) > 16000) throw new Error('#REF!');
      let sum = 0, count = 0;
      for (let r = r0; r <= r1; r++) {
        for (let c = c0; c <= c1; c++) {
          const value = valueAt(r, c);
          if (typeof value === 'string' && !value.startsWith('#')) continue;
          sum += requireNumber(value);
          count++;
        }
      }
      if (fn[1].toUpperCase() === 'SUM') return sum;
      if (!count) throw new Error('#DIV/0!');
      return sum/count;
    }
    const cell = take(refToken);
    if (cell) return requireNumber(valueAt(...coordinate(cell)));
    const literal = take(numericToken);
    if (!literal) throw new Error(/^[A-Z]/i.test(rest) ? '#NAME?' : '#FORMULA!');
    return Number(literal[0]);
  }
  function product(): number {
    let n = primary();
    for (let op = take(/^[*/]/); op; op = take(/^[*/]/)) {
      const rhs = primary();
      if (op[0] === '/' && rhs === 0) throw new Error('#DIV/0!');
      n = op[0] === '*' ? n * rhs : n / rhs;
    }
    return n;
  }
  function expression(): number {
    let n = product();
    for (let op = take(/^[+-]/); op; op = take(/^[+-]/)) {
      const rhs = product();
      n = op[0] === '+' ? n + rhs : n - rhs;
    }
    return n;
  }
  const result = expression();
  if (rest) throw new Error('#FORMULA!');
  if (!Number.isFinite(result)) throw new Error('#NUM!');
  return result;
}

export function worksheet(columns: string[], cells: Cell[][], inferNumbers: boolean) {
  if (!columns.length || !cells.length || columns.some(c => !c.trim())
      || new Set(columns).size !== columns.length || cells.length * columns.length > 16000
      || cells.some(row => row.length !== columns.length)) return null;
  const memo = new Map<number, Cell>();
  const pending = new Set<number>();
  let references = 0;
  function valueAt(r: number, c: number): Cell {
    if (r < 0 || c < 0 || r >= cells.length || c >= columns.length) return '#REF!';
    const key = r * columns.length + c;
    const raw = cells[r][c];
    if (typeof raw === 'number') return Number.isFinite(raw) ? raw : '#NUM!';
    if (!raw.startsWith('=')) {
      if (!inferNumbers || !numeric.test(raw)) return raw;
      const n = Number(raw);
      return Number.isFinite(n) ? n : '#NUM!';
    }
    if (memo.has(key)) return memo.get(key)!;
    if (pending.has(key)) return '#CYCLE!';
    if (pending.size >= 128 || raw.length > 512) return '#LIMIT!';
    pending.add(key);
    let result: Cell;
    try {
      result = calculate(raw.slice(1), (row, col) => {
        if (++references > 100000) throw new Error('#LIMIT!');
        return valueAt(row, col);
      });
    } catch (error) {
      result = error instanceof Error && error.message.startsWith('#') ? error.message : '#FORMULA!';
    } finally { pending.delete(key); }
    memo.set(key, result);
    return result;
  }
  const rows = cells.map((_, r) => Object.fromEntries(columns.map((col, c) => [col, valueAt(r, c)])));
  const numericColumns = columns.filter(col => rows.some(row => typeof row[col] === 'number'));
  return { columns, rows, numericColumns, labelColumn: columns.find(col => !numericColumns.includes(col)) || columns[0],
    range: 'A1:' + columnName(columns.length - 1) + (cells.length + 1), cells };
}
