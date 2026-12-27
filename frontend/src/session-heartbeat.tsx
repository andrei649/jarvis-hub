import React, { useEffect, useRef, useState } from 'react';
import { apiFetchOnce, apiGet } from './api/client';
import { isNetworkedOrigin, loadOwnerSession, ownerSession } from './api/owner-session';
import { selectableChatAgents, type ChatAgent } from './chat-routing-policy';
import { showDateTime } from './clock';
import { defineStrings, pick } from './frame/strings';

type Heartbeat = { revision: string; prompt: string; agent: string; channel: string; status: 'active' | 'running' | 'paused' | 'done'; interval_seconds: number; limit: number; runs: number; next_at: number | null; last_started_at: number | null; last_finished_at: number | null; reason: string | null };
type State = { heartbeat: Heartbeat | null; scheduler_running: boolean };
type Action = 'start' | 'pause' | 'resume' | 'clear';

const words = defineStrings({
  en: { title: 'This conversation: recurring instruction', needsSaved: 'Save and open a conversation before scheduling an instruction.', loading: 'Loading recurring instruction…', failed: 'Could not load the recurring instruction.', refresh: 'Refresh recurring instruction', changed: 'This instruction changed elsewhere. Refresh before making another change.', uncertain: 'The result could not be confirmed. Refresh before making another change.', scheduler: 'Scheduler', available: 'Available', unavailable: 'Unavailable', prompt: 'Instruction', agent: 'Agent', cadence: 'Repeat every (minutes)', limit: 'Maximum runs', next: 'Next run', status: 'Status', reason: 'Reason', runs: 'Runs', none: 'None', never: 'Not scheduled', start: 'Start recurring instruction', confirm: 'Confirm start', cancel: 'Cancel', pause: 'Pause recurring instruction', resume: 'Resume recurring instruction', clear: 'Clear recurring instruction', disclosure: 'This starts recurring normal owner turns in this saved conversation. The selected agent uses a local model. Its tools can use the network.', updates: 'In Chat, select Refresh saved messages to see replies. Pausing or clearing stops future runs. A turn already underway can finish.', invalid: 'Enter an instruction of at most 2,000 characters, without a leading slash, a cadence of 1–1,440 minutes, and 1–100 runs.' },
  ro: { title: 'Această conversație: instrucțiune recurentă', needsSaved: 'Salvează și deschide o conversație înainte de programarea instrucțiunii.', loading: 'Se încarcă instrucțiunea recurentă…', failed: 'Instrucțiunea recurentă nu a putut fi încărcată.', refresh: 'Actualizează instrucțiunea recurentă', changed: 'Instrucțiunea a fost schimbată în altă parte. Actualizează înainte de altă modificare.', uncertain: 'Rezultatul nu a putut fi confirmat. Actualizează înainte de altă modificare.', scheduler: 'Planificator', available: 'Disponibil', unavailable: 'Indisponibil', prompt: 'Instrucțiune', agent: 'Agent', cadence: 'Repetă la fiecare (minute)', limit: 'Număr maxim de rulări', next: 'Următoarea rulare', status: 'Stare', reason: 'Motiv', runs: 'Rulări', none: 'Niciuna', never: 'Neprogramată', start: 'Pornește instrucțiunea recurentă', confirm: 'Confirmă pornirea', cancel: 'Anulează', pause: 'Pune instrucțiunea pe pauză', resume: 'Reia instrucțiunea', clear: 'Șterge instrucțiunea', disclosure: 'Aceasta pornește ture normale recurente ale proprietarului în conversația salvată. Agentul ales folosește un model local. Instrumentele sale pot folosi rețeaua.', updates: 'În Chat, apasă Actualizează mesajele salvate pentru a vedea răspunsurile. Pauza sau ștergerea oprește rulările viitoare. O rulare începută se poate încheia.', invalid: 'Introdu o instrucțiune de cel mult 2.000 de caractere, fără slash inițial, un interval de 1–1.440 minute și 1–100 de rulări.' },
});

const STATES = defineStrings({
  en: { active: 'active', running: 'running', paused: 'paused', done: 'done' },
  ro: { active: 'activă', running: 'în curs', paused: 'în pauză', done: 'încheiată' },
});

export function SessionHeartbeat({ lang, sessionId, instance, agent, agents, onAvailabilityChange }: { lang: string; sessionId: string; instance: string | null; agent: string; agents: ChatAgent[]; onAvailabilityChange: (exists: boolean) => void }) {
  const k = lang === 'ro' ? words.ro : words.en;
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState('');
  const [blocked, setBlocked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [prompt, setPrompt] = useState('');
  const [chosenAgent, setChosenAgent] = useState(agent === 'athena' ? 'jarvis' : agent);
  const [minutes, setMinutes] = useState(60);
  const [limit, setLimit] = useState(10);
  const scope = `${sessionId}\u0000${instance || ''}`;
  const currentScope = useRef(scope);
  const mounted = useRef(true);
  currentScope.current = scope;
  const choices = selectableChatAgents(agents, false).filter(choice => choice.id !== 'athena');
  const path = `/sessions/${encodeURIComponent(sessionId)}/heartbeat`;
  const time = (value: number | null) => value == null ? k.never : showDateTime(value * 1000, lang);

  async function load() {
    if (!sessionId || !instance) return;
    const requested = scope;
    setError(''); setBusy(true);
    try {
      const result = await apiGet<State>(`${path}?expected_session_instance=${encodeURIComponent(instance)}`, { admin: true });
      if (!mounted.current || currentScope.current !== requested) return;
      setState(result); setBlocked(false); onAvailabilityChange(!!result.heartbeat);
    } catch (error) {
      if (mounted.current && currentScope.current === requested) {
        setBlocked(true);
        setError((error as { status?: number }).status === 409 ? k.changed : k.failed);
      }
    } finally { if (mounted.current && currentScope.current === requested) setBusy(false); }
  }
  useEffect(() => { void load(); }, [sessionId, instance]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  async function act(action: Action) {
    if (!instance || busy || blocked || !state) return;
    const requested = scope;
    setBusy(true); setError('');
    try {
      if (isNetworkedOrigin() && !ownerSession()) await loadOwnerSession();
      const body = { expected_session_instance: instance, action, revision: state.heartbeat?.revision ?? null,
        ...(action === 'start' ? { prompt: prompt.trim(), agent: chosenAgent, interval_seconds: minutes * 60, limit } : {}) };
      const response = await apiFetchOnce(path, { method: 'POST', admin: true, body });
      if (!mounted.current || currentScope.current !== requested) return;
      if (!response.ok) {
        setBlocked(true);
        setError(response.status === 409 ? k.changed : k.uncertain);
        return;
      }
      const result = await response.json() as State;
      if (!mounted.current || currentScope.current !== requested) return;
      setState(result); onAvailabilityChange(!!result.heartbeat); setConfirm(false);
    } catch { if (mounted.current && currentScope.current === requested) { setBlocked(true); setError(k.uncertain); } }
    finally { if (mounted.current && currentScope.current === requested) setBusy(false); }
  }

  const valid = !!prompt.trim() && Array.from(prompt.trim()).length <= 2000 && !prompt.trim().startsWith('/') &&
    Number.isInteger(minutes) && minutes >= 1 && minutes <= 1440 && Number.isInteger(limit) && limit >= 1 && limit <= 100 && choices.some(choice => choice.id === chosenAgent);
  const hb = state?.heartbeat;
  return <section aria-label={k.title} style={{ borderTop: '1px solid var(--panel-line)', marginTop: 16, paddingTop: 16 }}>
    <h3>{k.title}</h3>
    {!sessionId || !instance ? <p>{k.needsSaved}</p> : <>
      {!state && !error && <p role="status">{k.loading}</p>}
      {error && <p role="alert">{error}</p>}
      <button type="button" onClick={() => void load()} disabled={busy}>{k.refresh}</button>
      {state && <>
        <p>{k.scheduler}: {state.scheduler_running ? k.available : k.unavailable}</p>
        {hb ? <div>
          <dl>
            <dt>{k.prompt}</dt><dd style={{ whiteSpace: 'pre-wrap' }}>{hb.prompt}</dd>
            <dt>{k.agent}</dt><dd>{hb.agent}</dd>
            <dt>{k.cadence}</dt><dd>{hb.interval_seconds / 60}</dd>
            <dt>{k.limit}</dt><dd>{hb.limit}</dd>
            <dt>{k.runs}</dt><dd>{hb.runs}</dd>
            <dt>{k.next}</dt><dd>{time(hb.next_at)}</dd>
            <dt>{k.status}</dt><dd>{pick(STATES, lang)[hb.status] ?? hb.status}</dd>
            {hb.reason && <><dt>{k.reason}</dt><dd>{hb.reason}</dd></>}
          </dl>
          <p>{k.updates}</p>
          {(hb.status === 'active' || hb.status === 'running') && <button type="button" disabled={busy || blocked} onClick={() => void act('pause')}>{k.pause}</button>}{' '}
          {hb.status === 'paused' && hb.runs < hb.limit && <button type="button" disabled={busy || blocked || !state.scheduler_running} onClick={() => void act('resume')}>{k.resume}</button>}{' '}
          <button type="button" disabled={busy || blocked} onClick={() => void act('clear')}>{k.clear}</button>
        </div> : <form onSubmit={event => { event.preventDefault(); if (valid) setConfirm(true); else setError(k.invalid); }}>
          <label style={{ display: 'block' }}>{k.prompt}<textarea value={prompt} maxLength={2000} onChange={event => setPrompt(event.target.value)} rows={4} style={{ display: 'block', width: '100%', boxSizing: 'border-box' }} /></label>
          <label>{k.agent}<select value={chosenAgent} onChange={event => setChosenAgent(event.target.value)}>{choices.map(choice => <option key={choice.id} value={choice.id}>{choice.name || choice.id}</option>)}</select></label>{' '}
          <label>{k.cadence}<input type="number" min="1" max="1440" value={minutes} onChange={event => setMinutes(Number(event.target.value))} /></label>{' '}
          <label>{k.limit}<input type="number" min="1" max="100" value={limit} onChange={event => setLimit(Number(event.target.value))} /></label>
          {!confirm ? <p><button type="submit" disabled={busy || blocked || !state.scheduler_running || !valid}>{k.start}</button></p> : <div role="group" aria-label={k.confirm}>
            <p>{k.disclosure}</p>
            <button type="button" disabled={busy || blocked || !valid || !state.scheduler_running} onClick={() => void act('start')}>{k.confirm}</button>{' '}
            <button type="button" disabled={busy} onClick={() => setConfirm(false)}>{k.cancel}</button>
          </div>}
        </form>}
      </>}
    </>}
  </section>;
}
