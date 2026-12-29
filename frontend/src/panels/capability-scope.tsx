/* H204 — what one skill or one tool group reaches, beside its switch: the tools, who serves them,
   what is still to be set up, and for each agent whether it is offered in a turn and why not.

   GET /api/capabilities/hub/scope asks the hub's own turn code, so this page has no rule of its own.
   Off for one agent counts from its next call. On waits for the owner's approval, and until that has
   run the row still says off. */
import React, { useState } from 'react';
import { Row, SaidLine, Tag, actA, arr, inpS, mono, note as noteS, notDone, useApi, type Said } from '../panel-kit';
import { navigateHud } from '../hud-routing';
import { openDecisionsCard } from '../docket/links';
import { INSPECTOR_VIEWS, VIEW_LABELS } from './inspector';

export const HUB_PATH = '/api/capabilities/hub';
export const SCOPE_PATH = '/api/capabilities/hub/scope';
export const TOOLSET_SWITCH_PATH = '/api/capabilities/toolsets/switch';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
export type Kind = 'skill' | 'toolset';

/** What the hub answered to a switch, in words: applied, waiting for a yes, or nothing to do. */
export function switched(answer: any, enabled: boolean, who: string): string {
  if (answer?.status === 'pending') return `switching on ${arr(answer, 'pending').join(', ')} for ${who} waits for your approval · task ${answer.task_id}`;
  const changed = arr(answer, 'changed');
  const parts = [changed.length ? `switched ${enabled ? 'on' : 'off'} for ${who}: ${changed.join(', ')}` : 'nothing changed'];
  if (arr(answer, 'used_since').length) parts.push(`used meanwhile, left on: ${arr(answer, 'used_since').join(', ')}`);
  if (arr(answer, 'unstorable').length) parts.push(`could not be stored: ${arr(answer, 'unstorable').join(', ')}`);
  if (arr(answer, 'missing').length) parts.push(`not installed: ${arr(answer, 'missing').join(', ')}`);
  return parts.join(' · ');
}

/* `brief` in a tool group's drawer, which lists every service with its key above. */
function Provider({ row, brief }: { row: any; brief: boolean }) {
  const services = arr(row, 'providers').filter((service) => !brief || service.in_use);
  return <div style={{ marginBottom: 4 }}>
    <div style={META}><b>{row.label}</b> · done by {row.served_by}</div>
    {services.map((service) => (
      <Row key={service.id || service.name}>
        <span style={{ fontSize: 'var(--n-fs-meta)' }}>{service.name}</span>
        <Tag c={service.in_use ? 'var(--green)' : 'var(--ink-2)'}>{service.in_use ? 'in use' : service.set_up ? 'key set' : 'not set up'}</Tag>
        {service.host && <span style={{ ...META, ...mono }}>{service.host}</span>}
        {service.problem && <span style={{ ...META, color: 'var(--amber)' }}>{service.problem}</span>}
      </Row>
    ))}
    {!brief && services.length > 0 && <button type="button" className="tool-btn" onClick={() => navigateHud('/v2/console/integrations')}>set up a provider</button>}
  </div>;
}

export function CapabilityScope({ kind, name, demo, waiting = [], onChanged, showTools = false }: {
  kind: Kind; name: string; demo: boolean; waiting?: any[]; onChanged: () => void; showTools?: boolean }) {
  const [view, setView] = useState('owner');
  const { d, e, loading, reload } = useApi(`${SCOPE_PATH}?kind=${kind}&name=${encodeURIComponent(name)}&view=${encodeURIComponent(view)}`, true, true);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const scope: any = d;

  const flip = (agent: any, enabled: boolean) => {
    setBusy(true); setSaid(null);
    actA(kind === 'skill' ? '/api/skills/switch' : TOOLSET_SWITCH_PATH,
      { ...(kind === 'skill' ? { skill: name } : { toolsets: [name] }), enabled, agent: agent.id },
      (answer: any) => { setSaid({ text: switched(answer, enabled, agent.name) }); setBusy(false); reload(); onChanged(); },
      (err: any) => { setSaid({ bad: true, text: notDone('not switched', err) }); setBusy(false); reload(); });
  };

  if (e && !scope) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>what it reaches could not be read · {String(e)}</div>;
  if (!scope) return <div style={META}>{loading ? 'reading what it reaches…' : ''}</div>;
  const offFor = new Set(arr(scope, 'off_for'));
  const asked = new Set(waiting.filter((w) => w.kind === kind && !w.stale && arr(w, 'names').includes(name)).map((w) => w.agent || '*'));
  return (
    <section aria-label={`what ${name} reaches`} style={{ marginTop: 6 }}>
      {e && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>not read again · {String(e)}; this is the last answer</div>}
      {showTools && (arr(scope, 'tools').length
        ? arr(scope, 'tools').map((tool) => <Row key={tool.name}>
            <span style={mono}>{tool.name}</span>
            <Tag c={tool.available ? 'var(--green)' : 'var(--ink-2)'}>{tool.available ? 'available' : 'not available'}</Tag>
            {tool.approval && <Tag>asks for your approval</Tag>}
          </Row>)
        : <div style={META}>it names no tool that it needs</div>)}
      {arr(scope, 'provider').map((row) => <Provider key={row.toolset} row={row} brief={kind === 'toolset'} />)}
      {arr(scope, 'needs').map((need) => <div key={need.tool} style={{ ...META, color: 'var(--amber)' }}><span style={mono}>{need.tool}</span> · {need.text}</div>)}
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', margin: '6px 0' }}>
        <span style={META}>offered in a turn of</span>
        <select aria-label={`whose turn, for ${name}`} value={view} onChange={(ev) => setView(ev.target.value)} style={inpS}>
          {INSPECTOR_VIEWS.map((v) => <option key={v} value={v}>{VIEW_LABELS[v] || v}</option>)}
        </select>
        {loading && <span style={META}>reading…</span>}
      </div>
      {arr(scope, 'agents').map((agent) => {
        const off = offFor.has(agent.id);
        const waits = asked.has(agent.id) || asked.has('*');
        return <Row key={agent.id}>
          <span style={{ fontSize: 'var(--n-fs-meta)', minWidth: 80 }}>{agent.name}</span>
          <Tag c={agent.offered === 'all' ? 'var(--green)' : agent.offered === 'some' ? 'var(--amber)' : 'var(--ink-2)'}>
            {agent.offered === 'all' ? 'offered' : agent.offered === 'some' ? 'partly offered' : 'not offered'}</Tag>
          {agent.local_only && <Tag>answers only on this computer</Tag>}
          {waits && (off || scope.off_everywhere) && <Tag c="var(--amber)">waits for your approval</Tag>}
          <span style={{ ...META, flex: 1, minWidth: 120 }}>
            {arr(agent, 'reasons').map((r) => `${arr(r, 'tools').length ? `${arr(r, 'tools').join(', ')}: ` : ''}${r.why}`).join(' · ')}</span>
          {!scope.essential && <button type="button" className="tool-btn" disabled={demo || busy || scope.off_everywhere || (off && waits)}
            aria-label={`switch ${name} ${off ? 'on' : 'off'} for ${agent.name}`} onClick={() => flip(agent, off)}>{off ? 'switch on' : 'switch off'}</button>}
        </Row>;
      })}
      {scope.off_everywhere && <div style={META}>it is off for every agent: switch it on for every agent first, then off for those that should not have it</div>}
      {arr(scope, 'off_on').length > 0 && <div style={META}>it is also off on {arr(scope, 'off_on').join(', ')}</div>}
      <SaidLine said={said} />
    </section>
  );
}

/** What waits for a yes, each with everything it names: a card of many shows only the first ones. */
export function WaitingSwitches({ rows }: { rows: any[] | null | undefined }) {
  if (rows === null) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>the switches that wait for your approval could not be read</div>;
  return <>{(rows || []).map((w) => (
    <div key={w.task_id} data-testid="waiting-switch" style={{ ...META, color: 'var(--amber)', margin: '4px 0' }}>
      task {w.task_id} · {w.stale ? 'out of date: a switch changed since, so approving it does nothing. Ask again.' : 'waits for your approval'} · switch on {arr(w, 'names').join(', ')} for {w.agent || (w.channel ? `the channel ${w.channel}` : 'every agent')}{' '}
      <button type="button" className="tool-btn" onClick={() => openDecisionsCard(w.task_id)}>open the approvals</button>
    </div>
  ))}</>;
}

/** Every skill of a list, or the ones nobody used, switched with one request that names them all. */
export function BulkSwitches({ shown, unused, days, demo, onSwitched }: {
  shown: { name: string; off: boolean; essential: boolean }[]; unused: string[] | null | undefined; days: number; demo: boolean;
  onSwitched: () => void }) {
  const [picked, setPicked] = useState<{ names: string[]; enabled: boolean; idle: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const on = shown.filter((s) => !s.essential && !s.off).map((s) => s.name);
  const off = shown.filter((s) => !s.essential && s.off).map((s) => s.name);
  const idle = unused || [];
  const send = () => {
    if (!picked) return;
    setBusy(true); setSaid(null);
    actA('/api/skills/switch', { skills: picked.names, enabled: picked.enabled, ...(picked.idle ? { unused_days: days } : {}) },
      (answer: any) => { setSaid({ text: switched(answer, picked.enabled, 'every agent') }); setPicked(null); setBusy(false); onSwitched(); },
      (err: any) => { setSaid({ bad: true, text: notDone('not switched', err) }); setBusy(false); onSwitched(); });
  };
  return <div style={{ margin: '6px 0' }}>
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      <button type="button" className="tool-btn" disabled={demo || busy || !on.length} onClick={() => setPicked({ names: on, enabled: false, idle: false })}>switch off all shown ({on.length})</button>
      <button type="button" className="tool-btn" disabled={demo || busy || !off.length} onClick={() => setPicked({ names: off, enabled: true, idle: false })}>switch on all shown ({off.length})</button>
      <button type="button" className="tool-btn" disabled={demo || busy || !idle.length} onClick={() => setPicked({ names: idle, enabled: false, idle: true })}>switch off the unused ({idle.length})</button>
      {unused === null && <span style={{ ...META, color: 'var(--amber)' }}>how often the skills were used could not be read</span>}
    </div>
    {picked && <div role="group" aria-label="skills to switch" style={{ marginTop: 6, padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4 }}>
      <div style={META}>{picked.idle ? `Neither run nor opened in ${days} days, not pinned. ` : ''}
        {picked.enabled ? 'They are switched on for every agent and channel after you approve one request.' : 'They stay installed, and no agent is told about them.'}</div>
      <div style={{ ...META, ...mono, margin: '6px 0' }}>{picked.names.join(', ')}</div>
      <button type="button" className="tool-btn" disabled={busy} onClick={send}>{picked.enabled ? `ask to switch on these ${picked.names.length}` : `switch off these ${picked.names.length}`}</button>{' '}
      <button type="button" className="tool-btn" disabled={busy} onClick={() => setPicked(null)}>leave them</button>
    </div>}
    <SaidLine said={said} />
  </div>;
}
