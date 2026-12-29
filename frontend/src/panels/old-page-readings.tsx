/* Three readings that only the first page of Nerva (HUD v1) had, each drawn inside the panel it
   belongs to: who is stopped and why (KILL-SWITCH), what the guardrails did since the hub
   started (SECURITY POSTURE), and the names found in the owner's messages (KNOWLEDGE GRAPH). */
import React, { useState } from 'react';
import { Row, State, Tag, arr, inpS, mono, note, useApi } from '../panel-kit';
import { showDate, showDateTime } from '../clock';
import { say } from '../romanian/words';

const small: React.CSSProperties = { ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflowWrap: 'anywhere' };
const count = (value: unknown) => (typeof value === 'number' ? value.toLocaleString('en-US') : say('not measured'));

/** The scopes that are stopped, for the owner. The public state says only how many they are. */
export function HaltedScopes() {
  const { d, e } = useApi('/api/security/kill-switch/details', true, true);
  if (e) return <Row><span role="note" style={{ ...small, color: 'var(--amber)' }}>Who is stopped, and why, was not read: {e}</span></Row>;
  const halted = (d as any)?.halted;
  if (!halted || typeof halted !== 'object') return null;
  return <>{Object.entries(halted).map(([scope, stop]: [string, any]) => <Row key={scope}>
    <span style={small}>{scope === 'global' ? <>all agents</> : <span style={mono}>{scope}</span>} · {stop?.reason || say('no reason given')}
      {typeof stop?.at === 'number' && <> · since {showDateTime(stop.at * 1000)}</>}</span>
  </Row>)}</>;
}

/** Live counters of the guardrails and of the refused addresses. What was not counted says so. */
export function GuardrailActivity() {
  const { d, e } = useApi('/security/status');
  const rails = (d as any)?.guardrails;
  const refused = (d as any)?.ssrf?.blocked_requests;
  if (e) return <Row><span role="note" style={{ ...small, color: 'var(--amber)' }}>What the guardrails did was not read: {e}</span></Row>;
  if (!rails) return null;
  const scanners = Object.entries((d as any).scanners || {}) as [string, any][];
  return <section aria-label="Since the hub started">
    {rails.available === false ? <Row><span style={{ ...small, color: 'var(--amber)' }}>The guardrails are not running, so nothing is scanned.</span></Row>
      : rails.available === true && <Row><span style={small}>{count(rails.scans)} texts scanned since the hub started: {count(rails.findings)} findings, {count(rails.warn_count)} warned about, {count(rails.redact_count)} masked, {count(rails.block_count)} blocked</span></Row>}
    {scanners.map(([name, one]) => <Row key={name}><span style={mono}>{name}</span>
      <span style={{ ...small, marginLeft: 'auto' }}>{count(one?.patterns)} patterns · found: {count(one?.findings)}</span></Row>)}
    {typeof refused === 'number' && <Row><span style={small}>{count(refused)} web addresses refused since then</span></Row>}
  </section>;
}

function Names() {
  const [draft, setDraft] = useState('');
  const [find, setFind] = useState('');
  const { d, e, loading } = useApi(`/api/memory/entities?limit=50&q=${encodeURIComponent(find)}`);
  const names = e ? [] : arr(d, 'entities');
  const all = (d as any)?.stats?.entities;
  return <div>
    <p style={small}>Words with a capital letter in your messages, counted on this computer. They are not facts; the graph above is.</p>
    <form style={{ display: 'flex', gap: 6 }} onSubmit={(event) => { event.preventDefault(); setFind(draft.trim()); }}>
      <input aria-label="Find a name" placeholder="Find a name" value={draft} maxLength={200} onChange={(event) => setDraft(event.target.value)} style={{ ...inpS, flex: 1, minWidth: 0 }} />
      <button className="tool-btn" type="submit">find</button>
    </form>
    <State e={e || (d as any)?.error} loading={loading && !d} n={d ? names.length : undefined} />
    {names.map((one: any) => <Row key={one.name}><span style={{ overflowWrap: 'anywhere' }}>{one.name}</span>
      <span style={{ ...small, marginLeft: 'auto', textAlign: 'right' }}>{one.type && one.type !== 'unknown' && <Tag>{one.type}</Tag>} {one.mentions}×
        {typeof one.last_seen === 'number' && <> · last {showDate(one.last_seen * 1000)}</>}</span></Row>)}
    {typeof all === 'number' && all > names.length && <p style={small}>{names.length} of {all} names shown, the most often used first.</p>}
  </div>;
}

export function NamesInMessages() {
  const [opened, setOpened] = useState(false);
  return <details style={{ ...note, marginTop: 8 }} onToggle={(event) => { if (event.currentTarget.open) setOpened(true); }}>
    <summary>Names in your messages</summary>
    {opened && <Names />}
  </details>;
}
