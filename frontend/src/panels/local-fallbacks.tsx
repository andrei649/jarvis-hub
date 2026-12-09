import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPut } from '../api/client';
import { readDemoMode } from '../demo-mode';
import { mono } from '../panel-kit';
import { useRomanian } from './memory-removal';

const PATH = '/api/admin/local-fallbacks';
type Row = { provider: string; origin: string; model: string };
type View = { profile: string; scope: string; provider: 'lm-studio' | 'ollama' | null; origin: string | null;
  primary: string | null; primary_row?: string | null; managed: boolean; blocked: null | 'no_local_route' | 'residency_manager' | 'pinned_primary';
  revision: string; rows: Row[] };
const modelId = (value: unknown): value is string => typeof value === 'string' && value.length > 0
  && value.length <= 256 && value.trim() === value && !/[\x00-\x1f\x7f]/.test(value);
const sameRows = (a: Row[], b: Row[]) => a.length === b.length && a.every((r, i) =>
  r.provider === b[i].provider && r.origin === b[i].origin && r.model === b[i].model);

function validView(value: unknown): value is View {
  if (!value || typeof value !== 'object') return false;
  const v = value as Partial<View>;
  return typeof v.profile === 'string' && /^[a-z0-9][a-z0-9_-]{0,31}$/.test(v.profile)
    && typeof v.scope === 'string' && ['default', 'custom', 'named'].includes(v.scope)
    && (v.provider === null || v.provider === 'lm-studio' || v.provider === 'ollama')
    && (v.origin === null || typeof v.origin === 'string')
    && (v.primary === null || modelId(v.primary)) && typeof v.managed === 'boolean'
    && (v.blocked === null || ['no_local_route', 'residency_manager', 'pinned_primary'].includes(v.blocked ?? ''))
    && typeof v.revision === 'string' && /^[a-f0-9]{64}$/.test(v.revision)
    && Array.isArray(v.rows) && v.rows.length <= 4 && v.rows.every(row => row &&
      (row.provider === 'lm-studio' || row.provider === 'ollama') && typeof row.origin === 'string'
      && row.origin.length > 0 && modelId(row.model));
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

export function LocalFallbacks() {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const [view, setView] = useState<View | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [models, setModels] = useState<string[] | null>(null);
  const [selected, setSelected] = useState('');
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState(false);
  const sequence = useRef(0);

  const load = async () => {
    const ticket = ++sequence.current;
    setBusy(true); setView(null); setRows([]); setModels(null); setSelected(''); setConsent(false);
    setError(''); setConflict(false); setSaved(false);
    try {
      const answer = await apiGet<unknown>(PATH, { admin: true });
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

  const edit = (next: Row[]) => { setRows(next); setConsent(false); setSaved(false); setSelected(''); };
  const listModels = async () => {
    if (!view?.provider || !view.origin || view.managed || view.blocked || busy || conflict) return;
    const ticket = ++sequence.current;
    setBusy(true); setError(''); setModels(null); setSelected('');
    try {
      const answer = await apiGet<View & { models: string[] }>(PATH + '?include_models=true', { admin: true });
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
  const save = async () => {
    if (!view || view.managed || busy || conflict || sameRows(rows, view.rows) || (rows.length > 0 && !consent)) return;
    const ticket = ++sequence.current;
    const wanted = rows.map(row => ({ ...row }));
    setBusy(true); setError(''); setSaved(false);
    try {
      const answer = await apiPut<unknown>(PATH, { revision: view.revision, rows: wanted, acknowledge_context: rows.length > 0 && consent },
        { admin: true, conflictIsExpected: true });
      if (ticket !== sequence.current) return;
      if (!validView(answer) || !sameRows(answer.rows, wanted) || answer.revision === view.revision)
        throw new Error('unverified local fallback save');
      setView(answer); setRows(answer.rows); setConsent(false); setSaved(true); setModels(null);
    } catch (reason: any) {
      if (ticket !== sequence.current) return;
      setConflict(true);
      setError(reason?.status === 409
        ? t('Fallbacks changed. Reload and review before saving again.', 'Modelele de rezervă s-au schimbat. Reîncarcă și verifică înainte de o nouă salvare.')
        : reason?.status === 422
          ? t('Invalid fallback order. Reload and review before saving again.', 'Ordinea modelelor de rezervă este invalidă. Reîncarcă și verifică înainte de o nouă salvare.')
          : t('Save result could not be verified. Reload and review before saving again.', 'Rezultatul salvării nu a putut fi verificat. Reîncarcă și verifică înainte de o nouă salvare.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  const routeReady = !!view?.provider && !!view.origin && !view.blocked;
  const choices = models?.filter(id => !rows.some(row => row.provider === view?.provider
    && row.origin === view?.origin && row.model === id)) ?? [];
  const blockedText = view?.blocked === 'no_local_route'
    ? t('No local conversation route is active.', 'Nu există o rută locală activă pentru conversație.')
    : view?.blocked === 'residency_manager'
      ? t('The residency manager controls this route.', 'Managerul de rezidență controlează această rută.')
      : view?.blocked === 'pinned_primary'
        ? t('The primary model is pinned.', 'Modelul principal este fixat.') : '';

  return <section id="local-fallbacks" aria-label={t('Local conversation fallbacks', 'Modele locale de rezervă pentru conversație')}
    style={{ borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8 }}>
    <p>{t('Set an ordered list of local alternatives. Saving does not activate a model; actual use depends on eligibility.',
      'Stabilește o listă ordonată de alternative locale. Salvarea nu activează un model; folosirea depinde de eligibilitate.')}</p>
    <button type="button" className="tool-btn" onClick={() => void load()} disabled={busy}>
      {t('Reload local fallbacks', 'Reîncarcă modelele de rezervă')}
    </button>
    {busy && <span role="status"> {t('Loading…', 'Se încarcă…')}</span>}
    {error && <p role="alert" style={{ color: 'var(--red)' }}>{error}</p>}
    {view && <>
      <p style={{ overflowWrap: 'anywhere' }}><strong>{t('Profile', 'Profil')} {view.profile}</strong> · {view.scope}<br />
        {view.provider ?? t('No local provider', 'Niciun furnizor local')} {view.origin}
        {view.primary && <> · {t('Primary', 'Principal')}: <span style={mono}>{view.primary}</span></>}</p>
      {blockedText && <p role="status">{blockedText} {t('Saved entries can still be removed.', 'Intrările salvate pot fi totuși eliminate.')}</p>}
      {view.managed && <p role="status">{t('Managed profile: fallback order is read only.', 'Profil administrat: ordinea modelelor de rezervă este doar pentru citire.')}</p>}
      <ol style={{ paddingLeft: 24, overflowWrap: 'anywhere' }}>
        {rows.map((row, index) => <li key={`${row.provider}:${row.origin}:${row.model}`} style={{ marginBottom: 8 }}>
          <strong style={mono}>{row.model}</strong> · {row.provider} · <span style={mono}>{row.origin}</span>
          {row.provider !== view.provider || row.origin !== view.origin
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
        </li>)}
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
        {rows.length > 0 && <button type="button" className="tool-btn" disabled={busy || conflict} onClick={() => edit([])}>
          {t('Clear all fallbacks', 'Șterge toate modelele de rezervă')}
        </button>}
        {rows.length > 0 && !sameRows(rows, view.rows) && <label style={{ display: 'block', marginTop: 10 }}>
          <input type="checkbox" checked={consent} disabled={busy || conflict} onChange={event => setConsent(event.target.checked)} />{' '}
          {t('I understand that a local alternative can receive this conversation and earlier tool results. It stays on this local server. No cloud or other server is contacted by this fallback list.',
            'Înțeleg că un model local alternativ poate primi această conversație și rezultate anterioare ale instrumentelor. Lista rămâne pe acest server local. Nu contactează cloudul sau alt server.')}
        </label>}
        <button type="button" className="tool-btn" style={{ marginTop: 8 }}
          disabled={busy || conflict || sameRows(rows, view.rows) || (rows.length > 0 && !consent)} onClick={() => void save()}>
          {t('Save fallback order', 'Salvează ordinea modelelor de rezervă')}
        </button>
      </>}
      {saved && <p role="status">{t('Fallback order saved.', 'Ordinea modelelor de rezervă a fost salvată.')}</p>}
    </>}
  </section>;
}
