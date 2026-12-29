/* A table a person can put in another order: each heading is a button that sorts by its column
   (H047, H143). A value that is not known (null) stays at the end in either order. */
import React, { useState } from 'react';
import { say } from '../romanian/words';
import { MONO } from '../theme/type';

export type Column<R> = {
  key: string; head: string;
  /** What the column is sorted by; null when it is not known. */
  value: (row: R) => number | string | null;
  /** What the cell shows, when that is more than the value. */
  show?: (row: R) => React.ReactNode;
  ident?: boolean;
};

function ordered<R>(rows: R[], column: Column<R>, down: boolean): R[] {
  return [...rows].sort((one, other) => {
    const a = column.value(one), b = column.value(other);
    if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
    const order = typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b), 'en');
    return down ? -order : order;
  });
}

export function SortTable<R>({ label, rows, columns, first, rowKey, limit = 12 }: {
  label: string; rows: R[]; columns: Column<R>[]; first: string; rowKey: (row: R) => string; limit?: number;
}) {
  const [sort, setSort] = useState({ key: first, down: true });
  const [all, setAll] = useState(false);
  const column = columns.find((item) => item.key === sort.key) || columns[0];
  const sorted = ordered(rows, column, sort.down);
  const shown = all ? sorted : sorted.slice(0, limit);
  return <>
    <div style={{ overflowX: 'auto' }}>
      <table aria-label={label} style={{ width: '100%', textAlign: 'left', borderCollapse: 'collapse' }}>
        <thead><tr>{columns.map((item) => <th key={item.key} scope="col"
          aria-sort={item.key !== column.key ? 'none' : sort.down ? 'descending' : 'ascending'} style={{ padding: '2px 6px 2px 0' }}>
          <button type="button" className="tool-btn" onClick={() => setSort({ key: item.key, down: item.key === column.key ? !sort.down : true })}>
            {say(item.head)}{item.key === column.key && <span aria-hidden="true">{sort.down ? ' ↓' : ' ↑'}</span>}</button></th>)}</tr></thead>
        <tbody>{shown.map((row) => <tr key={rowKey(row)}>{columns.map((item) => <td key={item.key}
          style={{ ...(item.ident ? { ...MONO, overflowWrap: 'anywhere' } : {}), padding: '2px 6px 2px 0', verticalAlign: 'top' }}>
          {item.show ? item.show(row) : item.value(row)}</td>)}</tr>)}</tbody>
      </table>
    </div>
    {rows.length > limit && <button type="button" className="tool-btn" onClick={() => setAll(!all)}>
      {all ? `Show ${limit}` : `Show all ${rows.length}`}</button>}
  </>;
}
