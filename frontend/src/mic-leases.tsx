/* H247 — who holds each microphone, in the voice settings: the hub's lease table
   (GET /api/voice/mic). Each device names its holder (host:hub — the hub's wake-word
   listener; hud:<tab>; mobile:<device>) with pause and stop; a paused lease can be
   resumed (the hub asks again: consent, and whether another surface holds the device).
   The kinds the owner allows to open a microphone are shown (voice.mic_surfaces), and whether
   the hub's own sign for an open microphone is on its screen, with the reason when not (H222). */
import React, { useEffect, useState } from 'react';
import { apiGet, apiPost } from './api/client';
import { LABEL, MONO } from './theme/type';

export const MIC_STATUS = '/api/voice/mic';
const MIC_PAUSE = '/api/voice/mic/pause';
const MIC_RESUME = '/api/voice/mic/resume';
const MIC_STOP_ANY = '/api/voice/mic/stop';

/** Why the hub's sign is not on its screen (REASONS in agents/core/voice/cue.py). */
const NO_SIGN: Record<string, string> = {
  turned_off: "the sign is switched off (Settings → voice → mic_cue)",
  no_display: "Nerva's hub has no screen here: it runs without a desktop, or as a service of the system",
  no_tkinter: "its Python cannot draw a window: install tkinter (on Debian and Ubuntu the package python3-tk)",
  not_visible: "the system does not show the sign",
  not_answering: "the sign stopped answering and is started again",
  exited: "the sign ended and is started again",
};

const small = { padding: '0 5px', fontSize: 'var(--n-fs-meta)' };
/* Messages and status lines are words; a device and its holder (`default · hud:<tab>`) are
   identifiers and take MONO on their own span. */
const line = { display: 'flex', alignItems: 'center', gap: 6, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '3px 0' };

export function MicLeases() {
  const [st, setSt] = useState<any>(null);
  const [note, setNote] = useState('');
  const load = () => apiGet<any>(MIC_STATUS).then(setSt).catch(() => setSt({ error: true }));
  useEffect(() => { load(); }, []);
  const act = (path: string, surface: string) => apiPost(path, { surface })
    .then(() => { setNote(''); load(); })
    .catch((err: any) => { setNote(err?.body?.detail || err?.body?.error || 'refused'); load(); });
  if (!st) return null;
  if (st.error) return <div style={line}>microphones: the hub did not answer</div>;
  const devices = Array.isArray(st.devices) ? st.devices : [];
  const paused = Array.isArray(st.paused) ? st.paused : [];
  return (
    <div role="region" aria-label="microphones" style={{ marginTop: 8 }}>
      <div style={{ ...LABEL, color: 'var(--accent-light)', fontSize: 'var(--n-fs-meta)' }}>MICROPHONES</div>
      {devices.length === 0 && paused.length === 0 && <div style={line}>no microphone is open</div>}
      {devices.map((d: any) => (
        <div key={d.device} style={line}>
          <span style={MONO}>{d.device} · {d.holder.surface}</span>
          <button className="tool-btn" style={small} onClick={() => act(MIC_PAUSE, d.holder.surface)} aria-label={`pause ${d.holder.surface}`}>pause</button>
          <button className="tool-btn" style={small} onClick={() => act(MIC_STOP_ANY, d.holder.surface)} aria-label={`stop ${d.holder.surface}`}>stop</button>
        </div>
      ))}
      {paused.map((p: any) => (
        <div key={p.surface} style={line}>
          <span>{p.device} · {p.surface} (paused{p.paused_by ? ` by ${p.paused_by}` : ''})</span>
          <button className="tool-btn" style={small} onClick={() => act(MIC_RESUME, p.surface)} aria-label={`resume ${p.surface}`}>resume</button>
        </div>
      ))}
      {st.cue?.shown && <div style={line}>a sign on the screen of Nerva's computer says that a microphone is open</div>}
      {st.cue?.reason && st.cue.reason !== 'starting' && (
        <div role="status" style={{ ...line, color: 'var(--amber)' }}>
          <span>a microphone is open and Nerva's computer shows no sign of it:</span> <span>{NO_SIGN[st.cue.reason] || st.cue.message}</span>
        </div>
      )}
      <div style={{ ...line, color: 'var(--ink-2)' }}>allowed: {(st.allowed || []).join(', ') || 'none'}</div>
      {note && <div role="alert" style={{ ...line, color: 'var(--amber)' }}>{note}</div>}
    </div>
  );
}
