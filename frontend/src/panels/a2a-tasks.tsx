/* H246, H478, H562: what becomes of a task that another agent sent here, and of what this hub asked other agents
   (agents/core/a2a_tasks.py, a2a_sent.py). A yes lets an agent answer as a guest; "answer it myself" puts the task
   into a chat, and nothing goes back before the owner sends an answer from here. */
import React, { useState } from 'react';
import { opensWith } from '../romanian/words';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { showDateTime } from '../clock';
import { inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';

type Outcome = { state: 'waiting' | 'working' | 'done' | 'failed' | 'refused' | 'cancelled'; text?: string; why?: string };
export type PeerTask = { id?: string; task_id?: string; peer_id?: string; peer?: string; view?: string; received_at?: number;
  status?: string; outcome?: Outcome; taken?: string; draft?: string; told_at?: number };
type Sent = { key: string; peer: string; text: string; context_id: string; state: string; problem?: string; reply?: string; why?: string; sent_at: number };

const SAID: Record<string, string> = {
  already_decided: 'it was decided already', request_expired: 'it expired before your answer, so nothing was run',
  kernel_refused: 'the Action Kernel denied it; look at Trust, Emergency stop and Loop Breaker', not_taken: 'it was decided already', bad_text: 'write an answer first',
  'task not found or already decided': 'it was decided already', unknown_task: 'the hub no longer has it',
};
const small: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const box: React.CSSProperties = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 220, overflow: 'auto', margin: '4px 0', fontSize: 'var(--n-fs-meta)' };

/** The peer's own words, without the hub's frame around them. */
const words = (task: PeerTask) => String(task.view || '').split('\n\n').slice(1).join('\n\n').split('\n[end of the message')[0];
const stateOf = (task: PeerTask): Outcome => task.outcome || { state: task.status === 'rejected' ? 'refused' : task.status === 'approved' ? 'working' : 'waiting' };

function TaskRow({ task, reload }: { task: PeerTask; reload: () => void }) {
  const [open, setOpen] = useState(false);
  const [answer, setAnswer] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const id = encodeURIComponent(task.id || task.task_id || '');
  const STEPS = { decide: `/api/a2a/inbox/${id}/decide`, take: `/api/a2a/inbox/${id}/take`, answer: `/api/a2a/inbox/${id}/answer`, stop: `/api/a2a/inbox/${id}/stop` };
  const { state, text, why } = stateOf(task);
  const taken = !!task.taken && state === 'working';
  const act = (step: keyof typeof STEPS, body: unknown, done = '') => {
    setNote('');
    apiPost(STEPS[step], body, { admin: true })
      .then(() => { setNote(done); reload(); })
      .catch((err: any) => { const reason = refusalReason(err, 'failed'); setNote(`refused · ${SAID[reason] || reason}`); reload(); });
  };
  const shown = answer ?? task.draft ?? '';
  return <li style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0', listStyle: 'none' }}>
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      <span style={mono}>{task.peer_id || task.peer || '?'}</span>
      <button className="tool-btn" aria-expanded={open} onClick={() => setOpen(!open)} title="show the whole task"
        style={{ ...small, flex: 1, minWidth: 120, textAlign: 'left', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
        {words(task).split('\n').join(' ').slice(0, 90) || 'a task'}</button>
      <span style={small}>{state === 'waiting' ? 'waits for you' : taken ? 'you answer it' : state === 'working' ? 'an agent is answering'
        : state === 'done' ? (task.told_at ? 'answered' : 'answered · the peer has not asked yet') : state === 'refused' ? 'refused'
          : state === 'cancelled' ? 'the peer took it back' : `failed · ${why || ''}`}</span>
      {(state === 'waiting' || (state === 'failed' && !task.taken)) &&
        <button className="tool-btn" title={state === 'waiting' ? 'let an agent answer, as a guest' : 'let an agent try again'} onClick={() => act('decide', { approve: true })}>✓</button>}
      {(state === 'waiting' || state === 'failed') && !task.taken &&
        <button className="tool-btn" title="put it into a chat of mine" onClick={() => act('take', {}, 'it is in Chats now')}>answer it myself</button>}
      {(state === 'waiting' || taken) && <button className="tool-btn" title="refuse" onClick={() => act('decide', { approve: false })}>✕</button>}
      {state === 'working' && !taken && <button className="tool-btn" onClick={() => act('stop', {})}>stop</button>}
    </div>
    {open && <div style={box}>{words(task)}</div>}
    {open && state === 'done' && <div style={{ ...box, borderLeft: '2px solid var(--accent)', paddingLeft: 8 }}>{text}</div>}
    {taken && <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginTop: 4 }}>
      <span style={small}>The task is in Chats. Only what you send here goes to the peer.</span>
      <textarea aria-label={`Answer to ${task.peer_id}`} rows={3} value={shown} onChange={(ev) => setAnswer(ev.target.value)} style={{ ...inpS, width: '100%' }} />
      <button className="tool-btn" style={{ alignSelf: 'flex-end' }} disabled={!shown.trim()} onClick={() => act('answer', { text: shown }, 'sent when the peer asks')}>send this answer</button>
    </div>}
    {note && <div role="status" style={{ ...small, color: opensWith(note, 'refused') ? 'var(--red)' : 'var(--ink-2)' }}>{note}</div>}
  </li>;
}

export function PeerTasks({ rows, reload }: { rows: PeerTask[]; reload: () => void }) {
  return <ul aria-label="tasks from peers" style={{ margin: 0, padding: 0 }}>
    {rows.slice(0, 20).map((task) => <TaskRow key={task.id || task.task_id} task={task} reload={reload} />)}
  </ul>;
}

const SENT: Record<string, string> = { calling: 'being asked', sending: 'not delivered yet', waiting: 'waits for its owner', working: 'being answered',
  done: 'answered', refused: 'refused', failed: 'no answer', cancelled: 'cancelled' };
const PRIVATE = /^https?:\/\/(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i;

type Peer = { peer_id: string; name?: string; outbound?: { url?: string } | null; callback?: { url: string } | null };

/** What the owner does with one peer: ask it something, and say where it is told what became of its tasks. */
export function PeerSteps({ peer, say, reload }: { peer: Peer; say: (note: string) => void; reload: () => void }) {
  const name = peer.name || peer.peer_id;
  const id = encodeURIComponent(peer.peer_id);
  const ask = () => {
    const text = window.prompt(`What do you ask ${name}?`);
    if (!text?.trim()) return;
    apiPost(`/api/a2a/peers/${id}/ask`, { text: text.trim() }, { admin: true })
      .then(() => { say(`${name} is asked; the answer comes under "Asked of others"`); reload(); })
      .catch((err: any) => say(`refused · ${refusalReason(err, 'not sent')}`));
  };
  const tell = () => {
    const url = window.prompt(`Where is ${name} told what became of its tasks? Its owner gives you the address. Empty: it asks by itself.`, peer.callback?.url || '');
    if (url == null) return;
    apiPut(`/api/a2a/peers/${id}/callback`, { url: url.trim(), allow_lan: PRIVATE.test(url.trim()) }, { admin: true })
      .then(() => { say(url.trim() ? `${name} is told by itself now` : `${name} asks by itself`); reload(); })
      .catch((err: any) => say(`refused · ${refusalReason(err, 'not changed')}`));
  };
  return <>
    {peer.outbound?.url && <button className="tool-btn" onClick={ask}>ask…</button>}
    <button className="tool-btn" title={peer.callback?.url || 'the peer asks by itself'} onClick={tell}>tell it at…</button>
  </>;
}

/** What this hub asked other agents. Nothing is shown while there is none. */
export function SentTasks() {
  const { d, reload } = useApi('/api/a2a/sent', true, true);
  const [open, setOpen] = useState('');
  const rows: Sent[] = Array.isArray(d?.sent) ? d.sent : [];
  if (!rows.length) return null;
  const withdraw = (key: string) => { apiDelete(`/api/a2a/sent/${encodeURIComponent(key)}`, { admin: true }).then(reload, reload); };
  return <div style={{ marginTop: 8 }}>
    <div style={small}>Asked of others</div>
    <ul aria-label="asked of others" style={{ margin: 0, padding: 0 }}>
      {rows.slice(0, 20).map((row) => <li key={row.key} style={{ listStyle: 'none', padding: '4px 0', borderBottom: '1px solid var(--panel-line)' }}>
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={mono}>{row.peer}</span>
          <button className="tool-btn" aria-expanded={open === row.key} onClick={() => setOpen(open === row.key ? '' : row.key)}
            style={{ ...small, flex: 1, minWidth: 120, textAlign: 'left', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{row.text.slice(0, 90)}</button>
          <span style={small}>{SENT[row.state] || row.state} · {showDateTime(row.sent_at * 1000)}</span>
          <button className="tool-btn" onClick={() => withdraw(row.key)}>{['calling', 'sending', 'waiting', 'working'].includes(row.state) ? 'cancel' : 'remove'}</button>
        </div>
        {open === row.key && <div style={box}>{row.text}</div>}
        {open === row.key && (row.reply || row.why) && <div style={{ ...box, borderLeft: '2px solid var(--accent)', paddingLeft: 8 }}>{row.reply || row.why}</div>}
      </li>)}
    </ul>
  </div>;
}
