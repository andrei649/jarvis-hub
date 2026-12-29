/* H356 — the owner's sources of extensions: repositories, each approved at one commit, and a search in
   what they list. Nerva ships none. Being listed grants nothing: one is read and asked for like an address. */
import React, { useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inTwo, useRomanian } from '../page-lang';
import { Row, SaidLine, State, Tag, arr, inpS, mono, note, refusalReason, useApi, type Said } from '../panel-kit';

export const SOURCES_PATH = '/api/plugins/extension-sources';
const WAIT_MS = 120_000;
const wrap = { overflowWrap: 'anywhere' } as const;

export type Offer = { source: string; id: string; version: string; url: string; commit: string; path: string; tools: string[]; commands: string[]; events: string[] };
type Source = { name: string; url: string; path: string; commit: string; approved: boolean; waiting_card: number | null; extensions: number; refused: { path: string; reason: string }[] };

/** The review of an extension that a source lists, at the commit the source is approved at. */
export const listed = (offer: Offer) => ({ url: offer.url, ref: offer.commit, path: offer.path, source: offer.source });

const why = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error, 'no answer from the hub');

export function ExtensionSources({ busy: elsewhere, onRead }: { busy: boolean; onRead: (offer: Offer) => void }) {
  const t = inTwo(useRomanian());
  const [query, setQuery] = useState('');
  const [asked, setAsked] = useState('');
  const { d, e, loading, reload } = useApi(`${SOURCES_PATH}${asked ? `?q=${encodeURIComponent(asked)}` : ''}`, true, true);
  const [form, setForm] = useState({ url: '', ref: '', path: '', name: '' });
  const [working, setWorking] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const busy = elsewhere || working;
  const sources: Source[] = arr(d, 'sources'), found: Offer[] = arr(d, 'results');

  const run = async (work: () => Promise<string>) => {
    if (busy) return;
    setWorking(true); setSaid(null);
    try { setSaid({ text: await work() }); } catch (error) { setSaid({ text: `${t('Refused', 'Refuzat')}: ${why(error)}`, bad: true }); }
    setWorking(false); reload();
  };
  const ask = (path: string, body: object) => run(async () => {
    const r = await apiPost<{ changed: boolean; source: string; commit: string; pending?: number; extensions?: { id: string; version: string }[] }>(path, body, { admin: true, timeoutMs: WAIT_MS });
    if (!r.changed) return t(`${r.source} is approved at the newest commit already.`, `${r.source} este deja aprobată la cel mai nou commit.`);
    const names = (r.extensions || []).map((one) => `${one.id} ${one.version}`).join(', ');
    return t(`Request ${r.pending} waits on the Decisions page. ${r.source} holds: ${names}. Nothing of it is offered before you approve.`,
      `Cererea ${r.pending} așteaptă pe pagina Decizii. ${r.source} conține: ${names}. Nimic nu este oferit înainte să aprobați.`);
  });
  const field = (key: keyof typeof form, label: string, width: number) => <input aria-label={`${t('Source', 'Sursă')}: ${label}`} placeholder={label} title={label}
    value={form[key]} onChange={(event) => setForm((now) => ({ ...now, [key]: event.target.value }))} style={{ ...inpS, width, maxWidth: '100%' }} />;

  return <section aria-label={t('Sources of extensions', 'Surse de extensii')} style={{ ...note, marginTop: 12 }}>
    <h3 style={{ ...note, margin: '0 0 4px' }}>{t('Find one in your sources', 'Caută în sursele dumneavoastră')}</h3>
    <State e={e} loading={loading && !d} n={1} />
    {sources.some((row) => row.approved) && <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }} onSubmit={(event) => { event.preventDefault(); setAsked(query.trim()); }}>
      <input aria-label={t('Search your sources', 'Caută în surse')} value={query} maxLength={100} onChange={(event) => setQuery(event.target.value)} style={{ ...inpS, width: 260, maxWidth: '100%' }} />
      <button type="submit" className="tool-btn">{t('search', 'caută')}</button>
    </form>}
    {found.map((row) => <div key={`${row.source}/${row.id}`} style={{ padding: '3px 0' }}>
      <Row><strong style={mono}>{row.id}</strong><Tag>{row.version}</Tag><Tag>{row.source}</Tag>
        <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Read', 'Citește')} ${row.id} ${t('from', 'din')} ${row.source}`} onClick={() => onRead(row)}>{t('read it', 'citește')}</button></Row>
      <div style={{ ...mono, ...wrap }}>{[...row.tools, ...row.commands.map((name) => `/${name}`), ...row.events].join(', ')}</div>
    </div>)}
    {!found.length && sources.some((row) => row.approved) && <div>{t('Nothing found.', 'Nimic găsit.')}</div>}
    {(found.length > 0 || sources.length > 0) && <div role="note">{t('Indexed is not audited: a source says what somebody published, not that anybody checked it.',
      'Indexat nu înseamnă verificat: o sursă spune ce a publicat cineva, nu că a verificat cineva.')}</div>}
    <h3 style={{ ...note, margin: '10px 0 4px' }}>{t('Your sources', 'Sursele dumneavoastră')}</h3>
    {d && !sources.length && <div>{t('None. Nerva ships no list of its own.', 'Niciuna. Nerva nu vine cu o listă proprie.')}</div>}
    {sources.map((row) => <div key={row.name} style={{ padding: '3px 0' }}>
      <Row><strong style={mono}>{row.name}</strong><Tag>{row.approved ? `${row.extensions} ${t('extensions', 'extensii')}` : t('not approved yet', 'încă neaprobată')}</Tag>
        {row.waiting_card !== null && <span>{t(`request ${row.waiting_card} waits on the Decisions page`, `cererea ${row.waiting_card} așteaptă pe pagina Decizii`)}</span>}
        {row.approved && <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Look for a newer commit of', 'Caută un commit mai nou pentru')} ${row.name}`}
          onClick={() => void ask(`/api/plugins/extension-sources/${row.name}/refresh`, {})}>{t('look for a newer commit', 'caută un commit mai nou')}</button>}
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={t('remove', 'elimină')} ariaLabel={`${t('Remove the source', 'Elimină sursa')} ${row.name}`} disabled={busy}
          onConfirm={() => run(async () => { await apiDelete(`/api/plugins/extension-sources/${row.name}`, { admin: true }); return t(`Removed ${row.name}. Installed extensions stay.`, `${row.name} eliminată. Extensiile instalate rămân.`); })} /></Row>
      <div style={{ ...mono, ...wrap }}>{row.url} @ {row.commit}{row.path && ` · ${row.path}`}</div>
      {row.refused.length > 0 && <div style={wrap}>{t('Not offered', 'Neoferite')}: {row.refused.map((one) => `${one.path || (one.reason === 'unsafe_path' ? t('a folder with an unusual name', 'un dosar cu nume neobișnuit') : '/')} (${one.reason})`).join(', ')}</div>}
    </div>)}
    <details><summary>{t('Add a source', 'Adaugă o sursă')}</summary>
      <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 4 }} onSubmit={(event) => { event.preventDefault(); void ask(SOURCES_PATH, { url: form.url.trim(), ref: form.ref.trim(), path: form.path.trim(), name: form.name.trim() }); }}>
        {field('url', t('address of the repository', 'adresa depozitului'), 300)}
        {field('ref', t('branch, tag or commit (optional)', 'ramură, etichetă sau commit (opțional)'), 210)}
        {field('path', t('folder in it (optional)', 'dosar din el (opțional)'), 160)}
        {field('name', t('what you call it (optional)', 'cum o numiți (opțional)'), 160)}
        <button type="submit" className="tool-btn" disabled={busy || !form.url.trim()}>{working ? t('reading…', 'se citește…') : t('ask to add it', 'cere adăugarea')}</button>
      </form></details>
    <SaidLine said={said} />
  </section>;
}
