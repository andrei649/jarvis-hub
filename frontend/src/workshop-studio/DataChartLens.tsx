import React, { useMemo, useState } from 'react';
import { pick, type Lang } from '../frame/strings';
import { WORKSHOP_STRINGS } from './strings';

import { columnName, worksheet } from './worksheet';

export type ParsedDataset = NonNullable<ReturnType<typeof worksheet>>;

function parseCsv(text: string): string[][] | null {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  let closed = false;
  let wasQuoted = false;
  const pushCell = () => { row.push(wasQuoted ? cell : cell.trim()); cell = ''; closed = false; wasQuoted = false; };
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i += 1; }
      else if (ch === '"') { quoted = false; closed = true; }
      else cell += ch;
    } else if (ch === ',' || ch === '\n') {
      pushCell();
      if (ch === '\n') { rows.push(row); row = []; }
    } else if (ch === '"' && !cell && !closed) { quoted = true; wasQuoted = true; }
    else if (ch === '"' || (closed && ch !== ' ' && ch !== '\r')) return null;
    else if (!closed && ch !== '\r') cell += ch;
  }
  if (quoted) return null;
  pushCell();
  if (row.length > 1 || row[0]) rows.push(row);
  return rows;
}

export function parseDataset(source: string): ParsedDataset | null {
  const trimmed = (source || '').trim();
  if (!trimmed) return null;

  if (trimmed.startsWith('[') || trimmed.startsWith('{')) {
    try {
      const records: unknown = JSON.parse(trimmed);
      if (!Array.isArray(records) || !records.length || records.some(row =>
        !row || typeof row !== 'object' || Array.isArray(row))) return null;
      const columns = [...new Set(records.flatMap(row => Object.keys(row)))];
      if (columns.length * records.length > 16000) return null;
      const cells = records.map(row => columns.map(col => Object.prototype.hasOwnProperty.call(row, col) ? row[col] ?? '' : ''));
      if (cells.some(row => row.some(value => typeof value !== 'string' && typeof value !== 'number'))) return null;
      return worksheet(columns, cells, false);
    } catch { return null; }
  }

  const lines = trimmed.split(/\r?\n/);
  const markdown = lines[0].startsWith('|') || (lines.length > 1 && /^\s*\|?\s*:?-+:?\s*\|/.test(lines[1]));
  const rows = markdown ? lines.map(line => line.trim())
    .filter(line => line && !/^\|?[\s:-]+\|[\s|:-]*$/.test(line))
    .map(line => line.replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim()))
    : parseCsv(trimmed);
  if (!rows || rows.length < 2) return null;
  return worksheet(rows[0], rows.slice(1), true);
}

export interface DataChartLensProps {
  source: string;
  lang: Lang | string;
}

export function DataChartLens({ source, lang }: DataChartLensProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const data = useMemo(() => parseDataset(source), [source]);
  const [view, setView] = useState<'bar' | 'line' | 'table'>('bar');
  const [metricCol, setMetricCol] = useState<string>('');
  const [sortCol, setSortCol] = useState<string>('');
  const [sortAsc, setSortAsc] = useState<boolean>(false);

  const activeMetric = data?.numericColumns.includes(metricCol)
    ? metricCol
    : (data?.numericColumns[0] || '');

  const effectiveView = activeMetric ? view : 'table';

  const sortedRows = useMemo(() => {
    if (!data) return [];
    if (!sortCol) return data.rows;
    return [...data.rows].sort((a, b) => {
      const va = a[sortCol];
      const vb = b[sortCol];
      if (typeof va === 'number' && typeof vb === 'number') {
        return sortAsc ? va - vb : vb - va;
      }
      return sortAsc
        ? String(va).localeCompare(String(vb))
        : String(vb).localeCompare(String(va));
    });
  }, [data, sortCol, sortAsc]);

  const positions = useMemo(() => new Map(data?.rows.map((row, i) => [row, i])), [data]);
  const chartRows = sortedRows.slice(0, effectiveView === 'line' ? 16 : 14);
  const values = chartRows.map(row => row[activeMetric]).filter((val): val is number => typeof val === 'number');
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  const scale = Math.max(Math.abs(low), Math.abs(high)) || 1;
  const fraction = (value: number) => high === low ? 0 : (value / scale - low / scale) / (high / scale - low / scale);

  if (!data) return <p role={source.trim() ? 'alert' : undefined} className="n-ws-empty">
    {source.trim() ? s.dataInvalid : s.dataEmpty}</p>;

  return (
    <div className="n-ws-datalens">
      <details><summary>{lang === 'ro' ? 'Formule și unități' : 'Formulas and units'}</summary>
        <p>{lang === 'ro' ? 'În sursa cardului, pune unitatea în antet. Calculează cu referințe A1, +, −, *, /, ^, paranteze și funcții precum SUM, AVERAGE, MEDIAN sau RANK.'
          : 'Put units in column headers. In the card source, calculate with A1 references, +, -, *, /, ^, brackets, and functions such as SUM, AVERAGE, MEDIAN or RANK.'}
          {' '}<code>=B2*C2</code> · <code>=SUM(D2:D3)</code> · <code>=RANK(D2,D$2:D$3)</code></p></details>
      <div className="n-ws-datalens__bar">
        <small>{lang === 'ro' ? 'Interval sursă' : 'Source range'} {data.range}</small>
        <div className="n-seg" role="tablist">
          {activeMetric && (
            <>
              <button
                type="button"
                role="tab"
                aria-selected={effectiveView === 'bar'}
                className={`n-seg__item${effectiveView === 'bar' ? ' is-active' : ''}`}
                onClick={() => setView('bar')}
              >
                {s.dataViewBar}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={effectiveView === 'line'}
                className={`n-seg__item${effectiveView === 'line' ? ' is-active' : ''}`}
                onClick={() => setView('line')}
              >
                {s.dataViewLine}
              </button>
            </>
          )}
          <button
            type="button"
            role="tab"
            aria-selected={effectiveView === 'table'}
            className={`n-seg__item${effectiveView === 'table' ? ' is-active' : ''}`}
            onClick={() => setView('table')}
          >
            {s.dataViewTable}
          </button>
        </div>

        {data.numericColumns.length > 1 && effectiveView !== 'table' && (
          <select
            className="n-field n-ws-select"
            aria-label={lang === 'ro' ? 'Coloană numerică' : 'Metric column'}
            value={activeMetric}
            onChange={(e) => setMetricCol(e.target.value)}
          >
            {data.numericColumns.map((col) => (
              <option key={col} value={col}>{col}</option>
            ))}
          </select>
        )}
      </div>

      {data.rows.length > (effectiveView === 'table' ? 60 : chartRows.length) && <small>
        {lang === 'ro' ? 'Rânduri afișate' : 'Rows shown'}: {effectiveView === 'table' ? 60 : chartRows.length} / {data.rows.length}
      </small>}

      {effectiveView === 'bar' && activeMetric && (
        <svg className="n-ws-chart" viewBox={`0 0 520 ${Math.max(60, chartRows.length * 30 + 24)}`} role="img" aria-label={activeMetric}>
          {chartRows.map((row, idx) => {
            const label = String(row[data.labelColumn] ?? `#${idx + 1}`).slice(0, 20);
            const val = row[activeMetric];
            const origin = 156 + fraction(0) * 280;
            const end = typeof val === 'number' ? 156 + fraction(val) * 280 : origin;
            const y = 14 + idx * 30;
            return (
              <g key={`${label}-${idx}`}>
                <text x="8" y={y + 15} fill="var(--n-text-2)" fontSize="12" fontFamily="var(--n-font-ui)">
                  {label}
                </text>
                <rect
                  x={Math.min(origin, end)}
                  y={y + 2}
                  width={Math.abs(end - origin)}
                  height="18"
                  rx="2"
                  fill={idx === 0 ? 'var(--n-accent)' : 'var(--n-text-2)'}
                />
                <text
                  x={Math.max(origin, end) + 8}
                  y={y + 15}
                  fill="var(--n-text)"
                  fontSize="12"
                  fontFamily="var(--n-font-mono)"
                >
                  {val === '' ? '—' : val}
                </text>
              </g>
            );
          })}
        </svg>
      )}

      {effectiveView === 'line' && activeMetric && (
        <svg className="n-ws-chart" viewBox="0 0 520 180" role="img" aria-label={activeMetric}>
          <line x1="36" y1="148" x2="496" y2="148" stroke="var(--n-rule-2)" strokeWidth="1" />
          {(() => {
            const pts = chartRows.map((row, idx, arr) => {
              const val = row[activeMetric];
              const x = arr.length === 1 ? 260 : 48 + (idx / (arr.length - 1)) * 432;
              const y = typeof val === 'number' ? 140 - fraction(val) * 110 : null;
              return { x, y, val, label: String(row[data.labelColumn] ?? idx + 1).slice(0, 10) };
            });
            return (
              <>

                {pts.map((p, idx) => (
                  <g key={`${p.label}-${idx}`}>
                    {p.y !== null && idx > 0 && pts[idx - 1].y !== null &&
                      <line x1={pts[idx - 1].x} y1={pts[idx - 1].y!} x2={p.x} y2={p.y} stroke="var(--n-emph)" strokeWidth="2" />}
                    {p.y !== null && <circle cx={p.x} cy={p.y} r="4" fill="var(--n-accent)" />}
                    <text x={p.x} y={(p.y ?? 138) - 8} textAnchor="middle" fill="var(--n-text)" fontSize="12" fontFamily="var(--n-font-mono)">
                      {p.val === '' ? '—' : p.val}
                    </text>
                    <text x={p.x} y="166" textAnchor="middle" fill="var(--n-text-3)" fontSize="12" fontFamily="var(--n-font-ui)">
                      {p.label}
                    </text>
                  </g>
                ))}
              </>
            );
          })()}
        </svg>
      )}

      {effectiveView === 'table' && (
        <div className="n-ws-tablewrap">
          <table className="n-ws-table">
            <thead>
              <tr>
                {data.columns.map((col) => (
                  <th key={col} scope="col">
                    <button type="button" className="n-ws-table__sort" onClick={() => {
                      if (sortCol === col) setSortAsc(!sortAsc);
                      else { setSortCol(col); setSortAsc(false); }
                    }}>{col}{sortCol === col ? (sortAsc ? ' ↑' : ' ↓') : ''}</button>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sortedRows.slice(0, 60).map((row, idx) => (
                <tr key={idx}>
                  {data.columns.map((col, c) => {
                    const r = positions.get(row)!;
                    const raw = data.cells[r][c];
                    return <td key={col} title={columnName(c) + (r + 2) + ' ' + raw}>{String(row[col] ?? '')}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
