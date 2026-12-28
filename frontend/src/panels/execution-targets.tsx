/* Execution targets (H219) — where terminal commands run.

   The owner chooses one target; a command that names none goes there, whether the model, a quick command or
   /verify asks for it. The hub's own switches in .env stay above this page: a target they hold off says
   which one is missing. Nothing runs from here: "try it" makes a request that waits in Approvals.

   GET /api/environments/targets · PUT /api/environments/chosen · PUT /api/environments/targets/{name} · POST /api/environments/try */
import React, { useState } from 'react';
import { apiPost, apiPut } from '../api/client';
import { showDateTime } from '../clock';
import { Card, State, Tag, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { defineStrings, pick } from '../frame/strings';
import { useRomanian } from './memory-removal';

export const TARGETS_PATH = '/api/environments/targets';

export type Target = {
  name: string; backend: 'local' | 'docker' | 'ssh'; usable: boolean; enabled: boolean; chosen: boolean;
  why: { code: string; needs: string[]; said: string } | null; last_used: string | null;
};
type Listing = { targets: Target[]; chosen: string; saved: boolean; missing: string | null };

const META: React.CSSProperties = { ...noteS, color: 'var(--ink-2)' };
const PLACES = defineStrings({
  en: { local: 'this computer', docker: 'a container on this computer, without network', ssh: 'another machine, over SSH' },
  ro: { local: 'acest calculator', docker: 'un container pe acest calculator, fără rețea', ssh: 'alt calculator, prin SSH' },
});

/** What keeps commands from a target, in the language of the page. */
export function whyWords(target: Target, ro: boolean): string {
  const why = target.why;
  if (!why) return '';
  if (!ro) return why.said;
  const needs = why.needs.join(', ');
  return ({
    reserved: 'Numele este rezervat. Nicio comandă nu poate rula acolo.',
    flags: `Pune ${needs} pe 1 în .env-ul hub-ului și pornește hub-ul din nou.`,
    docker: 'Docker nu răspunde pe acest calculator. O comandă pentru container nu rulează niciodată în afara lui.',
    undeclared: `Niciun calculator folosibil cu acest nume nu este în ${needs}.`,
    switched_off: 'L-ai oprit tu.',
  } as Record<string, string>)[why.code] ?? why.said;
}

const refused = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error);

export function ExecutionTargetsPanel() {
  const ro = useRomanian();
  const { d, e, loading, reload } = useApi(TARGETS_PATH, true, true);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const listing = d as Listing | null;
  const targets = Array.isArray(listing?.targets) ? listing!.targets : [];
  const chosen = targets.find((t) => t.chosen);

  const make = async (change: () => Promise<unknown>, done: (reply: any) => string) => {
    setBusy(true); setSaid(null);
    try { setSaid({ bad: false, text: done(await change()) }); } catch (error) { setSaid({ bad: true, text: refused(error) }); }
    setBusy(false);
    reload();
  };
  const use = (t: Target) => make(() => apiPut('/api/environments/chosen', { target: t.name }, { admin: true }),
    () => (ro ? `De acum comenzile rulează pe ${t.name}. O cerere care așteaptă deja rămâne pe ținta scrisă pe ea.`
      : `Commands run on ${t.name} from now on. A request that waits already keeps the target written on it.`));
  const flip = (t: Target) => make(() => apiPut(`/api/environments/targets/${t.name}`, { enabled: !t.enabled }, { admin: true }),
    () => (t.enabled ? (ro ? `${t.name} este oprit.` : `${t.name} is off.`) : (ro ? `${t.name} este pornit.` : `${t.name} is on.`)));
  const tryIt = () => make(() => apiPost('/api/environments/try', {}, { admin: true }),
    (reply) => (ro ? `Cererea ${reply.task_id} așteaptă în Aprobări. După ce o aprobi, răspunsul ei spune unde a rulat.`
      : `Request ${reply.task_id} waits in Approvals. Once you approve it, its answer says where it ran.`));

  return <Card title={ro ? 'UNDE RULEAZĂ COMENZILE' : 'EXECUTION TARGETS'} live={d ? 'live' : undefined} onReload={reload}
    sub={ro ? 'ținta comenzilor de terminal care nu numesc una' : 'where a terminal command runs that names no target'}>
    <State e={e} loading={loading} n={d ? 1 : 0} />
    {said && <div role={said.bad ? 'alert' : 'status'} style={{ ...META, color: said.bad ? 'var(--red)' : 'var(--ink-2)' }}>{said.text}</div>}
    {listing?.missing && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>{ro
      ? `Ținta aleasă, ${listing.missing}, nu mai există. Comenzile sunt refuzate până alegi alta.`
      : `The target you chose, ${listing.missing}, is gone. Commands are refused until you choose another.`}</div>}
    {chosen && !chosen.usable && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>{ro
      ? `Comenzile ar merge pe ${chosen.name}, care nu poate rula nimic acum, așa că sunt refuzate.`
      : `Commands would go to ${chosen.name}, which can run nothing now, so they are refused.`}</div>}
    {targets.map((t) => <section key={t.name} aria-label={t.name} data-testid={`target-${t.name}`} style={{ borderTop: '1px solid var(--panel-line)', padding: '6px 0' }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={mono}>{t.name}</span>
        <Tag c={t.usable ? 'var(--green)' : 'var(--ink-2)'}>{t.usable ? (ro ? 'gata' : 'ready') : (ro ? 'nu poate rula' : 'cannot run')}</Tag>
        {t.chosen && <Tag c="var(--cyan)">{ro ? 'comenzile rulează aici' : 'commands run here'}</Tag>}
        {t.why?.code !== 'reserved' && <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
          {t.chosen && t.usable && <button type="button" className="tool-btn" disabled={busy} onClick={tryIt}>{ro ? 'încearcă…' : 'try it…'}</button>}
          {!t.chosen && <button type="button" className="tool-btn" disabled={busy || !t.usable} aria-label={`${ro ? 'folosește' : 'use'} ${t.name}`}
            onClick={() => use(t)}>{ro ? 'folosește' : 'use this target'}</button>}
          <button type="button" className="tool-btn" disabled={busy} aria-label={`${t.enabled ? (ro ? 'oprește' : 'switch off') : (ro ? 'pornește' : 'switch on')} ${t.name}`}
            onClick={() => flip(t)}>{t.enabled ? (ro ? 'oprește' : 'switch off') : (ro ? 'pornește' : 'switch on')}</button>
        </span>}
      </div>
      <div style={META}>{pick(PLACES, ro ? 'ro' : 'en')[t.backend] ?? t.backend}
        {t.last_used && ` · ${ro ? 'ultima comandă' : 'last command'} ${showDateTime(t.last_used)}`}</div>
      {t.why && <div style={{ ...META, overflowWrap: 'anywhere' }}>{whyWords(t, ro)}</div>}
    </section>)}
    {d && <div style={{ ...META, borderTop: '1px solid var(--panel-line)', paddingTop: 6 }}>{ro
      ? 'Terminalul din aplicație, scripturile programate, verificările unui obiectiv și sub-agenții lucrează cu fișiere de pe acest calculator, așa că cererile lor îl numesc pe el.'
      : 'The terminal of the app, scheduled scripts, the checks of a goal and sub-agents work with files of this computer, so their requests name it.'}</div>}
  </Card>;
}
