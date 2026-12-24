import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPut } from '../api/client';
import { readDemoMode } from '../demo-mode';
import { localModelRefusal, mono } from '../panel-kit';
import { TaskFallbackSettings } from './local-fallbacks';

const PATH = '/api/admin/task-models';
const TASKS = ['session_title', 'query_rewrite', 'review', 'compression', 'acquisition_capability', 'acquisition_draft', 'soul_description', 'oneshot'] as const;
const SOURCES = ['profile', 'managed setting', 'environment', 'active model', 'default'] as const;
type Task = typeof TASKS[number];
const LABELS: Record<Task, [string, string]> = {
  session_title: ['Session titles', 'Titluri de sesiune'],
  query_rewrite: ['Query rewrite', 'Rescrierea căutării'],
  review: ['Review', 'Revizie'],
  compression: ['Context compression', 'Comprimarea contextului'],
  acquisition_capability: ['Assess new skills', 'Evaluarea abilităților noi'],
  acquisition_draft: ['Draft new skills', 'Pregătirea abilităților noi'],
  soul_description: ['Agent description', 'Descrierea agentului'],
  oneshot: ['One-shot text', 'Text pentru o singură cerere'],
};
const SOURCE_LABELS: Record<Choice['source'], [string, string]> = {
  profile: ['profile override', 'alegere din profil'],
  'managed setting': ['managed setting', 'setare administrată'],
  environment: ['environment', 'mediu'],
  'active model': ['active model', 'model activ'],
  default: ['default', 'implicit'],
};
type Choice = { task: Task; model: string | null; source: typeof SOURCES[number]; fallback: string; env_name: string };
type View = { profile: string; scope: 'default' | 'custom' | 'named'; revision: string; active_model: string | null;
  provider: 'lm-studio' | 'ollama' | null; origin: string | null; tasks: Choice[] };
const modelId = (value: unknown): value is string => typeof value === 'string' && value.length > 0 && value.length <= 256 && value.trim() === value && !/[\x00-\x1f\x7f]/.test(value);

function validView(value: unknown): value is View {
  if (!value || typeof value !== 'object') return false;
  const v = value as Partial<View>;
  if (typeof v.profile !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,31}$/.test(v.profile)
      || typeof v.scope !== 'string' || !['default', 'custom', 'named'].includes(v.scope)
      || typeof v.revision !== 'string' || !/^[a-f0-9]{64}$/.test(v.revision)
      || !(v.provider === null || v.provider === 'lm-studio' || v.provider === 'ollama')
      || !(v.origin === null || typeof v.origin === 'string')
      || !(v.active_model === null || modelId(v.active_model)) || !Array.isArray(v.tasks)
      || v.tasks.length !== TASKS.length) return false;
  return TASKS.every((task, index) => {
    const row = v.tasks![index];
    return row && row.task === task && SOURCES.includes(row.source)
      && (row.model === null || modelId(row.model)) && modelId(row.fallback)
      && row.env_name === `JARVIS_AUX_${task.toUpperCase()}_MODEL`
      && (row.model !== null || row.source === 'active model');
  });
}

function useRomanian() {
  const [ro, setRo] = useState(() => document.documentElement.lang === 'ro');
  useEffect(() => {
    const sync = () => setRo(document.documentElement.lang === 'ro');
    const observer = new MutationObserver(sync);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
    window.addEventListener('jarvis:locale_changed', sync);
    return () => { observer.disconnect(); window.removeEventListener('jarvis:locale_changed', sync); };
  }, []);
  return ro;
}

export function TaskModelSettings() {
  const ro = useRomanian();
  const [open, setOpen] = useState(false);
  if (readDemoMode(location.search)) return <p>{ro ? 'Ieși din demo pentru a configura modelele.' : 'Leave demo to configure task models.'}</p>;
  return <>
    <button type="button" className="tool-btn" aria-expanded={open} aria-controls={open ? 'task-models' : undefined}
      onClick={() => setOpen(!open)} style={{ marginTop: 8 }}>
      {ro ? 'Modele pentru sarcini' : 'Task models'}
    </button>
    {open && <TaskModels />}
  </>;
}

export function TaskModels() {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const [view, setView] = useState<View | null>(null);
  const [selected, setSelected] = useState<Task>('session_title');
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState(false);
  const [models, setModels] = useState<string[] | null>(null);
  const sequence = useRef(0);

  const load = async () => {
    const ticket = ++sequence.current;
    setBusy(true); setView(null); setError(''); setConflict(false); setSaved(false); setDraft(''); setModels(null);
    try {
      const answer = await apiGet<unknown>(PATH, { admin: true });
      if (ticket !== sequence.current) return;
      if (!validView(answer)) throw new Error('invalid task-model response');
      setView(answer);
    } catch (reason: any) {
      if (ticket !== sequence.current) return;
      setError(reason?.status === 401 || reason?.status === 403
        ? t('Admin sign in required to view task models.', 'Autentificarea ca administrator este necesară pentru modelele sarcinilor.')
        : t('Task models unavailable. Reload to try again.', 'Modelele sarcinilor nu sunt disponibile. Reîncărcați pentru a încerca din nou.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };

  useEffect(() => { void load(); return () => { sequence.current++; }; }, []);
  const choice = view?.tasks.find(row => row.task === selected);
  const locked = choice?.source === 'managed setting' || choice?.source === 'environment';
  const model = draft.trim();
  const listModels = async () => {
    if (!view?.provider || busy || conflict || readDemoMode(location.search)) return;
    const ticket = ++sequence.current;
    setBusy(true); setError(''); setModels(null);
    try {
      const data = await apiGet<{ models: { provider: string; available: boolean; id: string }[] }>('/api/models/local', { admin: true });
      if (ticket !== sequence.current) return;
      setModels([...new Set(data.models.filter(m => m.provider === view.provider && m.available === true && modelId(m.id)).map(m => m.id))]);
    } catch {
      if (ticket === sequence.current) setError(t('Could not list models. Enter an ID manually.', 'Lista este indisponibilă. Introdu manual ID-ul.'));
    } finally { if (ticket === sequence.current) setBusy(false); }
  };
  const save = async (value: string | null) => {
    if (!view || !choice || locked || busy || conflict || readDemoMode(location.search) || (value !== null && !modelId(value))) return;
    const ticket = ++sequence.current;
    setBusy(true); setError(''); setSaved(false);
    try {
      const answer = await apiPut<unknown>(PATH, { revision: view.revision, task: selected, model: value },
        { admin: true, conflictIsExpected: true });
      if (ticket !== sequence.current) return;
      if (!validView(answer)) throw new Error('invalid task-model response');
      const result = answer.tasks.find(row => row.task === selected);
      if (!result || (value === null ? result.source === 'profile' : result.source !== 'profile' || result.model !== value))
        throw new Error('task choice changed');
      setView(answer); setDraft(''); setSaved(true);
    } catch (reason: any) {
      if (ticket !== sequence.current) return;
      const unsafe = localModelRefusal(reason);       // H634: another model can be typed at once
      if (unsafe) setError(unsafe);
      else if (reason?.status === 409) {
        setConflict(true);
        setError(t('Choices changed. Reload and review before saving again.', 'Alegerile s-au schimbat. Reîncărcați și verificați înainte de a salva din nou.'));
      } else {
        setView(null);
        setError(reason?.status === 401 || reason?.status === 403
          ? t('Admin sign in required to edit task models.', 'Autentificarea ca administrator este necesară pentru editare.')
          : t('Save result could not be verified. Reload before trying again.', 'Rezultatul salvării nu a putut fi verificat. Reîncărcați înainte de a încerca din nou.'));
      }
    } finally { if (ticket === sequence.current) setBusy(false); }
  };

  return <section id="task-models" aria-label={t('Task models', 'Modele pentru sarcini')} style={{ borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8 }}>
    <p style={{ margin: '0 0 6px', color: 'var(--ink-2)' }}>
      {t('Local only. Choose a model for each task. Saving leaves the chat model unchanged. Models are not tested or installed here.',
        'Alege un model local pentru fiecare sarcină. Modelul conversației rămâne neschimbat. Salvarea nu instalează și nu testează modelul.')}
    </p>
    <p style={{ margin: '0 0 6px', color: 'var(--ink-2)' }}>
      <a href="/v2/console/network-monitor">{t('Network Monitor', 'Monitor rețea')}</a>{' '}
      {t('shows the task, host and port for recorded attempts. Check the reply separately.', 'arată sarcina, adresa și portul pentru încercările înregistrate. Verifică separat răspunsul.')}
    </p>
    <button type="button" className="tool-btn" onClick={() => void load()} disabled={busy} aria-label={t('Reload task models', 'Reîncarcă modelele sarcinilor')}>
      {t('Reload task models', 'Reîncarcă modelele sarcinilor')}
    </button>
    {busy && <span role="status"> {t('Loading…', 'Se încarcă…')}</span>}
    {error && <p role="alert" style={{ color: 'var(--red)' }}>{error}</p>}
    {view && <>
      <p style={{ overflowWrap: 'anywhere' }}>
        <strong>{t('Profile', 'Profil')} {view.profile}</strong> · {t(view.scope, view.scope === 'default' ? 'implicit' : view.scope === 'custom' ? 'personalizat' : 'separat')}
        <br />{view.provider ?? t('Local backend unidentified', 'Server local neidentificat')} {view.origin}
      </p>
      <div style={{ display: 'grid', gap: 6, marginTop: 10, maxWidth: 480 }}>
        <label>{t('Task', 'Sarcină')}
          <select aria-label={t('Task', 'Sarcină')} value={selected} disabled={busy || conflict}
            onChange={event => { setSelected(event.target.value as Task); setDraft(''); setSaved(false); }}
            style={{ display: 'block', maxWidth: '100%', width: '100%' }}>
            {view.tasks.map(row => <option key={row.task} value={row.task}>{t(...LABELS[row.task])} ({row.task})</option>)}
          </select>
        </label>
        {choice && <div style={{ overflowWrap:'anywhere', padding:'8px 0' }}>
          {t('Current choice', 'Alegerea curentă')} · <strong style={mono}>{choice.model ?? view.active_model ?? choice.fallback}</strong>
          <br />{t(...SOURCE_LABELS[choice.source])}
          {choice.source === 'environment' && <span style={mono}> · {choice.env_name}</span>}
          {choice.source === 'active model' && <div>{t('If no model is active, use', 'Dacă nu există un model activ, se folosește')} <span style={mono}>{choice.fallback}</span></div>}
        </div>}
        {locked ? <p>{t('Read only: this choice comes from a managed setting or environment.', 'Doar citire: alegerea provine dintr-o setare administrată sau din mediu.')}</p> : <>
          <label>{t('Model ID', 'ID model')}
            <input aria-label={t('Model ID', 'ID model')} value={draft} maxLength={256} autoComplete="off" spellCheck={false}
              placeholder={choice?.source === 'profile' ? choice.model ?? '' : ''}
              onChange={event => setDraft(event.target.value)} disabled={busy || conflict}
              style={{ display: 'block', width: '100%', maxWidth: '100%', boxSizing: 'border-box', ...mono }} />
          </label>
          <span style={{ color: 'var(--ink-2)' }}>{t('Enter only a model ID. Keep keys and passwords private.', 'Introdu doar ID-ul modelului. Păstrează cheile și parolele private.')}</span>
          {view.provider && <button type="button" className="tool-btn" disabled={busy || conflict} onClick={() => void listModels()}>
            {t('List local models', 'Listează modelele locale')}
          </button>}
          {models && (models.length ? <label>{t('Available models', 'Modele disponibile')}
            <select style={{ display: 'block', width: '100%' }} disabled={busy || conflict} value={models.includes(draft) ? draft : ''}
              onChange={event => { setDraft(event.target.value); setSaved(false); }}>
              <option value="">{t('Choose a model', 'Alege un model')}</option>
              {models.map(id => <option key={id} value={id}>{id}</option>)}
            </select>
          </label> : <p>{t('No available models reported.', 'Serverul nu a raportat modele disponibile.')}</p>)}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            <button type="button" className="tool-btn" disabled={busy || conflict || !modelId(model)} onClick={() => void save(model)}>{t('Save model', 'Salvează modelul')}</button>
            {choice?.source === 'profile' && <button type="button" className="tool-btn" disabled={busy || conflict} onClick={() => void save(null)}>{t('Clear profile override', 'Șterge alegerea din profil')}</button>}
          </div>
        </>}
      </div>
      <TaskFallbackSettings key={selected} task={selected} name={t(...LABELS[selected])} />
      {saved && <p role="status">{t('Task model saved.', 'Modelul sarcinii a fost salvat.')}</p>}
      <details style={{ marginTop: 12, marginBottom: 12 }}>
        <summary style={{ cursor:'pointer' }}>{t('All task models', 'Toate modelele pe sarcini')}</summary>
        {view.tasks.map(row => <div key={row.task} style={{ padding:'6px 0', borderBottom:'1px solid var(--panel-line)', overflowWrap:'anywhere' }}>
          <strong>{t(...LABELS[row.task])}</strong> · {t(...SOURCE_LABELS[row.source])}
          <br /><span style={mono}>{row.model ?? view.active_model ?? row.fallback}</span>
        </div>)}
      </details>
    </>}
  </section>;
}
