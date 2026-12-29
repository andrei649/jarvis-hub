/* H211 — UI plugins: pages made by other people. Review one (every file, in full), ask for the install
   (a card on the Decisions page), open it in its sealed frame, take a permission away, remove it.
   Nothing of a plugin runs before its card is accepted and the owner opens it here. */
import React, { useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPatch, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inTwo, useRomanian } from '../page-lang';
import { Card, Row, SaidLine, State, Tag, arr, inpS, mono, note, refusalReason, useApi, type Said } from '../panel-kit';
import { PluginFrame, sourceWords, type Plugin } from './ui-plugin-frame';

type File = { path: string; sha256: string; bytes: number; text: string | null; notes: string[] };
type Review = {
  package_sha256: string; id: string; name: string; version: string; description: string; source: Plugin['source'] & { ref?: string };
  reads: { id: string; what: string }[]; actions: { id: string; what: string }[]; files: File[];
  installed: null | { version: string; same: boolean; readable: boolean; asks_more: string[]; added?: string[]; removed?: string[];
    changed?: string[]; diffs?: Record<string, string | null>; source: Plugin['source'] };
};
const code = { ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 420, overflow: 'auto', margin: '4px 0', padding: 8, background: 'var(--n-field-bg)' } as const;
const from = (source: Plugin['source']) => (source.kind === 'github' ? source.repo : `folder ${source.folder}`);
const why = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error, 'no answer from the hub');

function ReviewView({ review, busy, asked, onAsk, onDrop }: { review: Review; busy: boolean; asked: boolean; onAsk: () => void; onDrop: () => void }) {
  const t = inTwo(useRomanian());
  const old = review.installed;
  const words: Record<string, string> = {
    hidden_characters: t('has hidden characters, written out below as \\u{…}', 'are caractere ascunse, scrise mai jos ca \\u{…}'),
    long_lines: t('has very long lines: it was probably packed by a program and is hard to review', 'are linii foarte lungi: probabil a fost împachetat de un program și este greu de verificat'),
  };
  const asks = (rows: { id: string; what: string }[]) => (rows.length
    ? <ul style={{ margin: '2px 0', paddingLeft: 18 }}>{rows.map((row) => <li key={row.id}>{row.what}</li>)}</ul> : <div>{t('nothing', 'nimic')}</div>);
  return <section aria-label={t('Review of the plugin', 'Verificarea pluginului')} style={{ ...note, borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8 }}>
    <Row><strong>{review.name}</strong><span style={mono}>{review.id}</span><Tag>{review.version}</Tag></Row>
    {review.description && <p style={{ margin: '4px 0' }}>{review.description}</p>}
    <div style={{ overflowWrap: 'anywhere' }}>{t('From', 'De la')} <span style={mono}>{sourceWords(review.source)}{review.source.ref ? ` (${review.source.ref})` : ''}</span></div>
    <div style={{ overflowWrap: 'anywhere' }}>sha256 <span style={mono}>{review.package_sha256}</span></div>
    <h3 style={{ ...note, margin: '8px 0 0' }}>{t('What it may read', 'Ce are voie să citească')}</h3>{asks(review.reads)}
    <h3 style={{ ...note, margin: '8px 0 0' }}>{t('What it may ask', 'Ce are voie să ceară')}</h3>{asks(review.actions)}
    {old && <div role="note" style={{ margin: '8px 0' }}>
      {old.same ? t('Exactly these files are installed.', 'Exact aceste fișiere sunt instalate.')
        : `${t('It replaces version', 'Înlocuiește versiunea')} ${old.version}.`}
      {from(old.source) !== from(review.source) && <strong role="alert"> {t('It comes from another place than the installed one', 'Vine din alt loc decât cel instalat')}: {from(old.source)}.</strong>}
      {old.asks_more.length > 0 && <strong> {t('It asks for more than before', 'Cere mai mult decât înainte')}: {old.asks_more.join(', ')}.</strong>}
      {!old.same && old.readable && <> {t('Changed', 'Schimbate')}: {old.changed?.join(', ') || '–'}. {t('Added', 'Adăugate')}: {old.added?.join(', ') || '–'}. {t('Removed', 'Eliminate')}: {old.removed?.join(', ') || '–'}.</>}
      {Object.entries(old.diffs || {}).map(([path, diff]) => <details key={path}><summary>{t('What changes in', 'Ce se schimbă în')} {path}</summary>
        <pre style={code} tabIndex={0}>{diff ?? t('The file is too large to compare line by line. Read it below.', 'Fișierul este prea mare pentru o comparație pe linii. Citiți-l mai jos.')}</pre></details>)}
    </div>}
    <h3 style={{ ...note, margin: '8px 0 0' }}>{t('Every file', 'Toate fișierele')} ({review.files.length})</h3>
    {review.files.map((file) => <details key={file.path}>
      <summary><span style={mono}>{file.path}</span> · {file.bytes} B{file.notes.length > 0 && <strong> · {file.notes.map((one) => words[one] || one).join('; ')}</strong>}</summary>
      <div style={{ ...mono, overflowWrap: 'anywhere' }}>sha256 {file.sha256}</div>
      {file.text === null ? <div>{t('A picture. It cannot run.', 'O imagine. Nu poate rula.')}</div> : <pre style={code} tabIndex={0}>{file.text}</pre>}
    </details>)}
    <p style={{ margin: '8px 0' }}>{t(
      'Its scripts run in a sealed frame, only while you have it open here. They cannot reach the hub, the rest of this page or the internet. They can draw anything in their box, also something false.',
      'Scripturile lui rulează într-un cadru izolat, doar cât timp îl țineți deschis aici. Nu pot ajunge la hub, la restul paginii sau la internet. Pot desena orice în caseta lor, inclusiv ceva fals.')}</p>
    <Row>
      <button type="button" className="tool-btn" disabled={busy || asked || !!old?.same} onClick={onAsk}>{t('ask to install', 'cere instalarea')}</button>
      <button type="button" className="tool-btn" disabled={busy} onClick={onDrop}>{t('close the review', 'închide verificarea')}</button>
    </Row>
  </section>;
}

export function UiPluginsPanel() {
  const ro = useRomanian(), t = inTwo(ro);
  const { d, e, loading, reload } = useApi('/api/ui-plugins', true, true);
  const [form, setForm] = useState({ repo: '', ref: '', path: '' });
  const [folder, setFolder] = useState('');
  const [review, setReview] = useState<Review | null>(null);
  const [open, setOpen] = useState<Plugin | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const plugins: Plugin[] = arr(d, 'plugins'), folders: string[] = arr(d, 'folders');
  const waiting: { task_id: number; plugin: string; version: string; package_sha256: string; approved: boolean }[] = arr(d, 'waiting');
  const halted = (d as any)?.halted as string | null | undefined;

  // An approved card is applied by the hub's next round: look again until it is there.
  const installing = waiting.some((row) => row.approved);
  useEffect(() => {
    if (!installing) return undefined;
    const timer = setInterval(reload, 5000);
    return () => clearInterval(timer);
  }, [installing, reload]);

  const run = async (work: () => Promise<string>) => {
    if (busy) return;
    setBusy(true); setSaid(null);
    try { setSaid({ text: await work() }); } catch (error) { setSaid({ text: `${t('Refused', 'Refuzat')}: ${why(error)}`, bad: true }); }
    setBusy(false); reload();
  };
  const read = (body: Record<string, string>) => run(async () => {
    setReview(null);
    const seen = await apiPost<Review>('/api/ui-plugins/review', body, { admin: true });
    setReview(seen);
    return t('Read. Nothing is installed; look at the files below.', 'Citit. Nimic nu este instalat; uitați-vă la fișierele de mai jos.');
  });
  const ask = () => run(async () => {
    const answer = await apiPost<{ task_id: number }>('/api/ui-plugins/install', { package_sha256: review!.package_sha256 }, { admin: true });
    setReview(null);
    return t(`Request ${answer.task_id} waits on the Decisions page. The plugin is installed when you approve it there.`,
      `Cererea ${answer.task_id} așteaptă pe pagina Decizii. Pluginul se instalează când o aprobați acolo.`);
  });
  const change = (plugin: Plugin, body: object, words: string) => run(async () => {
    if (open?.id === plugin.id) setOpen(null);
    await apiPatch(`/api/ui-plugins/${plugin.id}`, body, { admin: true });
    return words;
  });
  const files = (digest: string, name: string) => <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Show the files of', 'Arată fișierele')} ${name}`}
    onClick={() => void run(async () => { setReview(await apiGet<Review>(`/api/ui-plugins/package/${digest}`, { admin: true })); return t('Its files are below.', 'Fișierele lui sunt mai jos.'); })}>
    {t('show its files', 'arată fișierele')}</button>;
  const field = (key: keyof typeof form, label: string, width: number) => <input aria-label={label} placeholder={label} title={label}
    value={form[key]} onChange={(event) => setForm((now) => ({ ...now, [key]: event.target.value }))} style={{ ...inpS, width, maxWidth: '100%' }} />;

  return <Card title={t('UI PLUGINS', 'PLUGINURI DE INTERFAȚĂ')} sub={t('pages made by other people', 'pagini făcute de alți oameni')} onReload={reload}>
    <p style={{ ...note, margin: '0 0 8px' }}>{t(
      'A plugin adds a page of its own. You read its files, you approve the install, and it runs sealed in a frame on this page. A plugin never sees your chats, memory, files or decisions.',
      'Un plugin adaugă o pagină a lui. Îi citiți fișierele, aprobați instalarea, iar el rulează izolat într-un cadru pe această pagină. Un plugin nu vede niciodată conversațiile, memoria, fișierele sau deciziile dumneavoastră.')}</p>
    <State e={e} loading={loading && !d} n={1} />
    {halted && <div role="alert" style={{ ...note, color: 'var(--amber)' }}>{halted === 'emergency_stop'
      ? t('The emergency stop is on. No plugin is shown until you resume.', 'Oprirea de urgență este activă. Niciun plugin nu este arătat până la reluare.')
      : t('The hub runs in safe mode, which leaves plugins out.', 'Hubul rulează în modul sigur, care lasă pluginurile deoparte.')}</div>}
    {d && !plugins.length && <div style={note}>{t('No plugin is installed.', 'Niciun plugin nu este instalat.')}</div>}
    {plugins.map((plugin) => <section key={plugin.id} aria-label={`${t('Plugin', 'Plugin')} ${plugin.id}`} style={{ ...note, borderTop: '1px solid var(--panel-line)', padding: '8px 0' }}>
      <Row>
        <strong>{plugin.name}</strong><span style={mono}>{plugin.id}</span><Tag>{plugin.version}</Tag>
        <span style={{ ...mono, overflowWrap: 'anywhere' }}>{sourceWords(plugin.source)}</span>
        {!plugin.enabled && <Tag c="var(--amber)">{t('off', 'oprit')}</Tag>}
        <button type="button" className="tool-btn" disabled={busy || !plugin.enabled || !!halted || open?.id === plugin.id} aria-label={`${t('Open', 'Deschide')} ${plugin.name}`}
          onClick={() => { setSaid(null); setOpen(plugin); }}>{t('open', 'deschide')}</button>
        <button type="button" className="tool-btn" disabled={busy} aria-label={`${plugin.enabled ? t('Turn off', 'Oprește') : t('Turn on', 'Pornește')} ${plugin.name}`}
          onClick={() => void change(plugin, { enabled: !plugin.enabled }, plugin.enabled ? t('Turned off.', 'Oprit.') : t('Turned on.', 'Pornit.'))}>
          {plugin.enabled ? t('turn off', 'oprește') : t('turn on', 'pornește')}</button>
        {files(plugin.package_sha256, plugin.name)}
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={t('remove', 'elimină')} ariaLabel={`${t('Remove', 'Elimină')} ${plugin.name}`} disabled={busy}
          onConfirm={() => run(async () => {
            if (open?.id === plugin.id) setOpen(null);
            const gone = await apiDelete<{ files_left: boolean }>(`/api/ui-plugins/${plugin.id}`, { admin: true });
            return gone.files_left ? t('Removed. Some of its files could not be deleted from the disk; they are not used.', 'Eliminat. Unele fișiere nu au putut fi șterse de pe disc; nu sunt folosite.')
              : t('Removed, with its files.', 'Eliminat, împreună cu fișierele lui.');
          })} />
      </Row>
      {plugin.permissions.map((one) => <label key={one.id} style={{ display: 'block', padding: '2px 0' }}>
        <input type="checkbox" checked={one.on} disabled={busy}
          onChange={(event) => void change(plugin, { permission: one.id, on: event.target.checked }, t('Changed.', 'Schimbat.'))} />{' '}
        {one.kind === 'read' ? t('may read', 'poate citi') : t('may', 'poate')} {one.what}
      </label>)}
    </section>)}
    {waiting.map((row) => <div key={row.task_id} style={note}>{row.approved ? t(
      `${row.plugin} ${row.version} is approved. The hub installs it within about a minute.`,
      `${row.plugin} ${row.version} este aprobat. Hubul îl instalează în aproximativ un minut.`) : t(
      `${row.plugin} ${row.version} waits for your decision (request ${row.task_id} on the Decisions page).`,
      `${row.plugin} ${row.version} așteaptă decizia dumneavoastră (cererea ${row.task_id} pe pagina Decizii).`)}{' '}
      {files(row.package_sha256, row.plugin)}</div>)}
    {open && <PluginFrame key={open.id + open.package_sha256} plugin={open} onClose={(text) => { setOpen(null); if (text) setSaid({ text, bad: true }); reload(); }} />}
    <h3 style={{ ...note, margin: '12px 0 4px' }}>{t('Review a plugin from GitHub', 'Verifică un plugin de pe GitHub')}</h3>
    <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }} onSubmit={(event) => { event.preventDefault(); void read({ repo: form.repo.trim(), ref: form.ref.trim(), path: form.path.trim() }); }}>
      {field('repo', t('owner/repository or its address', 'proprietar/depozit sau adresa lui'), 280)}
      {field('ref', t('commit, branch or tag (optional)', 'commit, ramură sau etichetă (opțional)'), 210)}
      {field('path', t('folder in it (optional)', 'dosar din el (opțional)'), 160)}
      <button type="submit" className="tool-btn" disabled={busy || !form.repo.trim()}>{busy ? t('reading…', 'se citește…') : t('read its files', 'citește fișierele')}</button>
    </form>
    <details style={note}><summary>{t('From a folder on the hub’s computer', 'Dintr-un dosar de pe calculatorul hubului')}</summary>
      <div style={{ overflowWrap: 'anywhere' }}>{t('Put the plugin in a folder of its own in', 'Puneți pluginul într-un dosar al lui în')} <span style={mono}>{String((d as any)?.folders_path || '')}</span></div>
      {folders.length > 0 && <Row>
        <select aria-label={t('Folder of the plugin', 'Dosarul pluginului')} value={folder} onChange={(event) => setFolder(event.target.value)} style={inpS}>
          <option value="">{t('choose a folder', 'alegeți un dosar')}</option>{folders.map((name) => <option key={name}>{name}</option>)}
        </select>
        <button type="button" className="tool-btn" disabled={busy || !folder} onClick={() => void read({ folder })}>{t('read this folder', 'citește acest dosar')}</button>
      </Row>}
    </details>
    <SaidLine said={said} />
    {review && <ReviewView review={review} busy={busy} asked={waiting.some((row) => row.package_sha256 === review.package_sha256)} onAsk={() => void ask()} onDrop={() => setReview(null)} />}
  </Card>;
}
