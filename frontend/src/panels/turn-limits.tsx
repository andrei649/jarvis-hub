/* H286 — what one answer may spend, as the hub enforces it now (GET /api/analytics/turn-limits,
   admin): time, model turns, money, tries and sub-agents, each with its setting and what happens
   when it is reached. A limit the hub could not read is named as such, never shown as "no limit". */
import React from 'react';
import { say } from '../romanian/words';
import { asLive, Card, Row, State, note, useApi } from '../panel-kit';
import { MONO } from '../theme/type';

export const LIMITS_PATH = '/api/analytics/turn-limits';
const META: React.CSSProperties = { ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

type Limit = { id: string; scope: string; label: string; unit: string; value: number | null; none: string; then: string;
  source: string; setting: string | null; set_to: number | null };

const SCOPES: [string, string][] = [['answer', 'One answer'], ['sub_agent', 'Its sub-agents'], ['day', 'One day']];
const SOURCES: Record<string, string> = { default: 'as shipped', setting: 'set by you', profile: 'held lower by the system profile' };

const plain = (value: number) => value.toLocaleString('en-US', { maximumFractionDigits: 6 });

function amount(row: Limit): string {
  if (row.value === null) return say('unknown: it could not be read');
  if (row.none) return say(row.none);
  if (row.unit === 'USD') return `$${row.value >= 0.01 ? row.value.toFixed(2) : plain(row.value)}`;
  return row.unit === 'percent' ? `${row.value}%` : `${plain(row.value)} ${say(row.unit)}`;
}

export function TurnLimits() {
  const { d, e, loading, reload } = useApi(LIMITS_PATH, true, true);
  const rows: Limit[] = d?.limits || [];
  return <Card title="LIMITS OF ONE ANSWER" live={asLive(d)} onReload={reload}>
    <State e={e} loading={loading && !d} n={d ? 1 : 0} />
    {rows.length > 0 && SCOPES.map(([scope, title]) => <section key={scope} aria-label={title}>
      <h3>{title}</h3>
      {rows.filter((row) => row.scope === scope).map((row) => <div key={row.id} data-limit={row.id}>
        <Row><span>{say(row.label)}</span>
          <span style={{ ...MONO, marginLeft: 'auto', color: row.value === null ? 'var(--amber)' : undefined }}>{amount(row)}</span></Row>
        <p style={META}>{say(row.then)}
          {row.setting && <> <code>{row.setting}</code>{SOURCES[row.source] ? `, ${say(SOURCES[row.source])}` : ''}{row.set_to !== null ? ` (${say('set to')} ${plain(row.set_to)})` : ''}</>}</p>
      </div>)}
    </section>)}
  </Card>;
}
