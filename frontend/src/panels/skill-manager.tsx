/* H147 — the Skills page: find, open, change, configure, update, install and remove a skill,
   and configure the toolsets, without writing JSON.

   H204: it is the one place to switch a skill or a tool group, for every agent or for one, and to
   see what each reaches (capability-scope.tsx). It has two tabs, Skills and Tools.

   It adds no authority. Each write goes through the route that owned it before this page:
   edits and removals through the atomic batch (skill-editor.tsx), a switch and a pin through
   their own routes, installs through the pinned import (quarantine, then the owner's review)
   or the vendored catalog, a taught procedure through its proposal. */
import React, { useRef, useState } from 'react';
import { Card, Row, State, Tag, actA, arr, asLive, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { readDemoMode } from '../demo-mode';
import { dropNamedOnPage, namedOnPage, navigateHud, useNamedOnPage } from '../hud-routing';
import { TeachProcedureDialog } from '../teach-procedure-dialog';
import { LABEL } from '../theme/type';
import { NewSkill, SkillDetail } from './skill-editor';
import { PIN_PATH, SKILLS_PATH, SWITCH_PATH, originLabel, usageCounts } from './skill-switches';
import { BatchReferences } from './skill-batches';
import { SkillUpdates, UPDATES_PATH } from './skill-updates';
import { LOCK_PATH, SkillLock } from './skill-sites';
import { SkillTaps } from './skills-import';
import { DocumentSkills } from './document-skills';
import { ToolsetsGrid } from './toolsets';
import { BulkSwitches, CapabilityScope, HUB_PATH, WaitingSwitches } from './capability-scope';

const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const H = ({ children }: { children: React.ReactNode }) => (
  <h3 style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '14px 0 5px', fontWeight: 'normal' }}>{children}</h3>
);
const NO_CATEGORY = '\u0000none';

/** Every word of the search is somewhere in the skill's name, description, category, origin or commands. */
export function skillMatches(name: string, skill: any, query: string): boolean {
  const text = [name, skill?.description, skill?.category, originLabel(skill?.usage), ...arr(skill, 'commands').map((c) => (typeof c === 'string' ? c : c?.command || c?.name))]
    .filter(Boolean).join(' ').toLowerCase();
  return query.trim().toLowerCase().split(/\s+/).every((word) => text.includes(word));
}

/* "Learn a skill": the same dialog the chat uses, started from an empty page. The proposal
   waits for the owner's approval like any other. */
function LearnSkill({ demo }: { demo: boolean }) {
  const { d } = useApi('/api/agents');
  const agents = arr(d, 'agents').filter((a) => typeof a?.id === 'string' && a.enabled !== false && a.status !== 'retired' && a.status !== 'disabled');
  const [agent, setAgent] = useState('jarvis');
  const [message, setMessage] = useState<{ text: string } | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [draft] = useState(() => ({ text: '' }));      // one draft per visit: closing keeps what was typed
  return <>
    <select aria-label="agent that learns it" value={agent} onChange={(ev) => setAgent(ev.target.value)} style={inpS}>
      {!agents.some((a) => a.id === agent) && <option value={agent}>{agent}</option>}
      {agents.map((a) => <option key={a.id} value={a.id}>{a.name || a.id}</option>)}
    </select>
    <button type="button" ref={button} className="tool-btn" disabled={demo} onClick={() => setMessage(draft)}>learn a skill</button>
    {message && button.current && <TeachProcedureDialog message={message} agent={agent} opener={button.current} onClose={() => setMessage(null)} />}
  </>;
}

export function SkillManagerPanel() {
  const { d, e, loading, reload } = useApi(SKILLS_PATH);
  const updates = useApi(UPDATES_PATH, true, true);
  const lock = useApi(LOCK_PATH, true, true);
  const hub = useApi(HUB_PATH, true, true);
  const about: any = hub.d;
  const [tab, setTab] = useState<'skills' | 'tools'>('skills');
  const demo = readDemoMode(window.location.search);
  // The address may name one skill (#skill=<name>, from the Ctrl K search, H189): it is listed and opened.
  const [query, setQuery] = useState(() => namedOnPage('skill') || '');
  const [category, setCategory] = useState('');
  const [open, setOpen] = useState(query);
  useNamedOnPage('skill', (name) => { setQuery(name); setCategory(''); setOpen(name); });
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState('');
  const [left, setLeft] = useState<any[]>([]);      // what still names the skill uninstalled last
  const map: Record<string, any> = (d && typeof (d as any).skills === 'object' && (d as any).skills) || {};
  const names = Object.keys(map).sort((a, b) => a.localeCompare(b));
  const categories = [...new Set(names.map((n) => map[n]?.category).filter((c) => typeof c === 'string' && c))].sort();
  const inCategory = (n: string) => !category || (category === NO_CATEGORY ? !map[n]?.category : map[n]?.category === category);
  const shown = names.filter((n) => inCategory(n) && skillMatches(n, map[n], query));
  const held = new Set(arr(updates.d, 'opted_out').map(String));
  const changed = () => { reload(); updates.reload(); lock.reload(); hub.reload(); };

  const post = (key: string, path: string, body: any, done: (r: any) => string) => {
    if (busy) return;
    setBusy(key); setMsg(''); setLeft([]);
    actA(path, body, (r: any) => { setMsg(done(r)); setBusy(''); changed(); },
      (err: any) => { setMsg(`not changed · ${refusalReason(err, String(err?.status || 'error'))}`); setBusy(''); reload(); });
  };
  const flip = (n: string, enabled: boolean) => post(`switch:${n}`, SWITCH_PATH, { skill: n, enabled }, (r) => (
    r?.status === 'pending' ? `${n}: switching it on waits for your approval · task ${r.task_id}`
      : arr(r, 'changed').includes(n) ? `${n} switched ${enabled ? 'on' : 'off'}` : `${n}: nothing changed`));
  const pin = (n: string, pinned: boolean) => post(`pin:${n}`, PIN_PATH, { skill: n, pinned }, (r) => (
    r?.ok === true && r.pinned === pinned ? `${n} ${pinned ? 'pinned' : 'unpinned'}` : `${n}: the hub did not confirm it`));
  const hold = (n: string, folder: string, optedOut: boolean) => post(`hold:${n}`, UPDATES_PATH, { skill: folder, opted_out: optedOut },
    () => `${n}: ${optedOut ? 'updates held' : 'follows its source again'}`);

  return (
    <Card title="SKILLS AND TOOLS" live={asLive(d)} sub={d ? `${names.length} installed${about?.profile ? ` · profile ${about.profile}` : ''}` : null} onReload={changed}>
      {demo && <div role="note" style={META}>The demo sample is on: nothing can be changed here. Exit the demo to manage your skills.</div>}
      <div role="tablist" aria-label="skills or tools" style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
        {(['skills', 'tools'] as const).map((t) => (
          <button key={t} type="button" role="tab" className="tool-btn" aria-selected={tab === t} aria-pressed={tab === t} onClick={() => setTab(t)}>
            {t === 'skills' ? 'Skills' : 'Tools'}</button>))}
      </div>
      {hub.e && !hub.d && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>what waits for approval and what is unused could not be read · {String(hub.e)}</div>}
      <WaitingSwitches rows={about ? about.waiting : undefined} />
      {tab === 'tools' && <ToolsetsGrid demo={demo} hub={about} onChanged={changed} />}
      {tab === 'skills' && <>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <input type="search" aria-label="search installed skills" placeholder="search installed skills" value={query}
          onChange={(ev) => { dropNamedOnPage('skill'); setQuery(ev.target.value); }} style={{ ...inpS, flex: 1, minWidth: 140 }} />
        <select aria-label="category" value={category} onChange={(ev) => { dropNamedOnPage('skill'); setCategory(ev.target.value); }} style={inpS}>
          <option value="">every category</option>
          {categories.map((c) => <option key={c} value={c}>{c}</option>)}
          {names.some((n) => !map[n]?.category) && categories.length > 0 && <option value={NO_CATEGORY}>no category</option>}
        </select>
        <button type="button" className="tool-btn" disabled={demo} aria-pressed={creating} onClick={() => setCreating(!creating)}>new skill</button>
        <LearnSkill demo={demo} />
      </div>
      {creating && <NewSkill demo={demo} onCancel={() => setCreating(false)}
        onCreated={(name) => { setCreating(false); setQuery(''); setCategory(''); setMsg(`${name} created`); setLeft([]); setOpen(name); changed(); }} />}
      {msg && <div role="status" style={{ ...META, color: 'var(--accent-light)', marginTop: 6 }}>{msg}</div>}
      <BatchReferences refs={left} />
      <State e={e} loading={loading && !d} n={names.length} />
      {names.length > 0 && <BulkSwitches demo={demo} unused={about ? about.unused : undefined} days={about?.unused_days || 30} onSwitched={changed}
        shown={shown.map((n) => ({ name: n, off: !!map[n]?.disabled, essential: !!map[n]?.essential }))} />}
      {names.length > 0 && !shown.length && <div style={META}>no installed skill matches</div>}
      {shown.map((n) => {
        const s = map[n] || {};
        const usage = s.usage && typeof s.usage === 'object' ? s.usage : null;
        const from = originLabel(usage);
        const pinned = usage?.pinned === true;
        const expanded = open === n;
        const channels = arr(s, 'disabled_channels');
        const agents = arr(s, 'disabled_agents');
        return (
          <div key={n} data-testid="skill-row">
            <Row>
              <button type="button" className="tool-btn" aria-expanded={expanded} aria-label={`${expanded ? 'close' : 'open'} ${n}`}
                onClick={() => { dropNamedOnPage('skill'); setOpen(expanded ? '' : n); }}><span style={mono}>{n}</span></button>
              {s.category && <Tag>{s.category}</Tag>}
              {from && <Tag>{from}</Tag>}
              {pinned && <Tag c="var(--accent-light)">pinned</Tag>}
              {s.readiness === 'unsupported' && <Tag c="var(--red)">{s.readiness_reason || 'unsupported here'}</Tag>}
              {channels.length > 0 && !s.disabled && <Tag c="var(--amber)">off on {channels.join(', ')}</Tag>}
              {agents.length > 0 && !s.disabled && <Tag c="var(--amber)">off for {agents.join(', ')}</Tag>}
              <span style={{ ...META, flex: 1, minWidth: 120 }}>{String(s.description || '')}</span>
              {s.essential
                ? <span style={META}>always on</span>
                : <label style={{ ...META, display: 'flex', gap: 4, alignItems: 'center' }}>
                    <input type="checkbox" role="switch" aria-label={`${n} is on`} checked={!s.disabled} disabled={demo || !!busy}
                      onChange={(ev) => flip(n, ev.target.checked)} />{s.disabled ? 'off' : 'on'}
                  </label>}
            </Row>
            {expanded && <SkillDetail key={n} name={n} demo={demo} onChanged={changed}
              onRemoved={(reply) => {
                setOpen(''); setMsg(`${n} uninstalled · a copy is kept on the hub`); setLeft(arr(reply, 'references')); changed();
              }}>
              {(view) => <><div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
                {usageCounts(usage) && <span style={META}>{usageCounts(usage)}</span>}
                {(pinned || usage?.pinnable === true) && <button type="button" className="tool-btn" disabled={demo || !!busy}
                  onClick={() => pin(n, !pinned)}>{pinned ? 'unpin' : 'pin'}</button>}
                {usage?.origin === 'import' && <button type="button" className="tool-btn" disabled={demo || !!busy || !updates.d}
                  onClick={() => hold(n, view.folder, !held.has(view.folder))}>{held.has(view.folder) ? 'follow its source again' : 'hold updates'}</button>}
                <button type="button" className="tool-btn" onClick={() => navigateHud('/v2/console/skill-switches')}>switch it off on one channel</button>
              </div>
              <H>WHAT IT REACHES</H>
              <CapabilityScope kind="skill" name={n} demo={demo} waiting={arr(about, 'waiting')} onChanged={changed} showTools /></>}
            </SkillDetail>}
          </div>
        );
      })}

      <H>SKILLS FROM DOCUMENTS</H>
      <DocumentSkills demo={demo} onChanged={changed} />

      <H>UPDATES</H>
      <SkillUpdates demo={demo} api={updates} onChanged={changed} />
      <SkillLock api={lock} />

      <H>FIND NEW SKILLS</H>
      <div style={META}>Preview reads a skill whole and scans it before anything is installed. A skill from outside waits for{' '}
        <button type="button" className="tool-btn" onClick={() => navigateHud('/v2/console/pending-skills')}>your review</button> before it is used.</div>
      <SkillTaps onInstalled={changed} />
      </>}
    </Card>
  );
}
