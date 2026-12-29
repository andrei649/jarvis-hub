/* H174 — uninstall from inside the app. The hub looks at the disk first (GET
   /api/admin/ops/uninstall): nothing is offered before the list of what exists is on the page.
   Each choice shows every path that goes and what stays; asking takes the name of the folder it
   is about, typed, and makes an approval card. Only the accepted card stops Nerva and removes the
   list (agents/core/uninstall_app.py). UninstallRequest is that card under Decisions. */
import React, { useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inTwo, useRomanian } from '../page-lang';
import { Card, mono, refusalReason } from '../panel-kit';

export const UNINSTALL_PATH = '/api/admin/ops/uninstall';
export const UNINSTALL_KIND = 'system.uninstall';

type Row = { path: string; what: string; kind?: string; to?: string; files?: number; bytes?: number; hint?: string };
type Entry = { name: string; files: number; bytes: number };
type Plan = { mode: string; removes: Row[]; keeps: Row[]; list_id: string; phrase: string; can_run: boolean;
  refused: { code: string; detail: string }[]; data?: { erased: Entry[]; kept: Entry[]; chat_copies: number; old_copies: number; copy_stays?: boolean } };
type Say = (en: string, ro: string) => string;

const MODES: [string, string, string, string, string][] = [
  ['desktop_app', 'Remove only the desktop app', 'Elimină doar aplicația desktop',
    'Nerva itself goes on running, and you use it in a browser.', 'Nerva rămâne pornită și o folosești în browser.'],
  ['software', 'Uninstall Nerva, keep my data', 'Dezinstalează Nerva, păstrează datele mele',
    'A later installation finds your conversations, memory and settings again.', 'O instalare ulterioară regăsește conversațiile, memoria și setările.'],
  ['software_and_data', 'Uninstall Nerva and erase my data', 'Dezinstalează Nerva și șterge datele mele',
    'One encrypted safety copy is made first. If that fails, nothing is removed.', 'Mai întâi se face o copie de siguranță criptată. Dacă nu reușește, nu se elimină nimic.'],
];
const WHAT: Record<string, [string, string]> = {
  program: ['the installed program: Python and its packages', 'programul instalat: Python și pachetele lui'],
  service: ['the background service that starts Nerva', 'serviciul de fundal care pornește Nerva'],
  desktop_app: ['the desktop app', 'aplicația desktop'],
  desktop_files: ['what the desktop app stored: window state, cache, logs', 'ce a păstrat aplicația desktop: starea ferestrei, cache, jurnale'],
  desktop_shortcut: ['a shortcut or an icon of the desktop app', 'o scurtătură sau o pictogramă a aplicației desktop'],
  desktop_build: ['the desktop app built from source', 'aplicația desktop construită din sursă'],
  data: ['your data, as listed below', 'datele tale, după lista de mai jos'],
  code: ['the folder with Nerva’s source code; delete it yourself to remove the last of it', 'folderul cu codul sursă al Nervei; șterge-l tu ca să nu mai rămână nimic'],
  your_data: ['your data', 'datele tale'],
  settings_file: ['settings and keys you wrote into this file', 'setări și chei scrise de tine în acest fișier'],
  data_kept: ['kept when data is erased: settings with stored keys, the audit log, locks', 'se păstrează când datele se șterg: setările cu cheile salvate, jurnalul de audit, fișierele de blocare'],
  profile_data: ['the data of another profile', 'datele altui profil'],
  safety_copy: ['the encrypted safety copy; delete it when you are sure', 'copia de siguranță criptată; șterge-o când ești sigur'],
  keys: ['the keys that open your backups and the safety copy', 'cheile care deschid copiile de rezervă și copia de siguranță'],
  package_manager: ['belongs to the system’s package manager', 'aparține managerului de pachete al sistemului'],
  other_service: ['a service that Nerva did not make', 'un serviciu pe care nu l-a creat Nerva'],
};

const NO_COPY: [string, string] = ['Nothing brings the data back: no safety copy is left, because NERVA_FORGET_ARCHIVE_KEEP is 0.',
  'Nimic nu aduce datele înapoi: nu rămâne nicio copie de siguranță, fiindcă NERVA_FORGET_ARCHIVE_KEEP este 0.'];

export function size(bytes: number | undefined): string {
  if (bytes == null) return '';
  if (bytes < 1000) return `${bytes} B`;
  const step = Math.min(3, Math.floor(Math.log10(bytes) / 3));
  return `${(bytes / 1000 ** step).toFixed(1)} ${['B', 'kB', 'MB', 'GB'][step]}`;
}

const small: React.CSSProperties = { fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const list: React.CSSProperties = { margin: '2px 0 6px', paddingLeft: 16, fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' };

function Paths({ label, rows, say }: { label: string; rows: Row[]; say: Say }) {
  return <>
    <div style={small}>{label}</div>
    <ul aria-label={label} style={list}>{rows.map((row) => <li key={`${row.what}:${row.path}`}>
      <span style={mono}>{row.path}</span>{row.to && <> → <span style={mono}>{row.to}</span> ({say('only the link goes', 'dispare doar legătura')})</>}
      {' · '}{say(...(WHAT[row.what] || [row.what, row.what]))}
      {row.files != null && ` · ${say('files', 'fișiere')}: ${row.files}, ${size(row.bytes)}`}
      {row.hint && <> · {row.hint}</>}
    </li>)}</ul>
  </>;
}

function Entries({ label, rows }: { label: string; rows: Entry[] }) {
  return <details><summary style={small}>{label}</summary>
    <ul aria-label={label} style={{ ...list, maxHeight: 240, overflow: 'auto' }}>{rows.map((row) => <li key={row.name}><span style={mono}>{row.name}</span> · {row.files} · {size(row.bytes)}</li>)}</ul>
  </details>;
}

function why(err: any): string {
  return typeof err?.body?.detail === 'string' && err.body.detail ? err.body.detail : refusalReason(err, String(err?.status || 'error'));
}

export function UninstallPanel() {
  const say = inTwo(useRomanian());
  const [plans, setPlans] = useState<Record<string, Plan> | null>(null);
  const [mode, setMode] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');

  const look = () => {
    setBusy(true); setNote('');
    apiGet<{ modes: Record<string, Plan> }>(UNINSTALL_PATH, { admin: true })
      .then((answer) => setPlans(answer.modes))
      .catch((err) => { setPlans(null); setNote(`${say('not shown', 'nu s-a putut afișa')} · ${why(err)}`); })
      .finally(() => setBusy(false));
  };
  const ask = (plan: Plan) => apiPost<{ task_id: number; receipt: string }>(UNINSTALL_PATH,
    { mode: plan.mode, typed: plan.phrase, list_id: plan.list_id }, { admin: true })
    .then((answer) => {
      setMode('');
      setNote(`${say(`approval card #${answer.task_id} waits under Decisions. Nothing is removed before you accept it.`,
        `cererea de aprobare nr. ${answer.task_id} așteaptă la Decizii. Nu se elimină nimic înainte să o accepți.`)} ${plan.mode === 'desktop_app' ? '' : say(
        'About a minute after that, Nerva stops and this page no longer answers.', 'La aproximativ un minut după aceea, Nerva se oprește și această pagină nu mai răspunde.')} ${
        say('What was removed is then written in', 'Ce s-a eliminat se scrie apoi în')} ${answer.receipt}`);
    })
    .catch((err) => {
      setNote(`${say('not asked', 'cererea nu s-a făcut')} · ${why(err)}`);
      if (err?.body?.error === 'changed') look();
      return false;
    });

  const plan = plans?.[mode];
  return <Card title={say('UNINSTALL', 'DEZINSTALARE')}>
    {!plans ? <>
      <p style={{ ...small, margin: '0 0 6px' }}>{say('Shows every file and folder that would go and what would stay. Looking removes nothing.',
        'Arată fiecare fișier și folder care ar dispărea și ce ar rămâne. Afișarea nu elimină nimic.')}</p>
      <button type="button" className="tool-btn" disabled={busy} onClick={look}>{busy ? say('looking…', 'se caută…') : say('show what would be removed', 'arată ce s-ar elimina')}</button>
    </> : <div role="radiogroup" aria-label={say('what to uninstall', 'ce se dezinstalează')}>
      {MODES.map(([id, en, ro, enMore, roMore]) => <label key={id} style={{ display: 'block', margin: '4px 0' }}>
        <input type="radio" name="uninstall-mode" checked={mode === id} onChange={() => { setMode(id); setNote(''); }} /> {say(en, ro)}
        <div style={{ ...small, marginLeft: 22 }}>{plans[id]?.data?.copy_stays === false ? say(...NO_COPY) : say(enMore, roMore)}</div>
      </label>)}
    </div>}
    {plan && <div role="region" aria-label={say('what would be removed', 'ce s-ar elimina')} style={{ marginTop: 6 }}>
      {plan.removes.length > 0 && <Paths label={say('Goes', 'Dispare')} rows={plan.removes} say={say} />}
      {plan.data && <>
        <Entries label={`${say('Erased in the data folder', 'Se șterge din folderul de date')} (${plan.data.erased.length})`} rows={plan.data.erased} />
        <Entries label={`${say('Kept in the data folder', 'Se păstrează în folderul de date')} (${plan.data.kept.length})`} rows={plan.data.kept} />
        {plan.data.chat_copies > 0 && <div style={small}>{say('Copies of deleted chats that go too', 'Copii ale chaturilor șterse, care dispar și ele')}: {plan.data.chat_copies}</div>}
        {plan.data.old_copies > 0 && <div style={small}>{say('Older safety copies that go too', 'Copii de siguranță mai vechi, care dispar și ele')}: {plan.data.old_copies}</div>}
      </>}
      <Paths label={say('Stays', 'Rămâne')} rows={plan.keeps} say={say} />
      {plan.refused.length > 0 ? <div role="alert" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>
        {say('Not possible from here', 'Nu se poate de aici')}:
        <ul style={list}>{plan.refused.map((row) => <li key={row.code}>{row.detail}</li>)}</ul>
      </div> : <ConfirmAction key={plan.mode + plan.list_id} tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} phrase={plan.phrase} enterConfirms={false}
        label={say('ask to uninstall…', 'cere dezinstalarea…')} armedLabel={say('make the approval card', 'creează cererea de aprobare')} onConfirm={() => ask(plan)} />}
    </div>}
    {plans && <button type="button" className="tool-btn" style={{ marginTop: 6 }} disabled={busy} onClick={look}>{say('look again', 'caută din nou')}</button>}
    {note && <div role="status" style={{ ...small, marginTop: 6, overflowWrap: 'anywhere' }}>{note}</div>}
  </Card>;
}

/** The whole of what an accepted card removes and keeps, before the decision. */
export function UninstallRequest({ task }: { task: any }) {
  const say = inTwo(useRomanian());
  const { removes, keeps, preview, receipt } = task?.payload || {};
  if (!Array.isArray(removes) || !removes.length) return <p role="alert" style={{ color: 'var(--amber)' }}>
    {say('This request does not say what it removes. Do not approve it.', 'Cererea nu spune ce elimină. Nu o aproba.')}</p>;
  const lines = (label: string, rows: unknown[]) => <>
    <div style={small}>{label}</div>
    <ul aria-label={label} style={list}>{rows.map((row, i) => <li key={i}>{String(row)}</li>)}</ul>
  </>;
  return <div role="region" aria-label={say('What this uninstall removes', 'Ce elimină această dezinstalare')} style={{ margin: '4px 0 8px 12px' }}>
    {lines(say('Goes', 'Dispare'), removes)}
    {lines(say('Stays', 'Rămâne'), Array.isArray(keeps) ? keeps : [])}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>{String(preview?.effect || '')}</div>
    <div style={small}>{say('Receipt', 'Dovadă')}: <span style={mono}>{String(receipt || '')}</span></div>
  </div>;
}
