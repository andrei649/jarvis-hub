/* H147 — the installed toolsets as a grid, each with the drawer that configures it.

   GET /api/tools/toolsets says what each group does, which of its tools this hub has and
   where it is configured. The drawer edits those settings with the control their kind calls
   for (PUT /api/admin/settings/{category}), sets the providers behind the group with the
   Integrations card (key, test, consent, choice), and names what only the hub's .env sets.
   H204: each group has a switch for every agent, and its drawer says which agent is offered it. */
import React, { useState } from 'react';
import { Row, SaidLine, Tag, actA, arr, inpS, mono, note as noteS, notDone, refusalReason, useApi, type Said } from '../panel-kit';
import { apiPut } from '../api/client';
import { navigateHud } from '../hud-routing';
import { CONSOLE_PANELS } from '../console-routes';
import { INTEGRATIONS_PATH, IntegrationDetail, type Integration } from './integrations';
import { CapabilityScope, TOOLSET_SWITCH_PATH, switched } from './capability-scope';

export const TOOLSETS_PATH = '/api/tools/toolsets';
export const SETTINGS_PATH = '/api/admin/settings';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

function Control({ row, value, onChange }: { row: any; value: any; onChange: (value: any) => void }) {
  const label = String(row.label || row.key);
  switch (row.kind) {
    case 'toggle': return <input type="checkbox" aria-label={label} checked={!!value} onChange={(ev) => onChange(ev.target.checked)} />;
    case 'select': return <select aria-label={label} value={value ?? ''} onChange={(ev) => onChange(ev.target.value)} style={inpS}>
      {arr(row.opts).map((o) => <option key={String(o)} value={String(o)}>{String(o)}</option>)}</select>;
    case 'number': case 'slider': return <input type="number" aria-label={label} value={value ?? ''} style={{ ...inpS, width: 90 }}
      onChange={(ev) => onChange(ev.target.value === '' ? '' : Number(ev.target.value))} />;
    default: return <input aria-label={label} value={value == null ? '' : String(value)} onChange={(ev) => onChange(ev.target.value)}
      style={{ ...inpS, minWidth: 180 }} />;
  }
}

function CategorySettings({ category, keys, demo, onSaved }: { category: string; keys: string[]; demo: boolean; onSaved?: () => void }) {
  const { d, e, reload } = useApi(`${SETTINGS_PATH}/${category}`, true, true);
  const [edits, setEdits] = useState<Record<string, any>>({});
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const rows = arr(d, category).filter((r) => keys.includes(r.key)).sort((a, b) => keys.indexOf(a.key) - keys.indexOf(b.key));
  const changed = rows.filter((r) => r.key in edits && edits[r.key] !== r.value);
  const save = () => {
    const values = Object.fromEntries(changed.map((r) => [r.key, edits[r.key]]));
    setBusy(true); setMsg(null);
    apiPut(`${SETTINGS_PATH}/${category}`, { values }, { admin: true })
      .then(() => { setEdits({}); setMsg({ ok: true, text: 'saved' }); reload(); onSaved?.(); })
      .catch((err: any) => {
        const details = arr(err?.body, 'details').map((x) => (typeof x === 'string' ? x : x?.message || x?.msg || '')).filter(Boolean);
        setMsg({ ok: false, text: `not saved · ${details.join(' · ') || refusalReason(err, String(err?.status || 'error'))}` });
      })
      .finally(() => setBusy(false));
  };
  if (e) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>its settings could not be read · {String(e)}</div>;
  return <>
    {rows.map((r) => (
      <Row key={r.key}>
        <span style={{ flex: 1, minWidth: 0, fontSize: 'var(--n-fs-meta)' }}>{String(r.label || r.key)}</span>
        {r.managed || r.written_by || r.overlay
          ? <span style={META}>{String(r.overlay ? r.in_effect : r.value)} · {r.managed ? 'managed by your administrator' : r.written_by ? `change it in ${r.written_by}` : 'set by the posture'}</span>
          : <Control row={r} value={r.key in edits ? edits[r.key] : r.value} onChange={(v) => setEdits((cur) => ({ ...cur, [r.key]: v }))} />}
      </Row>
    ))}
    {rows.length > 0 && <button type="button" className="tool-btn" disabled={demo || busy || !changed.length} onClick={save}
      aria-label={`save ${category} settings`}>save</button>}
    {msg && <div role={msg.ok ? 'status' : 'alert'} style={{ ...META, color: msg.ok ? 'var(--green)' : 'var(--amber)' }}>{msg.text}</div>}
  </>;
}

function Providers({ kind }: { kind: string }) {
  const { d, e, reload } = useApi(INTEGRATIONS_PATH, true, true);
  const [open, setOpen] = useState('');
  const rows: Integration[] = arr(d, 'integrations').filter((r) => r.kind === kind);
  if (e) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>its providers could not be read · {String(e)}</div>;
  return <>{rows.map((r) => (
    <div key={r.id}>
      <Row>
        <span style={{ fontSize: 'var(--n-fs-meta)' }}>{r.display_name}</span>
        <Tag c={r.selected ? 'var(--green)' : 'var(--ink-2)'}>{r.selected ? 'in use' : r.key.set ? 'key set' : 'not set up'}</Tag>
        <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={open === r.id}
          aria-label={`configure ${r.display_name}`} onClick={() => setOpen(open === r.id ? '' : r.id)}>{open === r.id ? 'close' : 'configure'}</button>
      </Row>
      {open === r.id && <IntegrationDetail item={r} onChanged={reload} />}
    </div>
  ))}</>;
}

function ToolsetDrawer({ row, demo, waiting, onChanged }: { row: any; demo: boolean; waiting: any[]; onChanged: () => void }) {
  const categories = [...new Set(arr(row, 'settings').map((s) => s.category as string))];
  const env = arr(row, 'env');
  const pages = arr(row, 'pages').map((id) => CONSOLE_PANELS.find((p) => p.id === id)).filter(Boolean);
  const nothing = !categories.length && !row.integrations && !env.length && !pages.length;
  return (
    <section aria-label={`configure ${row.label}`} style={{ gridColumn: '1 / -1', padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4 }}>
      {arr(row, 'tools').map((t) => (
        <Row key={t.name}>
          <span style={mono}>{t.name}</span>
          <Tag c={t.available ? 'var(--green)' : 'var(--ink-2)'}>{t.available ? 'available' : 'not available'}</Tag>
          {t.approval && <Tag>asks for your approval</Tag>}
        </Row>
      ))}
      {row.integrations && !demo && <Providers kind={row.integrations} />}
      {categories.map((c) => (
        <CategorySettings key={c} category={c} demo={demo} keys={arr(row, 'settings').filter((s) => s.category === c).map((s) => s.key)} />
      ))}
      {env.length > 0 && <div style={{ ...META, marginTop: 6 }}>
        Set in the hub’s .env and read when it starts:
        {env.map((v) => <div key={v.name}><span style={mono}>{v.name}</span> · {v.set ? 'set' : 'not set'}</div>)}
      </div>}
      {pages.length > 0 && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
        {pages.map((p) => <button type="button" key={p!.id} className="tool-btn" onClick={() => navigateHud(`/v2/console/${p!.id}`)}>open {p!.label}</button>)}
      </div>}
      {nothing && <div style={META}>there is nothing to configure</div>}
      <CapabilityScope kind="toolset" name={row.id} demo={demo} waiting={waiting} onChanged={onChanged} />
    </section>
  );
}

export function ToolsetsGrid({ demo = false, hub, onChanged }: { demo?: boolean; hub?: any; onChanged?: () => void }) {
  const { d, e, loading, reload } = useApi(TOOLSETS_PATH, true, true);
  const [open, setOpen] = useState('');
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const changed = () => { reload(); onChanged?.(); };
  const waiting = arr(hub, 'waiting').filter((w) => w.kind === 'toolset');
  const flip = (row: any, enabled: boolean) => {
    setBusy(true); setSaid(null);
    actA(TOOLSET_SWITCH_PATH, { toolsets: [row.id], enabled },
      (answer: any) => { setSaid({ text: switched(answer, enabled, 'every agent') }); setBusy(false); changed(); },
      (err: any) => { setSaid({ bad: true, text: notDone('not switched', err) }); setBusy(false); changed(); });
  };
  const rows = arr(d, 'toolsets');
  if (e) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>the toolsets could not be read · {String(e)}</div>;
  if (!d) return <div style={META}>{loading ? 'loading…' : ''}</div>;
  return <>
    {(d as any).wired === false && <div style={{ ...META, color: 'var(--amber)' }}>this hub has no tool server running, so no toolset is available</div>}
    {(d as any).switches_readable === false && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>which groups are switched off could not be read, so no agent is offered a tool of them. The hub’s log has the reason.</div>}
    {hub?.tool_loop === false && <section aria-label="tools in a chat" style={{ marginBottom: 8 }}>
      <div style={{ ...META, color: 'var(--amber)' }}>Agents use no tool in a chat while this is off, whatever is switched on below:</div>
      <CategorySettings category="llm" keys={['tool_loop_enabled']} demo={demo} onSaved={changed} /></section>}
    <SaidLine said={said} />
    <div style={{ display: 'grid', gap: 6, gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))', marginTop: 4 }}>
      {rows.map((r) => (
        <React.Fragment key={r.id}>
          <div data-testid={`toolset-${r.id}`} style={{ padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4 }}>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <b style={{ fontSize: 'var(--n-fs-meta)' }}>{r.label}</b>
              <Tag c={r.available ? 'var(--green)' : 'var(--ink-2)'}>
                {r.available ? 'available' : arr(r, 'tools').some((t) => t.available) ? 'partly available' : 'not available'}</Tag>
            </div>
            <div style={{ ...META, margin: '4px 0' }}>{r.about}</div>
            <label style={{ ...META, display: 'flex', gap: 4, alignItems: 'center', marginBottom: 4 }}>
              <input type="checkbox" role="switch" aria-label={`${r.label} is on`} checked={r.enabled === true} disabled={demo || busy || typeof r.enabled !== 'boolean'}
                onChange={(ev) => flip(r, ev.target.checked)} />
              {r.enabled === true ? 'on' : r.enabled === false ? 'off' : 'not known'}
              {arr(r, 'off_for').length > 0 && r.enabled && <Tag c="var(--amber)">off for {arr(r, 'off_for').join(', ')}</Tag>}
              {waiting.some((w) => !w.stale && !w.agent && arr(w, 'names').includes(r.id)) && <Tag c="var(--amber)">waits for your approval</Tag>}
            </label>
            <button type="button" className="tool-btn" aria-expanded={open === r.id} aria-label={`${open === r.id ? 'close' : 'configure'} toolset ${r.label}`}
              onClick={() => setOpen(open === r.id ? '' : r.id)}>{open === r.id ? 'close' : 'configure'}</button>
          </div>
          {open === r.id && <ToolsetDrawer row={r} demo={demo} waiting={waiting} onChanged={changed} />}
        </React.Fragment>
      ))}
    </div>
  </>;
}
