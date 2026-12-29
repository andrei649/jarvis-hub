import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from './api/client';
import { refusalReason } from './panel-kit';
import { programWords, type Program } from './panels/processes';
import { defineStrings } from './frame/strings';

/* H241 — the programs this conversation left running, with a stop for each. The hub is asked for this
   conversation alone, and a stop names it too, so this window cannot end the work of another one.
   GET /api/processes?session_id= · POST /api/processes/{id}/stop?session_id= */

const EVERY_MS = 5_000;
const words = defineStrings({
  en: { title: 'Programs of this conversation', none: 'This conversation has no background programs.',
    stop: 'Stop', stopped: 'Stopped, with everything it started:', gone: 'That program does not belong to this conversation any more.', all: 'All programs are in Build → Automate → Background programs.' },
  ro: { title: 'Programele acestei conversații', none: 'Această conversație nu are programe în fundal.',
    stop: 'Oprește', stopped: 'S-a oprit, cu tot ce pornise:', gone: 'Programul acela nu mai este al acestei conversații.', all: 'Toate programele sunt în Build → Automate → Programe în fundal.' },
});

/** Mount it with a key that changes with the conversation and with who is signed in. */
export function SessionPrograms({ lang, sessionId }: { lang: string; sessionId: string }) {
  const ro = lang === 'ro';
  const k = ro ? words.ro : words.en;
  const [programs, setPrograms] = useState<Program[] | null>(null);
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState('');
  const here = useRef(true);
  const of = `session_id=${encodeURIComponent(sessionId)}`;

  const load = useCallback(async () => {
    try {
      const reply = await apiGet<{ processes?: Program[] }>(`/api/processes?limit=20&${of}`, { admin: true });
      if (here.current) setPrograms(Array.isArray(reply?.processes) ? reply.processes : []);
    } catch (error) {
      if (here.current) setSaid({ bad: true, text: refusalReason(error) });
    }
  }, [of]);
  useEffect(() => {
    here.current = true;
    void load();
    return () => { here.current = false; };
  }, [load]);
  const running = !!programs?.some(program => program.status === 'running');
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => { void load(); }, EVERY_MS);
    return () => window.clearInterval(timer);
  }, [running, load]);

  async function stop(program: Program) {
    setBusy(program.id); setSaid(null);
    try {
      const reply = await apiPost<Partial<Program>>(`/api/processes/${program.id}/stop?${of}`, {}, { admin: true });
      const goesOn = reply?.status === 'running';          // its machine does not answer, or it does not end
      if (here.current) setSaid({ bad: goesOn, text: goesOn
        ? `${program.id}: ${programWords({ ...program, ...reply }, Date.now() / 1000, ro)}` : `${k.stopped} ${program.id}` });
    } catch (error) {
      if (here.current) setSaid({ bad: true, text: (error as { status?: number }).status === 404 ? k.gone : refusalReason(error) });
    }
    if (!here.current) return;
    setBusy('');
    void load();
  }

  const now = Date.now() / 1000;
  return <section aria-label={k.title} style={{ borderTop: '1px solid var(--panel-line)', paddingTop: 12 }}>
    <h3>{k.title}</h3>
    {said && <p role={said.bad ? 'alert' : 'status'}>{said.text}</p>}
    {programs?.length === 0 && <p>{k.none}</p>}
    {!!programs?.length && <ul style={{ paddingInlineStart: 20 }}>{programs.map(program => <li key={program.id} style={{ margin: '12px 0', overflowWrap: 'anywhere' }}>
      <code>{program.command}</code>
      <div>{programWords(program, now, ro)}</div>
      {program.status === 'running' && <button type="button" disabled={busy === program.id} aria-label={`${k.stop} ${program.id}`}
        onClick={() => void stop(program)}>{k.stop}</button>}
    </li>)}</ul>}
    <p>{k.all}</p>
  </section>;
}
