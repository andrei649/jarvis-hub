/* H445 — the memory map as a list: everything on it, oldest first, in the hub's own order.
   Each row carries the exact node id, and its actions are the canvas menu's. */
import React from 'react';
import type { GNode } from './memory-graph-layout';
import { showDate } from '../clock';

const KIND = { memory: 'entity', note: 'learned', skill: 'skill' } as const;

export function LearnedList({ nodes, unread, selectedId, when, onSelect, onActions }: {
  nodes: GNode[]; unread: boolean; selectedId: string | null; when: (seconds: number) => string;
  onSelect: (id: string) => void; onActions: (id: string, from: Element) => void;
}) {
  const dated = nodes.filter(n => n.ts !== null);
  const undated = nodes.filter(n => n.ts === null);
  const row = (n: GNode) => <li key={n.id} style={{ display: 'flex', gap: 8, alignItems: 'baseline', padding: '2px 0' }}>
    <span style={{ flex: '0 0 auto', color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', minWidth: 62 }}>{n.ts === null ? 'no date' : showDate(n.ts * 1000) || when(n.ts)}</span>
    <span style={{ flex: '0 0 auto', color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', minWidth: 44 }}>{KIND[n.kind]}</span>
    <button className={'tool-btn' + (n.id === selectedId ? ' on' : '')} aria-pressed={n.id === selectedId} title={n.entryId || undefined}
      style={{ flex: '1 1 auto', minWidth: 0, textAlign: 'left', justifyContent: 'flex-start', whiteSpace: 'normal', overflowWrap: 'anywhere' }}
      onClick={() => onSelect(n.id)}>{n.label}</button>
    <button className="tool-btn" aria-label={`Actions for ${n.label} in the list`} aria-haspopup="menu" onClick={event => onActions(n.id, event.currentTarget)}>⋯</button>
  </li>;
  return <div role="region" aria-label="Learned, oldest first" style={{ borderTop: '1px solid var(--panel-line)', marginTop: 8, paddingTop: 8, maxHeight: 260, overflowY: 'auto' }}>
    {dated.length > 0 && <ol style={{ listStyle: 'none', margin: 0, padding: 0 }}>{dated.map(row)}</ol>}
    {undated.length > 0 && <>
      <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '6px 0 2px' }}>No date is known for these: entities written directly and skills it did not learn.</p>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>{undated.map(row)}</ul></>}
    {nodes.length === 0 && <p style={{ margin: 0 }}>{unread ? 'Nothing to list: not everything could be read.' : 'Nothing learned yet.'}</p>}
  </div>;
}
