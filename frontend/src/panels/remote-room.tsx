/* A room of another hub that this hub is a member of (H658, agents/core/room_relay.py).

   What is said there is asked for while this is open, from the moment this hub joined, and is kept nowhere here. The
   other hub answers with the numbers of its room, so a message that is missing or comes twice is an error and not a gap
   nobody sees. When it takes the membership back, what was read stays on the screen until it is closed, and says so. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { showDateTime } from '../clock';
import { inpS, note as noteS, refusalReason } from '../panel-kit';

export type Said = { seq: number; prev: number; at?: number; from: { kind: 'agent' | 'member' | 'person'; name: string; you?: boolean }; text: string; answers?: number; cut?: boolean };

const WAIT_SECONDS = 15;
const RETRY_MS = 5000;
/** After these the other hub has no more to say to this one. */
const OVER = ['membership_revoked', 'link_revoked', 'link_needs_invitation', 'room_reauthorization_required', 'room_gone', 'permission_denied', 'unknown_link'];
const WHY: Record<string, string> = {
  transport_failed: 'the other hub does not answer; trying again',
  response_unverified: 'the answer was not signed by the other hub; trying again',
  out_of_order: 'a message is missing or came out of its order; trying again',
  room_went_back: 'the room there is older than what you read here: close it and open it again',
  ops_budget_exhausted: 'asked too often this hour; it goes on by itself',
  call_budget_exhausted: 'you have written as often as you may within an hour',
  called_too_often: 'asked too often within a minute; try again in a minute',
  kill_switch_engaged: 'stopped by the kill switch',
  room_not_authority: 'another hub holds this room now', room_fenced: 'another hub holds this room now',
  handed_over: 'the room is on its way to another hub', holder_unconfirmed: 'the room takes no messages now',
  permission_denied: 'the other hub did not allow this',
};
const REVOKED = 'the other hub took this membership back; nothing more comes from it';
const wordsFor = (reason: string) => (OVER.includes(reason) && reason !== 'permission_denied' ? REVOKED : WHY[reason] || reason);
const eventId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, '0')).join('');

export function RemoteRoom({ link, name, read, write, onClose }: { link: string; name: string; read: boolean; write: boolean; onClose: () => void }) {
  const [said, setSaid] = useState<Said[]>([]);
  const [problem, setProblem] = useState('');
  const [missed, setMissed] = useState(false);
  const [over, setOver] = useState(false);
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState('');
  // The number a message goes under, kept until the other hub has it: sent again it is one message.
  const event = useRef({ text: '', id: '' });
  const path = `/api/room-peers/links/${encodeURIComponent(link)}/messages`;

  useEffect(() => {
    if (!read) return undefined;
    let open = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let after = 0;
    let first = true;
    const step = () => {
      apiGet(`${path}?after=${after}&wait=${first ? 0 : WAIT_SECONDS}`, { admin: true })
        .then((page: any) => {
          if (!open) return;
          first = false;
          const rows: Said[] = Array.isArray(page?.said) ? page.said : [];
          if (rows.length) { after = rows[rows.length - 1].seq; setSaid((was) => [...was, ...rows]); }
          if (page?.missed) setMissed(true);
          setProblem('');
          timer = setTimeout(step, 0);
        })
        .catch((err: any) => {
          if (!open) return;
          const reason = refusalReason(err, 'transport_failed');
          setProblem(reason);
          if (OVER.includes(reason)) setOver(true);
          else if (reason !== 'room_went_back') timer = setTimeout(step, RETRY_MS);
        });
    };
    step();
    return () => { open = false; clearTimeout(timer); };
  }, [path, read]);

  const send = () => {
    const words = text.trim();
    if (!words || sending) return;
    if (event.current.text !== words) event.current = { text: words, id: eventId() };
    setSending(true); setSent('');
    apiPost(path, { text: words, client_event_id: event.current.id }, { admin: true })
      .then(() => { event.current = { text: '', id: '' }; setText(''); setSent(read ? '' : 'delivered'); })
      .catch((err: any) => {
        const reason = refusalReason(err, 'transport_failed');
        if (OVER.includes(reason)) { setOver(true); setProblem(reason); }
        setSent(`not sent · ${reason === 'transport_failed' ? 'the other hub does not answer; send it again' : wordsFor(reason)}`);
      })
      .finally(() => setSending(false));
  };
  const who = (row: Said) => (row.from.you ? 'you' : row.from.kind === 'person' ? 'someone at that hub' : row.from.name || 'the hub');

  return (
    <section aria-label={`Room ${name}`} style={{ flexBasis: '100%', background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, ...noteS }}>
        <span style={{ color: 'var(--ink-2)' }}>What is said there since this hub joined. Nothing of it is kept here.</span>
        <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={onClose}>close</button>
      </div>
      {missed && <div role="note" style={{ ...noteS, color: 'var(--amber)' }}>The room keeps its newest messages; some older ones are gone.</div>}
      {read && <ol aria-label="messages" style={{ listStyle: 'none', margin: 0, padding: 0, maxHeight: 320, overflowY: 'auto' }}>
        {said.map((row) => {
          const asked = row.answers ? said.find((other) => other.seq === row.answers) : undefined;
          return (
            <li key={row.seq} style={{ padding: '3px 0', fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere', whiteSpace: 'pre-wrap' }}>
              <b title={row.at ? showDateTime(row.at * 1000) : undefined}>{who(row)}</b>
              {asked && <span style={{ color: 'var(--ink-2)' }}> to “{asked.text.length > 40 ? `${asked.text.slice(0, 40)}…` : asked.text}”</span>}
              {': '}{row.text}{row.cut && <span style={{ color: 'var(--amber)' }}> [the rest of this message is not shown]</span>}
            </li>);
        })}
      </ol>}
      {problem && <div role="status" style={{ ...noteS, color: 'var(--amber)' }}>{wordsFor(problem)}</div>}
      {write && !over && <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <input aria-label={`Write in ${name}`} value={text} onChange={(ev) => setText(ev.target.value)} maxLength={16000}
          onKeyDown={(ev) => { if (ev.key === 'Enter') send(); }} style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={send} disabled={!text.trim() || sending}>send</button>
      </div>}
      {sent && <div role="status" style={{ ...noteS, color: 'var(--ink-2)' }}>{sent}</div>}
    </section>
  );
}
