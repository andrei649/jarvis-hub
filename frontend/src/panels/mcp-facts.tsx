/* What stands beside each MCP server in the panel (D08): where it is from, the scopes and the
   account of its sign-in, its health with the last failure, what its calls cost, and taking its
   access back. Everything comes from `GET /api/admin/mcp`, which never sends a token. What the
   hub was not told is said as "not reported", never guessed. */
import React from 'react';
import { mono } from '../panel-kit';
import { FailureNote, type Failure } from './mcp-manage';
import { showDateTime } from '../clock';

const usd = (n: number) => `$${n.toFixed(2)}`;
const list = (v: any): any[] => (Array.isArray(v) ? v : []);

function originOf(s: any): React.ReactNode {
  const o = s.origin || {};
  if (s.conversation_only === true) return 'handed over by an editor for one conversation';
  if (o.kind === 'link') return 'a link, not the reviewed catalog';
  if (o.kind === 'edited') return `edited here to another target${o.from ? `; first installed from catalog entry ${o.from}` : ''}`;
  if (!o.catalog && s.imported) return `imported from ${s.imported}`;
  if (!o.catalog) return 'added by the owner';
  if (!o.commit) return `catalog entry ${o.catalog}, commit not recorded`;
  return <>catalog entry {o.catalog}, pinned at commit <span style={mono} title={o.commit}>{String(o.commit).slice(0, 12)}</span></>;
}

/** `[scopes, account]`: only those of a sign-in that is held now. */
function accessOf(s: any): [React.ReactNode, React.ReactNode] {
  const oauth = s.oauth || {};
  if (oauth.signed_in) {
    return [
      oauth.scope ? <bdi style={mono}>{oauth.scope}</bdi> : 'not reported',
      oauth.account ? <><bdi>{oauth.account}</bdi>{oauth.as_host ? `, signed in at ${oauth.as_host}` : ''}</> : 'not reported',
    ];
  }
  if (s.auth === 'oauth') return ['none: not signed in', 'not signed in'];
  if (s.auth === 'api_key' || list(s.secrets).length) return ['not reported: they were set where the key was issued', 'not reported'];
  return ['none: no sign-in', 'none: no sign-in'];
}

function priceOf(s: any): string {
  const costs = list(s.tools).map((t) => t.cost_usd ?? s.tool_prices?.[t.name]?.cost_usd);
  const known = costs.filter((c) => typeof c === 'number');
  const low = Math.min(...known);
  const high = Math.max(...known);
  let price = low === high ? `${usd(low)} per call` : `${usd(low)} to ${usd(high)} per call`;
  if (high === 0) price = 'free';
  if (!known.length) price = costs.length ? 'unknown: no price set' : 'unknown: no tools listed';
  const parts = [price];
  const unset = costs.length - known.length;
  if (known.length && unset) parts.push(`${unset} of ${costs.length} tools ${unset === 1 ? 'has' : 'have'} no price set`);
  if (typeof s.options?.max_chat_spend_usd === 'number') parts.push(`at most ${usd(s.options.max_chat_spend_usd)} in one chat`);
  return parts.join(' · ');
}

function Health({ s, note }: { s: any; note: string | null }) {
  const up = s.connected || s.health?.connected;
  const last: (Failure & { at: number }) | null | undefined = s.last_failure;
  const when = last ? showDateTime(last.at * 1000) : '';
  return (
    <>
      {up ? `connected${typeof s.health?.connect_ms === 'number' ? ` in ${Math.round(s.health.connect_ms)} ms` : ''}` : 'not connected'}
      {up && s.protocol?.ping === false && ' · it does not support ping'}
      {!s.failure && last && <> · last failure {when}: {last.message} <span style={mono}>({last.detail || last.reason})</span></>}
      {!s.failure && last === null && ' · no failure on record since the hub started'}
      {s.failure && last && ` · last failure ${when}`}
      <FailureNote failure={s.failure} />
      {note && <div>{note}</div>}
    </>
  );
}

export function ServerFacts({ server: s, note, revoke }: { server: any; note: string | null; revoke: React.ReactNode }) {
  const [scopes, account] = accessOf(s);
  const facts: [string, React.ReactNode][] = [
    ['Origin', originOf(s)],
    ['Scopes', scopes],
    ['Account', account],
    ['Health', <Health s={s} note={note} />],
    ['Price', priceOf(s)],
    ['Revoke', s.conversation_only === true ? 'ends with its conversation; disconnect or remove it to end it now' : revoke],
  ];
  return (
    <dl aria-label={`about ${s.name}`} style={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)', gap: '2px 10px', margin: '4px 0 0', overflowWrap: 'anywhere' }}>
      {facts.map(([term, said]) => (
        <React.Fragment key={term}>
          <dt style={{ color: 'var(--ink-2)' }}>{term}</dt>
          <dd style={{ margin: 0 }}>{said}</dd>
        </React.Fragment>
      ))}
    </dl>
  );
}
