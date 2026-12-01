import React, { useMemo, useState } from 'react';
import { pick, type Lang } from '../frame/strings';
import { WORKSHOP_STRINGS } from './strings';

export interface ParsedDataset {
  columns: string[];
  rows: Record<string, string | number>[];
  numericColumns: string[];
  labelColumn: string;
}

export function parseDataset(source: string): ParsedDataset | null {
  const trimmed = (source || '').trim();
  if (!trimmed) return null;

  try {
    const parsed = JSON.parse(trimmed);
    if (Array.isArray(parsed) && parsed.length > 0 && typeof parsed[0] === 'object' && parsed[0] !== null) {
      const columns = Array.from(
        new Set(parsed.flatMap((row) => Object.keys(row as Record<string, unknown>))),
      );
      const rows = parsed.slice(0, 60).map((raw) => {
        const out: Record<string, string | number> = {};
        for (const col of columns) {
          const val = (raw as Record<string, unknown>)[col];
          if (typeof val === 'number' && Number.isFinite(val)) out[col] = val;
          else if (typeof val === 'string' && val.trim() !== '' && !Number.isNaN(Number(val))) out[col] = Number(val);
          else out[col] = val == null ? '' : String(val);
        }
        return out;
      });
      const numericColumns = columns.filter((col) => rows.some((r) => typeof r[col] === 'number'));
      const labelColumn = columns.find((col) => !numericColumns.includes(col)) || columns[0];
      return { columns, rows, numericColumns, labelColumn };
    }
  } catch {
    // Try CSV / pipe table next
  }

  const lines = trimmed
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !/^\|?[\s:-]+\|[\s|:-]*$/.test(l));
  if (lines.length < 2) return null;
  const sep = lines[0].includes('|') ? '|' : ',';
  const splitRow = (line: string) => {
    const cleaned = sep === '|' ? line.replace(/^\|/, '').replace(/\|$/, '') : line;
    return cleaned.split(sep).map((cell) => cell.trim());
  };
  const columns = splitRow(lines[0]).filter(Boolean);
  if (columns.length === 0) return null;
  const rows = lines.slice(1, 61).map((line) => {
    const cells = splitRow(line);
    const out: Record<string, string | number> = {};
    columns.forEach((col, i) => {
      const raw = cells[i] ?? '';
      const num = Number(raw);
      out[col] = raw !== '' && Number.isFinite(num) ? num : raw;
    });
    return out;
  });
  const numericColumns = columns.filter((col) => rows.some((r) => typeof r[col] === 'number'));
  const labelColumn = columns.find((col) => !numericColumns.includes(col)) || columns[0];
  return { columns, rows, numericColumns, labelColumn };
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

  if (!data) {
    return <p className="n-ws-empty">{s.dataEmpty}</p>;
  }

  const activeMetric = data.numericColumns.includes(metricCol)
    ? metricCol
    : (data.numericColumns[0] || '');

  const effectiveView = activeMetric ? view : 'table';

  const sortedRows = useMemo(() => {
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
  }, [data.rows, sortCol, sortAsc]);

  const maxVal = useMemo(() => {
    if (!activeMetric) return 1;
    const nums = sortedRows.map((r) => (typeof r[activeMetric] === 'number' ? (r[activeMetric] as number) : 0));
    return Math.max(1, ...nums);
  }, [sortedRows, activeMetric]);

  return (
    <div className="n-ws-datalens">
      <div className="n-ws-datalens__bar">
        <div className="n-seg" role="tablist">
          {activeMetric && (
            <>
              <button
                type="button"
                className={`n-seg__item${effectiveView === 'bar' ? ' is-active' : ''}`}
                onClick={() => setView('bar')}
              >
                {s.dataViewBar}
              </button>
              <button
                type="button"
                className={`n-seg__item${effectiveView === 'line' ? ' is-active' : ''}`}
                onClick={() => setView('line')}
              >
                {s.dataViewLine}
              </button>
            </>
          )}
          <button
            type="button"
            className={`n-seg__item${effectiveView === 'table' ? ' is-active' : ''}`}
            onClick={() => setView('table')}
          >
            {s.dataViewTable}
          </button>
        </div>

        {data.numericColumns.length > 1 && effectiveView !== 'table' && (
          <select
            className="n-field n-ws-select"
            aria-label="Metric column"
            value={activeMetric}
            onChange={(e) => setMetricCol(e.target.value)}
          >
            {data.numericColumns.map((col) => (
              <option key={col} value={col}>{col}</option>
            ))}
          </select>
        )}
      </div>

      {effectiveView === 'bar' && activeMetric && (
        <svg className="n-ws-chart" viewBox={`0 0 520 ${Math.max(120, sortedRows.length * 32 + 24)}`} role="img" aria-label={activeMetric}>
          {sortedRows.slice(0, 14).map((row, idx) => {
            const label = String(row[data.labelColumn] ?? `#${idx + 1}`).slice(0, 20);
            const val = typeof row[activeMetric] === 'number' ? (row[activeMetric] as number) : 0;
            const barW = Math.max(4, Math.round((Math.max(0, val) / maxVal) * 280));
            const y = 14 + idx * 30;
            return (
              <g key={`${label}-${idx}`}>
                <text x="8" y={y + 15} fill="var(--n-text-2)" fontSize="12" fontFamily="var(--n-font-ui)">
                  {label}
                </text>
                <rect
                  x="156"
                  y={y + 2}
                  width={barW}
                  height="18"
                  rx="2"
                  fill={idx === 0 ? 'var(--n-accent)' : 'var(--n-text-2)'}
                />
                <text
                  x={164 + barW}
                  y={y + 15}
                  fill="var(--n-text)"
                  fontSize="12"
                  fontFamily="var(--n-font-mono)"
                >
                  {val}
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
            const pts = sortedRows.slice(0, 16).map((row, idx, arr) => {
              const val = typeof row[activeMetric] === 'number' ? (row[activeMetric] as number) : 0;
              const x = arr.length === 1 ? 260 : 48 + (idx / (arr.length - 1)) * 432;
              const y = 140 - (Math.max(0, val) / maxVal) * 110;
              return { x, y, val, label: String(row[data.labelColumn] ?? idx + 1).slice(0, 10) };
            });
            const poly = pts.map((p) => `${p.x},${p.y}`).join(' ');
            return (
              <>
                <polyline fill="none" stroke="var(--n-emph)" strokeWidth="2" points={poly} />
                {pts.map((p, idx) => (
                  <g key={`${p.label}-${idx}`}>
                    <circle cx={p.x} cy={p.y} r="4" fill="var(--n-accent)" />
                    <text x={p.x} y={p.y - 8} textAnchor="middle" fill="var(--n-text)" fontSize="12" fontFamily="var(--n-font-mono)">
                      {p.val}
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
                  <th
                    key={col}
                    onClick={() => {
                      if (sortCol === col) setSortAsc(!sortAsc);
                      else { setSortCol(col); setSortAsc(false); }
                    }}
                  >
                    {col}{sortCol === col ? (sortAsc ? ' ↑' : ' ↓') : ''}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sortedRows.map((row, idx) => (
                <tr key={idx}>
                  {data.columns.map((col) => (
                    <td key={col}>{String(row[col] ?? '')}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
