/* H028, H148, H356 — the installed extensions: what each asked for beside what you granted, agree, activate,
   update, remove; and an extension from a Git address, read here before anything is asked for.
   Asking only queues a card on the Decisions page. The code never runs outside the sealed container. */
import React, { useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inTwo, useRomanian } from '../page-lang';
import { Card, Row, SaidLine, State, Tag, arr, inpS, mono, note, refusalReason, useApi, type Said } from '../panel-kit';
import { ExtensionInspectionPanel } from './extension-inspection';
import { PluginPermissions } from './plugin-permissions';
import { ExtensionSources, SOURCES_PATH, listed, type Offer } from './extension-sources';

export const PACKAGES_PATH = '/api/plugins/extension-packages';
const GIT_PREVIEW = '/api/plugins/extension-packages/git/preview';
const GIT_INSTALL = '/api/plugins/extension-packages/git/install';
const CONSENT = '/api/plugins/extensions/consent';
const ACTIVATE = '/api/plugins/extensions/activate';
/** The hub reads a repository, then runs the package in the sandbox, before it answers. */
const WAIT_MS = 300_000;

type Source = { kind?: string; url?: string; commit?: string; path?: string; ref?: string; distribution?: string; version?: string; source?: string; entry?: string; publisher?: string };
type Consent = { consent: string; added_declarations?: string[]; removed_declarations?: string[] } | null;
type Pkg = { id: string; version: string; status: string; package_hash: string; signed: boolean; active: boolean; consent: Consent; provenance: Source | null; waiting_card: number | null };
type Capability = { id: string; title: string; risk: string; granted?: boolean };
type Detail = Pkg & {
  observer?: { failed: number; dropped: number; reason: string } | null;
  source_sha256: string; descriptor: Record<string, unknown> | null; callable_tools: string[]; callable_commands: string[];
  declared: null | { capabilities: Capability[]; tools: string[]; commands: string[]; events: string[]; channels: string[]; event_risks: { event: string; risk: string }[] };
  versions: { version: string; package_hash: string; status: string }[]; needed_by: string[];
};
type FileView = { text: string; hidden: number; bytes: number; sha256: string };
export type Review = {
  url: string; path: string; ref: string; commit: string; extension: string; version: string; provenance: string; pins: Record<string, string>;
  source_name?: string;
  screen: { capabilities: Capability[]; tools: string[]; commands: string[]; events: string[]; channels: string[]; state: string;
    event_risks: { event: string; risk: string }[]; added_declarations: string[]; removed_declarations: string[] };
  source: FileView; test: FileView; checks: { ok: boolean; reason: string; detail: string }; installed: null | { version: string };
};
type T = (en: string, ro: string) => string;

const code = { ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 420, overflow: 'auto', margin: '4px 0', padding: 8, background: 'var(--n-field-bg)' } as const;
const wrap = { overflowWrap: 'anywhere' } as const;
export const why = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error, 'no answer from the hub');
const fetched = (source: Source | null) => source?.kind === 'git' || source?.kind === 'catalog';

function cameFrom(source: Source | null, t: T): string {
  if (!source) return t('not recorded', 'neînregistrată');
  if (fetched(source)) return `${source.url} @ ${source.commit}${source.path ? ` · ${source.path}` : ''}${source.kind === 'catalog' ? ` · ${t('your source', 'sursa dumneavoastră')} ${source.source}` : ''}`;
  if (source.kind === 'distribution') return `${t('the installed Python distribution', 'distribuția Python instalată')} ${source.distribution} ${source.version}`;
  return t('a folder on your computer', 'un dosar de pe calculatorul dumneavoastră');
}

function stateOf(row: Pkg, t: T): string {
  if (row.status !== 'active') return t('revoked', 'revocată');
  if (!row.signed) return t('its files are not what was signed, so it does not run', 'fișierele ei nu sunt cele semnate, deci nu rulează');
  if (row.active) return t('active', 'activă');
  if (!row.consent) return t('its descriptor is not kept', 'descriptorul ei nu este păstrat');
  return ({ granted: t('you agreed; not activated', 'ați fost de acord; neactivată'),
    changed: t('it declares other things than you agreed to', 'declară altceva decât ați acceptat') } as Record<string, string>)[row.consent.consent]
    || t('you have not agreed yet', 'nu ați fost încă de acord');
}

function Declared({ what, t }: { what: { tools: string[]; commands: string[]; events: string[]; channels: string[]; event_risks: { event: string; risk: string }[] }; t: T }) {
  const rows: [string, string[]][] = [[t('Tools', 'Unelte'), what.tools], [t('Commands', 'Comenzi'), what.commands.map((name) => `/${name}`)],
    [t('Events', 'Evenimente'), what.events], [t('Messenger', 'Mesagerie'), what.channels]];
  return <>{rows.filter(([, items]) => items.length).map(([label, items]) => <div key={label} style={wrap}>{label}: <span style={mono}>{items.join(', ')}</span></div>)}
    {what.event_risks.map((row) => <div key={row.event} style={wrap}><span style={mono}>{row.event}</span>: {row.risk}</div>)}</>;
}

/** What the owner reads before a card is asked for: where it is from, what it asks for, all of its code. */
export function ExtensionReview({ review, busy, onAsk, onDrop }: { review: Review; busy: boolean; onAsk: () => void; onDrop: () => void }) {
  const t = inTwo(useRomanian());
  const file = (title: string, view: FileView) => <details open={title === 'main.py'}>
    <summary><span style={mono}>{title}</span> · {view.bytes} B{view.hidden > 0 && <strong> · {t(`${view.hidden} hidden characters, written out as \\uXXXX`, `${view.hidden} caractere ascunse, scrise ca \\uXXXX`)}</strong>}</summary>
    <div style={{ ...mono, ...wrap }}>sha256 {view.sha256}</div>
    <pre style={code} tabIndex={0}>{view.text}</pre>
  </details>;
  return <section aria-label={t('Review of the extension', 'Verificarea extensiei')} style={{ ...note, borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8 }}>
    <Row><strong style={mono}>{review.extension}</strong><Tag>{review.version}</Tag>{review.installed && <Tag>{t('installed now', 'instalată acum')}: {review.installed.version}</Tag>}</Row>
    <div style={wrap}>{review.provenance}.</div>
    <h3 style={{ ...note, margin: '8px 0 0' }}>{t('What it asks for', 'Ce cere')}</h3>
    <ul style={{ margin: '2px 0', paddingLeft: 18 }}>{review.screen.capabilities.map((row) => <li key={row.id}><strong>{row.title}</strong>: {row.risk}</li>)}</ul>
    <Declared what={review.screen} t={t} />
    {review.screen.state === 'changed' && <div role="note" style={wrap}>{t('Other than you agreed to before', 'Altceva decât ați acceptat înainte')}: <span style={mono}>
      {[...review.screen.added_declarations.map((item) => `+ ${item}`), ...review.screen.removed_declarations.map((item) => `- ${item}`)].join(', ')}</span></div>}
    <h3 style={{ ...note, margin: '8px 0 0' }}>{t('Its code', 'Codul ei')}</h3>
    {file('main.py', review.source)}{file('test_extension.py', review.test)}
    {!review.checks.ok && <div role="alert" style={{ color: 'var(--amber)', ...wrap }}>{t('It cannot be installed', 'Nu poate fi instalată')}: {review.checks.detail || review.checks.reason}</div>}
    <p style={{ margin: '8px 0' }}>{t(
      'Asking runs its tests in the sealed container and puts a request on the Decisions page. When you approve it, the hub signs and keeps exactly this code. It runs only after you also agree and activate it here.',
      'Cererea îi rulează testele în containerul izolat și pune o cerere pe pagina Decizii. Când o aprobați, hubul semnează și păstrează exact acest cod. Rulează doar după ce sunteți de acord și o activați aici.')}</p>
    <Row>
      <button type="button" className="tool-btn" disabled={busy || !review.checks.ok} onClick={onAsk}>{busy ? t('checking in the container…', 'se verifică în container…') : t('ask to install', 'cere instalarea')}</button>
      <button type="button" className="tool-btn" disabled={busy} onClick={onDrop}>{t('close the review', 'închide verificarea')}</button>
    </Row>
  </section>;
}

/** The queued card of exactly what the review showed. */
export async function askInstall(review: Review, updates: string | null, t: T): Promise<string> {
  const { url, commit, path, ref, pins, source_name: source } = review;
  const answer = await apiPost<{ pending: number }>(GIT_INSTALL, { url, commit, path, ref, pins, ...(source ? { source } : {}), ...(updates ? { updates } : {}) }, { admin: true, timeoutMs: WAIT_MS });
  return t(`Request ${answer.pending} waits on the Decisions page. It is installed when you approve it there.`,
    `Cererea ${answer.pending} așteaptă pe pagina Decizii. Se instalează când o aprobați acolo.`);
}

function DetailView({ of, busy, onAgree, onActivate, onWithdraw, onBack }: { of: Detail; busy: boolean; onAgree: (capabilities: string[]) => void; onActivate: () => void; onWithdraw: () => void; onBack: (version: string, hash: string) => void }) {
  const t = inTwo(useRomanian());
  const all = of.declared?.capabilities || [];
  const [off, setOff] = useState<string[]>([]);
  const chosen = all.map((row) => row.id).filter((id) => !off.includes(id));
  const agreed = of.consent?.consent === 'granted';
  const kept = of.versions.filter((row) => row.package_hash !== of.package_hash && row.status === 'retained');
  return <div style={{ padding: '4px 0 4px 12px' }}>
    <div style={wrap}>{t('From', 'De la')} <span style={mono}>{cameFrom(of.provenance, t)}</span>. {of.provenance?.publisher
      ? <>{t('Signed by the publisher whose key you named', 'Semnată de autorul a cărui cheie ați indicat-o')}: <span style={mono}>{of.provenance.publisher}</span></>
      : t('Nerva does not check who wrote it.', 'Nerva nu verifică cine a scris-o.')}</div>
    <div style={wrap}>{of.signed ? t('Signed by this hub', 'Semnată de acest hub') : t('Not what this hub signed', 'Nu este ce a semnat acest hub')} · sha256 <span style={mono}>{of.package_hash}</span></div>
    {kept.length > 0 && <Row><span>{t('Other versions kept', 'Alte versiuni păstrate')}:</span>{kept.map((row) => <ConfirmAction key={row.package_hash} tier={RISK_TIER.REVERSIBLE}
      label={t(`go back to ${row.version}`, `revino la ${row.version}`)} ariaLabel={`${t('Go back to', 'Revino la')} ${of.id} ${row.version}`} disabled={busy} onConfirm={() => onBack(row.version, row.package_hash)} />)}</Row>}
    {of.observer && <div role="note">{t(`Since the hub started it failed on ${of.observer.failed} events, and ${of.observer.dropped} were left out because too many were waiting`,
      `De la pornirea hubului a eșuat la ${of.observer.failed} evenimente, iar ${of.observer.dropped} au fost lăsate deoparte, fiindcă prea multe așteptau`)} (<span style={mono}>{of.observer.reason}</span>). {t('Nothing else waited for it.', 'Nimic altceva nu a așteptat-o.')}</div>}
    {of.needed_by.length > 0 && <div>{t('Needed by', 'Necesară pentru')}: <span style={mono}>{of.needed_by.join(', ')}</span></div>}
    {!of.declared ? <div role="note">{t('It was installed before Nerva kept descriptors, so what it asked for is not shown. Agree and activate it in a terminal, with its extension.json file.',
      'A fost instalată înainte ca Nerva să păstreze descriptorii, deci nu se vede ce a cerut. Acceptați-o și activați-o într-un terminal, cu fișierul ei extension.json.')}</div> : <>
      <Declared what={of.declared} t={t} />
      {all.map((row) => <label key={row.id} style={{ display: 'block', padding: '3px 0' }}>
        <input type="checkbox" checked={!off.includes(row.id)} disabled={busy} onChange={(event) => setOff((now) => (event.target.checked ? now.filter((id) => id !== row.id) : [...now, row.id]))} />{' '}
        <strong>{row.title}</strong> · {row.granted ? t('granted', 'acordată') : t('not granted', 'neacordată')}<div style={{ paddingLeft: 22 }}>{row.risk}</div>
      </label>)}
      <div style={wrap}>{t('Can be called now', 'Se pot apela acum')}: <span style={mono}>{[...of.callable_tools, ...of.callable_commands.map((name) => `/${name}`)].join(', ') || t('nothing', 'nimic')}</span></div>
      <Row>
        <button type="button" className="tool-btn" disabled={busy || !chosen.length} onClick={() => onAgree(chosen)}>{t('agree to what is ticked', 'accept ce este bifat')}</button>
        <button type="button" className="tool-btn" disabled={busy || !agreed || of.active} onClick={onActivate}>{t('activate', 'activează')}</button>
        {agreed && <button type="button" className="tool-btn" disabled={busy} onClick={onWithdraw}>{t('take the agreement back', 'retrage acordul')}</button>}
      </Row>
    </>}
  </div>;
}

export function ExtensionPackages({ onChange }: { onChange?: () => void } = {}) {
  const t = inTwo(useRomanian());
  const { d, e, refusal, loading, reload } = useApi(PACKAGES_PATH, true, true);
  const refused = typeof (refusal as any)?.detail === 'string' ? String((refusal as any).detail) : '';
  const [form, setForm] = useState({ url: '', ref: '', path: '' });
  const [review, setReview] = useState<{ seen: Review; updates: string | null } | null>(null);
  const [open, setOpen] = useState<Detail | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const packages: Pkg[] = arr(d, 'packages');
  const leftovers: { id: string; consent: boolean; restart: boolean }[] = arr(d, 'leftovers');

  const run = async (work: () => Promise<string>) => {
    if (busy) return;
    setBusy(true); setSaid(null);
    try { setSaid({ text: await work() }); } catch (error) { setSaid({ text: `${t('Refused', 'Refuzat')}: ${why(error)}`, bad: true }); }
    setBusy(false); reload(); onChange?.();
  };
  const look = (body: object, updates: string | null, expected = '') => run(async () => {
    setReview(null);
    const seen = await apiPost<Review>(GIT_PREVIEW, body, { admin: true, timeoutMs: WAIT_MS });
    if (expected && seen.extension !== expected) throw { body: { detail: t(`that address holds ${seen.extension} now, not ${expected}`, `la adresa aceea este acum ${seen.extension}, nu ${expected}`) } };
    setReview({ seen, updates });
    return t('Read. Nothing is installed; look at the code below.', 'Citit. Nimic nu este instalat; uitați-vă la codul de mai jos.');
  });
  /** A newer version: from the source at the commit you approved, else from the address it came from. */
  const newer = async (row: Pkg) => {
    const from = row.provenance!;
    if (from.kind !== 'catalog') return look({ url: from.url, ref: from.ref || '', path: from.path || '' }, row.version, row.id);
    let offer: Offer | undefined;
    try { offer = arr(await apiGet(`${SOURCES_PATH}?q=${encodeURIComponent(row.id)}&source=${encodeURIComponent(from.source || '')}&limit=100`, { admin: true }), 'results').find((one) => one.id === row.id); }
    catch (error) { setSaid({ text: `${t('Refused', 'Refuzat')}: ${why(error)}`, bad: true }); return undefined; }
    if (!offer) { setSaid({ text: t(`Your source ${from.source} does not list ${row.id} any more.`, `Sursa ${from.source} nu mai listează ${row.id}.`), bad: true }); return undefined; }
    return look(listed(offer), row.version, row.id);
  };
  const show = async (id: string) => setOpen(await apiGet<Detail>(`${PACKAGES_PATH}/${id}`, { admin: true }));
  const remove = (id: string, hash = '') => run(async () => {
    setOpen(null);
    const gone = await apiDelete<{ versions: string[]; channels: string[]; restart_restore?: { state?: string } }>(`${PACKAGES_PATH}/${id}${hash ? `?package_hash=${hash}` : ''}`, { admin: true });
    return `${t(`Removed ${id}: the agreement, its tools and every version of it.`, `${id} eliminată: acordul, uneltele și toate versiunile ei.`)}${gone.channels.length
      ? ` ${t('Keys you gave its messenger are still stored; take them out under Channels.', 'Cheile date mesageriei ei sunt încă păstrate; le puteți scoate din Canale.')}` : ''}${gone.restart_restore?.state === 'remove_failed'
      ? ` ${t('A note about its commands could not be deleted; it does nothing without the package.', 'O notă despre comenzile ei nu a putut fi ștearsă; nu face nimic fără pachet.')}` : ''}`;
  });
  const field = (key: keyof typeof form, label: string, width: number) => <input aria-label={label} placeholder={label} title={label}
    value={form[key]} onChange={(event) => setForm((now) => ({ ...now, [key]: event.target.value }))} style={{ ...inpS, width, maxWidth: '100%' }} />;

  return <Card title={t('INSTALLED EXTENSIONS', 'EXTENSII INSTALATE')} sub={t('signed by this hub, run in a sealed container', 'semnate de acest hub, rulate într-un container izolat')} onReload={reload}>
    {e && refused ? <div role="alert" style={{ ...note, color: 'var(--amber)' }}>{refused}</div> : <State e={e} loading={loading && !d} n={1} />}
    {d && !packages.length && <div style={note}>{t('No extension is installed.', 'Nicio extensie nu este instalată.')}</div>}
    {packages.map((row) => <section key={row.id} aria-label={`${t('Installed extension', 'Extensie instalată')} ${row.id}`} style={{ ...note, borderTop: '1px solid var(--panel-line)', padding: '8px 0' }}>
      <Row>
        <strong style={mono}>{row.id}</strong><Tag>{row.version}</Tag><Tag>{stateOf(row, t)}</Tag>
        {row.waiting_card !== null && <span>{t(`request ${row.waiting_card} waits on the Decisions page`, `cererea ${row.waiting_card} așteaptă pe pagina Decizii`)}</span>}
        <button type="button" className="tool-btn" disabled={busy} aria-expanded={open?.id === row.id} aria-label={`${t('Show', 'Arată')} ${row.id}`}
          onClick={() => (open?.id === row.id ? setOpen(null) : void run(async () => { await show(row.id); return ''; }))}>{open?.id === row.id ? t('hide', 'ascunde') : t('show', 'arată')}</button>
        {fetched(row.provenance) && <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Look for a newer version of', 'Caută o versiune nouă pentru')} ${row.id}`}
          onClick={() => void newer(row)}>{t('look for an update', 'caută o actualizare')}</button>}
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={t('remove', 'elimină')} ariaLabel={`${t('Remove', 'Elimină')} ${row.id}`} disabled={busy} onConfirm={() => remove(row.id, row.package_hash)} />
      </Row>
      {open?.id === row.id && <DetailView key={open.package_hash} of={open} busy={busy}
        onAgree={(capabilities) => void run(async () => {
          await apiPost(CONSENT, { manifest: open.descriptor, revoke: false, capabilities }, { admin: true });
          await show(row.id);
          return t('You agreed. It runs after you activate it.', 'Ați fost de acord. Rulează după ce o activați.');
        })}
        onActivate={() => void run(async () => {
          await apiPost(ACTIVATE, { manifest: open.descriptor, package_hash: open.package_hash }, { admin: true, timeoutMs: WAIT_MS });
          await show(row.id);
          return t(`${row.id} is active.`, `${row.id} este activă.`);
        })}
        onBack={(version, hash) => run(async () => {
          const back = await apiPost<{ version: string; consent: string | null }>(`/api/plugins/extension-packages/${row.id}/rollback`, { package_hash: open.package_hash, to: hash }, { admin: true });
          await show(row.id);
          return back.consent === 'granted'
            ? t(`${row.id} ${version} is installed again. It runs after you activate it.`, `${row.id} ${version} este instalată din nou. Rulează după ce o activați.`)
            : t(`${row.id} ${version} is installed again. It declares other things than you agreed to: agree first, then activate it.`, `${row.id} ${version} este instalată din nou. Declară altceva decât ați acceptat: acceptați întâi, apoi activați-o.`);
        })}
        onWithdraw={() => void run(async () => {
          await apiPost(CONSENT, { manifest: open.descriptor, revoke: true }, { admin: true });
          await show(row.id);
          return t('The agreement is taken back; nothing of it can be called.', 'Acordul este retras; nimic din ea nu mai poate fi apelat.');
        })} />}
    </section>)}
    {leftovers.length > 0 && <h3 style={{ ...note, margin: '12px 0 4px' }}>{t('Left over', 'Rămase')}</h3>}
    {leftovers.map((row) => <div key={row.id} style={note}><Row><strong style={mono}>{row.id}</strong>
      <span>{t('is not installed, but', 'nu este instalată, dar')} {[row.consent && t('your agreement', 'acordul'), row.restart && t('a restart note', 'o notă de repornire')].filter(Boolean).join(t(' and ', ' și '))} {t('is still here', 'a rămas')}</span>
      <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Clear what is left of', 'Șterge ce a rămas din')} ${row.id}`} onClick={() => void remove(row.id)}>{t('clear', 'șterge')}</button></Row></div>)}
    <h3 style={{ ...note, margin: '12px 0 4px' }}>{t('Review an extension from a Git address', 'Verifică o extensie de la o adresă Git')}</h3>
    <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }} onSubmit={(event) => { event.preventDefault(); void look({ url: form.url.trim(), ref: form.ref.trim(), path: form.path.trim() }, null); }}>
      {field('url', t('https address of the repository, or owner/repo', 'adresa https a depozitului, sau proprietar/depozit'), 320)}
      {field('ref', t('branch, tag or commit (optional)', 'ramură, etichetă sau commit (opțional)'), 210)}
      {field('path', t('folder in it (optional)', 'dosar din el (opțional)'), 160)}
      <button type="submit" className="tool-btn" disabled={busy || !form.url.trim()}>{busy ? t('reading…', 'se citește…') : t('read it', 'citește')}</button>
    </form>
    <div style={{ ...note, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)' }}>{t('The hub reads one public repository over https and shows its code. Nothing is installed or kept.', 'Hubul citește un depozit public prin https și îi arată codul. Nimic nu se instalează și nu se păstrează.')}</div>
    <ExtensionSources busy={busy} onRead={(offer) => void look(listed(offer), packages.find((row) => row.id === offer.id)?.version || null, offer.id)} />
    <SaidLine said={said?.text ? said : null} />
    {review && <ExtensionReview review={review.seen} busy={busy} onDrop={() => setReview(null)}
      onAsk={() => void run(async () => { const words = await askInstall(review.seen, review.updates, t); setReview(null); return words; })} />}
  </Card>;
}

/** The page Build → Extensions. */
export function ExtensionsPage() {
  const [stamp, setStamp] = useState(0);
  return <><PluginPermissions stamp={stamp} /><ExtensionPackages onChange={() => setStamp((now) => now + 1)} /><ExtensionInspectionPanel /></>;
}
