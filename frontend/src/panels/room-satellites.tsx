/* H534 — room satellites: whether the hub's port for them is open and why not (GET /api/voice/wyoming), and pairing
   one (GET|POST /api/voice/rooms, DELETE /api/voice/rooms/{id}). A satellite is a small computer with a microphone
   and a loudspeaker in another room (scripts/room_satellite.py). Its key is in the answer to pairing alone, so this
   card shows it once. Switching it on or off is the setting voice.wyoming_enabled; an open port is what the hub
   says, never the setting. */
import React, { useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { showDateTime } from '../clock';
import { useApi, arr, inpS, asLive, note as noteS, Card, Row, State, Tag } from '../panel-kit';
import { MONO } from '../theme/type';

const STATUS = '/api/voice/wyoming';
const ROOMS = '/api/voice/rooms';
const quiet = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const wide = { flex: 1, minWidth: 0, overflowWrap: 'anywhere' as const };
const why = (err: any) => err?.body?.error || err?.body?.detail || err?.message || 'refused';
const BLANK = { id: '', room: '', address: '', speaks: true };

/** Why the last answer was not said aloud, by the hub's reason. */
const TEXT_ONLY: Record<string, string> = {
  text_only_room: 'answered in writing',
  private_agent_needs_a_local_voice: 'answered in writing: a private agent, and the voice is a service',
  voice_needs_ffmpeg: 'answered in writing: this voice needs ffmpeg',
  tts_not_installed: 'answered in writing: the hub has no voice',
};
const last = (one: any) => (!one.last ? 'not heard yet'
  : one.last.said === 'spoken' ? 'answered aloud' : TEXT_ONLY[one.last.said] || 'answered in writing');

export function RoomSatellites() {
  const status = useApi(STATUS);
  const { d, e, reload } = useApi(ROOMS, true, true);          // admin-tier read
  const [form, setForm] = useState(BLANK);
  const [paired, setPaired] = useState<any>(null);
  const [host, setHost] = useState('');
  const [problem, setProblem] = useState('');
  const s = status.d;
  const again = () => { status.reload(); reload(); };
  const act = (work: Promise<unknown>) => { void work.then(() => setProblem(''), (err) => setProblem(why(err))).then(again); };
  const save = (values: object) => act(apiPut('/api/admin/settings/voice', { values }, { admin: true })
    .then(() => new Promise((seen) => { setTimeout(seen, 2200); })));          // the hub looks every two seconds
  const field = (name: 'id' | 'room' | 'address', label: string, hint: string) => (
    <input aria-label={label} value={form[name]} placeholder={hint} maxLength={64} style={inpS}
      onChange={(ev) => setForm({ ...form, [name]: ev.target.value })} />
  );
  const pair = (ev: React.FormEvent) => {
    ev.preventDefault();
    const body = { id: form.id.trim().toLowerCase(), room: form.room.trim(), address: form.address.trim(), speaks: form.speaks };
    act(apiPost(ROOMS, body, { admin: true }).then((made: any) => { setPaired(made); setForm(BLANK); }));
  };
  return (
    <Card title="ROOM SATELLITES" live={asLive(s, s?.reachable === true)} sub={s ? `port ${s.port}` : null} onReload={again}>
      <State e={status.e} loading={status.loading} n={s ? 1 : 0} />
      {s && <>
        <div style={quiet}>A small computer with a microphone and a loudspeaker in another room. What you ask there is answered there, aloud.
          Everybody in that room can ask and hears the answer, so it gets a guest’s answers: nothing private, and nothing is done without your approval.</div>
        <Row>
          <span style={wide} role="status">{d?.says || s.note || 'The port for room satellites is open.'}</span>
          <button className="tool-btn" onClick={() => save({ wyoming_enabled: !s.enabled })}>{s.enabled ? 'switch off' : 'switch on'}</button>
        </Row>
        {!s.reachable && s.listening && <div style={{ ...quiet, color: 'var(--amber)' }}>Another program listens on this port of the hub’s computer.</div>}
      </>}
      {e && <div style={quiet}>The satellites are shown to the owner: {e}</div>}
      {d && <>
        {arr(d, 'satellites').map((one: any) => (
          <Row key={one.id}>
            <span style={wide}><b>{one.id}</b> · {one.room} · {one.address}</span>
            <span style={quiet}>{last(one)}{one.last ? ` · ${showDateTime(one.last.at * 1000)}` : ''}</span>
            {!one.speaks && <Tag>in writing only</Tag>}
            {one.expired && <Tag c="var(--amber)">pairing is over</Tag>}
            <button className="tool-btn" aria-label={`unpair ${one.id}`} onClick={() => act(apiDelete(`${ROOMS}/${encodeURIComponent(one.id)}`, { admin: true }))}>unpair</button>
          </Row>
        ))}
        {paired && <div role="group" aria-label="key of the satellite" style={{ margin: '8px 0' }}>
          <div>The key of {paired.id}, shown this once:</div>
          <div style={{ ...MONO, overflowWrap: 'anywhere' }}>{paired.key}</div>
          <div style={quiet}>Copy scripts/room_satellite.py from Nerva’s folder to that computer and run this there. It asks for the key.</div>
          <div style={{ ...MONO, overflowWrap: 'anywhere' }}>{`python3 room_satellite.py --hub <address of this computer> --port ${s?.port ?? 10700} --name ${paired.id}`}</div>
          <button className="tool-btn" onClick={() => setPaired(null)}>I have it</button>
        </div>}
        <form onSubmit={pair} style={{ display: 'grid', gap: 6, marginTop: 8 }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 6 }}>
            {field('id', 'satellite name', 'name, such as kitchen')}
            {field('room', 'satellite room', 'room, such as Kitchen')}
            {field('address', 'satellite address', 'its address, 192.168.1.41')}
          </div>
          <label><input type="checkbox" checked={form.speaks} onChange={(ev) => setForm({ ...form, speaks: ev.target.checked })} /> say the answers aloud in this room</label>
          <button className="tool-btn" type="submit" disabled={!form.id.trim() || !form.room.trim() || !form.address.trim()}>pair a satellite</button>
        </form>
        <form onSubmit={(ev) => { ev.preventDefault(); if (host.trim()) save({ wyoming_host: host.trim() }); }}
          style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 6, marginTop: 8 }}>
          <input aria-label="address satellites connect to" value={host} maxLength={64} style={inpS}
            placeholder="this computer’s address in your network, such as 192.168.1.20" onChange={(ev) => setHost(ev.target.value)} />
          <button className="tool-btn" type="submit" disabled={!host.trim()}>use this address</button>
        </form>
        <div style={quiet}>What is said crosses your network unencrypted. On a network you share, use the address of a private overlay such as Tailscale.</div>
      </>}
      {problem && <div role="alert" style={{ ...quiet, color: 'var(--amber)' }}>{problem}</div>}
    </Card>
  );
}
