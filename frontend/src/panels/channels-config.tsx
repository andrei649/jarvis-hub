/* Channels — each messaging channel's settings, edited in the HUD (G21 · H151/H160).

   The hub owns the rules (agents/core/channel_config.py). A secret (the bot token)
   is typed once, stored encrypted by the hub and never shown
   again: the panel only says whether it is set and where. Plain settings
   (allowlists, switches) are stored in the hub's settings. A value set in `.env` wins and is
   changed there; a value the administrator pinned cannot be changed here. A running channel
   keeps the values it was started with: the panel says when a change waits, and "connect now"
   (H017) starts or reopens the channel with it, without a restart. "test" asks the platform who
   the bot is and says which way the connection went (H101: the Telegram proxy or not).
   "delivery check" (H018, H070) sends labelled messages and two files to the owner through the
   running bot and says what Telegram confirmed; it asks once more before it sends. */
import React, { useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { Card, Tag, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { ChannelDeliveriesPanel } from './channel-deliveries';

export const CHANNELS_CONFIG_PATH = '/api/admin/channels/config';

type FieldState = { name: string; label: string; kind: string; secret: boolean; applies: 'now' | 'restart';
  set: boolean; source: 'env' | 'hub' | 'managed' | 'external' | null; editable: boolean; value?: string | null };
type Health = { state?: string; error?: string | null } | null;
type ChannelRow = { id: string; label: string; note: string; running: boolean; health?: Health; fields: FieldState[];
  restart_required: boolean; changed: string[] };

const SOURCE: Record<string, string> = { env: 'set in .env', hub: 'set here', managed: '🔒 managed by your administrator',
  external: 'from your external secret source' };

const why = (err: any) => {
  const body = err?.body;
  if (body && typeof body === 'object') {
    if (body.error === 'invalid_value') return `${body.field || 'a value'} is not valid${typeof body.detail === 'string' ? `: ${body.detail}` : ''}`;
    if (typeof body.detail === 'string') return body.detail;
  }
  return refusalReason(err, String(err?.status || 'error'));
};

function FieldEditor({ channel, field, onChanged }: { channel: string; field: FieldState; onChanged: (msg: string) => void }) {
  const [value, setValue] = useState(field.secret ? '' : (field.value ?? ''));
  const [busy, setBusy] = useState(false);
  const id = `ch-${channel}-${field.name}`;
  const done = (p: Promise<unknown>, msg: string) => {
    setBusy(true);
    p.then(() => { if (field.secret) setValue(''); onChanged(msg); })
      .catch((e: any) => onChanged(`${field.name} not changed · ${why(e)}`))
      .finally(() => setBusy(false));
  };
  const save = () => {
    if (field.secret) {
      const v = value.trim();
      if (!v) return;
      setValue('');   // the typed secret leaves the input at once
      done(apiPut(`/api/admin/channels/${channel}/secret`, { name: field.name, value: v }, { admin: true }), `${field.name} saved`);
      return;
    }
    const v: any = field.kind === 'bool' ? value === '1' : (value === '' ? null : value);
    done(apiPut(`/api/admin/channels/${channel}/config`, { values: { [field.name]: v } }, { admin: true }), `${field.name} saved`);
  };
  const clear = () => done(apiDelete(`/api/admin/channels/${channel}/secret/${field.name}`, { admin: true }), `${field.name} removed`);
  return (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', padding: '3px 0' }}>
      <label htmlFor={id} style={{ fontSize: 'var(--n-fs-meta)', minWidth: 180 }}>{field.label}</label>
      {field.secret ? <Tag c={field.set ? 'var(--green)' : 'var(--ink-2)'}>{field.set ? 'set' : 'not set'}</Tag> : null}
      {field.source && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{SOURCE[field.source] || field.source}</span>}
      {field.editable ? (
        <>
          {field.kind === 'bool'
            ? (
              <select id={id} value={value === '1' ? '1' : '0'} onChange={(e) => setValue(e.target.value)} style={inpS}>
                <option value="0">off</option><option value="1">on</option>
              </select>
            )
            : <input id={id} type={field.secret ? 'password' : 'text'} autoComplete="off" value={value}
                placeholder={field.secret ? (field.set ? 'type to replace' : 'type to set') : ''}
                onChange={(e) => setValue(e.target.value)} style={{ ...inpS, minWidth: 180 }} />}
          <button className="tool-btn" disabled={busy} onClick={save}>save</button>
          {field.secret && field.set && field.source === 'hub' && <button className="tool-btn" disabled={busy} onClick={clear}>remove</button>}
        </>
      ) : !field.secret && field.value ? <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{field.value}</span> : null}
      {field.applies === 'now' && <Tag>applies now</Tag>}
    </div>
  );
}

const HEALTH: Record<string, string> = { healthy: 'connected', retrying: 'connection fails', fatal: 'stopped by an error',
  stopped: 'stopped', idle: 'connecting' };

function State({ row }: { row: ChannelRow }) {
  const state = row.running ? row.health?.state : undefined;
  if (!state) return <Tag c={row.running ? 'var(--green)' : 'var(--ink-2)'}>{row.running ? 'running' : 'not running'}</Tag>;
  const colour = state === 'healthy' ? 'var(--green)' : state === 'retrying' || state === 'fatal' ? 'var(--amber)' : 'var(--ink-2)';
  return <Tag c={colour}>{HEALTH[state] || state}{row.health?.error ? ` · ${row.health.error}` : ''}</Tag>;
}

function trialWords(report: any): string {
  const steps: any[] = Array.isArray(report?.steps) ? report.steps : [];
  if (!steps.length) return 'The hub gave no result.';
  const source = report.mode === 'live' ? '' : ' This was a simulation: the answers did not come from Telegram.';
  return steps.map((s) => `${s.step}: ${s.status}. ${s.detail}`).join(' ') + source;
}

function Connect({ channel, running, onDone }: { channel: string; running: boolean; onDone: (msg: string) => void }) {
  const [busy, setBusy] = useState<'test' | 'start' | 'trial' | null>(null);
  const [asked, setAsked] = useState(false);
  const run = (step: 'test' | 'start', ask: Promise<any>) => {
    setBusy(step);
    ask.then((reply) => {
      const found = step === 'test' ? reply?.test : reply;
      onDone(typeof found?.detail === 'string' ? found.detail : 'The hub gave no result.');
    }).catch((e: any) => onDone(`${step === 'test' ? 'Not tested' : 'Not connected'} · ${why(e)}`))
      .finally(() => setBusy(null));
  };
  const trial = () => {
    if (!asked) { setAsked(true); return; }
    setAsked(false);
    setBusy('trial');
    apiPost(`/api/admin/channels/${channel}/trial`, {}, { admin: true, timeoutMs: 300_000 })
      .then((report: any) => onDone(trialWords(report)))
      .catch((e: any) => onDone(`Delivery not checked · ${why(e)}`))
      .finally(() => setBusy(null));
  };
  return (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', padding: '3px 0' }}>
      <button className="tool-btn" disabled={busy !== null}
        onClick={() => run('test', apiPost(`/api/admin/channels/${channel}/test`, {}, { admin: true }))}>
        {busy === 'test' ? 'testing…' : 'test'}</button>
      <button className="tool-btn" disabled={busy !== null}
        onClick={() => run('start', apiPost(`/api/admin/channels/${channel}/activate`, {}, { admin: true, timeoutMs: 120_000 }))}>
        {busy === 'start' ? 'connecting…' : 'connect now'}</button>
      {running && <button className="tool-btn" disabled={busy !== null} onClick={trial}>
        {busy === 'trial' ? 'checking…' : asked ? 'send 5 messages and 2 files now' : 'delivery check'}</button>}
    </div>
  );
}

export function ChannelsConfigPanel() {
  const { d, e, reload } = useApi(CHANNELS_CONFIG_PATH, true, true);
  const [open, setOpen] = useState<string | null>(null);
  const [receiptsOpen, setReceiptsOpen] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const rows: ChannelRow[] = Array.isArray((d as any)?.channels) ? (d as any).channels : [];
  const waiting = rows.filter((r) => r.restart_required).map((r) => r.label);
  const changed = (msg: string) => { setNote(msg); reload(); };
  return (
    <Card title="CHANNELS" live={d ? 'live' : undefined} onReload={reload}
      sub={d ? `${rows.filter((r) => r.running).length} running of ${rows.length}` : null}>
      {e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>not loaded · {String(e)}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
        Secrets are stored encrypted and never shown again. A value in <span style={mono}>.env</span> wins. A saved change waits until you press connect now, or until Nerva restarts.
      </div>
      {waiting.length > 0 && (
        <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 6 }}>
          Restart Nerva to apply the changes to {waiting.join(', ')} (Console → Admin → Restart / Update), or open it below and press connect now.
        </div>
      )}
      {note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>{note}</div>}
      <ul aria-label="channels" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {rows.map((r) => (
          <li key={r.id} style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <span style={{ fontSize: 'var(--n-fs-meta)' }}>{r.label}</span>
              <State row={r} />
              {r.restart_required && <Tag c="var(--amber)">restart to apply</Tag>}
              <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={open === r.id}
                onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? 'close' : 'configure'}</button>
            </div>
            {open === r.id && (
              <div style={{ marginTop: 4 }}>
                {r.note && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>{r.note}</div>}
                {r.fields.map((f) => <FieldEditor key={`${f.name}:${f.value ?? ""}:${f.set}`} channel={r.id} field={f} onChanged={changed} />)}
                <Connect channel={r.id} running={r.running} onDone={changed} />
              </div>
            )}
          </li>
        ))}
      </ul>
      <button className="tool-btn" aria-expanded={receiptsOpen} aria-controls="channel-delivery-receipts"
        onClick={() => setReceiptsOpen((value) => !value)} style={{ marginTop: 9 }}>
        {receiptsOpen ? 'hide delivery receipts' : 'delivery receipts'}
      </button>
      {receiptsOpen && <div id="channel-delivery-receipts"><ChannelDeliveriesPanel /></div>}
    </Card>
  );
}
