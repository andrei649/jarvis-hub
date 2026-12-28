/* Channels — each messaging channel's settings, edited in the HUD (G21 · H151/H160).

   The hub owns the rules (agents/core/channel_config.py). A secret (the bot token)
   is typed once, stored encrypted by the hub and never shown
   again: the panel only says whether it is set and where. Plain settings
   (allowlists, switches) are stored in the hub's settings. A value set in `.env` wins and is
   changed there; a value the administrator pinned cannot be changed here. A running channel
   keeps the values it was started with: the panel says when a change waits, and "connect now"
   (H017) starts or reopens the channel with it, without a restart. "test" asks the platform who
   the bot is and says which way the connection went (H101: the Telegram proxy or not). The switch of
   a channel (H151) starts or stops it now and is kept for the next start. Each card carries its
   own steps from nothing to a channel that answers (H118), and the Telegram card the people who
   may write (H201, channel-senders.tsx). "who is answered, and when" opens the rules by chat, topic
   and hour (H111, channel-rules.tsx); "voice, skills and detail" says with which personality and skills
   each place is answered and what stands beside the answer (H114, channel-profiles.tsx).
   "delivery check" (H018, H070) sends labelled messages and two files to the owner through the
   running bot and says what Telegram confirmed; it asks once more before it sends. "connection
   check" (H083, H092) checks the formatting and the command menu, cuts the bot's line and watches it
   come back, and pauses and resumes the bot; the owner presses two buttons in the chat. */
import React, { useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { Card, Tag, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { ChannelDeliveriesPanel } from './channel-deliveries';
import { ChannelPackages } from './channel-packages';
import { ChannelProfiles } from './channel-profiles';
import { ChannelRules } from './channel-rules';
import { ChannelSenders } from './channel-senders';

export const CHANNELS_CONFIG_PATH = '/api/admin/channels/config';

type FieldState = { name: string; label: string; kind: string; secret: boolean; applies: 'now' | 'restart';
  set: boolean; source: 'env' | 'hub' | 'managed' | 'external' | null; editable: boolean; value?: string | null };
type Health = { state?: string; error?: string | null } | null;
type ChannelRow = { id: string; label: string; note: string; running: boolean; health?: Health; fields: FieldState[];
  setup?: string[]; switch?: boolean; enabled?: boolean; bot?: string | null;
  restart_required: boolean; changed: string[] };

const SOURCE: Record<string, string> = { env: 'set in .env', hub: 'set here', managed: '🔒 managed by your administrator',
  external: 'from your external secret source' };

/** What is wrong with *value* before it is sent, or null. The hub decides; this saves a trip. */
export function shapeProblem(field: { name: string; kind: string }, value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  if (field.name === 'TELEGRAM_BOT_TOKEN' && !text.startsWith('${') && !/^\d{1,20}:[A-Za-z0-9_-]{32,200}$/.test(text)) {
    return 'That is not a bot token. It is digits, a colon, then 35 letters and digits.';
  }
  if (field.kind === 'proxy' && !text.startsWith('${') && !/^https?:\/\/\S+$/i.test(text)) return 'A proxy address starts with http:// or https://.';
  if (field.kind === 'int_list' && !/^-?\d{1,20}(\s*,\s*-?\d{1,20})*,?$/.test(text)) return 'Numbers only, with commas between them.';
  if (field.kind === 'id' && !/^[1-9]\d{0,19}$/.test(text)) return 'A chat id is one number, for example 123456789.';
  if (field.kind === 'int' && !/^\d{1,9}$/.test(text)) return 'A whole number.';
  return null;
}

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
    const wrong = shapeProblem(field, value);
    if (wrong) { if (field.secret) setValue(''); onChanged(`${field.label} not saved · ${wrong}`); return; }
    if (field.secret) {
      const v = value.trim();
      if (!v) return;
      setValue('');   // the typed secret leaves the input at once
      done(apiPut(`/api/admin/channels/${channel}/secret`, { name: field.name, value: v }, { admin: true }), `${field.name} saved`);
      return;
    }
    // An empty list is a choice of its own (nobody); any other empty field goes back to its default.
    const v: any = field.kind === 'bool' ? value === '1' : (value.trim() === '' && field.kind !== 'list' ? null : value);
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
  stopped: 'stopped', idle: 'connecting', running: 'running' };
/** H100: what a failed connection means, where its short name does not say it. */
const CAUSE: Record<string, string> = { conflict: 'another program reads this bot, or a webhook is set for it',
  unauthorized: 'Telegram does not accept the bot token', network: 'no network', timeout: 'no answer in time',
  device: 'the microphone cannot be opened', not_consented: 'the microphone of this computer is not allowed',
  mic_busy: 'the microphone is used elsewhere', mic_paused: 'the microphone is used elsewhere',
  mic_stopped: 'somebody stopped the microphone', no_wake_word: 'no model here knows any of the wake words',
  not_installed: 'a program for the wake word is not installed' };

function State({ row }: { row: ChannelRow }) {
  const state = row.running ? row.health?.state : undefined;
  // H100: the browser opens its own line, and a microphone is closed on purpose; the channel runs all the same.
  if (row.id === 'web' && state === 'idle') return <Tag c="var(--green)">running · no window open</Tag>;
  if (row.id === 'voice' && state === 'stopped' && row.health?.error) return <Tag c="var(--ink-2)">running · {CAUSE[row.health.error] || row.health.error}</Tag>;
  if (!state) return <Tag c={row.running ? 'var(--green)' : 'var(--ink-2)'}>{row.running ? 'running' : row.switch === false ? 'turned off' : 'not running'}</Tag>;
  const colour = state === 'healthy' || state === 'running' ? 'var(--green)' : state === 'retrying' || state === 'fatal' ? 'var(--amber)' : 'var(--ink-2)';
  return <Tag c={colour}>{HEALTH[state] || state}{row.health?.error ? ` · ${CAUSE[row.health.error] || row.health.error}` : ''}</Tag>;
}

/** Chosen off, in Settings or by a stop that was not confirmed, and still there. */
const lingers = (row: ChannelRow) => row.running && row.switch === false;

/** On and off, now and for the next start. It shows the owner's choice, and on while a channel that
    is chosen off still runs, so that pressing it stops it; State shows how it went. */
function Switch({ row, onDone }: { row: ChannelRow; onDone: (msg: string) => void }) {
  const [busy, setBusy] = useState(false);
  const on = !!row.enabled || lingers(row);
  const flip = () => {
    setBusy(true);
    const ask = on ? apiPost(`/api/admin/channels/${row.id}/deactivate`, {}, { admin: true, timeoutMs: 120_000 })
      : apiPost(`/api/admin/channels/${row.id}/activate`, {}, { admin: true, timeoutMs: 120_000 });
    ask.then((reply: any) => onDone(typeof reply?.detail === 'string' ? reply.detail : 'The hub gave no result.'))
      .catch((e: any) => onDone(`${row.label} not turned ${on ? 'off' : 'on'} · ${why(e)}`))
      .finally(() => setBusy(false));
  };
  return (
    <label style={{ display: 'flex', gap: 5, alignItems: 'center', fontSize: 'var(--n-fs-meta)' }}>
      <input type="checkbox" role="switch" aria-label={`${row.label} is on`} checked={on} disabled={busy} onChange={flip} />
      {busy ? 'one moment…' : on ? 'on' : 'off'}
    </label>
  );
}

type Trial = 'trial' | 'line' | 'voice';
const STEPS_OF = { line: ['rich', 'menu', 'reconnect', 'pause'], voice: ['voice'] };

function trialWords(report: any): string {
  const steps: any[] = Array.isArray(report?.steps) ? report.steps : [];
  if (!steps.length) return 'The hub gave no result.';
  const source = report.mode === 'live' ? '' : ' This was a simulation: the answers did not come from Telegram.';
  return steps.map((s) => `${s.step}: ${s.status}. ${s.detail}`).join(' ') + source;
}

function Connect({ channel, running, onDone, onBot }:
  { channel: string; running: boolean; onDone: (msg: string) => void; onBot: (name: string) => void }) {
  const [busy, setBusy] = useState<'test' | 'start' | Trial | null>(null);
  const [asked, setAsked] = useState<Trial | null>(null);
  const run = (step: 'test' | 'start', ask: Promise<any>) => {
    setBusy(step);
    ask.then((reply) => {
      const found = step === 'test' ? reply?.test : reply;
      const bot = reply?.test?.bot?.username;
      if (typeof bot === 'string' && bot) onBot(bot);
      onDone(typeof found?.detail === 'string' ? found.detail : 'The hub gave no result.');
    }).catch((e: any) => onDone(`${step === 'test' ? 'Not tested' : 'Not connected'} · ${why(e)}`))
      .finally(() => setBusy(null));
  };
  const trial = (which: Trial) => {
    if (asked !== which) { setAsked(which); return; }
    setAsked(null);
    setBusy(which);
    apiPost(`/api/admin/channels/${channel}/trial`, which === 'trial' ? {} : { steps: STEPS_OF[which] },
      { admin: true, timeoutMs: which === 'trial' ? 300_000 : 1_200_000 })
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
      {running && channel === 'telegram' && <button className="tool-btn" disabled={busy !== null} onClick={() => trial('trial')}>
        {busy === 'trial' ? 'checking…' : asked === 'trial' ? 'send 5 messages and 2 files now' : 'delivery check'}</button>}
      {running && channel === 'telegram' && <button className="tool-btn" disabled={busy !== null} onClick={() => trial('line')}>
        {busy === 'line' ? 'open the chat and press the buttons the bot sends…'
          : asked === 'line' ? 'cut the bot off for half a minute now' : 'connection check'}</button>}
      {running && channel === 'telegram' && <button className="tool-btn" disabled={busy !== null} onClick={() => trial('voice')}>
        {busy === 'voice' ? 'record a voice note in the chat with the bot…'
          : asked === 'voice' ? 'the bot asks me for a voice note now' : 'voice check'}</button>}
    </div>
  );
}

export function ChannelsConfigPanel() {
  const { d, e, reload } = useApi(CHANNELS_CONFIG_PATH, true, true);
  const [open, setOpen] = useState<string | null>(null);
  const [receiptsOpen, setReceiptsOpen] = useState(false);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [profilesOpen, setProfilesOpen] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [bot, setBot] = useState('');     // the @name the last test found, for a pairing link
  const rows: ChannelRow[] = Array.isArray((d as any)?.channels) ? (d as any).channels : [];
  const waiting = rows.filter((r) => r.restart_required && !lingers(r)).map((r) => r.label);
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
      {rows.filter(lingers).map((r) => (
        <div key={r.id} role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 6 }}>
          {r.label} is turned off but still runs. Press its switch to stop it now; the next start leaves it out.
        </div>
      ))}
      {note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>{note}</div>}
      <ul aria-label="channels" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {rows.map((r) => (
          <li key={r.id} style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <span style={{ fontSize: 'var(--n-fs-meta)' }}>{r.label}</span>
              <State row={r} />
              {r.bot && <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>@{r.bot}</span>}
              {typeof r.enabled === 'boolean' && <Switch row={r} onDone={changed} />}
              {r.restart_required && <Tag c="var(--amber)">restart to apply</Tag>}
              <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={open === r.id}
                onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? 'close' : 'configure'}</button>
            </div>
            {open === r.id && (
              <div style={{ marginTop: 4 }}>
                {r.note && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>{r.note}</div>}
                {!!r.setup?.length && (
                  <ol aria-label={`set up ${r.label}`} style={{ margin: '0 0 6px', paddingLeft: 20, fontSize: 'var(--n-fs-meta)' }}>
                    {r.setup.map((step) => <li key={step}>{step}</li>)}
                  </ol>
                )}
                {r.fields.map((f) => <FieldEditor key={`${f.name}:${f.value ?? ""}:${f.set}`} channel={r.id} field={f} onChanged={changed} />)}
                <Connect channel={r.id} running={r.running} onDone={changed} onBot={setBot} />
                {r.id === 'telegram' && <ChannelSenders channel={r.id} bot={r.bot || bot || null} />}
              </div>
            )}
          </li>
        ))}
      </ul>
      <ChannelPackages />
      <button className="tool-btn" aria-expanded={rulesOpen} aria-controls="channel-rules"
        onClick={() => setRulesOpen((value) => !value)} style={{ marginTop: 9, marginRight: 6 }}>
        {rulesOpen ? 'hide who is answered' : 'who is answered, and when'}
      </button>
      <button className="tool-btn" aria-expanded={profilesOpen} aria-controls="channel-profiles"
        onClick={() => setProfilesOpen((value) => !value)} style={{ marginTop: 9, marginRight: 6 }}>
        {profilesOpen ? 'hide voice, skills and detail' : 'voice, skills and detail'}
      </button>
      <button className="tool-btn" aria-expanded={receiptsOpen} aria-controls="channel-delivery-receipts"
        onClick={() => setReceiptsOpen((value) => !value)} style={{ marginTop: 9 }}>
        {receiptsOpen ? 'hide delivery receipts' : 'delivery receipts'}
      </button>
      {rulesOpen && <div id="channel-rules"><ChannelRules /></div>}
      {profilesOpen && <div id="channel-profiles"><ChannelProfiles /></div>}
      {receiptsOpen && <div id="channel-delivery-receipts"><ChannelDeliveriesPanel /></div>}
    </Card>
  );
}
