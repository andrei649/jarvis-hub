import React, { useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { useApi, arr, mono, note as noteS, asLive, Card, State, Row, Tag, refusalReason } from '../panel-kit';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { useRomanian } from './memory-removal';
import { PackageScan, scanBlocks, type Scan } from './package-scan';
import { SkillAsks, type Asks } from './skill-asks';
import { SkillPublish } from './marketplace-publish';
import { showDateTime, showStamp } from '../clock';
import { defineStrings, pick } from '../frame/strings';

type Revision = {
  revision: string; sha256: string; version: string; published_at: string;
  review_status: string; signed: boolean; agents: string[]; requires: string[];
  description: string; author: string;
};
type Versions = { name: string; current: Revision; archived: Revision[] };
type Preview = { source_revision: string; installed: boolean; added: string[]; changed: string[]; removed: string[]; unchanged: number; signature_check?: 'verified' | 'integrity_only' | 'unverified'; scan?: Scan; privileges?: Asks; added_privileges?: Asks; changed_code?: string[] };

const FILE_CHANGES = defineStrings({
  en: { added: 'added', changed: 'changed', removed: 'removed' },
  ro: { added: 'Adăugate', changed: 'Modificate', removed: 'Eliminate' },
});

export function MarketplacePanel() {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const { d, e, loading, reload } = useApi('/api/skills/marketplace', true, true);
  const skills = arr(d, 'skills');
  const [name, setName] = useState('');
  const [versions, setVersions] = useState<Versions | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewError, setPreviewError] = useState('');
  const [selected, setSelected] = useState('');
  const [detailLoading, setDetailLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [messageError, setMessageError] = useState(false);
  const sequence = useRef(0);

  const load = async (skillName: string) => {
    const mine = ++sequence.current;
    setName(skillName); setVersions(null); setPreview(null); setPreviewError(''); setSelected('');
    setMessage(''); setMessageError(false); setDetailLoading(true);
    try {
      const result = await apiGet<Versions>(`/api/skills/marketplace/${encodeURIComponent(skillName)}/versions`, { admin: true });
      if (mine !== sequence.current) return;
      if (result.name !== skillName || !/^[0-9a-f]{64}$/i.test(result.current?.revision || '') || !Array.isArray(result.archived)) throw new Error('invalid revision response');
      setVersions(result); setDetailLoading(false);
      try {
        const p = await apiGet<Preview>(`/api/skills/marketplace/${encodeURIComponent(skillName)}/install-preview?expected_revision=${encodeURIComponent(result.current.revision)}`, { admin: true });
        if (mine !== sequence.current) return;
        if (!/^[0-9a-f]{64}$/i.test(p.source_revision || '') || !Array.isArray(p.added) || !Array.isArray(p.changed) || !Array.isArray(p.removed)) throw new Error('invalid install preview');
        setPreview(p);
      } catch (err) {
        if (mine === sequence.current) setPreviewError(Number((err as any)?.status) === 409
          ? t('Catalog changed. Review revisions again before installing.', 'Catalogul s-a schimbat. Verificați din nou reviziile înainte de instalare.')
          : `${t('Install preview unavailable', 'Previzualizarea instalării nu este disponibilă')}: ${refusalReason(err, 'request failed')}`);
      }
    } catch (err) {
      if (mine === sequence.current) {
        setDetailLoading(false); setMessageError(true);
        setMessage(`${t('Could not load revisions', 'Nu s-au putut încărca reviziile')}: ${refusalReason(err, 'request failed')}`);
      }
    }
  };

  const mutate = async (path: string, body: object) => {
    if (!versions || busy || detailLoading) return false;
    const mine = sequence.current;
    setBusy(true); setMessage('');
    try {
      const answer: any = await apiPost(path, body, { admin: true });
      if (mine !== sequence.current) {
        setBusy(false); setMessageError(false);
        setMessage(t('Action completed while the view refreshed. Review revisions again.', 'Acțiunea s-a încheiat în timpul actualizării. Verificați din nou reviziile.'));
        return false;
      }
      setBusy(false);
      setMessageError(false);
      reload();
      void load(versions.name);
      setMessage(path.endsWith('/install') && answer?.quarantined === true
        ? t('Installed and held for your review: it does not run until you approve it in PENDING SKILLS.', 'Instalat și oprit pentru revizuire: nu rulează până nu îl aprobați în PENDING SKILLS.')
        : path.endsWith('/install')
        ? t('Catalog package installed. Review the current catalog and local files again.', 'Pachetul din catalog a fost instalat. Verificați din nou catalogul și fișierele locale.')
        : path.endsWith('/rollback')
          ? t('Catalog revision restored. Installed files were not changed.', 'Revizia din catalog a fost restaurată. Fișierele instalate nu au fost modificate.')
          : t('Catalog review updated. Refreshing revisions and install preview.', 'Revizuirea din catalog a fost actualizată. Se actualizează reviziile și previzualizarea instalării.'));
      return true;
    } catch (err) {
      if (mine !== sequence.current) {
        setBusy(false); setMessageError(true);
        setMessage(t('Action result is stale. Review revisions again.', 'Rezultatul acțiunii este depășit. Verificați din nou reviziile.'));
        return false;
      }
      setBusy(false);
      setMessageError(true);
      if (Number((err as any)?.status) === 409) {
        ++sequence.current; setVersions(null); setPreview(null); setSelected('');
        setMessage(t('Stale revision or local files changed. Review revisions and local edits again before any action.', 'Revizia sau fișierele locale s-au schimbat. Verificați din nou reviziile și modificările locale înainte de orice acțiune.'));
      } else setMessage(`${t('Refused', 'Refuzat')}: ${refusalReason(err, 'request failed')}`);
      return false;
    }
  };

  const current = versions?.current;
  const target = versions?.archived.find((revision) => revision.revision === selected);
  const canInstall = !!(current && preview?.source_revision && !previewError && current.review_status === 'approved' && !scanBlocks(preview.scan) && !busy && !detailLoading);
  const status = (value: string) => {
    if (value === 'approved') return t('approved', 'aprobată');
    if (value === 'rejected') return t('rejected', 'respinsă');
    return t('pending', 'în așteptare');
  };
  const published = (value: string) => {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : showDateTime(date, ro ? 'ro' : 'en');
  };
  const facts = (revision: Revision) => <div style={{ ...noteS, margin: '4px 0 8px', overflowWrap: 'anywhere' }}>
    <div>{revision.description || t('No description', 'Fără descriere')}</div>
    <div>{published(revision.published_at)} · {status(revision.review_status)}</div>
    <div>{t('Author', 'Autor')} · {revision.author && revision.author !== 'unknown' ? revision.author : t('unknown', 'necunoscut')}</div>
    <div>{t('Declared agents', 'Agenți declarați')} · {revision.agents?.join(', ') || '—'}</div>
    <div>{t('Declared requirements', 'Cerințe declarate')} · {revision.requires?.join(', ') || '—'}</div>
    <details>
      <summary style={{ cursor: 'pointer' }}>SHA-256 · {revision.sha256.slice(0, 12)}…</summary>
      <div>{revision.signed ? t('Signature present', 'Semnătură prezentă') : t('Signature absent', 'Semnătură absentă')}</div>
      <div>{t('Published', 'Publicat')} · {showStamp(revision.published_at, ro ? 'ro' : 'en')}</div>
      <div>{t('Package SHA-256', 'SHA-256 pachet')} · <span style={mono}>{revision.sha256}</span></div>
      <div>{t('Revision ID', 'ID revizie')} · <span style={mono}>{revision.revision}</span></div>
    </details>
  </div>;

  return <Card title="SKILLS MARKETPLACE" live={asLive(d)} sub={skills.length} onReload={() => { ++sequence.current; setVersions(null); setPreview(null); setSelected(''); reload(); }}>
    <State e={e} loading={loading} n={skills.length} />
    {skills.map((skill) => <Row key={skill.name}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, alignItems: 'center', minWidth: 0 }}>
        <span style={{ ...mono, color: 'var(--accent-light)', minWidth: 0, overflowWrap: 'anywhere' }}>{skill.name}</span>
        <Tag>{skill.version || '—'}</Tag>
        {skill.installable === false ? <Tag>{t('broker only', 'doar broker')}</Tag> : <Tag>{status(skill.review_status)}</Tag>}
        {skill.installable === false
          ? <span style={noteS}>{t('Acquired package: deploy through the sandbox broker.', 'Pachet achiziționat: se instalează prin brokerul izolat.')}</span>
          : <button className="tool-btn" aria-label={`${t('Review revisions for', 'Verifică reviziile pentru')} ${skill.name}`} disabled={busy} onClick={() => void load(skill.name)}>{t('review revisions', 'verifică reviziile')}</button>}
      </div>
    </Row>)}
    {name && <section aria-label={`${t('Revisions for', 'Revizii pentru')} ${name}`} style={{ marginTop: 10, borderTop: '1px solid var(--panel-line)', paddingTop: 8 }}>
      <div style={{ ...mono, color: 'var(--accent-light)', overflowWrap: 'anywhere' }}>{name}</div>
      {detailLoading && <div role="status">{t('Loading revisions…', 'Se încarcă reviziile…')}</div>}
      {current && <>
        <h3 style={{ ...noteS, margin: '8px 0 2px' }}>{t('Current catalog revision', 'Revizia curentă din catalog')} · {current.version}</h3>
        {facts(current)}
        {preview && <div style={noteS}>{preview.signature_check === 'verified'
          ? t('The keyed signature matches.', 'Semnătura corespunde cheii configurate.')
          : preview.signature_check === 'integrity_only'
            ? t('Checksum verified. Signer not verified.', 'Suma de control corespunde. Identitatea autorului rămâne neverificată.')
            : t('Signature not verified.', 'Semnătura nu a fost verificată.')}</div>}
        <PackageScan scan={preview?.scan} />
        <div>{t('Catalog changes do not replace installed files.', 'Modificările din catalog nu înlocuiesc fișierele instalate.')}</div>
        {current.review_status !== 'approved' && <ConfirmAction
          key={`approve-${current.revision}`} tier={RISK_TIER.REVERSIBLE}
          label={t('Approve current revision', 'Aprobă revizia curentă')}
          armedLabel={t('Confirm approve current revision', 'Confirmă aprobarea reviziei curente')}
          disabled={busy} repeatConfirms={false}
          onConfirm={() => mutate('/api/skills/marketplace/review', { name, status: 'approved', expected_revision: current.revision })}
        />}
        {current.review_status !== 'rejected' && <ConfirmAction
          key={`reject-${current.revision}`} tier={RISK_TIER.REVERSIBLE}
          label={t('Reject current revision', 'Respinge revizia curentă')}
          armedLabel={t('Confirm reject current revision', 'Confirmă respingerea reviziei curente')}
          disabled={busy} repeatConfirms={false}
          onConfirm={() => mutate('/api/skills/marketplace/review', { name, status: 'rejected', expected_revision: current.revision })}
        />}
        <h3 style={{ ...noteS, margin: '10px 0 2px' }}>{t('Archived catalog revisions', 'Revizii arhivate în catalog')}</h3>
        {versions!.archived.length === 0 && <div>{t('No archived revision available.', 'Nu există revizii arhivate.')}</div>}
        {versions!.archived.map((revision) => <div key={revision.revision} style={{ display: 'block', margin: '6px 0' }}>
          <label><input type="radio" name="marketplace-revision" aria-label={`${t('Select revision', 'Selectează revizia')} ${revision.version}, ${t('published', 'publicată')} ${showStamp(revision.published_at, ro ? 'ro' : 'en')}, SHA-256 ${revision.sha256}`} checked={selected === revision.revision} disabled={busy} onChange={() => setSelected(revision.revision)} /> {t('Version', 'Versiunea')} {revision.version}</label>
          {facts(revision)}
        </div>)}
        {target && <ConfirmAction
          key={`restore-${target.revision}`} tier={RISK_TIER.REVERSIBLE}
          label={t('Restore catalog revision', 'Restaurează revizia din catalog')}
          armedLabel={t('Confirm restore catalog revision', 'Confirmă restaurarea reviziei din catalog')}
          prompt={`${t('Restore', 'Restaurează')} ${target.version} (SHA-256 ${target.sha256.slice(0, 12)}…, ${t('revision', 'revizie')} ${target.revision.slice(0, 12)}…) ${t('to the catalog? Installed files stay as they are.', 'în catalog? Fișierele instalate rămân neschimbate.')}`}
          disabled={busy} repeatConfirms={false}
          onConfirm={() => mutate(`/api/skills/marketplace/${encodeURIComponent(name)}/rollback`, { expected_revision: current.revision, target_revision: target.revision })}
        />}
        <SkillPublish name={name} revision={current.revision} approved={current.review_status === 'approved'} />
        <h3 style={{ ...noteS, margin: '10px 0 2px' }}>{t('Installed files', 'Fișiere instalate')}</h3>
        {previewError && <div role="alert" style={{ color: 'var(--red)' }}>{previewError}</div>}
        {!preview && !previewError && <div role="status">{t('Installed files not checked yet.', 'Fișierele instalate nu au fost verificate încă.')}</div>}
        {preview && <>
          <div>{preview.installed ? t('A local copy is installed.', 'O copie locală este instalată.') : t('No local copy is installed.', 'Nu există o copie locală instalată.')} {t('Unchanged files', 'Fișiere neschimbate')}: {preview.unchanged}</div>
          {(['added', 'changed', 'removed'] as const).map((kind) => <div key={kind}>{pick(FILE_CHANGES, ro ? 'ro' : 'en')[kind]}: {preview[kind].length ? <ul>{preview[kind].map((path) => <li key={path} style={{ ...mono, overflowWrap: 'anywhere' }}>{path}</li>)}</ul> : '—'}</div>)}
          <SkillAsks asks={preview.privileges} added={preview.added_privileges} changedCode={arr(preview, 'changed_code')} update={preview.installed} />
          <div style={{ ...noteS, color: 'var(--amber)' }}>{t('Back up local edits first. Installing replaces the local files and removes prior execution approval.', 'Faceți mai întâi o copie de siguranță a modificărilor locale. Instalarea înlocuiește fișierele locale și elimină aprobarea anterioară de execuție.')}</div>
        </>}
        {current.review_status !== 'approved' && <div>{t('Approve this catalog revision before installing.', 'Aprobați această revizie din catalog înainte de instalare.')}</div>}
        <ConfirmAction
          key={`install-${current.revision}-${preview?.source_revision || ''}`}
          tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} phrase="INSTALL"
          label={t('Install current catalog revision', 'Instalează revizia curentă din catalog')}
          armedLabel={t('Confirm install current catalog revision', 'Confirmă instalarea reviziei curente din catalog')}
          prompt={t('Back up local edits. Type INSTALL to replace installed files and remove prior execution approval.', 'Salvați modificările locale. Scrieți INSTALL pentru a înlocui fișierele instalate și a elimina aprobarea anterioară de execuție.')}
          disabled={!canInstall} repeatConfirms={false}
          onConfirm={() => mutate('/api/skills/marketplace/install', { name, expected_revision: current.revision, expected_source: preview!.source_revision })}
        />
      </>}
    </section>}
    {message && <div role={messageError ? 'alert' : 'status'} style={{ ...noteS, color: messageError ? 'var(--red)' : 'var(--green)', marginTop: 6 }}>{message}</div>}
  </Card>;
}
