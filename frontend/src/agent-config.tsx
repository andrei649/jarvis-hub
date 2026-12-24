/* H260 — one agent's own model and on/off switch, in its Dossier: what it runs with on every
   surface (chat, Telegram, jobs, …), who set each value, and whether the surface has its own
   or inherits it. Backed by agents/core/agent_overrides.py:

     GET /api/admin/agents/{id}/config     every surface: enabled, model, source, route
     PUT /api/admin/agents/{id}            {updates: {model|enabled: value|null}, channel}

   null takes the value away, so the wider one is inherited again. The hub validates the model
   (installed, permitted, on the agent's approved list) and says in words why it refused. */
import React, { useEffect, useState } from 'react';
import { apiGet, apiPut, getAdminToken } from './api/client';
import { rosterRefusal } from './agent-roster';
import { MONO } from './theme/type';

const field = { background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 5, fontFamily: 'var(--n-font-ui)', fontSize: 'var(--n-fs-meta)' };
const small = { fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

/** The hub's refusal of a settings change, in words: its own detail where it gave one. */
export function configRefusal(err: any): string {
  const detail = err?.body?.detail;
  return typeof detail === 'string' && detail ? `not saved: ${detail}` : rosterRefusal(err);
}

/** What an administrator pinned for this agent (H498): "llm_policy: local · tools: none". */
function pinnedWords(fields: Record<string, unknown>): string {
  return Object.entries(fields).map(([name, value]) => `${name}: ${Array.isArray(value) ? value.join(', ') || 'none' : value}`).join(' · ');
}

/** Who set a value, and that it is inherited where the surface has none of its own. */
export function whoSet(row: any, what: 'enabled' | 'model', words: Record<string, string>): string {
  const source = row[`${what}_source`];
  const inherited = row[`${what}_inherited`] && source !== 'default' && source !== 'policy';
  return (words[source] || source || '') + (inherited ? ' · inherited' : '');
}

export function AgentConfig({ id, onChanged = undefined }: { id: string; onChanged?: () => void }) {
  // An admin route: loaded at once when the HUD holds an admin token, else on request.
  const [open, setOpen] = useState(() => !!getAdminToken());
  const [view, setView] = useState<any>(null);
  const [place, setPlace] = useState('');
  const [model, setModel] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const path = '/api/admin/agents/' + encodeURIComponent(id);
  useEffect(() => {
    setView(null); setPlace(''); setModel(''); setNote(''); setError('');
    if (!open) return;
    let alive = true;
    apiGet<any>(path + '/config', { admin: true })
      .then((r) => { if (alive) setView(r); })
      .catch((e) => { if (alive) setError(configRefusal(e)); });
    return () => { alive = false; };
  }, [open, id]);
  if (!open) return <button className="tool-btn" onClick={() => setOpen(true)}>Show settings</button>;
  if (!view) return error ? <div role="alert" style={{ ...small, color: 'var(--amber)' }}>{error}</div> : <div style={small}>Loading…</div>;

  const words = view.sources || {};
  const surfaces = view.surfaces || [];
  const row = surfaces.find((r: any) => r.surface === place);
  const own = row ? row.own : view.own;
  const where = row ? row.title : 'every surface';
  const save = (updates: Record<string, unknown>, said: string) => {
    if (busy) return;
    setBusy(true); setError(''); setNote('');
    apiPut<any>(path, { updates, channel: place }, { admin: true })
      .then((r) => { setView(r.settings); setModel(''); setNote(`${said} · ${where} · kept across restarts`); onChanged?.(); })
      .catch((e) => setError(configRefusal(e)))
      .finally(() => setBusy(false));
  };
  return (
    <div className="agent-config" style={{ display: 'grid', gap: 8 }}>
      {view.problem && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>{view.problem}</div>}
      <label style={small}>Set for{' '}
        <select aria-label="Set for" value={place} onChange={(ev) => { setPlace(ev.target.value); setModel(''); setNote(''); setError(''); }} style={field}>
          <option value="">every surface</option>
          {surfaces.map((r: any) => <option key={r.surface} value={r.surface}>{r.title}</option>)}
        </select>
      </label>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        {view.always_on
          ? <span style={small}>Always on: every turn no other agent takes goes to this agent.</span>
          : <>
            <button className="tool-btn" disabled={busy || own.enabled === true} onClick={() => save({ enabled: true }, 'on')}>Turn on</button>
            <button className="tool-btn" disabled={busy || own.enabled === false} onClick={() => save({ enabled: false }, 'off')}>Turn off</button>
            {own.enabled != null && <button className="tool-btn" disabled={busy} onClick={() => save({ enabled: null }, 'on/off inherited')}>Inherit on/off</button>}
          </>}
      </div>
      {(!row || row.takes_model) && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        <input aria-label="Model" value={model} maxLength={300} placeholder={own.model || 'provider:model — inherited now'}
          onChange={(ev) => setModel(ev.target.value)} onKeyDown={(ev) => { if (ev.key === 'Enter' && model.trim()) save({ model: model.trim() }, 'model saved'); }}
          style={{ ...field, ...MONO, flex: 1, minWidth: 180 }} />
        <button className="tool-btn" disabled={busy || !model.trim()} onClick={() => save({ model: model.trim() }, 'model saved')}>Save model</button>
        {own.model && <button className="tool-btn" disabled={busy} onClick={() => save({ model: null }, 'model inherited')}>Inherit model</button>}
      </div>}
      {view.approved_models?.length > 0 && <div style={small}>Approved models: <span style={MONO}>{view.approved_models.join(', ')}</span></div>}
      {view.managed && <div style={small}>🔒 managed by your administrator ({view.managed.source}): <span style={MONO}>{pinnedWords(view.managed.fields)}</span></div>}
      {note && <div role="status" style={{ ...small, color: 'var(--green)' }}>{note}</div>}
      {error && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>{error}</div>}
      <table aria-label={`Settings of ${id} on every surface`} style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--n-fs-meta)' }}>
        <thead><tr>{['Surface', 'State', 'Model'].map((h) => <th key={h} scope="col" style={{ textAlign: 'left', color: 'var(--ink-2)', fontWeight: 400 }}>{h}</th>)}</tr></thead>
        <tbody>
          {surfaces.map((r: any) => (
            <tr key={r.surface} data-surface={r.surface} style={{ borderTop: '1px solid var(--panel-line)', verticalAlign: 'top' }}>
              <th scope="row" style={{ textAlign: 'left', fontWeight: 400, padding: '4px 6px 4px 0' }}>{r.title}</th>
              <td style={{ padding: '4px 6px 4px 0' }}>{r.enabled ? 'on' : 'off'}<div style={small}>{whoSet(r, 'enabled', words)}</div></td>
              <td style={{ padding: '4px 0', overflowWrap: 'anywhere' }}>
                {!r.takes_model ? <span style={small}>asks no model</span> : <>
                  <span style={MONO}>{r.chosen || r.model || 'none'}</span>{r.leaves_machine ? ' · leaves this machine' : ''}
                  <div style={small}>{whoSet(r, 'model', words)}</div>
                  {r.problem && <div style={{ ...small, color: 'var(--amber)' }}>{r.problem}</div>}
                </>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
