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

// Safe spreadsheet formulas: arithmetic, cell references, ROUND, and SUM/AVERAGE/MIN/MAX/COUNT/COUNTA over ranges or arguments.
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
    const roundFn = take(/^ROUND\s*\(/i);
    if (roundFn) {
      const value = expression();
      let digits = 0;
      if (take(/^,/)) {
        digits = expression();
      }
      if (!take(/^\)/)) throw new Error('#FORMULA!');
      const places = Math.trunc(digits);
      if (!Number.isFinite(places) || Math.abs(places) > 12) throw new Error('#NUM!');
      const factor = 10 ** places;
      return Math.round((value + Number.EPSILON * Math.sign(value || 1)) * factor) / factor;
    }
    const fn = take(/^(SUM|AVERAGE|MIN|MAX|COUNT|COUNTA)\s*\(/i);
    if (fn) {
      const kind = fn[1].toUpperCase();
      const nums: number[] = [];
      let counted = 0;
      if (take(/^\)/)) throw new Error('#FORMULA!');
      do {
        const rangeMatch = rest.match(/^(\$?[A-Z]+\$?[1-9]\d*)\s*:\s*(\$?[A-Z]+\$?[1-9]\d*)/i);
        if (rangeMatch) {
          rest = rest.slice(rangeMatch[0].length).trimStart();
          const begin = rangeMatch[1].match(refToken)!;
          const end = rangeMatch[2].match(refToken)!;
          const [r0, c0] = coordinate(begin), [r1, c1] = coordinate(end);
          if (r1 < r0 || c1 < c0 || (r1 - r0 + 1) * (c1 - c0 + 1) > 16000) throw new Error('#REF!');
          for (let r = r0; r <= r1; r++) {
            for (let c = c0; c <= c1; c++) {
              const value = valueAt(r, c);
              if (typeof value === 'string' && value.startsWith('#')) throw new Error(value);
              if (kind === 'COUNTA') {
                if (typeof value === 'number' || value.trim() !== '') counted++;
              } else if (kind === 'COUNT') {
                if (typeof value === 'number') counted++;
              } else {
                if (typeof value === 'string') continue;
                nums.push(requireNumber(value));
              }
            }
          }
          continue;
        }
        const bareCellMatch = (kind === 'COUNT' || kind === 'COUNTA')
          ? rest.match(/^(\$?[A-Z]+\$?[1-9]\d*)(?=\s*[,)])/i)
          : null;
        if (bareCellMatch) {
          rest = rest.slice(bareCellMatch[0].length).trimStart();
          const value = valueAt(...coordinate(bareCellMatch[1].match(refToken)!));
          if (typeof value === 'string' && value.startsWith('#')) throw new Error(value);
          if (kind === 'COUNTA') {
            if (typeof value === 'number' || value.trim() !== '') counted++;
          } else if (typeof value === 'number') {
            counted++;
          }
          continue;
        }
        const argVal = expression();
        if (kind === 'COUNT' || kind === 'COUNTA') {
          counted++;
        } else {
          nums.push(argVal);
        }
      } while (take(/^,/));
      if (!take(/^\)/)) throw new Error('#FORMULA!');
      if (kind === 'COUNT' || kind === 'COUNTA') return counted;
      if (kind === 'SUM') return nums.reduce((acc, v) => acc + v, 0);
      if (kind === 'MIN') return nums.length ? Math.min(...nums) : 0;
      if (kind === 'MAX') return nums.length ? Math.max(...nums) : 0;
      if (!nums.length) throw new Error('#DIV/0!');
      return nums.reduce((acc, v) => acc + v, 0) / nums.length;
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
