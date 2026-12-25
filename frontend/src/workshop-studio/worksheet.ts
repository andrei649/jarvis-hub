import { evaluateFormula, type Cell } from './formula';

export function columnName(index: number): string {
  let name = '';
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) {
    name = String.fromCharCode(65 + (n - 1) % 26) + name;
  }
  return name;
}

const numeric = /^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:e[+-]?\d+)?$/i;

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
    if (pending.size >= 128) return '#LIMIT!';
    pending.add(key);
    let result: Cell;
    try {
      result = evaluateFormula(raw, (column, row) => {
        if (++references > 100000) throw new Error('#LIMIT!');
        return valueAt(row - 2, column - 1);  // Row 1 contains headers.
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
