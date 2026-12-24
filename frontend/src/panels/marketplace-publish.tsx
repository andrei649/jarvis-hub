/* H352 — publish the catalog revision on screen to a GitHub repository, by pull request, and
   take it back. Every button that would change something on GitHub asks for an approval card
   (Decisions page) and says so; only "check" asks GitHub, and only for what was decided. The
   repository's decision is shown beside the local review and never replaces it. */
import React, { useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { useApi, arr, inpS, mono, note as noteS, refusalReason, Row, SaidLine, Tag, type Said } from '../panel-kit';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { useRomanian } from './memory-removal';

type Target = { id: string; repo: string; base: string; path: string; key_name: string; status: string };
type Publication = {
  id: string; action: string; name: string; version?: string; repo: string; folder: string; state: string; url?: string;
  decision?: string; reason_text?: string; changed_there?: boolean; returns_to?: string; task_id?: number;
};

const why = (err: any) => {
  const detail = err?.body?.detail;
  return typeof detail === 'string' && detail ? detail : refusalReason(err, 'request failed');
};

export function SkillPublish({ name, revision, approved }: { name: string; revision: string; approved: boolean }) {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const { d, e, reload } = useApi('/api/skills/publishing', true, true);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const [form, setForm] = useState({ repo: '', base: 'main', path: 'skills', key_name: 'github_token' });
  const targets: Target[] = arr(d, 'targets');
  const sent: Publication[] = arr(d, 'publications').filter((row: Publication) => row.name === name);

  const run = async (work: () => Promise<any>, done: (answer: any) => string) => {
    if (busy) return;
    setBusy(true); setSaid(null);
    try {
      setSaid({ text: done(await work()) });
    } catch (err) {
      setSaid({ text: `${t('Refused', 'Refuzat')}: ${why(err)}`, bad: true });
    }
    setBusy(false); reload();
  };
  const waits = (answer: any) => t(
    `Request ${answer?.task_id} waits on the Decisions page. Nothing is sent before you approve it there.`,
    `Cererea ${answer?.task_id} așteaptă pe pagina Decizii. Nimic nu se trimite înainte să o aprobați acolo.`);
  const post = (path: string, body: object = {}) => apiPost(path, body, { admin: true });
  const states: Record<string, string> = {
    requested: t('waits for your decision', 'așteaptă decizia dumneavoastră'),
    sending: t('is being opened', 'se deschide'),
    open: t('waits for their review', 'așteaptă verificarea lor'),
    merged: t('accepted: merged', 'acceptat: integrat'),
    closed: t('rejected: closed without merging', 'respins: închis fără integrare'),
    failed: t('not opened', 'nedeschis'),
    unconfirmed: t('not known whether it was opened: check it', 'nu se știe dacă a fost deschis: verificați'),
    declined: t('you did not approve it', 'nu l-ați aprobat'),
  };
  const stateOf = (row?: Publication) => row?.decision === 'withdrawn' ? t('closed by you', 'închis de dumneavoastră')
    : states[row?.state || ''] || row?.state || t('no answer', 'niciun răspuns');
  const field = (key: keyof typeof form, label: string, width: number) => <input aria-label={label} placeholder={label}
    title={label} value={form[key]} onChange={(ev) => setForm((cur) => ({ ...cur, [key]: ev.target.value.trim() }))}
    style={{ ...inpS, width }} />;

  return <section aria-label={t('Publish to GitHub', 'Publicare pe GitHub')}>
    <h3 style={{ ...noteS, margin: '10px 0 2px' }}>{t('Publish to GitHub', 'Publicare pe GitHub')}</h3>
    {e && <div role="alert" style={{ color: 'var(--amber)' }}>{t('The publish targets could not be read', 'Destinațiile de publicare nu au putut fi citite')} · {String(e)}</div>}
    <div style={noteS}>{t(
      'A skill goes out as a pull request that the people of the repository accept or close. Its files are readable by everyone who can read the repository, also after it is closed.',
      'O abilitate pleacă sub forma unui pull request pe care oamenii depozitului îl acceptă sau îl închid. Fișierele ei pot fi citite de oricine poate citi depozitul, și după ce este închis.')}</div>
    {!approved && targets.length > 0 && <div>{t('Approve this catalog revision before publishing it.', 'Aprobați această revizie din catalog înainte de publicare.')}</div>}
    {targets.map((target) => <Row key={target.id}>
      <span style={{ ...mono, minWidth: 0, overflowWrap: 'anywhere' }}>{target.repo}</span>
      <Tag>{target.base}</Tag><Tag>{target.path}</Tag><Tag>{target.key_name}</Tag>
      {target.status === 'active'
        ? <button type="button" className="tool-btn" disabled={!approved || busy} aria-label={`${t('Ask to publish to', 'Cere publicarea în')} ${target.repo}`}
            onClick={() => void run(() => post('/api/skills/publishing/publish', { name, target: target.id, expected_revision: revision }), waits)}>
            {t('ask to publish', 'cere publicarea')}</button>
        : <Tag c="var(--amber)">{t('waits for your decision', 'așteaptă decizia dumneavoastră')}</Tag>}
      <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={t('remove', 'elimină')} ariaLabel={`${t('Remove target', 'Elimină destinația')} ${target.repo}`}
        disabled={busy} onConfirm={() => run(() => apiDelete(`/api/skills/publishing/targets/${encodeURIComponent(target.id)}`, { admin: true }),
          () => t('Target removed. Pull requests opened there stay.', 'Destinație eliminată. Pull requesturile deschise acolo rămân.'))} />
    </Row>)}
    {sent.map((row) => <div key={row.id} style={{ margin: '4px 0', overflowWrap: 'anywhere' }}>
      <Row>
        <span>{row.action === 'rollback' ? t('take back', 'retragere') : row.version} → <span style={mono}>{row.repo}/{row.folder}</span></span>
        <Tag c={row.state === 'merged' ? 'var(--green)' : ['closed', 'failed', 'unconfirmed'].includes(row.state) ? 'var(--amber)' : undefined}>{stateOf(row)}</Tag>
        {row.url && <a href={row.url} target="_blank" rel="noopener noreferrer">{t('pull request', 'pull request')}</a>}
        {['open', 'unconfirmed'].includes(row.state) && <button type="button" className="tool-btn" disabled={busy}
          aria-label={`${t('Check', 'Verifică')} ${row.id}`} onClick={() => void run(() => post(`/api/skills/publishing/${row.id}/refresh`),
            (answer) => `${row.repo}: ${stateOf(answer?.publication)}`)}>{t('check', 'verifică')}</button>}
        {['open', 'merged'].includes(row.state) && <button type="button" className="tool-btn" disabled={busy}
          aria-label={`${t('Ask to take back', 'Cere retragerea')} ${row.id}`} onClick={() => void run(() => post(`/api/skills/publishing/${row.id}/rollback`), waits)}>
          {row.state === 'open' ? t('ask to close it', 'cere închiderea') : t('ask to restore the earlier folder', 'cere restaurarea dosarului anterior')}</button>}
      </Row>
      {row.returns_to && <div style={noteS}>{t('Returns the folder to', 'Readuce dosarul la')}: {row.returns_to}</div>}
      {row.changed_there && <div style={noteS}>{t('Its branch was changed there after it was published.', 'Ramura a fost schimbată acolo după publicare.')}</div>}
      {row.reason_text && <div style={noteS}>{row.reason_text}</div>}
    </div>)}
    <details>
      <summary style={{ cursor: 'pointer' }}>{t('Add a repository', 'Adaugă un depozit')}</summary>
      <div style={noteS}>{t(
        'First store a GitHub key in Secrets, under the name github_token or github_token_ and a word of yours. It needs to write contents and pull requests of that one repository.',
        'Mai întâi salvați o cheie GitHub în Secrets, sub numele github_token sau github_token_ și un cuvânt ales. Are nevoie de scriere pentru conținut și pull requesturi, doar în acel depozit.')}</div>
      <form style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }} onSubmit={(ev) => { ev.preventDefault(); void run(() => post('/api/skills/publishing/targets', form), waits); }}>
        {field('repo', t('owner/repository', 'proprietar/depozit'), 180)}
        {field('base', t('branch', 'ramură'), 90)}
        {field('path', t('folder of skills', 'dosarul abilităților'), 110)}
        {field('key_name', t('name of the stored key', 'numele cheii salvate'), 150)}
        <button type="submit" className="tool-btn" disabled={busy || !/^[^/\s]+\/[^/\s]+$/.test(form.repo)}>{t('ask to add', 'cere adăugarea')}</button>
      </form>
    </details>
    <SaidLine said={said} />
  </section>;
}
