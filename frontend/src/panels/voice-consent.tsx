/* VOICE CONSENT — which voices can sound like a person, and which of them the owner agreed to
   (H525; GET/POST /api/permissions/voices, POST /api/permissions/{id}/revoke).

   Every voice this hub knows is listed with what it is: a stock voice needs nothing. Any other is spoken only with
   a consent for exactly that voice. "Ask for consent" files a card and nothing else; the card is answered in the
   Decision Inbox, where the voice is shown whole. Revoke ends it with the next sentence. A consent names the
   recording, model or program it is for, so a changed one asks again.

   The switch above this list (voice.persona_voice_consent) stops all of them at once; while it is off nothing can
   be asked for, and the list says so. */
import React, { useState } from 'react';
import { useApi, arr, mono, note as noteS, act, actA, Row, State, Tag } from '../panel-kit';
import { showDateTime } from '../clock';

const VOICES_PATH = '/api/permissions/voices';
const IS = { stock: 'stock voice', cloning: 'cloned or persona voice', unclassified: 'not classified' };

const quiet = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const stamp = (v) => (typeof v === 'number' && isFinite(v) ? showDateTime(v * 1000) : '—');
const said = (err) => (err && err.body && (err.body.message || err.body.reason || err.body.detail)) || `error ${(err && err.status) || ''}`.trim();

function standing(v) {
  if (v.capability === 'stock') return ['no consent needed', 'var(--ink-2)'];
  if (v.allowed) return ['consented', 'var(--green)'];
  if (v.waiting_task != null) return [`card #${v.waiting_task} waits in the Decision Inbox`, 'var(--amber)'];
  return ['not spoken', 'var(--amber)'];
}

export function VoiceConsent() {
  const [typed, setTyped] = useState('');
  const [also, setAlso] = useState('');
  const { d, e, loading, reload } = useApi(also ? `${VOICES_PATH}?voice=${encodeURIComponent(also)}` : VOICES_PATH, true, true);
  const [note, setNote] = useState(null);
  const voices = arr(d, 'voices');
  const history = arr(d, 'history');
  const settled = (text) => { setNote({ text }); reload(); };

  const ask = (v) => actA(VOICES_PATH, { voice: v.selector, key: v.key },
    (reply) => settled(`Card #${reply.task_id} waits in the Decision Inbox. ${v.voice} is not spoken until you approve it.`),
    (err) => setNote({ bad: true, text: `No card was filed: ${said(err)}` }));
  const revoke = (h) => act(`/api/permissions/${encodeURIComponent(h.id)}/revoke`, {},
    () => settled(`Revoked. ${h.voice} is not spoken any more.`),
    (err) => setNote({ bad: true, text: `Not revoked: ${said(err)}` }));

  return (
    <section aria-label="Consent for each voice" style={{ marginTop: 10 }}>
      <div style={{ fontWeight: 600 }}>Consent for each voice</div>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && d.switch === false && <div role="status" style={{ ...quiet, color: 'var(--amber)' }}>
        The switch above is off: only stock voices are spoken, and no consent can be asked for.</div>}
      {voices.map((v) => {
        const [text, color] = standing(v);
        return <Row key={v.selector}>
          <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>
            <code style={{ ...mono, color: 'var(--accent-light)' }}>{v.voice}</code>
            <span style={quiet}> · {IS[v.capability] || v.capability} · {v.why}{v.source ? ` · ${v.source}` : ''}</span>
          </span>
          <Tag c={color}>{text}</Tag>
          {v.key && !v.allowed && v.waiting_task == null && d.switch === true
            && <button className="tool-btn" aria-label={`Ask for consent to ${v.voice}`} onClick={() => ask(v)}>ask for consent</button>}
        </Row>;
      })}
      {d && <form style={{ display: 'flex', gap: 6, marginTop: 4 }} onSubmit={(ev) => { ev.preventDefault(); setAlso(typed.trim()); }}>
        <input aria-label="another voice" placeholder="another voice, for example elevenlabs:<voice id>" maxLength={200}
          value={typed} onChange={(ev) => setTyped(ev.target.value)} style={{ flex: 1, minWidth: 0, ...mono }} />
        <button className="tool-btn" type="submit">look up</button>
      </form>}
      {history.length > 0 && <div style={{ ...quiet, marginTop: 6 }}>Consents so far</div>}
      {history.map((h) => (
        <Row key={h.id}>
          <Tag c={h.status === 'active' ? 'var(--green)' : 'var(--ink-2)'}>{h.status}</Tag>
          <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>
            <code style={mono}>{h.voice}</code>
            <span style={quiet}> · {h.source} · given by {h.granted_by} {stamp(h.granted_at)}
              {h.ended_at ? ` · ended by ${h.ended_by || 'nobody recorded'} ${stamp(h.ended_at)}` : ''}</span>
          </span>
          {h.status === 'active' && <button className="tool-btn" aria-label={`Revoke the consent to ${h.voice}`} onClick={() => revoke(h)}>revoke</button>}
        </Row>
      ))}
      {note && <div role="alert" style={{ ...quiet, color: note.bad ? 'var(--amber)' : 'var(--ink-2)', marginTop: 6 }}>{note.text}</div>}
    </section>
  );
}
