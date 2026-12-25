/* H641 / H203 — a profile as one file: export the running one, or preview a file and make a
   new profile from it.

   The hub decides everything shown here. The preview is a full trial build that is thrown
   away; the import sends the same file with the digest the preview returned, so what the
   owner read is what is imported. It only ever makes a new profile: one that exists is
   compared, not changed. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPostZip } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { defineStrings, pick, type Lang } from '../frame/strings';
import { Card, inpS, mono, note as noteS, taS } from '../panel-kit';

const STRINGS = defineStrings({
  en: {
    title: 'PROFILE FILES', exportHead: 'Export this profile', export: 'export this profile', exporting: 'exporting…',
    exportNote: 'Settings, personas, skills, jobs, projects, boards, model committees and denials go into the file. Keys, addresses, folders, chat ids, memory, history, missions and permissions stay here. Afterwards you see by name what stayed.',
    saved: 'Started download of', stayed: 'Stayed here', importHead: 'Import a profile', file: 'Profile file',
    name: 'New profile name', preview: 'preview', previewing: 'checking…', from: 'Digest', holds: 'In the file',
    settings: 'Settings that change from the shipped values', persona: 'Persona', warnings: 'Warnings',
    notApplied: 'Not applied', setUp: 'Stayed in the profile it came from. Set up yourself what you need of it', conflicts: 'Profile {name} exists already. In both',
    problems: 'This file cannot be imported', review: 'In the new profile, new agents stay retired, skills wait for your review and jobs stay paused until you turn each on.',
    exists: 'Import only makes a new profile. {name} is free.', use: 'use {name}', import: 'import as {name}',
    confirm: 'make profile {name}', made: 'Made profile {name}. Start it from the Nerva checkout:', was: 'was', error: 'The hub did not answer.',
    jobs: 'Jobs', none: 'nothing',
  },
  ro: {
    title: 'FIȘIERE DE PROFIL', exportHead: 'Exportă acest profil', export: 'exportă acest profil', exporting: 'se exportă…',
    exportNote: 'În fișier intră setările, personalitățile, abilitățile, sarcinile, proiectele, tablele, comitetele de modele și refuzurile. Cheile, adresele, folderele, identificatorii de chat, memoria, istoricul, misiunile și permisiunile rămân aici. După export vezi pe nume ce a rămas.',
    saved: 'A început descărcarea', stayed: 'Au rămas aici', importHead: 'Importă un profil', file: 'Fișier de profil',
    name: 'Numele noului profil', preview: 'previzualizează', previewing: 'se verifică…', from: 'Amprentă', holds: 'În fișier',
    settings: 'Setări diferite de valorile livrate', persona: 'Personalitate', warnings: 'Avertismente',
    notApplied: 'Nu se aplică', setUp: 'Au rămas în profilul de origine. Configurează tu ce îți trebuie din ele', conflicts: 'Profilul {name} există deja. În ambele',
    problems: 'Fișierul nu poate fi importat', review: 'În noul profil, agenții noi rămân retrași, abilitățile așteaptă verificarea ta, iar sarcinile rămân în pauză până le activezi.',
    exists: 'Importul creează doar un profil nou. {name} este liber.', use: 'folosește {name}', import: 'importă ca {name}',
    confirm: 'creează profilul {name}', made: 'Profilul {name} a fost creat. Pornește-l din directorul Nerva:', was: 'era', error: 'Hubul nu a răspuns.',
    jobs: 'Sarcini', none: 'nimic',
  },
});

type Row = { item: string; reason: string; value?: unknown };
type Preview = {
  digest: string; name: string; target: 'new' | 'empty' | 'in_use'; free_name: string | null; can_import: boolean;
  conflicts: { kind: string; item: string; detail: string }[]; holds: Record<string, string[]>;
  personas: { agent: string; text: string }[]; jobs: { name: string; schedule: string; action: Record<string, unknown> }[];
  settings: { setting: string; from: unknown; to: unknown }[]; warnings: string[]; problems: string[];
  not_applied: Row[]; left_out: Row[];
};

const small = { ...noteS, fontSize: 'var(--n-fs-meta)' };
const fill = (text: string, name: string) => text.replace('{name}', name);

function reasonOf(err: any, fallback: string): string[] {
  const body = err?.body;
  const said = typeof body?.detail === 'string' ? body.detail : fallback;
  return [said, ...(Array.isArray(body?.problems) ? body.problems.map(String) : [])];
}

function saveFile(name: string, base64: string): void {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: 'application/zip' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  try { a.click(); } finally { a.remove(); setTimeout(URL.revokeObjectURL.bind(URL), 1000, url); }
}

function List({ title, rows, tone }: { title: string; rows: string[]; tone?: string }) {
  if (!rows.length) return null;
  return <div style={{ marginTop: 8 }}>
    <strong style={{ ...small, color: tone }}>{title}</strong>
    <ul style={{ ...small, margin: '2px 0 0', paddingLeft: 18, overflowWrap: 'anywhere' }}>{rows.map((row, i) => <li key={i}>{row}</li>)}</ul>
  </div>;
}

export function ProfileBundlesPanel() {
  const [lang, setLang] = useState<Lang>(() => (document.documentElement.lang === 'ro' ? 'ro' : 'en'));
  useEffect(() => {
    const observer = new MutationObserver(() => setLang(document.documentElement.lang === 'ro' ? 'ro' : 'en'));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
    return () => observer.disconnect();
  }, []);
  const s = pick(STRINGS, lang);
  const [busy, setBusy] = useState<'' | 'export' | 'preview' | 'import'>('');
  const [exported, setExported] = useState<{ filename: string; left_out: Row[] } | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState('');
  const [plan, setPlan] = useState<Preview | null>(null);
  const [made, setMade] = useState('');
  const [errors, setErrors] = useState<string[]>([]);
  const asked = useRef(0);
  const reasons = (rows: Row[]) => rows.map((r) => `${r.item}: ${r.reason}${'value' in r ? ` (${s.was} ${JSON.stringify(r.value)})` : ''}`);
  const reset = () => { asked.current++; setPlan(null); setErrors([]); setMade(''); };

  const doExport = async () => {
    setBusy('export'); setErrors([]); setExported(null);
    try {
      const got = await apiGet<{ filename: string; data: string; left_out: Row[] }>('/api/admin/profile-bundle', { admin: true });
      saveFile(got.filename, got.data);
      setExported(got);
    } catch (err) { setErrors(reasonOf(err, s.error)); } finally { setBusy(''); }
  };
  const doPreview = async (as: string) => {
    if (!file) return;
    reset();
    const mine = asked.current;
    setBusy('preview');
    try {
      const got = await apiPostZip<Preview>(`/api/admin/profile-bundle/preview${as ? `?name=${encodeURIComponent(as)}` : ''}`, file);
      if (mine === asked.current) { setPlan(got); setName(got.name); }
    } catch (err) { if (mine === asked.current) setErrors(reasonOf(err, s.error)); } finally { setBusy(''); }
  };
  const doImport = async () => {
    if (!file || !plan) return false;
    setBusy('import'); setErrors([]);
    try {
      await apiPostZip(`/api/admin/profile-bundle/import?name=${encodeURIComponent(plan.name)}&digest=${encodeURIComponent(plan.digest)}`, file);
      setMade(plan.name); setPlan(null);
      return true;
    } catch (err) { setErrors(reasonOf(err, s.error)); return true; } finally { setBusy(''); }
  };

  return <Card title={s.title}>
    <strong>{s.exportHead}</strong>
    <p style={small}>{s.exportNote}</p>
    <button type="button" className="tool-btn" disabled={!!busy} onClick={() => void doExport()}>{busy === 'export' ? s.exporting : s.export}</button>
    {exported && <div role="status" style={small}>{s.saved} {exported.filename}<List title={s.stayed} rows={reasons(exported.left_out)} /></div>}

    <div style={{ marginTop: 14, borderTop: '1px solid var(--panel-line)', paddingTop: 10, display: 'grid', gap: 8 }}>
      <strong>{s.importHead}</strong>
      <label style={small}>{s.file} <input type="file" accept=".zip,application/zip" disabled={!!busy}
        onChange={(e) => { setFile(e.target.files?.[0] ?? null); setName(''); reset(); }} /></label>
      <label style={small}>{s.name} <input style={{ ...inpS, ...mono }} value={name} maxLength={32} disabled={!!busy}
        onChange={(e) => { setName(e.target.value); reset(); }} /></label>
      <div><button type="button" className="tool-btn" disabled={!file || !!busy} onClick={() => void doPreview(name.trim())}>
        {busy === 'preview' ? s.previewing : s.preview}</button></div>
    </div>
    {errors.length > 0 && <div role="alert" style={{ ...small, color: 'var(--red)' }}>{errors.map((e, i) => <div key={i}>{e}</div>)}</div>}
    {made && <p role="status" style={small}>{fill(s.made, made)}<br /><code>python scripts/nerva.py profile start {made} --port 8123</code></p>}

    {plan && <section aria-label={`${s.preview} ${plan.name}`} style={{ marginTop: 10 }}>
      <div style={{ ...small, ...mono, overflowWrap: 'anywhere' }}>{s.from}: {plan.digest}</div>
      <List title={s.problems} rows={plan.problems} tone="var(--red)" />
      <List title={fill(s.conflicts, plan.name)} rows={plan.conflicts.map((c) => `${c.kind} ${c.item}: ${c.detail}`)} tone="var(--amber)" />
      {plan.free_name && <p style={small}>{fill(s.exists, plan.free_name)} <button type="button" className="tool-btn" disabled={!!busy}
        onClick={() => { const free = plan.free_name as string; setName(free); void doPreview(free); }}>{fill(s.use, plan.free_name)}</button></p>}
      <List title={s.holds} rows={Object.entries(plan.holds).filter(([, v]) => v.length).map(([k, v]) => `${k}: ${v.join(', ')}`)} />
      <List title={s.settings} rows={plan.settings.map((c) => `${c.setting}: ${JSON.stringify(c.from)} → ${JSON.stringify(c.to)}`)} />
      <List title={s.jobs} rows={plan.jobs.map((j) => `${j.name} · ${j.schedule} · ${JSON.stringify(j.action)}`)} />
      {plan.personas.map((p) => <label key={p.agent} style={{ ...small, display: 'block', marginTop: 8 }}>{s.persona} {p.agent}
        <textarea readOnly value={p.text} style={{ ...taS, ...mono, minHeight: 120 }} /></label>)}
      <List title={s.warnings} rows={plan.warnings} tone="var(--amber)" />
      <List title={s.notApplied} rows={reasons(plan.not_applied)} />
      <List title={s.setUp} rows={reasons(plan.left_out)} />
      <p style={small}>{s.review}</p>
      {plan.can_import && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={fill(s.import, plan.name)}
        armedLabel={fill(s.confirm, plan.name)} onConfirm={doImport} />}
    </section>}
  </Card>;
}
