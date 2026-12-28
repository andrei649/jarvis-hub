/* H409: outbound webhooks, the second half of the WEBHOOKS card. The owner registers an address
   and the events it hears; the hub then sends each of them there as one signed POST.

   The signing secret is on screen once, after "add" and after "new secret", and lives only in
   this component's state. No second one is made while it is shown. Deleting asks first; so does a
   new secret, because the old one ends at once. "test" sends a real webhook.ping and shows what
   the receiver answered. When nothing may be sent (the emergency stop, a spent budget, the approval
   mode, safe mode) a line says so and why. */
import React, { useState } from 'react';
import { say } from '../romanian/words';
import { apiDelete, apiGet, apiPatch, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Card, Row, State, Tag, arr, asLive, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { LABEL } from '../theme/type';
import { showDateTime } from '../clock';

export const OUTBOUND_PATH = '/api/outbound-webhooks';

type Delivery = {
  id: string; event: string; state: string; attempts: number; max_attempts: number; created_at: number;
  next_at?: number | null; status?: number | null; detail?: string;
};

const when = (seconds: unknown): string => showDateTime(Number(seconds) * 1000) || '';

/** One delivery in a line: "waiting · tool.completed · try 1 of 5 · HTTP 503 · …". */
export function deliveryLine(row: Delivery): string {
  const parts = [say(row.state), row.event];
  if (row.attempts) parts.push(`try ${row.attempts} of ${row.max_attempts}`);
  if (row.status) parts.push(`HTTP ${row.status}`);
  if (row.detail && row.state !== 'delivered') parts.push(say(row.detail));
  if (row.next_at && row.attempts) parts.push(`next try ${when(row.next_at)}`);
  return parts.join(' · ');
}

export function OutboundWebhooks() {
  const list = useApi(OUTBOUND_PATH, true, true);
  const hooks = arr(list.d, 'webhooks');
  const events = arr(list.d, 'events');
  const [url, setUrl] = useState('');
  const [name, setName] = useState('');
  const [chosen, setChosen] = useState<string[]>([]);
  const [made, setMade] = useState<any>(null);
  const [note, setNote] = useState('');
  const [held, setHeld] = useState('');              // the row (or "new") whose call is on its way
  const [open, setOpen] = useState('');
  const [log, setLog] = useState<Delivery[] | null>(null);

  const choose = (event: string) =>
    setChosen((old) => (old.includes(event) ? old.filter((one) => one !== event) : [...old, event]));
  // Every call ends with a fresh list, whatever the hub said: a row deleted elsewhere goes too.
  const call = (key: string, work: Promise<any>, done: (reply: any) => void): Promise<void | false> => {
    setHeld(key);
    return work.then((reply) => { setNote(''); done(reply); })
      .catch((err: any): false => { setNote(`refused · ${refusalReason(err)}`); return false; })
      .finally(() => { setHeld(''); list.reload(); });
  };
    const add = () => {
    if (!url.trim() || !chosen.length) {
      setNote('enter an address and choose at least one event');
      return;
    }
    void call('new', apiPost(OUTBOUND_PATH, { url: url.trim(), name: name.trim(), events: chosen }, { admin: true }),
      (row) => { setMade(row); setUrl(''); setName(''); setChosen([]); });
  };
  const show = (hook: any) => {
    if (open === hook.id) { setOpen(''); return; }
    setOpen(hook.id);
    setLog(null);
    apiGet(`/api/outbound-webhooks/${encodeURIComponent(hook.id)}/deliveries`, { admin: true })
      .then((reply: any) => setLog(arr(reply, 'deliveries')))
      .catch((err: any) => { setOpen(''); setNote(`refused · ${refusalReason(err)}`); });
  };
  const test = (hook: any) => {
    void call(hook.id, apiPost(`/api/outbound-webhooks/${encodeURIComponent(hook.id)}/test`, {}, { admin: true, timeoutMs: 30_000 }),
      (reply) => setNote(`${hook.name}: ${reply?.delivery ? deliveryLine(reply.delivery)
        : `nothing sent · ${say(String(reply?.hold_text || ''))}`}`));
  };

  return (
    <Card title="Outbound webhooks" sub="signed events, sent to your address" live={asLive(list.d)}>
      <div style={{ ...noteS, color: 'var(--ink-2)', marginBottom: 6 }}>
        When something you choose happens, Nerva posts it as signed JSON: names, states and ids, never what was said.
        Up to five tries; a redirect is not followed.
      </div>
      {list.d?.hold_text ? (
        <div role="status" data-testid="outbound-hold" style={{ ...noteS, color: 'var(--amber)', marginBottom: 6 }}>
          {`nothing is sent now · ${say(String(list.d.hold_text))}`}
        </div>
      ) : null}
      {made && (
        <div role="group" aria-label="the signing secret of the outbound webhook" data-testid="outbound-reveal"
          style={{ border: '1px solid var(--amber)', borderRadius: 4, padding: 8, marginBottom: 8 }}>
          <div role="alert" style={{ ...noteS, color: 'var(--amber)', marginBottom: 4 }}>
            Save this now. The signing secret is shown once and never again.
          </div>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>{made.name}</span>
            <code data-testid="outbound-secret" style={{ ...mono, overflowWrap: 'anywhere' }}>{made.signing_secret}</code>
          </Row>
          <div style={{ ...noteS, color: 'var(--ink-2)', margin: '4px 0 6px' }}>
            The receiver checks the X-Signature-256 header: sha256= and the HMAC-SHA256 of the raw body with this secret.
          </div>
          <button className="tool-btn" onClick={() => setMade(null)}>I have saved it</button>
        </div>
      )}
      <div style={{ display: 'grid', gap: 4, marginBottom: 8 }}>
        <input aria-label="outbound address" placeholder="https://ci.example.com/nerva" value={url} maxLength={2048}
          onChange={(e) => setUrl(e.target.value)} style={inpS} />
        <input aria-label="outbound name" placeholder="name (empty: the host)" value={name} maxLength={80}
          onChange={(e) => setName(e.target.value)} style={inpS} />
        <fieldset style={{ border: 0, padding: 0, margin: 0, display: 'grid', gap: 2 }}>
          <legend style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>send when</legend>
          {events.map((one: any) => (
            <label key={one.event} style={noteS}>
              <input type="checkbox" checked={chosen.includes(one.event)} onChange={() => choose(one.event)} aria-label={one.event} />
              {' '}<span style={mono}>{one.event}</span> {say(String(one.about || ''))}
              {one.carries_command_text ? <Tag c="var(--amber)">command text</Tag> : null}
            </label>
          ))}
        </fieldset>
        <span><button className="tool-btn" disabled={!!held || !!made} onClick={add}
          title={made ? 'save the signing secret first' : undefined}>add webhook</button>
          {' '}<button className="tool-btn" onClick={list.reload} aria-label="read the outbound webhooks again">look again</button></span>
      </div>
      {note && <div role="status" data-testid="outbound-note" style={{ ...noteS, color: 'var(--amber)', marginBottom: 6 }}>{note}</div>}
      <State e={list.e} loading={list.loading && !list.d} n={hooks.length} />
      {hooks.map((hook: any) => (
        <div key={hook.id}>
          <Row>
            <button className="tool-btn" aria-expanded={open === hook.id} style={{ ...noteS, textAlign: 'left' }}
              onClick={() => show(hook)}>{hook.name}</button>
            <span style={{ ...mono, overflowWrap: 'anywhere' }}>{hook.url}</span>
            <Tag c={hook.enabled ? 'var(--green)' : 'var(--amber)'}>{hook.enabled ? 'on' : 'off'}</Tag>
            {hook.readable === false && <Tag c="var(--amber)">address or secret unreadable</Tag>}
            <Tag>{`${hook.delivered} delivered`}</Tag>
            {hook.failed ? <Tag c="var(--red)">{`${hook.failed} failed`}</Tag> : null}
            {hook.waiting ? <Tag>{`${hook.waiting} waiting`}</Tag> : null}
            {hook.dropped ? <Tag c="var(--amber)">{`${hook.dropped} left out`}</Tag> : null}
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
              <button className="tool-btn" disabled={!!held || !hook.enabled} onClick={() => test(hook)}
                aria-label={`test ${hook.name}`}>test</button>
              <button className="tool-btn" disabled={!!held} aria-label={`${hook.enabled ? 'switch off' : 'switch on'} ${hook.name}`}
                onClick={() => void call(hook.id, apiPatch(`/api/outbound-webhooks/${encodeURIComponent(hook.id)}`, { enabled: !hook.enabled }, { admin: true }), () => {})}>
                {hook.enabled ? 'switch off' : 'switch on'}
              </button>
              <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="new secret" ariaLabel={`new secret for ${hook.name}`}
                armedLabel="end the old one" confirmAriaLabel={`end the old secret of ${hook.name}`} disabled={!!held || !!made}
                onConfirm={() => call(hook.id, apiPost(`/api/outbound-webhooks/${encodeURIComponent(hook.id)}/rotate`, {}, { admin: true }), setMade)} />
              <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="delete" ariaLabel={`delete ${hook.name}`} armedLabel="delete for good"
                confirmAriaLabel={`delete ${hook.name} for good`} disabled={!!held}
                onConfirm={() => call(hook.id, apiDelete(`/api/outbound-webhooks/${encodeURIComponent(hook.id)}`, { admin: true }), () => {})} />
            </span>
          </Row>
          {open === hook.id && (
            <div style={{ ...noteS, color: 'var(--ink-2)', padding: '2px 0 8px 8px' }}>
              <div style={mono}>{arr(hook, 'events').join(', ')}</div>
              {log === null ? <div>reading…</div> : log.length === 0 ? <div>nothing sent yet</div>
                : log.map((row) => <div key={row.id}>{when(row.created_at)} · {deliveryLine(row)}</div>)}
            </div>
          )}
        </div>
      ))}
    </Card>
  );
}
