/* A discussion between the agents of a room (H656). The hub leads it (agents/core/room_discussion.py): it goes on
   when this page is closed, so everything shown here is read from the hub, and while it runs the page asks again
   every two seconds. The owner starts it with a topic and its limits, and the room's stop button ends it. */
import React, { useEffect, useRef, useState } from 'react';
import { apiPost } from '../api/client';
import { showTime } from '../clock';
import { SaidLine, Tag, inpS, note as noteS, type Said } from '../panel-kit';

export type Discussion = {
  id: string; topic: string; agents: string[]; turn: number; max_turns: number; replies: number; running: boolean;
  reason: string; detail: string; speaking: string; ends_by: number;
};
type Room = { id: string; agents?: string[]; authority_role?: string; discussion?: Discussion | null };

const ENDED: Record<string, string> = {
  turns: 'over: all turns were used', time: 'over: its time was up', nothing_more: 'over: nobody had more to add',
  no_answers: 'over: no agent could answer', stopped: 'stopped by you', refused: 'ended by the hub',
  moved: 'ended: another hub took the room over',
};

export function RoomDiscussion({ room, onChange }: { room: Room; onChange: () => void }) {
  const now = room.discussion || null;
  const held = !room.authority_role || room.authority_role === 'owner';
  const running = Boolean(now?.running);
  const [topic, setTopic] = useState('');
  const [names, setNames] = useState<string | null>(null);
  const [turns, setTurns] = useState('8');
  const [minutes, setMinutes] = useState('10');
  const [said, setSaid] = useState<Said>(null);
  const [busy, setBusy] = useState(false);
  // One start has one id, also when its answer got lost and it is sent again: the hub then starts no second one.
  const request = useRef('');
  const refresh = useRef(onChange);
  useEffect(() => { refresh.current = onChange; });
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => { if (!document.hidden) refresh.current(); }, 2000);
    return () => { window.clearInterval(timer); refresh.current(); };      // the last answers came with the end
  }, [running, room.id]);

  const who = names ?? (room.agents || []).join(', ');
  const edit = <T,>(set: (value: T) => void) => (value: T) => { request.current = ''; set(value); };
  const start = () => {
    request.current ||= `page-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    setBusy(true); setSaid(null);
    apiPost(`/api/rooms/${encodeURIComponent(room.id)}/discussions`, {
      topic: topic.trim(), agents: who.split(/[\s,]+/).filter(Boolean), max_turns: Number(turns), max_seconds: Math.round(Number(minutes) * 60),
      client_event_id: request.current,
    }, { admin: true })
      .then(() => { request.current = ''; setTopic(''); refresh.current(); })
      .catch((err: any) => {
        const detail = err?.body?.detail;
        setSaid({ bad: true, text: typeof detail === 'string' ? detail
          : err?.status === 422 ? 'not started: choose 2 to 24 turns and 1 to 60 minutes'
            : err?.status ? 'not started: the hub refused it' : 'the hub did not answer; try again' });
      })
      .finally(() => setBusy(false));
  };

  return <div style={{ marginTop: 6 }}>
    {now && <div role="status" style={{ ...noteS, color: 'var(--ink-2)', overflowWrap: 'anywhere' }}>
      <Tag c={running ? 'var(--green)' : 'var(--ink-2)'}>discussion</Tag>{' '}
      <span>{now.topic}</span>{' · '}
      <span>{`turn ${now.turn} of ${now.max_turns}`}</span>{' · '}
      {running
        ? <><span>{now.speaking ? `${now.speaking} is speaking` : 'the next one is about to speak'}</span>{' · '}<span>{`until ${showTime(now.ends_by * 1000)} at the latest`}</span></>
        : <span>{ENDED[now.reason] || now.reason}</span>}
      {now.detail && <span>{` · ${now.detail}`}</span>}
      {running && !held && <span>{' · '}<span>the hub that holds the room leads it</span></span>}
    </div>}
    {held && !running && <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      <input value={topic} onChange={(ev) => edit(setTopic)(ev.target.value)} maxLength={2000} aria-label="Topic of the discussion"
        placeholder="a topic for the agents to discuss" style={{ ...inpS, flex: 1, minWidth: 180 }} />
      <input value={who} onChange={(ev) => edit(setNames)(ev.target.value)} aria-label="Agents who speak, in this order"
        placeholder="jarvis, friday" style={{ ...inpS, width: 150 }} />
      <label style={{ ...noteS, color: 'var(--ink-2)' }}><span>turns</span>{' '}
        <input type="number" min={2} max={24} value={turns} onChange={(ev) => edit(setTurns)(ev.target.value)} style={{ ...inpS, width: 62 }} /></label>
      <label style={{ ...noteS, color: 'var(--ink-2)' }}><span>minutes</span>{' '}
        <input type="number" min={1} max={60} value={minutes} onChange={(ev) => edit(setMinutes)(ev.target.value)} style={{ ...inpS, width: 62 }} /></label>
      <button className="tool-btn" disabled={busy || !topic.trim()} onClick={start}
        title="the agents speak in turn, on a local model, also when this page is closed">let them discuss</button>
    </div>}
    <SaidLine said={said} />
  </div>;
}
