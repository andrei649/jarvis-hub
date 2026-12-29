/* Who may write to a channel, on the channel's own card (H201), and the rows the Pairing page
   shows for every channel. The hub decides who is heard (agents/core/channels/pairing.py); `heard`
   and `allowlisted` come from it. The owner id list of the card is asked before a pairing, so a
   sender can be approved and not heard, or revoked and still heard: the row says which.
   "pair a phone" (H118) makes a link that works once. It is a live credential until then: it is
   shown from the answer that made it, never read again, and cleared when it is revoked. */
import React, { useState } from 'react';
import { apiPost } from '../api/client';
import { SaidLine, Tag, mono, refusalReason, useApi, type Said } from '../panel-kit';

type Sender = { channel: string; sender_id?: string; id?: string; name?: string; status?: string;
  heard?: boolean; allowlisted?: boolean };
type Action = 'approve' | 'reject' | 'block' | 'unpair';

/* H051: the store writes "allowed"; 'paired' is accepted too so an older reply still reads as approved. */
export const senderApproved = (status?: string) => status === 'allowed' || status === 'paired';
const idOf = (s: Sender) => String(s.sender_id || s.id || '');
const small = { fontSize: 'var(--n-fs-meta)' };
const quiet = { ...small, color: 'var(--ink-2)' };

/** Whether being approved, or not, is what decides if this sender is heard. */
function exception(s: Sender): string {
  if (s.allowlisted) return 'always heard: in the owner ids';
  if (senderApproved(s.status) && s.heard === false) return 'not heard: not in the owner ids';
  return '';
}

export function SenderRows({ senders, decide, showChannel = false }:
  { senders: Sender[]; decide: (s: Sender, action: Action) => void; showChannel?: boolean }) {
  return (
    <ul aria-label="senders" style={{ listStyle: 'none', margin: 0, padding: 0, maxHeight: 280, overflow: 'auto' }}>
      {senders.map((s) => {
        const status = s.status || 'pending';
        const approved = senderApproved(status);
        const id = idOf(s);
        const undo = status === 'pending' ? 'reject' : 'unpair';
        const said = exception(s);
        return (
          <li key={`${s.channel}:${id}`} className="n-row" style={{ flexWrap: 'wrap' }}>
            {s.name && s.name !== id && <span style={small}>{s.name}</span>}
            <span style={mono}>{id}</span>
            {showChannel && <Tag>{s.channel}</Tag>}
            <Tag c={approved ? 'var(--green)' : status === 'blocked' ? 'var(--red)' : 'var(--amber)'}>{status}</Tag>
            {said && <span style={{ ...small, color: 'var(--amber)' }}>{said}</span>}
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
              {!approved && <button className="tool-btn" title="approve" aria-label={`approve ${id}`} onClick={() => decide(s, 'approve')}>✓</button>}
              {status !== 'blocked' && <button className="tool-btn" title="block" aria-label={`block ${id}`} onClick={() => decide(s, 'block')}>⛔</button>}
              {/* reject only drops a pending record; an approved or blocked sender is revoked with unpair. */}
              <button className="tool-btn" title={undo} aria-label={`${undo} ${id}`} onClick={() => decide(s, undo)}>✕</button>
            </span>
          </li>
        );
      })}
    </ul>
  );
}

const DONE: Record<Action, string> = { approve: 'approved', reject: 'rejected; they can ask again',
  block: 'blocked', unpair: 'revoked; they can ask again' };

/** What the hub did, and what it means when the decision is not what settles it. */
export function decided(id: string, action: Action, reply: any): Said {
  const took = `${id} ${DONE[action]}`;
  if (reply?.rejected === false || reply?.unpaired === false) return { text: `${id} was not changed: the list was out of date`, bad: true };
  if (action !== 'approve' && reply?.heard) {
    return { text: `${took}, but the bot still answers them${reply.allowlisted ? ': their id is in the owner ids. Take it out there and press connect now' : ': pairing is switched off on this hub'}.`, bad: true };
  }
  if (action === 'approve' && reply?.heard === false) {
    return { text: `${took}, but the bot does not answer them: owner ids are set and theirs is not one. Add it there, or empty the list, and press connect now.`, bad: true };
  }
  return { text: `${took}${reply?.audited === false ? ' · not audited' : ''}` };
}

export function PairLink({ link }: { link: any }) {
  const [copied, setCopied] = useState('');
  const text = String(link.url || link.token || '');
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied('copied'); } catch { setCopied('not copied; select the text'); }
  };
  return (
    <div style={{ ...small, marginTop: 6, wordBreak: 'break-all' }}>
      <div style={{ ...mono, color: 'var(--green)' }}>{text}</div>
      <button className="tool-btn" onClick={copy}>copy</button>{copied && <span role="status" style={quiet}> {copied}</span>}
      {!link.url && <div style={quiet}>The bot is not connected, so there is no link. Send it: /start and this text.</div>}
      {/* Said plainly: a link that looks reusable gets treated as one. */}
      <div style={{ ...small, color: 'var(--amber)', marginTop: 3 }}>
        One use, then dead — whoever opens it first is the one paired. Expires in
        {' '}{Math.round((link.ttl_seconds || 0) / 60)} min.
      </div>
    </div>
  );
}

const ORDER = ['pending', 'allowed', 'paired', 'blocked'];

/** *links*: whether the channel understands a pairing link; a package's messenger does not (H091). */
export function ChannelSenders({ channel, bot, links = true }: { channel: string; bot?: string | null; links?: boolean }) {
  const { d, e, reload } = useApi(`/api/channels/pairing?channel=${encodeURIComponent(channel)}`, true, true);
  const [said, setSaid] = useState<Said>(null);
  const [link, setLink] = useState<any>(null);
  const body: any = d;
  const all: Sender[] = (Array.isArray(body?.senders) ? body.senders : []).filter((s: Sender) => s.channel === channel);
  const senders = [...all].sort((a, b) => ORDER.indexOf(a.status || 'pending') - ORDER.indexOf(b.status || 'pending'));
  const count = (test: (s: Sender) => boolean) => senders.filter(test).length;
  const failed = (what: string) => (err: any) => setSaid({ text: `${what} · ${refusalReason(err, String(err?.status || 'error'))}`, bad: true });
  const decide = (s: Sender, action: Action) => {
    apiPost('/api/channels/pairing/decide', { channel, sender_id: idOf(s), action }, { admin: true })
      .then((reply: any) => { setSaid(decided(idOf(s), action, reply)); reload(); })
      .catch(failed(`${idOf(s)} not changed`));
  };
  const mint = () => {
    apiPost('/api/channels/pairing/link', { channel, bot_username: bot || null }, { admin: true })
      .then((reply: any) => { setLink(reply); setSaid(null); reload(); })
      .catch(failed('No link was made'));
  };
  const revoke = () => {
    apiPost('/api/channels/pairing/link/revoke', {}, { admin: true })
      .then((reply: any) => { setLink(null); setSaid({ text: `${reply?.revoked ?? 0} links revoked` }); reload(); })
      .catch(failed('Links not revoked'));
  };
  return (
    <section aria-label={`who may write on ${channel}`} style={{ marginTop: 8 }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={small}>Who may write</span>
        {body && <span style={quiet}>{count((s) => (s.status || 'pending') === 'pending')} waiting · {count((s) => senderApproved(s.status))} approved · {count((s) => s.status === 'blocked')} blocked</span>}
        <button className="tool-btn" onClick={reload}>look again</button>
        {links && <button className="tool-btn" title="mint a one-use pairing link" onClick={mint}>pair a phone</button>}
        {links && (body?.summary?.deeplinks_outstanding ?? 0) > 0
          && <button className="tool-btn" title="invalidate every outstanding link" onClick={revoke}>revoke links</button>}
      </div>
      {e && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>senders not loaded · {String(e)}</div>}
      {body?.owner_ids > 0 && <div style={quiet}>Owner ids are set, so the bot answers only them. Someone you approve here also has to be one.</div>}
      {body?.summary?.enabled === false && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>Pairing is switched off on this hub (NERVA_CHANNEL_PAIRING), so nobody is held here.</div>}
      {body && !senders.length && <div style={quiet}>Nobody has written yet. Write to the bot, then press look again.</div>}
      <SenderRows senders={senders} decide={decide} />
      <SaidLine said={said} />
      {link && <PairLink link={link} />}
    </section>
  );
}
