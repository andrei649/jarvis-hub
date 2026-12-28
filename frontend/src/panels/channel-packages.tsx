/* The messengers that extension packages add (H091), below the channels of Nerva on the Channels card.

   A package's messenger is off until the owner turns it on here or with `nerva channels enable`; the hub
   decides what that needs (agents/core/channels/packages.py) and says what is missing. A key is typed once,
   goes to the one address the row names, and is never shown again. Nothing is drawn while no activated
   extension adds one. */
import React, { useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { Tag, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { ChannelSenders } from './channel-senders';

export const CHANNEL_PACKAGES_PATH = '/api/admin/channels/packages';

type Key = { name: string; label: string; required: boolean; set: boolean };
type Row = { id: string; extension: string; version: string; label: string; host: string; poll_seconds: number;
  keys: Key[]; on: boolean; running: boolean; health?: { state?: string } | null; why?: string | null };

const small = { fontSize: 'var(--n-fs-meta)' };
const STATE: Record<string, string> = { healthy: 'connected', retrying: 'does not get through', fatal: 'stopped by an error',
  idle: 'connecting', stopped: 'stopped' };
const why = (err: any) => (typeof err?.body?.detail === 'string' ? err.body.detail : refusalReason(err, String(err?.status || 'error')));

function KeyField({ row, item, onDone }: { row: Row; item: Key; onDone: (msg: string) => void }) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const id = `pkg-${row.id}-${item.name}`;
  const run = (ask: Promise<unknown>, done: string) => {
    setBusy(true);
    ask.then(() => onDone(`${item.label} ${done}`)).catch((e: any) => onDone(`${item.label} not changed · ${why(e)}`))
      .finally(() => setBusy(false));
  };
  const save = () => {
    const typed = value.trim();
    if (!typed) return;
    setValue('');       // the typed key leaves the input at once
    run(apiPut(`/api/admin/channels/packages/${row.id}/secret`, { name: item.name, value: typed }, { admin: true }), 'saved');
  };
  return (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', padding: '3px 0' }}>
      <label htmlFor={id} style={{ ...small, minWidth: 180 }}>{item.label}{item.required ? '' : ' (optional)'}</label>
      <Tag c={item.set ? 'var(--green)' : 'var(--ink-2)'}>{item.set ? 'set' : 'not set'}</Tag>
      <input id={id} type="password" autoComplete="off" value={value} placeholder={item.set ? 'type to replace' : 'type to set'}
        onChange={(e) => setValue(e.target.value)} style={{ ...inpS, minWidth: 180 }} />
      <button className="tool-btn" disabled={busy} onClick={save}>save</button>
      {item.set && <button className="tool-btn" disabled={busy}
        onClick={() => run(apiDelete(`/api/admin/channels/packages/${row.id}/secret/${item.name}`, { admin: true }), 'removed')}>remove</button>}
    </div>
  );
}

function Switch({ row, onDone }: { row: Row; onDone: (msg: string) => void }) {
  const [busy, setBusy] = useState(false);
  const flip = () => {
    setBusy(true);
    const ask = row.on ? apiPost(`/api/admin/channels/packages/${row.id}/disable`, {}, { admin: true, timeoutMs: 120_000 })
      : apiPost(`/api/admin/channels/packages/${row.id}/enable`, {}, { admin: true, timeoutMs: 120_000 });
    ask.then((reply: any) => onDone(typeof reply?.detail === 'string' ? reply.detail : 'The hub gave no result.'))
      .catch((e: any) => onDone(`${row.label} not turned ${row.on ? 'off' : 'on'} · ${why(e)}`))
      .finally(() => setBusy(false));
  };
  return (
    <label style={{ display: 'flex', gap: 5, alignItems: 'center', ...small }}>
      <input type="checkbox" role="switch" aria-label={`${row.label} is on`} checked={row.on} disabled={busy} onChange={flip} />
      {busy ? 'one moment…' : row.on ? 'on' : 'off'}
    </label>
  );
}

export function ChannelPackages() {
  const { d, reload } = useApi(CHANNEL_PACKAGES_PATH, true, true);
  const [open, setOpen] = useState<string | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const listed = (d as any)?.channels;
  const rows: Row[] = Array.isArray(listed) ? listed.filter((row: any) => typeof row?.id === 'string' && Array.isArray(row.keys)) : [];
  if (!rows.length) return null;
  const done = (msg: string) => { setSaid(msg); reload(); };
  return (
    <section aria-label="messengers from extensions" style={{ marginTop: 9 }}>
      <div style={{ ...small, color: 'var(--ink-2)' }}>From extensions you activated. Each one is off until you turn it on.</div>
      {said && <div role="status" style={{ ...small, color: 'var(--ink-2)' }}>{said}</div>}
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {rows.map((row) => (
          <li key={row.id} style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span style={small}>{row.label}</span>
              {row.on && <Tag c={row.health?.state === 'healthy' ? 'var(--green)' : 'var(--amber)'}>
                {STATE[row.health?.state || ''] || 'not running'}{row.why ? ` · ${row.why}` : ''}</Tag>}
              <Switch row={row} onDone={done} />
              <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={open === row.id} aria-label={`configure ${row.label}`}
                onClick={() => setOpen(open === row.id ? null : row.id)}>{open === row.id ? 'close' : 'configure'}</button>
            </div>
            {open === row.id && (
              <div style={{ marginTop: 4 }}>
                <div style={{ ...small, color: 'var(--ink-2)' }}>
                  Added by the extension {row.extension} {row.version}. While it is on, Nerva asks <span style={mono}>{row.host}</span> for
                  messages every {row.poll_seconds} seconds and sends the answers there. The keys go to that address only.
                </div>
                {row.keys.map((item) => <KeyField key={`${item.name}:${item.set}`} row={row} item={item} onDone={done} />)}
                <ChannelSenders channel={row.id} links={false} />
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
