/* Remote Members — a room member that lives on another machine (H658), and a room that two hubs
   share: one holds it, the other keeps a copy and can take it over (H245, agents/core/room_follow.py).

   The hub decides everything that matters (agents/core/room_peers.py): this panel only
   shows what it is given and says why something was refused.

   On the hub whose tools run (the target):
   - Invite a member into a room with the tools it may use. The invitation is a card in
     the decision inbox; only after you accept it can you take the one-time bundle.
   - Change a member's tools (its grant stops working until it is invited again) or
     revoke it (its next call is refused).

   On the hub where the member lives:
   - Join with a bundle, call a tool through the link (the target's own approvals decide),
     renew the grant, or leave. Grants and keys are never shown.
   - Keep a copy of the room here, when the invitation allows it. The room itself is on the
     Rooms panel, where the copy can be promoted. A copy that is no copy of that room any more
     can be deleted here, and is then made anew.
   - Open the room itself: read what is said in it, and write (remote-room.tsx).
   - Let the other hub answer a chat of this hub's bot, or go on with a conversation (H085,
     agents/core/room_relay.py and session_moves.py), each when the invitation allows it. */
import React, { useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { showDateTime } from '../clock';
import { RemoteRoom } from './remote-room';
import { DeleteRoom } from './room-delete';
// The panel keeps its last answer in a `note` state, so the kit's note style is noteS here.
import { Card, Tag, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';

export const ROOM_PEERS_PATH = '/api/room-peers';

type Policy = { tools: string[]; permissions: string[]; max_calls_per_hour: number };
type Invitation = { id: string; room_id: string; member_id: string; policy: Policy; status: string; task_id?: number; bundle_issued?: boolean };
type Copy = { last_seq?: number; at?: number | null; role?: string; epoch?: number; host?: string; problem?: string };
type Member = { id: string; room_id: string; member_id: string; member_hub: string; principal: string; policy: Policy; status: string; key_fingerprint: string; calls?: number; copy?: Copy };
type Link = { id: string; room_id: string; room_name?: string; member_id: string; target_hub: string; status: string; epoch?: number; target_key_fingerprint: string; last_reason?: string; label?: string; permissions?: string[]; follow?: boolean; copy?: Copy; chats?: { channel: string; chat: string }[]; wait_seconds?: number };
type Moved = { session_id: string; direction: 'given' | 'taken'; peer?: string; link?: string; state?: string; at?: number; came_back_as?: string | null; owed?: boolean; problem?: string };

/* What an invitation may allow beside tools, in the words of its approval card. */
const MAY: [string, string][] = [['follow', 'keep a copy of the room'], ['stand_in', 'take the room over when this hub is gone'],
  ['message', 'write in the room and get answers'], ['read', 'read what is said in the room from then on'], ['sessions', 'hand conversations over to this hub']];
const PROBLEMS: Record<string, string> = {
  transport_failed: 'the other hub does not answer', membership_revoked: 'the other hub took this membership back',
  permission_denied: 'the other hub did not allow this', kill_switch_engaged: 'stopped by the kill switch',
  both_hold_it: 'both hubs say they hold this room: promote it once more on the one that should go on',
  stand_in_taken: 'another hub may take this room over already; only one can',
  copy_behind: 'the copy is not up to date yet',
  room_is_owner: 'this hub has a room of its own with this id', entry_too_large: 'one message is too large to copy',
  log_divergence: 'the two logs have nothing in common any more: delete the copy and follow the room again',
  more_to_copy: 'still copying', ops_budget_exhausted: 'too many requests this hour; it goes on by itself',
  called_too_often: 'asked too often within a minute; try again in a minute',
  chat_already_given: 'another link answers this chat already', bad_chat: 'write it as telegram:1000',
  already_away: 'it is at another hub already', still_owed: 'the hub it was at before has yet to hear that it is over',
  conversation_too_large: 'it is too long to be handed over', source_busy: 'it is being answered now; try again in a moment',
  session_not_found: 'there is no such conversation', not_away: 'it is not at another hub',
};
/* H475: how long the hub that holds the room must be silent before the one that stands in may take it over by itself. */
const WAITS: [number, string][] = [[600, '10 minutes'], [3600, 'an hour'], [86400, 'a day'], [604800, 'a week']];
/** The same finding on the hub that holds the room: what is to go is not here. */
const NOT_A_COPY = 'what the other hub has is no copy of this room any more; this hub goes on holding the room';
function CopyState({ copy }: { copy: Copy }) {
  const when = copy.at ? showDateTime(copy.at * 1000) : '';
  const words = copy.problem === 'log_divergence' && copy.role === 'owner' ? NOT_A_COPY : PROBLEMS[copy.problem || ''];
  if (copy.problem) return <span role="status" style={{ ...noteS, color: 'var(--amber)' }}>{words || copy.problem}{when && ` · last in step ${when}`}</span>;
  return <span style={{ ...noteS, color: 'var(--ink-2)' }}>{copy.role === 'owner' ? 'this hub holds the room' : `copy up to message ${copy.last_seq ?? 0}`}{when && ` · in step ${when}`}</span>;
}

const why = (err: any) => refusalReason(err, String(err?.status || 'error'));
const said = (err: any) => PROBLEMS[why(err)] || why(err);
const tools = (s: string) => s.split(',').map((t) => t.trim()).filter(Boolean);

export function RoomPeersPanel() {
  const st = useApi(ROOM_PEERS_PATH, true, true);
  const moves = (Array.isArray(st.d?.links) ? st.d.links : []).some((l: Link) => (l.permissions || []).includes('sessions'))
    || (Array.isArray(st.d?.members) ? st.d.members : []).some((m: Member) => (m.policy?.permissions || []).includes('sessions'));
  const moved = useApi('/api/room-peers/conversations', moves, true);
  const recent = useApi('/sessions/page?limit=30', moves, true);
  const [picked, setPicked] = useState('');
  const [opened, setOpened] = useState('');            // H658: the link whose room is on the screen
  const conversations: Moved[] = Array.isArray(moved.d?.conversations) ? moved.d.conversations : [];
  const sessions: { id: string; title?: string | null }[] = Array.isArray(recent.d?.sessions) ? recent.d.sessions : [];
  const nameOf = (id: string) => sessions.find((s) => s.id === id)?.title || id;
  const d: any = st.d || {};
  const invitations: Invitation[] = Array.isArray(d.invitations) ? d.invitations : [];
  const members: Member[] = Array.isArray(d.members) ? d.members : [];
  const links: Link[] = Array.isArray(d.links) ? d.links : [];
  const [note, setNote] = useState<string | null>(null);
  const [room, setRoom] = useState('');
  const [member, setMember] = useState('');
  const [toolList, setToolList] = useState('');
  const [may, setMay] = useState<string[]>([]);
  const [url, setUrl] = useState('');
  const [bundle, setBundle] = useState('');
  const [shown, setShown] = useState<string | null>(null);
  const [callTool, setCallTool] = useState('');
  const [callArgs, setCallArgs] = useState('{}');
  const [answer, setAnswer] = useState<string | null>(null);
  // The answer is the hub's JSON, or a refusal sentence; each keeps its own face.
  const [answerRefused, setAnswerRefused] = useState(false);

  // Taking a room over needs its copy, so the second choice brings the first.
  const allow = (what: string, on: boolean) => setMay((was) => {
    const next = on ? [...was, what] : was.filter((w) => w !== what && !(what === 'follow' && w === 'stand_in'));
    return MAY.map(([id]) => id).filter((id) => next.includes(id) || (id === 'follow' && next.includes('stand_in')));
  });
  const invite = () => {
    const listed = tools(toolList);
    apiPost('/api/room-peers/invitations', { room_id: room.trim(), member_id: member.trim(), tools: listed, permissions: [...(listed.length ? ['dispatch', 'status'] : []), ...may], target_url: url.trim() }, { admin: true })
      .then((r: any) => { setNote(`invitation waits for your decision · card #${r?.task_id} in the decision inbox`); st.reload(); })
      .catch((x: any) => setNote(`not invited · ${why(x)}`));
  };
  const takeBundle = (inv: Invitation) => {
    apiPost(`/api/room-peers/invitations/${encodeURIComponent(inv.id)}/bundle`, {}, { admin: true })
      .then((r: any) => { setShown(r?.bundle || null); setNote(`hand this to the member's hub once · key ${r?.key_fingerprint}`); st.reload(); })
      .catch((x: any) => setNote(`no bundle · ${why(x)}`));
  };
  const narrow = (m: Member) => {
    const next = window.prompt(`tools for ${m.member_id} (comma separated)`, m.policy.tools.join(', '));
    if (next == null) return;
    apiPost(`/api/room-peers/members/${encodeURIComponent(m.id)}/policy`, { tools: tools(next), permissions: m.policy.permissions, max_calls_per_hour: m.policy.max_calls_per_hour }, { admin: true })
      .then(() => { setNote(`${m.member_id}'s policy changed · its grant must be re-issued by a new invitation`); st.reload(); })
      .catch((x: any) => setNote(`not changed · ${why(x)}`));
  };
  const revoke = (m: Member) => {
    apiDelete(`/api/room-peers/members/${encodeURIComponent(m.id)}`, { admin: true })
      .then(() => { setNote(`${m.member_id} revoked · refused from its next call`); st.reload(); })
      .catch((x: any) => setNote(`not revoked · ${why(x)}`));
  };
  const join = () => {
    apiPost('/api/room-peers/links', { bundle: bundle.trim() }, { admin: true })
      .then(() => { setBundle(''); setNote('joined · the target key is pinned'); st.reload(); })
      .catch((x: any) => setNote(`not joined · ${why(x)}`));
  };
  const call = (lk: Link) => {
    let args: unknown = {};
    try { args = JSON.parse(callArgs || '{}'); } catch { setNote('arguments must be JSON'); return; }
    apiPost(`/api/room-peers/links/${encodeURIComponent(lk.id)}/call`, { op: 'dispatch', tool: callTool.trim(), args }, { admin: true })
      .then((r: any) => { setAnswer(JSON.stringify(r, null, 2)); setAnswerRefused(false); st.reload(); })
      .catch((x: any) => { setAnswer(`refused · ${why(x)}`); setAnswerRefused(true); });
  };
  const renew = (lk: Link) => {
    apiPost(`/api/room-peers/links/${encodeURIComponent(lk.id)}/renew`, {}, { admin: true })
      .then((r: any) => { setNote(r?.ok ? 'grant renewed' : `not renewed · ${r?.reason}`); st.reload(); })
      .catch((x: any) => setNote(`not renewed · ${why(x)}`));
  };
  const follow = (lk: Link, on: boolean, wait?: number) => {
    apiPut(`/api/room-peers/links/${encodeURIComponent(lk.id)}/follow`, { on, ...(wait ? { wait_seconds: wait } : {}) }, { admin: true })
      .then(() => { setNote(wait ? 'the new time holds from the next round on' : on ? 'a copy of the room is kept here' : 'no longer kept in step; the copy stays'); st.reload(); })
      .catch((x: any) => setNote(`not changed · ${why(x)}`));
  };
  const sync = (lk: Link) => {
    apiPost(`/api/room-peers/links/${encodeURIComponent(lk.id)}/sync`, {}, { admin: true })
      .then(() => { setNote(null); st.reload(); })
      .catch((x: any) => setNote(`not copied · ${why(x)}`));
  };
  const copyAnew = (lk: Link) => {
    if (lk.follow) { sync(lk); return; }
    setNote('the copy is deleted'); st.reload();
  };
  // The chats of this hub's bot that the other hub answers, written as channel:chat.
  const giveChats = (lk: Link) => {
    const was = (lk.chats || []).map((c) => `${c.channel}:${c.chat}`).join(', ');
    const next = window.prompt('chats the other hub answers, such as telegram:1000 (comma separated, empty: none)', was);
    if (next == null) return;
    const chats = tools(next).map((c) => ({ channel: c.split(':')[0], chat: c.slice(c.indexOf(':') + 1) }));
    apiPut(`/api/room-peers/links/${encodeURIComponent(lk.id)}/chats`, { chats }, { admin: true })
      .then(() => { setNote(chats.length ? 'the other hub answers these chats now' : 'this hub answers its chats itself'); st.reload(); })
      .catch((x: any) => setNote(`not changed · ${said(x)}`));
  };
  const handOver = (lk: Link) => {
    if (!picked) return;
    apiPost('/api/room-peers/conversations', { session_id: picked, link_id: lk.id }, { admin: true })
      .then(() => { setPicked(''); setNote('the conversation goes on at the other hub'); moved.reload(); })
      .catch((x: any) => { setNote(`not handed over · ${said(x)}`); moved.reload(); });
  };
  const takeBack = (m: Moved, alone: boolean) => {
    apiPost(`/api/room-peers/conversations/${encodeURIComponent(m.session_id)}/back`, { alone }, { admin: true })
      .then((r: any) => { setNote(r?.conversation?.came_back_as ? 'it is back, as a new conversation in Chats' : 'it goes on here'); moved.reload(); })
      .catch((x: any) => { setNote(`not taken back · ${said(x)}`); moved.reload(); });
  };
  const leave = (lk: Link) => {
    apiDelete(`/api/room-peers/links/${encodeURIComponent(lk.id)}`, { admin: true })
      .then(() => { setNote('left'); st.reload(); })
      .catch((x: any) => setNote(`not left · ${why(x)}`));
  };

  return (
    <Card title="REMOTE MEMBERS" live={st.d ? 'live' : undefined} onReload={st.reload}
      sub={st.d ? `${members.length} members · ${links.length} links` : null}>
      {st.e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>not loaded · {String(st.e)}</div>}
      {st.d && d.enabled === false && <div role="status" style={{ fontSize: 'var(--n-fs-meta)' }}>Off on this hub (<span style={mono}>JARVIS_ROOM_PEERS</span>).</div>}
      {d.key_fingerprint && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>This hub's key · <span style={mono}>{d.key_fingerprint}</span>. Compare it with the other owner before you accept a bundle.</div>}
      {note && <div role="status" style={{ color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>{note}</div>}

      <div role="group" aria-label="invite" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 6 }}>
        <label htmlFor="rp-room" style={{ fontSize: 'var(--n-fs-meta)' }}>Room</label>
        <input id="rp-room" value={room} onChange={(ev) => setRoom(ev.target.value)} style={{ ...inpS, width: 110 }} />
        <label htmlFor="rp-member" style={{ fontSize: 'var(--n-fs-meta)' }}>Member</label>
        <input id="rp-member" value={member} onChange={(ev) => setMember(ev.target.value)} style={{ ...inpS, width: 90 }} />
        <label htmlFor="rp-tools" style={{ fontSize: 'var(--n-fs-meta)' }}>Tools</label>
        <input id="rp-tools" value={toolList} onChange={(ev) => setToolList(ev.target.value)} style={{ ...inpS, width: 160 }} />
        <label htmlFor="rp-url" style={{ fontSize: 'var(--n-fs-meta)' }}>This hub's address</label>
        <input id="rp-url" value={url} onChange={(ev) => setUrl(ev.target.value)} style={{ ...inpS, width: 180 }} />
        <button className="tool-btn" onClick={invite} disabled={!room.trim() || !member.trim() || !(toolList.trim() || may.length) || !url.trim()}>invite…</button>
        <span role="group" aria-label="It may also" style={{ display: 'flex', gap: 10, flexBasis: '100%', flexWrap: 'wrap', ...noteS, color: 'var(--ink-2)' }}>
          {MAY.map(([id, words]) => (
            <label key={id}><input type="checkbox" checked={may.includes(id)} onChange={(ev) => allow(id, ev.target.checked)} /> {words}</label>
          ))}
        </span>
      </div>

      <ul aria-label="invitations" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {invitations.map((inv) => (
          <li key={inv.id} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '3px 0', flexWrap: 'wrap' }}>
            <Tag>{inv.status}</Tag>
            <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{inv.member_id} → {inv.room_id}</span>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{inv.policy?.tools?.join(', ')}</span>
            {inv.status === 'approved' && <button className="tool-btn" onClick={() => takeBundle(inv)}>bundle</button>}
          </li>
        ))}
      </ul>
      {shown && <pre aria-label="bundle" style={{ ...mono, fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', background: 'var(--surface)', padding: 6 }}>{shown}</pre>}

      <ul aria-label="members" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {members.map((m) => (
          <li key={m.id} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '3px 0', borderBottom: '1px solid var(--panel-line)', flexWrap: 'wrap' }}>
            <Tag c={m.status === 'active' ? 'var(--accent-light)' : 'var(--amber)'}>{m.status}</Tag>
            <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{m.principal}</span>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{m.policy?.tools?.join(', ')} · key {m.key_fingerprint}{m.copy ? ` · its hub has a copy up to message ${m.copy.last_seq ?? 0}` : ''}</span>
            {m.status === 'active' && <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
              <button className="tool-btn" onClick={() => narrow(m)}>tools…</button>
              <button className="tool-btn" onClick={() => revoke(m)}>revoke</button>
            </span>}
          </li>
        ))}
      </ul>

      <div role="group" aria-label="join" style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 8 }}>
        <label htmlFor="rp-bundle" style={{ fontSize: 'var(--n-fs-meta)' }}>Bundle</label>
        <input id="rp-bundle" value={bundle} onChange={(ev) => setBundle(ev.target.value)} style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={join} disabled={!bundle.trim()}>join</button>
      </div>
      <ul aria-label="links" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {links.map((lk) => (
          <li key={lk.id} style={{ display: 'flex', gap: 6, alignItems: 'center', padding: '3px 0', borderBottom: '1px solid var(--panel-line)', flexWrap: 'wrap' }}>
            <Tag c={lk.status === 'active' ? 'var(--accent-light)' : 'var(--amber)'}>{lk.status}</Tag>
            <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)' }}>{lk.member_id} in {lk.room_name || lk.room_id}</span>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>target key {lk.target_key_fingerprint}{lk.last_reason ? ` · ${lk.last_reason}` : ''}</span>
            {lk.copy && <CopyState copy={lk.copy} />}
            {lk.status === 'active' && (lk.permissions || []).includes('follow') && (
              <button className="tool-btn" onClick={() => follow(lk, !lk.follow)}>{lk.follow ? 'stop copying' : 'keep a copy here'}</button>)}
            {lk.status === 'active' && lk.follow && <button className="tool-btn" onClick={() => sync(lk)}>copy now</button>}
            {lk.status === 'active' && lk.follow && (lk.permissions || []).includes('stand_in') && (
              <label style={{ ...noteS, color: 'var(--ink-2)' }} title="Each of the two hubs also stops taking messages in the room when it has not heard from the other for this long.">
                may take over after{' '}
                <select aria-label={`Silence before ${lk.room_name || lk.room_id} is taken over`} value={lk.wait_seconds || 86400}
                  onChange={(ev) => follow(lk, true, Number(ev.target.value))} style={{ ...inpS }}>
                  {[...WAITS, ...(lk.wait_seconds && !WAITS.some(([s]) => s === lk.wait_seconds) ? [[lk.wait_seconds, `${Math.round(lk.wait_seconds / 60)} minutes`] as [number, string]] : [])]
                    .map(([s, words]) => <option key={s} value={s}>{words} of silence</option>)}
                </select></label>)}
            {lk.copy?.problem === 'log_divergence' && lk.copy.role !== 'owner' && (
              <DeleteRoom room={lk.room_id} role={lk.copy.role || 'replica'} onDeleted={() => copyAnew(lk)}
                onRefused={(reason) => setNote(`not deleted · ${reason}`)} />)}
            {(lk.chats || []).length > 0 && <span style={{ ...noteS, color: 'var(--ink-2)' }}>answers {lk.chats!.map((c) => `${c.channel}:${c.chat}`).join(', ')}</span>}
            {(opened === lk.id || lk.status === 'active') && ['read', 'message'].some((right) => (lk.permissions || []).includes(right)) && (
              <button className="tool-btn" aria-expanded={opened === lk.id} onClick={() => setOpened(opened === lk.id ? '' : lk.id)}>room</button>)}
            {(lk.permissions || []).includes('message') && <button className="tool-btn" onClick={() => giveChats(lk)}>chats…</button>}
            {lk.status === 'active' && (lk.permissions || []).includes('sessions') && <>
              <select aria-label={`Conversation for ${lk.room_name || lk.room_id}`} value={picked} onChange={(ev) => setPicked(ev.target.value)} style={{ ...inpS, maxWidth: 200 }}>
                <option value="">pick a conversation</option>
                {sessions.map((s) => <option key={s.id} value={s.id}>{s.title || s.id}</option>)}
              </select>
              <button className="tool-btn" onClick={() => handOver(lk)} disabled={!picked}>hand over</button>
            </>}
            {lk.status === 'active' && <button className="tool-btn" onClick={() => renew(lk)}>renew</button>}
            {lk.status === 'active' && (lk.permissions || ['dispatch']).includes('dispatch') && <>
              <label htmlFor={`rp-tool-${lk.id}`} style={{ fontSize: 'var(--n-fs-meta)' }}>tool</label>
              <input id={`rp-tool-${lk.id}`} value={callTool} onChange={(ev) => setCallTool(ev.target.value)} style={{ ...inpS, width: 100 }} />
              <label htmlFor={`rp-args-${lk.id}`} style={{ fontSize: 'var(--n-fs-meta)' }}>args</label>
              <input id={`rp-args-${lk.id}`} value={callArgs} onChange={(ev) => setCallArgs(ev.target.value)} style={{ ...inpS, width: 120 }} />
              <button className="tool-btn" onClick={() => call(lk)} disabled={!callTool.trim()}>call</button>
            </>}
            <button className="tool-btn" onClick={() => leave(lk)}>leave</button>
            {opened === lk.id && <RemoteRoom key={lk.id} link={lk.id} name={lk.room_name || lk.room_id} read={(lk.permissions || []).includes('read')}
              write={(lk.permissions || []).includes('message')} onClose={() => setOpened('')} />}
          </li>
        ))}
      </ul>
      {conversations.length > 0 && <ul aria-label="conversations at another hub" style={{ listStyle: 'none', margin: '8px 0 0', padding: 0 }}>
        {conversations.map((m) => (
          <li key={`${m.direction}:${m.session_id}`} style={{ display: 'flex', gap: 6, alignItems: 'center', padding: '3px 0', flexWrap: 'wrap', ...noteS }}>
            <span>{nameOf(m.session_id)}</span>
            <span style={{ color: m.problem || m.owed ? 'var(--amber)' : 'var(--ink-2)' }}>
              {m.direction === 'taken' ? (m.state === 'here' ? `came from ${m.peer}` : `went back to ${m.peer}`)
                : m.state === 'away' ? `is at ${m.peer}` : m.state === 'sending' ? `on its way to ${m.peer}`
                  : m.owed ? `goes on here; ${m.peer} has yet to hear of it` : `came back from ${m.peer}`}
              {m.problem ? ` · ${PROBLEMS[m.problem] || m.problem}` : ''}</span>
            {m.direction === 'given' && m.state !== 'back' && <button className="tool-btn" onClick={() => takeBack(m, false)}>take back</button>}
            {m.direction === 'given' && m.state !== 'back' && m.problem && <button className="tool-btn" onClick={() => takeBack(m, true)}>go on without it</button>}
          </li>
        ))}
      </ul>}
      {/* A <pre> defaults to the browser's monospace, so a refusal sentence inherits the interface face explicitly. */}
      {answer && <pre aria-label="answer" style={{ ...(answerRefused ? { ...noteS, fontFamily: 'inherit' } : mono), fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', background: 'var(--surface)', padding: 6 }}>{answer}</pre>}
    </Card>
  );
}
