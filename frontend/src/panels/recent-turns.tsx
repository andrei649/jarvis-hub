/* The last turns one by one, as the first page of Nerva had them: what was decided for each, by
   which model, how long each step took. `GET /api/traces` lists what the running hub still holds
   in memory, `GET /api/traces/{id}` has the steps of one. Erasing (`POST /api/traces/clear`,
   admin) also takes the history kept for fourteen days and what waits for a collector; the
   cost ledger is another record and stays. Read only when the owner opens it. */
import React, { useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Row, State, arr, mono, note, refusalReason, useApi } from '../panel-kit';
import { showDateTime } from '../clock';
import { say } from '../romanian/words';

const TRACES_PATH = '/api/traces';
const QUIET: React.CSSProperties = { color: 'var(--ink-2)', overflowWrap: 'anywhere' };
// Not `route`: the hub writes a fixed 5 ms there. Choosing the agent is what it measures as `classify`.
const STEPS: [string, string][] = [['classify', 'choosing the agent'], ['plugin', 'reading sources'], ['synthesize', 'writing the answer']];
const seconds = (ms: unknown) => (typeof ms === 'number' && Number.isFinite(ms) ? `${(ms / 1000).toFixed(ms < 1000 ? 2 : 1)} s` : '');

function Turn({ turn }: { turn: any }) {
  const [full, setFull] = useState<any>(null);
  const [failed, setFailed] = useState('');
  const read = () => {
    if (full) return;
    setFailed('');
    apiGet(`/api/traces/${encodeURIComponent(turn.id)}`).then(setFull).catch((err) => setFailed(refusalReason(err)));
  };
  const facts: [string, unknown][] = full ? [
    ['came in by', full.channel], ['agent chosen by', full.intent], ['given to', full.route],
    ['agents', arr(full.agents).join(', ')], ['model', full.model],
    ['tokens in / out', `${full.tokens_in || 0} / ${full.tokens_out || 0}`],
    ...STEPS.map(([key, words]): [string, unknown] => [words, seconds(full.timings?.[key])]),
  ] : [];
  return <details onToggle={(event) => { if (event.currentTarget.open) read(); }}>
    <summary>{showDateTime(turn.ts * 1000)} · <span>{turn.text_preview || say('no words kept')}</span>
      <span style={QUIET}> · {arr(turn.agents).join(', ')} · {seconds(turn.total_ms)}</span>{turn.ok === false && <span style={{ color: 'var(--red)' }}> · failed</span>}</summary>
    {failed && <p role="alert" style={{ color: 'var(--amber)' }}>Not read: {failed}</p>}
    {facts.filter(([, value]) => value).map(([name, value]) => <Row key={name}><span>{say(name)}</span>
      <span style={{ ...mono, marginLeft: 'auto', textAlign: 'right', overflowWrap: 'anywhere' }}>{String(value)}</span></Row>)}
  </details>;
}

function List() {
  const { d, e, loading, reload } = useApi(TRACES_PATH + '?limit=50');
  const [said, setSaid] = useState('');
  const turns = e ? [] : arr(d, 'traces');
  // A hub without its recorder answers 200 with the reason beside an empty list.
  const problem = (d as any)?.error;
  const erase = () => apiPost('/api/traces/clear', {}, { admin: true })
    .then(() => { setSaid(say('Erased.')); reload(); })
    .catch((err) => { setSaid(`${say('Not erased:')} ${refusalReason(err)}`); reload(); });
  return <div>
    <State e={e || problem} loading={loading && !d} n={d ? turns.length : undefined} />
    {turns.map((turn) => <Turn key={turn.id} turn={turn} />)}
    {turns.length > 0 && <p style={QUIET}>The newest first, 50 at most, since the hub started. Older ones are in the file above.</p>}
    <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} label="erase the record of all turns" phrase="ERASE"
      prompt="These turns, the history of fourteen days and what waits for a collector go for good. Chats and costs stay. Type ERASE:" onConfirm={erase} />
    {said && <p role="status">{said}</p>}
  </div>;
}

export function RecentTurns() {
  const [opened, setOpened] = useState(false);
  return <details style={note} onToggle={(event) => { if (event.target === event.currentTarget && event.currentTarget.open) setOpened(true); }}>
    <summary>Recent turns</summary>
    {opened && <List />}
  </details>;
}
