import React, { useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPut } from '../api/client';
import { readDemoMode } from '../demo-mode';
import { localModelRefusal, mono } from '../panel-kit';
import { useSelectionGuard, type GuardFlags } from '../selection-guard';
import { useRomanian } from './memory-removal';

const PATH = '/api/admin/local-fallbacks';
const RESTS_PATH = '/api/admin/local-fallbacks/rests';
type LocalRow = { provider: string; origin: string; model: string };
/* H374 — a cloud model; `host` is the destination the owner accepts. */
type CloudRow = { provider: string; model: string; host: string };
type Row = LocalRow | CloudRow;
type CloudProvider = { provider: string; name: string; host: string; models: string[] };
type View = { profile: string; scope: string; provider: 'lm-studio' | 'ollama' | null; origin: string | null;
  primary: string | null; primary_withheld?: boolean; primary_label?: string | null; withheld_rows?: number;
  primary_row?: string | null; managed: boolean; blocked: null | 'no_local_route' | 'residency_manager' | 'pinned_primary';
  revision: string; rows: Row[]; resting?: Rest[]; notes?: string[];
  /* H635 — only on the list of a background task. */
  task?: string; local_only_reason?: string; sends?: string; last?: Last | null;
  chosen?: { provider: string; model: string } | null };
/* H606 — a model that failed is passed over until this time. */
type Rest = { provider: string; place: string; model: string; text: string };
type Last = { provider: string; model: string; tried: { provider: string; model: string; reason: string }[] };
const modelId = (value: unknown): value is string => typeof value === 'string' && value.length > 0
  && value.length <= 256 && value.trim() === value && !/[\x00-\x1f\x7f]/.test(value);
const isCloud = (row: Row): row is CloudRow => 'host' in row;
const place = (row: Row) => isCloud(row) ? row.host : row.origin;
const sameRow = (a: Row, b: Row) => a.provider === b.provider && isCloud(a) === isCloud(b)
  && place(a) === place(b) && a.model === b.model;
const sameRows = (a: Row[], b: Row[]) => a.length === b.length && a.every((r, i) => sameRow(r, b[i]));
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const validRow = (row: any) => !!row && modelId(row.model) && ('host' in row
  ? text(row.provider) && text(row.host) && !('origin' in row)
  : (row.provider === 'lm-studio' || row.provider === 'ollama') && text(row.origin));
const validCloud = (value: unknown): value is CloudProvider[] => Array.isArray(value) && value.every(p =>
  p && text(p.provider) && text(p.name) && text(p.host) && Array.isArray(p.models) && p.models.every(modelId));

function validView(value: unknown): value is View {
  if (!value || typeof value !== 'object') return false;
  const v = value as Partial<View>;
  return typeof v.profile === 'string' && /^[a-z0-9][a-z0-9_-]{0,31}$/.test(v.profile)
    && typeof v.scope === 'string' && ['default', 'custom', 'named'].includes(v.scope)
    && (v.provider === null || v.provider === 'lm-studio' || v.provider === 'ollama')
    && (v.origin === null || typeof v.origin === 'string')
    && (v.primary === null || modelId(v.primary)) && typeof v.managed === 'boolean'
    && (v.primary_label === undefined || v.primary_label === null || typeof v.primary_label === 'string')
    && (v.withheld_rows === undefined || (Number.isInteger(v.withheld_rows) && v.withheld_rows > 0 && v.withheld_rows <= 4))
    && (v.blocked === null || ['no_local_route', 'residency_manager', 'pinned_primary'].includes(v.blocked ?? ''))
    && typeof v.revision === 'string' && /^[a-f0-9]{64}$/.test(v.revision)
    && Array.isArray(v.rows) && v.rows.length <= 4 && v.rows.every(validRow)
    && (v.resting === undefined || (Array.isArray(v.resting) && v.resting.every(r => r && text(r.provider) && text(r.text))))
    && (v.notes === undefined || (Array.isArray(v.notes) && v.notes.length === v.rows.length))
    && (!v.last || Array.isArray(v.last.tried));
}

export function LocalFallbackSettings() {
  const ro = useRomanian();
  const [open, setOpen] = useState(false);
  if (readDemoMode(location.search)) return null;
  return <>
    <button type="button" className="tool-btn" aria-expanded={open} aria-controls={open ? 'local-fallbacks' : undefined}
      onClick={() => setOpen(!open)} style={{ marginTop: 8 }}>
      {ro ? 'Modele locale de rezervă' : 'Local conversation fallbacks'}
    </button>
    {open && <LocalFallbacks />}
  </>;
}

/* H635 — the list of one background task, apart from the conversation's. */
export function TaskFallbackSettings({ task, name }: { task: string; name: string }) {
  const ro = useRomanian();
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="tool-btn" aria-expanded={open} onClick={() => setOpen(!open)} style={{ marginTop: 8 }}>
      {ro ? `Dacă modelul eșuează: ${name}` : `If its model fails: ${name}`}
    </button>
    {open && <LocalFallbacks key={task} task={task} name={name} />}
  </>;
}

export function LocalFallbacks({ task, name }: { task?: string; name?: string } = {}) {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const [view, setView] = useState<View | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [models, setModels] = useState<string[] | null>(null);
  const [selected, setSelected] = useState('');
  const [cloud, setCloud] = useState<CloudProvider[] | null>(null);
  const [cloudProvider, setCloudProvider] = useState('');
  const [cloudModel, setCloudModel] = useState('');
  const guard = useSelectionGuard();
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState(false);
  const sequence = useRef(0);
  const of = task ? `task=${encodeURIComponent(task)}` : '';
  const path = PATH + (of && `?${of}`);
  const catalog = PATH + '?include_models=true' + (of && `&${of}`);

  const load = async () => {
    const ticket = ++sequence.current;
    setBusy(true); setView(null); setRows([]); setModels(null); setSelected(''); setConsent(false);
    setCloud(null); setCloudProvider(''); setCloudModel(''); guard.cancel();
    setError(''); setConflict(false); setSaved(false);
    try {
      const answer = await apiGet<unknown>(path, { admin: true });
      if (ticket !== sequence.current) return;
      if (!validView(answer)) throw new Error('invalid local fallback response');
      setView(answer); setRows(answer.rows);
    } catch (reason: any) {
      if (ticket !== sequence.current) return;
      setError(reason?.status === 401 || reason?.status === 403
        ? t('Admin sign in required to view local fallbacks.', 'Autentificarea ca administrator este necesară pentru modelele de rezervă.')
        : t('Local fallbacks unavailable. Reload to try again.', 'Modelele de rezervă nu sunt disponibile. Reîncarcă pentru a încerca din nou.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  useEffect(() => { void load(); return () => { sequence.current++; }; }, []);

  const edit = (next: Row[]) => { setRows(next); setConsent(false); setSaved(false); setSelected(''); guard.cancel(); };
  const listCloud = async () => {
    if (!view || view.managed || busy || conflict) return;
    const ticket = ++sequence.current;
    setBusy(true); setError(''); setCloud(null); setCloudProvider(''); setCloudModel('');
    try {
      const answer = await apiGet<View & { cloud?: unknown }>(catalog, { admin: true });
      if (ticket !== sequence.current) return;
      if (answer.revision !== view.revision) {
        setConflict(true);
        setError(t('Fallbacks changed. Reload and review before saving again.', 'Modelele de rezervă s-au schimbat. Reîncarcă și verifică înainte de o nouă salvare.'));
        return;
      }
      if (!validCloud(answer.cloud)) throw new Error('invalid cloud provider list');
      setCloud(answer.cloud);
    } catch {
      if (ticket === sequence.current) setError(t('Could not list cloud providers. Try again.',
        'Lista furnizorilor cloud nu este disponibilă. Încearcă din nou.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  const listModels = async () => {
    if (!view?.provider || !view.origin || view.managed || view.blocked || busy || conflict) return;
    const ticket = ++sequence.current;
    setBusy(true); setError(''); setModels(null); setSelected('');
    try {
      const answer = await apiGet<View & { models: string[] }>(catalog, { admin: true });
      if (ticket !== sequence.current) return;
      if (answer.revision !== view.revision) {
        setConflict(true);
        setError(t('Fallbacks changed. Reload and review before saving again.', 'Modelele de rezervă s-au schimbat. Reîncarcă și verifică înainte de o nouă salvare.'));
        return;
      }
      if (!Array.isArray(answer.models) || !answer.models.every(modelId)) throw new Error('invalid local model inventory');
      setModels(answer.models);
    } catch {
      if (ticket === sequence.current) setError(t('Could not list local models. Reload the list to try again.',
        'Lista modelelor locale nu este disponibilă. Reîncarcă lista pentru a încerca din nou.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  const save = async (flags: GuardFlags = {}) => {
    if (!view || view.managed || busy || conflict || sameRows(rows, view.rows) || (rows.length > 0 && !consent)) return;
    const ticket = ++sequence.current;
    const wanted = rows.map(row => ({ ...row }));
    setBusy(true); setError(''); setSaved(false);
    try {
      const answer = await apiPut<unknown>(path, { revision: view.revision, rows: wanted, acknowledge_context: rows.length > 0 && consent,
        ...(wanted.some(isCloud) ? { acknowledge_cloud: consent } : {}), ...flags },
        { admin: true, conflictIsExpected: true });
      if (ticket !== sequence.current) return;
      if (!validView(answer) || !sameRows(answer.rows, wanted) || answer.revision === view.revision)
        throw new Error('unverified local fallback save');
      setView(answer); setRows(answer.rows); setConsent(false); setSaved(true); setModels(null);
    } catch (reason: any) {
      if (ticket !== sequence.current) return;
      guard.catchGuard(save, failed)(reason);
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  const failed = (reason: any) => {
      const unsafe = localModelRefusal(reason);       // H634: the order stays editable
      if (unsafe) { setError(unsafe); return; }
      setConflict(true);
      setError(reason?.status === 409
        ? t('Fallbacks changed. Reload and review before saving again.', 'Modelele de rezervă s-au schimbat. Reîncarcă și verifică înainte de o nouă salvare.')
        : reason?.status === 422
          ? t('Invalid fallback order. Reload and review before saving again.', 'Ordinea modelelor de rezervă este invalidă. Reîncarcă și verifică înainte de o nouă salvare.')
          : t('Save result could not be verified. Reload and review before saving again.', 'Rezultatul salvării nu a putut fi verificat. Reîncarcă și verifică înainte de o nouă salvare.'));
  };
  const askAgain = async () => {
    if (!view || busy) return;
    const ticket = ++sequence.current;
    setBusy(true); setError('');
    try {
      const answer = await apiDelete<unknown>(RESTS_PATH + (of && `?${of}`), { admin: true });
      if (ticket !== sequence.current) return;
      if (!validView(answer)) throw new Error('invalid local fallback response');
      // Unsaved edits stay; a list changed elsewhere is still refused at Save by its old revision.
      setView({ ...view, resting: answer.resting });
    } catch {
      if (ticket === sequence.current) setError(t('The models that rest could not be released. Try again.',
        'Modelele în pauză nu au putut fi eliberate. Încearcă din nou.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  const routeReady = !!view?.provider && !!view.origin && !view.blocked;
  const choices = models?.filter(id => !rows.some(row => row.provider === view?.provider
    && place(row) === view?.origin && row.model === id)) ?? [];
  const chosen = cloud?.find(p => p.provider === cloudProvider);
  const cloudChoice: CloudRow | null = chosen && modelId(cloudModel.trim())
    ? { provider: chosen.provider, model: cloudModel.trim(), host: chosen.host } : null;
  const hasCloud = rows.some(isCloud);
  const cloudHosts = [...new Set(rows.filter(isCloud).map(row => row.host))].join(', ');
  const blockedText = view?.blocked === 'no_local_route'
    ? t('No local conversation route is active.', 'Nu există o rută locală activă pentru conversație.')
    : view?.blocked === 'residency_manager'
      ? t('The residency manager controls this route.', 'Managerul de rezidență controlează această rută.')
      : view?.blocked === 'pinned_primary'
        ? t('The primary model is pinned.', 'Modelul principal este fixat.') : '';

  return <section id={task ? 'task-fallbacks' : 'local-fallbacks'}
    aria-label={task ? t(`Fallback models: ${name}`, `Modele de rezervă: ${name}`)
      : t('Local conversation fallbacks', 'Modele locale de rezervă pentru conversație')}
    style={{ borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8 }}>
    <p>{task ? t('Models to ask, in order, when the model of this task fails without an answer. The list of the conversation is separate.',
      'Modelele întrebate, în ordine, când modelul acestei sarcini eșuează fără răspuns. Lista conversației este separată.')
      : t('Set an ordered list of alternatives, local or cloud. The next one continues a reply after a rate limit, an overload, a refused key or a failed connection. Saving does not activate a model; actual use depends on eligibility.',
      'Stabilește o listă ordonată de alternative, locale sau cloud. Următoarea continuă răspunsul după o limită de cereri, o supraîncărcare, o cheie refuzată sau o conexiune eșuată. Salvarea nu activează un model; folosirea depinde de eligibilitate.')}</p>
    <button type="button" className="tool-btn" onClick={() => void load()} disabled={busy}>
      {t('Reload local fallbacks', 'Reîncarcă modelele de rezervă')}
    </button>
    {busy && <span role="status"> {t('Loading…', 'Se încarcă…')}</span>}
    {error && <p role="alert" style={{ color: 'var(--red)' }}>{error}</p>}
    {view && <>
      <p style={{ overflowWrap: 'anywhere' }}><strong>{t('Profile', 'Profil')} {view.profile}</strong> · {view.scope}<br />
        {view.provider ?? t('No local provider', 'Niciun furnizor local')} {view.origin}
        {view.primary && <> · {t('Primary', 'Principal')}: <span style={mono}>{view.primary}</span></>}
        {/* A file name this page cannot show (padded with spaces, too long) is left out; saved rows can still be removed. */}
        {!view.primary && typeof view.primary_label === 'string' && <> · {t('Primary', 'Principal')}: {modelId(view.primary_label) && <span style={mono}>{view.primary_label}</span>} ({t('full ID hidden', 'ID complet ascuns')})</>}</p>
      {!!view.withheld_rows && <p role="status">{t(
        `${view.withheld_rows} saved model ID(s) cannot be shown because they look like a path or a key. Saving a changed list removes them.`,
        `${view.withheld_rows} ID-uri de model salvate nu pot fi afișate, pentru că arată ca o cale sau o cheie. Salvarea unei liste modificate le elimină.`)}</p>}
      {view.chosen && <p>{t(`${view.chosen.provider}/${view.chosen.model} is asked first, then this list, then the local model.`,
        `${view.chosen.provider}/${view.chosen.model} este întrebat primul, apoi lista, apoi modelul local.`)}</p>}
      {view.last && <p>{t('Last run', 'Ultima rulare')}: {view.last.model
        ? <>{t('answered by', 'a răspuns')} <span style={mono}>{view.last.provider}/{view.last.model}</span></>
        : t('no model answered', 'niciun model nu a răspuns')}
        {view.last.tried.length > 0 && <> · {t('before it', 'înainte')}: {view.last.tried.map(row => `${row.provider}/${row.model} (${row.reason})`).join(', ')}</>}</p>}
      {view.resting && view.resting.length > 0 && <div role="status">
        {view.resting.map(rest => <div key={`${rest.provider}:${rest.place}:${rest.model}`} style={{ overflowWrap: 'anywhere' }}>
          <span style={mono}>{rest.provider}/{rest.model || t('every model', 'toate modelele')}</span> · {rest.text}</div>)}
        <button type="button" className="tool-btn" disabled={busy} onClick={() => void askAgain()}>
          {t('Ask them again now', 'Întreabă-le din nou acum')}
        </button>
      </div>}
      {blockedText && <p role="status">{blockedText} {t('Saved entries can still be removed.', 'Intrările salvate pot fi totuși eliminate.')}</p>}
      {view.managed && <p role="status">{t('Managed profile: fallback order is read only.', 'Profil administrat: ordinea modelelor de rezervă este doar pentru citire.')}</p>}
      <ol style={{ paddingLeft: 24, overflowWrap: 'anywhere' }}>
        {rows.map((row, index) => { const note = view.notes?.[view.rows.findIndex(kept => sameRow(kept, row))]; return <li key={`${row.provider}:${place(row)}:${row.model}`} style={{ marginBottom: 8 }}>
          <strong style={mono}>{row.model}</strong> · {row.provider} · <span style={mono}>{place(row)}</span>
          {isCloud(row) ? <span> · {t('cloud', 'cloud')}{note && <> · {note}</>}</span>
            : note !== undefined && row.model !== view.primary_row ? (note && <span> · {note}</span>)
            : row.provider !== view.provider || row.origin !== view.origin
            ? <span> · {t('different local route; skipped on this route', 'altă rută locală; omis pe ruta curentă')}</span>
            : row.model === view.primary_row
              ? <span> · {t('primary model; skipped', 'model principal; omis')}</span> : null}
          {!view.managed && <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 4 }}>
            <button type="button" className="tool-btn" disabled={busy || conflict || index === 0}
              aria-label={t(`Move ${row.model} up`, `Mută ${row.model} în sus`)} onClick={() => {
                const next = [...rows]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; edit(next);
              }}>{t('Up', 'Sus')}</button>
            <button type="button" className="tool-btn" disabled={busy || conflict || index === rows.length - 1}
              aria-label={t(`Move ${row.model} down`, `Mută ${row.model} în jos`)} onClick={() => {
                const next = [...rows]; [next[index + 1], next[index]] = [next[index], next[index + 1]]; edit(next);
              }}>{t('Down', 'Jos')}</button>
            <button type="button" className="tool-btn" disabled={busy || conflict}
              aria-label={t(`Remove ${row.model}`, `Elimină ${row.model}`)} onClick={() => edit(rows.filter((_, n) => n !== index))}>
              {t('Remove', 'Elimină')}</button>
          </div>}
        </li>; })}
      </ol>
      {rows.length === 0 && <p>{t('No models in this order.', 'Lista este goală.')}</p>}
      {!view.managed && <>
        {routeReady && rows.length < 4 && <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 6, maxWidth: 480 }}>
          <button type="button" className="tool-btn" disabled={busy || conflict} onClick={() => void listModels()}>
            {t('List available local models', 'Listează modelele locale disponibile')}
          </button>
          {models && (choices.length ? <label>{t('Available local models', 'Modele locale disponibile')}
            <select aria-label={t('Available local models', 'Modele locale disponibile')} value={selected} disabled={busy || conflict}
              onChange={event => setSelected(event.target.value)} style={{ display: 'block', width: '100%', maxWidth: '100%' }}>
              <option value="">{t('Choose a model', 'Alege un model')}</option>
              {choices.map(id => <option key={id} value={id}>{id}</option>)}
            </select>
          </label> : <p>{t('No additional available models on this route.', 'Nu există alte modele disponibile pe această rută.')}</p>)}
          {models && choices.length > 0 && <button type="button" className="tool-btn" disabled={busy || conflict || !choices.includes(selected)}
            onClick={() => { if (view.provider && view.origin && choices.includes(selected) && rows.length < 4)
              edit([...rows, { provider: view.provider, origin: view.origin, model: selected }]); }}>
            {t('Add fallback', 'Adaugă model de rezervă')}
          </button>}
        </div>}
        {view.local_only_reason && <p>{view.local_only_reason}</p>}
        {rows.length < 4 && !view.local_only_reason && <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 6, maxWidth: 480, marginTop: 6 }}>
          <button type="button" className="tool-btn" disabled={busy || conflict} onClick={() => void listCloud()}>
            {t('List cloud providers with a key', 'Listează furnizorii cloud cu cheie')}
          </button>
          {cloud && cloud.length === 0 && <p>{t('No cloud provider has a key on this hub.', 'Niciun furnizor cloud nu are cheie pe acest hub.')}</p>}
          {cloud && cloud.length > 0 && <>
            <label>{t('Cloud provider', 'Furnizor cloud')}
              <select value={cloudProvider} disabled={busy || conflict} style={{ display: 'block', width: '100%', maxWidth: '100%' }}
                onChange={event => { setCloudProvider(event.target.value);
                  setCloudModel(cloud.find(p => p.provider === event.target.value)?.models[0] ?? ''); }}>
                <option value="">{t('Choose a provider', 'Alege un furnizor')}</option>
                {cloud.map(p => <option key={p.provider} value={p.provider}>{p.name} ({p.host})</option>)}
              </select>
            </label>
            {chosen && <label>{t('Cloud model ID', 'ID-ul modelului cloud')}
              <input value={cloudModel} list="cloud-fallback-models" maxLength={256} disabled={busy || conflict}
                onChange={event => setCloudModel(event.target.value)} style={{ display: 'block', width: '100%', maxWidth: '100%' }} />
              <datalist id="cloud-fallback-models">{chosen.models.map(id => <option key={id} value={id} />)}</datalist>
            </label>}
            <button type="button" className="tool-btn"
              disabled={busy || conflict || !cloudChoice || rows.some(row => sameRow(row, cloudChoice))}
              onClick={() => { if (cloudChoice) edit([...rows, cloudChoice]); }}>
              {t('Add cloud fallback', 'Adaugă model cloud de rezervă')}
            </button>
          </>}
        </div>}
        {rows.length > 0 && <button type="button" className="tool-btn" disabled={busy || conflict} onClick={() => edit([])}>
          {t('Clear all fallbacks', 'Șterge toate modelele de rezervă')}
        </button>}
        {rows.length > 0 && !sameRows(rows, view.rows) && <label style={{ display: 'block', marginTop: 10 }}>
          <input type="checkbox" checked={consent} disabled={busy || conflict} onChange={event => setConsent(event.target.checked)} />{' '}
          {task ? (hasCloud
            ? t(`I understand that ${cloudHosts} can receive the text of this task when an earlier model fails, and may charge for it. ${view.sends ?? ''}`,
              `Înțeleg că ${cloudHosts} pot primi textul acestei sarcini când un model anterior eșuează și pot costa bani. ${view.sends ?? ''}`)
            : t('I understand that these local models can read the text of this task. It stays on this computer.',
              'Înțeleg că aceste modele locale pot citi textul acestei sarcini. Rămâne pe acest calculator.'))
            : hasCloud ? t(`I understand that the cloud models in this list (${cloudHosts}) can receive this conversation and earlier tool results when an earlier model fails, and may charge for them. Agents that only use local models never reach them.`,
            `Înțeleg că modelele cloud din listă (${cloudHosts}) pot primi această conversație și rezultate anterioare ale instrumentelor când un model anterior eșuează și pot costa bani. Agenții care folosesc doar modele locale nu ajung la ele.`)
            : t('I understand that a local alternative can receive this conversation and earlier tool results. It stays on this local server. No cloud or other server is contacted by this fallback list.',
            'Înțeleg că un model local alternativ poate primi această conversație și rezultate anterioare ale instrumentelor. Lista rămâne pe acest server local. Nu contactează cloudul sau alt server.')}
        </label>}
        <button type="button" className="tool-btn" style={{ marginTop: 8 }}
          disabled={busy || conflict || sameRows(rows, view.rows) || (rows.length > 0 && !consent)} onClick={() => void save()}>
          {t('Save fallback order', 'Salvează ordinea modelelor de rezervă')}
        </button>
        {guard.view}
      </>}
      {saved && <p role="status">{t('Fallback order saved.', 'Ordinea modelelor de rezervă a fost salvată.')}</p>}
    </>}
  </section>;
}
