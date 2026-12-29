/* Who does each kind of work for Nerva, on the Integrations page (H357): search memory, web search,
   pictures, videos, speech, the browser, long conversations. Read only (`GET /api/admin/backends`):
   the hub reads its own registries and asks no provider anything. Each family says where it is changed. */
import React, { useState } from 'react';
import { Card, Tag, mono, note, useApi } from '../panel-kit';

export const FAMILIES_PATH = '/api/admin/backends';

type Provider = { name: string; source: string; place: string; ready: boolean; reason: string; in_use: boolean | null };
type Family = { family: string; chosen: string; problem: string; change: string; providers: Provider[] };

const small = { fontSize: 'var(--n-fs-meta)' } as const;
const TITLES: Record<string, string> = { memory: 'Search memory', web: 'Web search', image: 'Pictures', video: 'Videos',
  tts: 'Speech out', stt: 'Speech in', browser: 'Browser', context: 'Long conversations' };

function Families() {
  const { d, e } = useApi(FAMILIES_PATH, true, true);
  const families: Family[] = Array.isArray((d as any)?.families) ? (d as any).families : [];
  return <>
    {e && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>The list could not be loaded: {String(e)}</div>}
    {!d && !e && <div role="status" style={small}>reading…</div>}
    {families.map((one) => (
      <section key={one.family} aria-label={TITLES[one.family] || one.family} style={{ borderTop: '1px solid var(--panel-line)', padding: '5px 0' }}>
        <h3 style={{ margin: 0, fontSize: 'var(--n-fs-label)' }}>{TITLES[one.family] || one.family}{one.chosen && <span style={mono}> · {one.chosen}</span>}</h3>
        {one.problem && <div role="note" style={{ ...small, color: 'var(--amber)' }}>{one.problem}</div>}
        <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {one.providers.map((row) => (
            <li key={`${row.source} ${row.name}`} aria-label={row.name} style={{ padding: '3px 0', ...small, overflowWrap: 'anywhere' }}>
              <b>{row.name}</b>{' '}
              <Tag c={row.ready ? 'var(--green)' : 'var(--ink-2)'}>{!row.ready ? 'not ready' : row.in_use ? 'in use' : 'can be used'}</Tag>{' '}
              {row.source === 'yours' && <Tag>yours</Tag>} <span style={{ color: 'var(--ink-2)' }}>{row.place}</span>
              {row.reason && <div style={{ color: 'var(--ink-2)' }}>{row.reason}</div>}
            </li>
          ))}
        </ul>
        {one.change && <div style={{ ...small, color: 'var(--ink-2)' }}>Change it: {one.change}</div>}
      </section>
    ))}
  </>;
}

export function ProviderFamilies() {
  const [open, setOpen] = useState(false);
  return (
    <Card title="WHO DOES WHAT">
      <div style={{ ...note, color: 'var(--ink-2)', marginBottom: 6 }}>
        For each kind of work: who does it now, who else could, and what is missing. This asks none of them anything.
      </div>
      <button className="tool-btn" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'hide the list' : 'show who does what'}</button>
      {open && <Families />}
    </Card>
  );
}
