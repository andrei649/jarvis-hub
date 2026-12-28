/* H602 — the wake word at Nerva's own computer: what is there, what is missing, the model for any wake word, and
   the microphone's start and stop (GET /api/voice/wake, POST /api/voice/wake/listen, POST|DELETE
   /api/voice/wake/models/{id}). The check asks that computer only: it contacts no address and opens no microphone.
   Nothing is downloaded before the button is pressed. */
import React, { useEffect, useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { MIC_STOP } from '../mic-lease';
import { useApi, arr, note as noteS, Card, Row, State, Tag } from '../panel-kit';

export const WAKE = '/api/voice/wake';
const LISTEN = '/api/voice/wake/listen';
const LOOK_AGAIN_MS = 1500;
const quiet = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const wide = { flex: 1, minWidth: 0, overflowWrap: 'anywhere' as const };
const megabytes = (bytes: number) => Math.max(1, Math.round(bytes / 1_000_000));
const why = (err: any) => err?.body?.detail || err?.message || 'refused';

function Model({ m, act }: { m: any; act: (work: Promise<unknown>) => void }) {
  const path = `/api/voice/wake/models/${encodeURIComponent(m.id)}`;
  const set = () => act(apiPost(path, {}, { admin: true }));
  return (
    <div role="group" aria-label={m.title} style={{ marginTop: 8 }}>
      <Row>
        <span style={wide}><b>{m.title}</b></span>
        {m.state === 'ready' && <Tag c="var(--green)">set up</Tag>}
        {m.state === 'ready' && <button className="tool-btn" onClick={() => act(apiDelete(path, { admin: true }))}>remove</button>}
        {m.state === 'downloading' && <span role="status">{`${megabytes(m.done)} of ${megabytes(m.bytes)} MB`}</span>}
        {['absent', 'changed', 'failed'].includes(m.state) && <button className="tool-btn" onClick={set}>{`set up (${megabytes(m.bytes)} MB)`}</button>}
      </Row>
      <div style={quiet}>{m.about}</div>
      <div style={quiet}>Downloaded once from <a href={m.source} target="_blank" rel="noopener noreferrer">{m.source}</a>, licence {m.licence}. Without
        the internet, copy {arr(m, 'files').join(', ')} from there into {m.folder}.</div>
      {m.state === 'changed' && <div role="status" style={{ ...quiet, color: 'var(--amber)' }}>A file of it is not the one Nerva was tested with, so it is not used.</div>}
      {m.state === 'failed' && <div role="alert" style={{ ...quiet, color: 'var(--amber)' }}>{m.message}</div>}
    </div>
  );
}

export function WakeSetup() {
  const { d, e, loading, reload } = useApi(WAKE);
  const [problem, setProblem] = useState('');
  const downloading = arr(d, 'models').some((m: any) => m.state === 'downloading');
  useEffect(() => {
    if (!downloading) return undefined;
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [downloading, reload]);
  const act = (work: Promise<unknown>) => { void work.then(() => setProblem(''), (err) => setProblem(why(err))).then(reload); };
  return (
    <Card title="WAKE WORD">
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && <>
        <Row>
          <span style={wide} role="status">{d.listening ? 'Nerva’s computer is listening for the wake word.'
            : d.stopped ? 'Somebody stopped the microphone of Nerva’s computer. It stays closed until you start it or Nerva starts again.'
              : d.ready ? 'Everything is there; it does not listen yet.' : 'Nerva’s computer does not listen for the wake word.'}</span>
          {d.listening && <button className="tool-btn" onClick={() => act(apiPost(MIC_STOP, { surface: 'host:hub' }))}>stop listening</button>}
          {!d.listening && (d.stopped || d.ready) && <button className="tool-btn" onClick={() => act(apiPost(LISTEN, {}))}>start listening</button>}
        </Row>
        <div role="group" aria-label="wake words" style={{ marginTop: 8 }}>
          {arr(d, 'words').map((w: any) => <Row key={w.word}>
            <span style={wide}><b>{w.word}</b>{w.heard ? <span style={quiet}> · say “{w.say}”</span> : <span style={quiet}> · {w.message}</span>}</span>
            <Tag c={w.heard ? 'var(--green)' : 'var(--amber)'}>{w.heard ? 'heard' : 'not heard'}</Tag></Row>)}
          <div style={quiet}>The words are in Settings, Channels, Voice.</div>
        </div>
        <div role="group" aria-label="is it ready" style={{ marginTop: 8 }}>
          {arr(d, 'checks').map((c: any) => <Row key={c.id}>
            <span style={wide}>{c.says}{!c.ok && c.fix ? <span style={quiet}> {c.fix}</span> : null}</span>
            <Tag c={c.ok ? 'var(--green)' : 'var(--amber)'}>{c.ok ? 'ok' : 'missing'}</Tag></Row>)}
        </div>
        {arr(d, 'models').map((m: any) => <Model key={m.id} m={m} act={act} />)}
        <div style={{ ...quiet, marginTop: 8 }}>What the microphone hears while it waits is looked at on this computer and dropped.</div>
      </>}
      {problem && <div role="alert" style={{ ...quiet, color: 'var(--amber)' }}>{problem}</div>}
    </Card>
  );
}
