/* H535 — screens: a browser page on a TV, a tablet or an old laptop that the Media Director plays and shows on
   (GET|POST /api/media/screens, DELETE /api/media/screens/{id}). The page is /screen on this hub; it pairs with
   a code that works once. Whether a screen is connected and what it does are its own words, asked again every few
   seconds; what plays is not named here. */
import React, { useEffect, useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { appUrl } from '../base-path';
import { useApi, arr, inpS, note as noteS, Card, Row, State, Tag } from '../panel-kit';
import { MONO } from '../theme/type';

export const SCREENS = '/api/media/screens';
const LOOK_AGAIN_MS = 4000;
const quiet = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const wide = { flex: 1, minWidth: 0, overflowWrap: 'anywhere' as const };
const why = (err: any) => err?.body?.error || err?.message || 'refused';
const HERE = ['localhost', '127.0.0.1', '[::1]'];
const DOES: Record<string, string> = {
  playing: 'playing', paused: 'paused', loading: 'loading', finished: 'nothing playing', idle: 'nothing playing',
};

/** Why a request did not reach a screen, for the outcome line of the Media Director page. */
export const SCREEN_REASONS: Record<string, string> = {
  screen_not_paired: 'This screen is not paired yet.',
  screen_not_connected: 'The page is not open on this screen.',
  screen_not_answering: 'The screen did not answer.',
  screen_sound_not_started: 'The browser of this screen plays no sound yet. Press Start this screen on it.',
  screen_cannot_play_it: 'The browser of this screen cannot play this file.',
  unsupported_media_type: 'A screen plays pictures, sounds and films that a browser knows. This is another kind of file.',
};

export function MediaScreens() {
  const { d, e, loading, reload } = useApi(SCREENS);
  const [name, setName] = useState('');
  const [room, setRoom] = useState('');
  const [code, setCode] = useState<any>(null);
  const [problem, setProblem] = useState('');
  const screens = arr(d, 'screens');
  const on = !!d?.enabled;
  useEffect(() => {
    if (!on) return undefined;
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [on, reload]);
  // The code has done its work when the screen it was made for is there.
  const waiting = code && !screens.some((one: any) => one.id === code.id && one.connected && one.paired) ? code : null;
  const pair = (body: Record<string, string>) => apiPost(SCREENS, body, { admin: true })
    .then((made: any) => { setCode(made); setProblem(''); setName(''); setRoom(''); }, (err) => setProblem(why(err)))
    .then(reload);
  const forget = (id: string) => apiDelete(`/api/media/screens/${encodeURIComponent(id)}`, { admin: true })
    .then(() => { setProblem(''); setCode(null); }, (err) => setProblem(why(err))).then(reload);
  const address = `${window.location.origin}${appUrl('/screen')}`;
  return (
    <Card title="SCREENS" sub={on ? `${screens.length}` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && !on && <div style={quiet}>{d.hint}</div>}
      {on && <>
        <div style={quiet}>A TV, a tablet or an old laptop with a browser plays and shows what you approve. Open this address on it:</div>
        <div style={{ ...MONO, overflowWrap: 'anywhere' }}>{address}</div>
        {HERE.includes(window.location.hostname) && <div style={quiet}>On another device, put the address of this computer in your network in place of {window.location.hostname}.</div>}
        {screens.map((one: any) => (
          <Row key={one.id}>
            <span style={wide}>{one.name}{one.room ? ` · ${one.room}` : ''}</span>
            <Tag c={one.connected ? 'var(--green)' : 'var(--ink-2)'}>{!one.paired ? 'not paired' : !one.connected ? 'page not open' : DOES[one.state] || 'does not answer'}</Tag>
            <button className="tool-btn" aria-label={`new code for ${one.name}`} onClick={() => void pair({ id: one.id })}>{one.paired ? 'pair again' : 'pair'}</button>
            {one.paired && <button className="tool-btn" aria-label={`unpair ${one.name}`} onClick={() => void forget(one.id)}>unpair</button>}
          </Row>
        ))}
        {waiting && <div role="status" style={{ margin: '8px 0' }}>
          <div>Type this code on {waiting.name}:</div>
          <div style={{ ...MONO, fontSize: 28, letterSpacing: '.12em' }}>{waiting.code}</div>
          <div style={quiet}>It works once, for {Math.round(waiting.seconds / 60)} minutes.</div>
        </div>}
        <form onSubmit={(ev) => { ev.preventDefault(); if (name.trim()) void pair({ name: name.trim(), room: room.trim() }); }}
          style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr auto', gap: 6, marginTop: 8 }}>
          <input aria-label="screen name" value={name} onChange={(ev) => setName(ev.target.value)} maxLength={120} placeholder="name, such as Kitchen tablet" style={inpS} />
          <input aria-label="screen room" value={room} onChange={(ev) => setRoom(ev.target.value)} maxLength={64} placeholder="room (optional)" style={inpS} />
          <button className="tool-btn" type="submit" disabled={!name.trim()}>add a screen</button>
        </form>
      </>}
      {problem && <div role="alert" style={{ ...quiet, color: 'var(--amber)' }}>{problem}</div>}
    </Card>
  );
}
