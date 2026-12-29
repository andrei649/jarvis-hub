/* H529 — what is said in a recording, when and by whom.

   One audio file goes to POST /api/voice/stt?detail=1, the engine that also hears voice notes. The hub keeps
   neither the file nor the text. A field the engine does not give is null in the answer and is named here:
   an engine that cannot tell people apart must not look like a recording of one person. */
import React, { useEffect, useRef, useState } from 'react';
import { apiPostChatFile } from '../api/client';
import { Card, note } from '../panel-kit';

type Part = { start: number; end: number; text: string; speaker: number | null };
type Word = { start: number | null; end: number | null; text: string };
type Heard = { text: string; engine: string; words: Word[] | null; segments: Part[] | null; speakers: number | null; problems: string[] };

const small: React.CSSProperties = { ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', lineHeight: 1.5, marginTop: 6 };

/** Seconds from the start of the recording: 0:02.5, 1:05:00.0. */
export function at(seconds: number): string {
  const tenths = Math.round(seconds * 10);
  const [h, m, s] = [Math.floor(tenths / 36000), Math.floor(tenths / 600) % 60, (tenths % 600) / 10];
  return `${h ? `${h}:${String(m).padStart(2, '0')}` : m}:${s.toFixed(1).padStart(4, '0')}`;
}

/** What the answer lacks, in words. */
export function missing(heard: Heard): string[] {
  const refused = heard.problems.length > 0;
  return [
    !heard.segments?.length && !heard.words?.length
      ? (refused ? 'The times it gave cannot be right and are not shown.' : 'This speech engine gives no times.')
      : refused && 'Some of the times it gave cannot be right and are not shown.',
    heard.speakers === null && 'This speech engine does not tell who speaks.',
  ].filter((line): line is string => typeof line === 'string');
}

export function HeardRecordingCard() {
  const [heard, setHeard] = useState<Heard | null>(null);
  const [status, setStatus] = useState('');
  const [failed, setFailed] = useState('');
  const running = useRef<AbortController | null>(null);
  useEffect(() => () => running.current?.abort(), []);

  const listen = async (file: File | undefined) => {
    if (!file) return;
    running.current?.abort();
    const mine = running.current = new AbortController();
    setHeard(null); setFailed(''); setStatus(`Listening to ${file.name}…`);
    try {
      const answer = await apiPostChatFile('/api/voice/stt?detail=1', file, mine.signal);
      const body = await answer.json().catch(() => null);
      if (mine.signal.aborted) return;
      if (!answer.ok) throw new Error(body?.error || `The hub answered ${answer.status}.`);
      const text = String(body?.text ?? '').trim();
      if (text === '[silence]' || !text) setStatus('Nothing is said in it.');
      else if (/^\[STT (error|unavailable)/.test(text)) throw new Error(`Not transcribed: ${text.slice(1, -1)}`);
      else { setStatus(''); setHeard({ ...body, problems: body.problems ?? [] }); }
    } catch (err: any) {
      if (!mine.signal.aborted) { setStatus(''); setFailed(String(err?.message || err)); }
    }
  };

  return (
    <Card title="WORDS OF A RECORDING">
      <label style={note}>Audio file{' '}
        <input type="file" accept="audio/*" onChange={(e) => { void listen(e.target.files?.[0]); e.target.value = ''; }} />
      </label>
      {status && <div role="status" style={small}>{status}</div>}
      {failed && <div role="alert" style={{ ...small, color: 'var(--red)' }}>{failed}</div>}
      {heard && (
        <>
          {heard.segments?.length ? (
            <ol aria-label="What is said" style={{ listStyle: 'none', margin: '8px 0 0', padding: 0 }}>
              {heard.segments.map((part, i) => (
                <li key={i} style={{ ...note, color: 'var(--ink)', marginTop: 4 }}>
                  <span style={{ color: 'var(--ink-2)' }}>{at(part.start)}–{at(part.end)}</span>{' '}
                  {part.speaker !== null && <strong>Speaker {part.speaker}: </strong>}{part.text}
                </li>
              ))}
            </ol>
          ) : <p style={{ ...note, color: 'var(--ink)' }}>{heard.text}</p>}
          {!!heard.words?.length && (
            <details style={small}>
              <summary>When each word is said</summary>
              {heard.words.map((word, i) => (
                <span key={i}>{word.text}{word.start === null ? ' ' : ` (${at(word.start)}) `}</span>
              ))}
            </details>
          )}
          <div style={small}>Heard by {heard.engine}. {missing(heard).join(' ')}</div>
        </>
      )}
      <div style={small}>
        The speech engine that hears your voice notes reads the file. Nerva keeps neither the file nor the text.
      </div>
    </Card>
  );
}
