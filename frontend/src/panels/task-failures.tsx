/* H261: which server a background task was sent to when it failed, and what happened there. */
import React from 'react';
import { mono } from '../panel-kit';
import { showDateTime } from '../clock';

export type TaskFailure = { provider: string; model: string; place: string; reason: string; at: number };

export function TaskFailures({ rows, ro }: { rows?: TaskFailure[]; ro: boolean }) {
  if (!Array.isArray(rows) || rows.length === 0) return null;
  return <div style={{ color: 'var(--amber)', overflowWrap: 'anywhere' }}>
    {rows.map(row => <div key={`${row.provider}:${row.place}:${row.model}`}>
      {ro ? 'Eșec' : 'Failed'} · {showDateTime(row.at * 1000)} · <span style={mono}>
        {row.provider || 'local'}/{row.model}{row.place && ` @ ${row.place}`}</span> · {row.reason}
    </div>)}
  </div>;
}
