/* What each tool's key or sign-in is worth (H290), inside Integrations.

   Every tool, service, account and connector that needs a credential is a row of
   GET /api/admin/credentials: its state (not set, set, working, expired, revoked, refused,
   unreadable), what that means, the names it is set under with the place each comes from, and
   the step that mends it. The state is what the service last answered; opening this page asks
   no service. The hub sends names and never a value, not even its last characters. */
import React, { useEffect, useRef, useState } from 'react';
import { showDateTime } from '../clock';
import { Card, Tag, mono, useApi } from '../panel-kit';

export const TOOL_CREDENTIALS_PATH = '/api/admin/credentials';

type State = 'missing' | 'set' | 'working' | 'expired' | 'revoked' | 'refused' | 'unreadable';
type Row = { id: string; tool: string; kind: string; state: State; tools: string[]; plugin: string | null; affects: string[];
  optional: boolean; source: string | null; checked_at: number | null; ends_at: number | null; means: string; next: string;
  keys: { name: string; source: string | null; state: State }[] };

const WORDS: Record<State, [string, string]> = {
  missing: ['not set', 'var(--ink-2)'],
  set: ['set', 'var(--amber)'],
  working: ['working', 'var(--green)'],
  expired: ['expired', 'var(--red)'],
  revoked: ['revoked', 'var(--red)'],
  refused: ['refused', 'var(--red)'],
  unreadable: ['unreadable', 'var(--red)'],
};
const TROUBLE = new Set<State>(['expired', 'revoked', 'refused', 'unreadable']);
const VIEWS = [{ id: 'in-use', label: 'configured' }, { id: 'trouble', label: 'needs attention' },
  { id: 'missing', label: 'not set' }, { id: 'all', label: 'every one' }] as const;
type View = typeof VIEWS[number]['id'];
const small = { fontSize: 'var(--n-fs-meta)' };
const quiet = { ...small, color: 'var(--ink-2)' };

const fits = (row: Row, view: View) => view === 'all' || (view === 'missing' ? row.state === 'missing'
  : view === 'trouble' ? TROUBLE.has(row.state) : row.state !== 'missing');

/** *fresh* changes when a key was saved, tested or removed elsewhere on the page. */
export function ToolCredentials({ fresh }: { fresh?: unknown }) {
  const { d, e, reload } = useApi(TOOL_CREDENTIALS_PATH, true, true);
  const [view, setView] = useState<View>('in-use');
  const known = useRef(fresh);
  useEffect(() => { if (known.current && known.current !== fresh) reload(); known.current = fresh; }, [fresh, reload]);
  const rows: Row[] = Array.isArray((d as any)?.tools) ? (d as any).tools : [];
  const bad = rows.filter((row) => TROUBLE.has(row.state)).length;
  const shown = rows.filter((row) => fits(row, view)).sort((a, b) => Number(TROUBLE.has(b.state)) - Number(TROUBLE.has(a.state)));
  return (
    <Card title="KEYS AND SIGN-INS OF YOUR TOOLS" live={d ? 'live' : undefined} onReload={reload}
      sub={d ? `${rows.filter((row) => row.state === 'working').length} working · ${bad} need attention` : null}>
      {e && <div role="status" style={{ ...small, color: 'var(--amber)' }}>not loaded · {String(e)}</div>}
      <div style={{ ...quiet, marginBottom: 6 }}>
        What each service last said about the key or sign-in Nerva uses with it. Opening this list asks nobody; a key that no request has carried yet reads “set”.
      </div>
      <div role="group" aria-label="which credentials" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
        {VIEWS.map(({ id, label }) => (
          <button key={id} className="tool-btn" aria-pressed={view === id} onClick={() => setView(id)}>
            {label} ({rows.filter((row) => fits(row, id)).length})
          </button>
        ))}
      </div>
      <ul aria-label="keys and sign-ins of your tools" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {shown.map((row) => {
          const [label, color] = WORDS[row.state] || [row.state, 'var(--ink-2)'];
          return (
            <li key={row.id} style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0' }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <span style={small}>{row.tool}</span>
                <Tag c={color}>{label}</Tag>
                {row.state === 'missing' && row.optional && <Tag>optional</Tag>}
                {row.tools.map((tool) => <Tag key={tool}>{tool}</Tag>)}
                {row.checked_at != null && <span style={quiet}>last answer {showDateTime(row.checked_at * 1000)}</span>}
                {row.ends_at != null && row.state !== 'expired' && <span style={quiet}>ends {showDateTime(row.ends_at * 1000)}</span>}
              </div>
              <div style={quiet}>for {row.affects.join('; ')}</div>
              <div style={small}>{row.means}</div>
              {row.next && <div style={{ ...small, color: TROUBLE.has(row.state) ? 'var(--amber)' : 'var(--ink-2)' }}>{row.next}</div>}
              <div style={quiet}>
                {row.source && !row.keys.some((key) => key.source) && <>from {row.source}</>}
                {row.keys.filter((key) => key.source || row.state === 'missing').map((key, i) => (
                  <span key={key.name}>{i > 0 && ' · '}<span style={mono}>{key.name}</span>{key.source ? ` from ${key.source}` : ''}
                    {row.keys.length > 1 && key.source && key.state !== row.state ? ` (${WORDS[key.state]?.[0] || key.state})` : ''}</span>
                ))}
              </div>
            </li>
          );
        })}
      </ul>
      {d && !shown.length && <div style={quiet}>{view === 'trouble' ? 'nothing needs your attention' : 'nothing here'}</div>}
    </Card>
  );
}
