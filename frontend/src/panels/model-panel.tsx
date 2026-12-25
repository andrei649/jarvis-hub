/* MODEL PANEL (H144, H379) — which model does what, and what each one has cost.

   One card per model with its tokens and cost, and a "Use as" menu that fills the editor for
   the main model, one background task, or an ensemble member. Nothing is stored by the menu:
   the owner reviews the filled editor and saves.

   · main        POST /api/models/local/switch, or PUT /api/admin/settings/llm for a cloud
                 model. The hub's selection guards answer 409 for an expensive model or a
                 vendor that may train on prompts; `useSelectionGuard` shows the price.
   · background  GET/PUT /api/model/auxiliary for a cloud provider (the owner acknowledges
                 what leaves), PUT /api/admin/task-models for the local model.
   · ensembles   /api/llm/moa/presets, edited in MoaPresetsPanel below.

   EGRESS marks every row whose text leaves this machine. The command line can change the same
   choices, so everything is read again when the window gets the focus back. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet, apiPost, apiPut } from '../api/client';
import { readDemoMode } from '../demo-mode';
import { Card, Row, Tag, arr, mono, note } from '../panel-kit';
import { useSelectionGuard, type GuardFlags } from '../selection-guard';
import { MoaPresetsPanel, type MoaSeed } from './moa-presets';
import { useRomanian } from './memory-removal';
import { TaskFailures, type TaskFailure } from './task-failures';

const AUX = '/api/model/auxiliary';
const TASK_MODELS = '/api/admin/task-models';
const LOCAL = 'local';

type Usage = { calls: number; unmeasured_calls: number; unpriced_calls: number; input_tokens: number; output_tokens: number; cost_usd: number };
type AuxTask = {
  task: string; cloud_allowed: boolean; local_only_reason: string; sends: string; managed: boolean;
  by_environment?: boolean; saved?: boolean;
  provider: string | null; model: string | null; base_url: string; auto: boolean; egress: boolean;
  provider_default: boolean; source: string; hold: string | null; hold_text: string;
  usage: Usage | null; last: { route: string; reason: string; text: string } | null;
  local: { model: string | null; source: string; fallback: string; provider?: string | null } | null;
  failures?: TaskFailure[];
};
type Provider = {
  id: string; name: string; configured: boolean; text: boolean; vision: boolean;
  default_model: string; default_vision_model: string; data_policy: string; data_policy_note: string;
};
type AuxView = { revision: string; active_model: string | null; tasks: AuxTask[]; providers: Provider[] };
type ModelRow = { model: string; runs: number; input_tokens: number; output_tokens: number; cost_usd: number; unpriced_calls?: number };
type LocalModel = { provider: string; id: string; available: boolean };
type Main = { provider: string; model: string; label: string };
/** How a model answered in the chats (H414): the wait for the first words, and the speed after them. */
type Pace = { model: string; answers: number; first_words_ms: number; slow_ms: number; chars_per_second: number | null };
type Loaded = { aux: AuxView; main: Main[]; usage: ModelRow[]; local: LocalModel[]; pace: Pace[] };

const TASK_LABELS: Record<string, [string, string]> = {
  session_title: ['Conversation titles', 'Titluri de conversații'],
  query_rewrite: ['Memory search wording', 'Formularea căutării în memorie'],
  review: ['Background review', 'Revizie în fundal'],
  compression: ['Conversation summaries', 'Rezumatele conversațiilor'],
  acquisition_capability: ['Assess new skills', 'Evaluarea abilităților noi'],
  acquisition_draft: ['Draft new skills', 'Pregătirea abilităților noi'],
  soul_description: ['Agent description', 'Descrierea agentului'],
  oneshot: ['Side questions and plugin calls', 'Întrebări secundare și apeluri de extensii'],
  vision: ['Reading images', 'Citirea imaginilor'],
};
const figure = (n: number) => Number(n || 0).toLocaleString('en-US');
const seconds = (ms: number) => `${(Number(ms || 0) / 1000).toFixed(ms < 9950 ? 1 : 0)} s`;
export const usd = (n: number) => `$${Number(n || 0).toFixed(Number(n) > 0 && Number(n) < 0.01 ? 6 : 2)}`;

export function Egress({ ro }: { ro: boolean }) {
  return <span title={ro ? 'Textul pleacă de pe acest calculator' : 'The text leaves this machine'}><Tag c="var(--amber)">EGRESS</Tag></span>;
}

/** The provider a model id most likely belongs to: a first guess the owner reviews. */
export function guessProvider(model: string, local: LocalModel[]): string {
  if (local.some((m) => m.id === model)) return LOCAL;
  if (model.startsWith('claude-')) return 'anthropic';
  if (model.startsWith('gemini-')) return 'gemini';
  if (/^(gpt-|o\d)/.test(model)) return 'openai-responses';
  if (model.startsWith('grok-')) return 'xai';
  return LOCAL;
}

/** H261: the local server a task's model is on, to be named for it; undefined when that is the
    chat's own server or not known. A server named already is kept while it has the model. */
export function taskServer(model: string, named: string | null | undefined, chat: string | null | undefined, local: LocalModel[]): string | undefined {
  const on = local.filter((m) => m.id === model && m.available !== false).map((m) => m.provider);
  if (named && (on.length === 0 || on.includes(named))) return named;
  return !chat || on.includes(chat) ? undefined : on[0];
}

/** How an ensemble names the same model. */
export function memberSpec(provider: string, model: string): string {
  if (provider === LOCAL) return model;
  if (provider === 'anthropic') return `claude:${model}`;
  if (provider === 'gemini') return `gemini:${model}`;
  return `compatible:${model}`;
}

function mainRows(settings: any, active: string | null): Main[] {
  const rows = arr(settings, 'llm');
  const value = (key: string) => String(rows.find((r: any) => r.key === key)?.value ?? '');
  const out: Main[] = [{ provider: LOCAL, model: active || value('default_model'), label: 'Local' }];
  if (value('claude_model')) out.push({ provider: 'anthropic', model: value('claude_model'), label: 'Claude' });
  if (value('gemini_model')) out.push({ provider: 'gemini', model: value('gemini_model'), label: 'Gemini' });
  if (value('compatible_provider') && value('compatible_model'))
    out.push({ provider: value('compatible_provider'), model: value('compatible_model'), label: value('compatible_provider') });
  return out;
}

const why = (err: any): string => {
  const body = err?.body || {};
  const text = body.detail || body.error || body.errors || 'request failed';
  return `${Array.isArray(text) ? text.join('; ') : String(text)} (HTTP ${err?.status || '?'})`;
};

export function ModelPanel() {
  const ro = useRomanian();
  const t = useCallback((en: string, romanian: string) => (ro ? romanian : en), [ro]);
  const [data, setData] = useState<Loaded | null>(null);
  const [unread, setUnread] = useState('');      // why nothing could be read
  const [error, setError] = useState('');        // why the last save was refused
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [role, setRole] = useState('main');
  const [provider, setProvider] = useState(LOCAL);
  const [model, setModel] = useState('');
  const [agreed, setAgreed] = useState(false);
  const [seed, setSeed] = useState<MoaSeed | null>(null);
  const editor = useRef<HTMLDivElement>(null);
  const sequence = useRef(0);
  const guard = useSelectionGuard();
  const demo = readDemoMode(location.search);

  const load = useCallback(async (): Promise<AuxView | null> => {
    if (demo) return null;
    const ticket = ++sequence.current;
    try {
      const [aux, settings, apm, local, pace] = await Promise.all([
        apiGet<AuxView>(AUX, { admin: true }),
        apiGet<any>('/api/admin/settings/llm', { admin: true }),
        apiGet<any>('/api/admin/apm', { admin: true }),
        apiGet<any>('/api/models/local', { admin: true }).catch(() => ({ models: [] })),
        apiGet<any>('/api/models/pace', { admin: true }).catch(() => ({ models: [] })),
      ]);
      if (ticket !== sequence.current) return aux;
      if (!Array.isArray(aux?.tasks) || !Array.isArray(aux?.providers)) throw new Error('unexpected answer');
      setData({ aux, main: mainRows(settings, aux.active_model), usage: arr(apm, 'by_model'),
        local: arr(local, 'models').filter((m: any) => m && typeof m.id === 'string'), pace: arr(pace, 'models') });
      setUnread('');
      return aux;
    } catch (err) {
      if (ticket === sequence.current) { setData(null); setUnread(why(err)); }
      return null;
    }
  }, [demo]);

  useEffect(() => {
    void load();
    const back = () => { if (document.visibilityState !== 'hidden') void load(); };
    window.addEventListener('focus', back);
    document.addEventListener('visibilitychange', back);
    return () => {
      sequence.current++;
      window.removeEventListener('focus', back);
      document.removeEventListener('visibilitychange', back);
    };
  }, [load]);

  if (demo) return <Card title="MODEL PANEL"><p>{t('Leave demo to configure models.', 'Ieși din demo pentru a configura modelele.')}</p></Card>;
  if (!data) return <Card title="MODEL PANEL" onReload={() => void load()}>
    {unread ? <p role="alert" style={{ color: 'var(--red)' }}>{t('Models unavailable', 'Modelele nu sunt disponibile')} · {unread}</p>
      : <p role="status">{t('Loading…', 'Se încarcă…')}</p>}
  </Card>;

  const { aux, main, usage, local, pace } = data;
  const label = (task: string) => t(...(TASK_LABELS[task] || [task, task]));
  const task = aux.tasks.find((row) => row.task === role) || null;
  const choices = aux.providers.filter((p) => (role === 'vision' ? p.vision : p.text) && (!task || task.cloud_allowed));
  const chosen = choices.find((p) => p.id === provider) || null;
  const cloud = provider !== LOCAL && !!chosen;
  const fallback = !chosen ? '' : role === 'main' ? '' : role === 'vision' ? chosen.default_vision_model : chosen.default_model;
  const fixed = (row: AuxTask) => row.managed || (!!row.by_environment && !row.saved);
  const locked = !!task && (fixed(task) || (!!task.by_environment && cloud));
  const environment = t('The environment decides who reads images (JARVIS_ROLE_VISION_* or JARVIS_VLM_*). Change it there and restart the hub.',
    'Mediul decide cine citește imaginile (JARVIS_ROLE_VISION_* sau JARVIS_VLM_*). Schimbă acolo și repornește hub-ul.');

  const pick = (nextRole: string, nextProvider: string, nextModel: string) => {
    setRole(nextRole); setProvider(nextProvider); setModel(nextModel);
    setAgreed(false); setStatus(''); setError(''); guard.cancel();
  };
  const useAs = (id: string, target: string) => {
    if (!target) return;
    const from = guessProvider(id, local);
    if (target === 'ensemble:proposer' || target === 'ensemble:aggregator') {
      setSeed({ nonce: Date.now(), field: target === 'ensemble:proposer' ? 'proposer' : 'aggregator', spec: memberSpec(from, id) });
      return;
    }
    const row = aux.tasks.find((r) => r.task === target);
    pick(target, row && !row.cloud_allowed ? LOCAL : from, id);
    editor.current?.scrollIntoView?.({ block: 'nearest' });
  };

  const saveLocalTask = async (row: AuxTask, id: string) => {
    if (row.by_environment ? row.saved : row.egress) {
      await apiPut<AuxView>(AUX, { revision: aux.revision, task: row.task, provider: null, model: '' },
        { admin: true });
    }
    if (row.task === 'vision') return;
    const view = await apiGet<any>(TASK_MODELS, { admin: true });
    const now = arr(view, 'tasks').find((r: any) => r.task === row.task);
    const server = id ? taskServer(id, now?.provider, view?.provider, local) : undefined;
    if (id ? now?.model === id && now?.source === 'profile' && (now?.provider || undefined) === server : now?.source !== 'profile') return;
    await apiPut(TASK_MODELS, { revision: view.revision, task: row.task, model: id || null, ...(server ? { provider: server } : {}) }, { admin: true });
  };

  const write = async (flags: GuardFlags) => {
    const id = model.trim();
    if (task) {
      if (!cloud) return saveLocalTask(task, id);
      return apiPut(AUX, { revision: aux.revision, task: task.task, provider, model: id, acknowledge_egress: agreed, ...flags },
        { admin: true });
    }
    if (!cloud) {
      const found = local.find((m) => m.id === id);
      return apiPost('/api/models/local/switch', { model: id, ...(found ? { provider: found.provider } : {}) }, { admin: true });
    }
    const values = provider === 'anthropic' ? { claude_model: id } : provider === 'gemini' ? { gemini_model: id }
      : { compatible_provider: provider, compatible_model: id };
    return apiPut('/api/admin/settings/llm', { values, ...flags }, { admin: true });
  };
  const save = async (flags: GuardFlags = {}) => {
    setBusy(true); setError(''); setStatus('');
    try {
      await write(flags);
      setAgreed(false); setModel('');
      const now = (await load())?.tasks?.find((row) => row.task === task?.task);
      setStatus(now?.by_environment ? `${t('Saved choice removed', 'Alegerea salvată a fost ștearsă')} · ${environment}`
        : `${t('Saved', 'Salvat')} · ${task ? label(task.task) : t('main model', 'modelul principal')}`);
    } catch (err) {
      guard.catchGuard((more) => save(more), (other) => {
        setError(other?.body?.error?.startsWith?.('review_')
          ? t('Choices changed elsewhere. They were read again; review and save once more.', 'Alegerile s-au schimbat în altă parte. Au fost recitite; verifică și salvează din nou.')
          : why(other));
        if (other?.status === 409) void load();
      })(err);
    } finally { setBusy(false); }
  };

  const jobs = new Map<string, { text: string; egress: boolean }[]>();
  const add = (id: string | null, text: string, egress: boolean) => {
    if (id) jobs.set(id, [...(jobs.get(id) || []), { text, egress }]);
  };
  main.forEach((m) => add(m.model, m.provider === LOCAL ? t('main', 'principal') : `${t('main', 'principal')} · ${m.label}`, m.provider !== LOCAL));
  aux.tasks.forEach((row) => add(row.model, label(row.task), row.egress));
  const names = [...new Set([...usage.map((r) => r.model), ...jobs.keys(), ...pace.map((p) => p.model)])];
  const needsModel = role === 'main' || (cloud && !fallback && !(role === 'vision' && provider === 'deepinfra'));
  const canSave = !busy && !locked && (!needsModel || !!model.trim()) && (!task || !cloud || agreed);

  return <>
    <Card title="MODEL PANEL" live sub={`${names.length} ${t('models', 'modele')}`} onReload={() => void load()}>
      {error && <p role="alert" style={{ ...note, color: 'var(--red)' }}>{error}</p>}
      {status && <p role="status" style={{ ...note, color: 'var(--green)' }}>{status}</p>}

      <section aria-label={t('Main model', 'Modelul principal')}>
        <h3 style={{ ...note, margin: '4px 0' }}>{t('Main model', 'Modelul principal')}</h3>
        {main.map((m) => <Row key={m.provider}>
          <span>{m.label}</span><span style={{ ...mono, overflowWrap: 'anywhere' }}>{m.model || t('none', 'niciunul')}</span>
          {m.provider !== LOCAL && <Egress ro={ro} />}
          <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} aria-label={`${t('Change', 'Schimbă')} ${t('main', 'principal')} ${m.label}`}
            onClick={() => pick('main', m.provider, m.model)}>{t('Change', 'Schimbă')}</button>
        </Row>)}
        {main.length > 1 && <p style={{ ...note, color: 'var(--ink-2)', margin: '4px 0' }}>{t('A cloud model answers only for agents whose routing allows a cloud.', 'Un model din cloud răspunde doar pentru agenții a căror rutare permite cloud.')}</p>}
      </section>

      <section aria-label={t('Background tasks', 'Sarcini în fundal')}>
        <h3 style={{ ...note, margin: '10px 0 4px' }}>{t('Background tasks', 'Sarcini în fundal')}</h3>
        {aux.tasks.map((row) => <div key={row.task} data-testid={`aux-${row.task}`} style={{ padding: '6px 0', borderBottom: '1px solid var(--panel-line)' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <strong>{label(row.task)}</strong>
            <span style={{ ...mono, overflowWrap: 'anywhere' }}>
              {row.provider || (row.task === 'vision' ? t('off', 'oprit') : t('this machine', 'acest calculator'))} · {row.model || t('auto', 'automat')}
            </span>
            {row.egress ? <Egress ro={ro} /> : <Tag>{t('local', 'local')}</Tag>}
            {row.managed && <Tag>{t('managed', 'administrat')}</Tag>}
            <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} disabled={fixed(row)}
              aria-label={`${t('Change', 'Schimbă')} ${label(row.task)}`}
              onClick={() => pick(row.task, row.egress && row.provider ? row.provider : LOCAL, row.provider_default ? '' : row.source === 'profile' ? row.model || '' : '')}>
              {t('Change', 'Schimbă')}</button>
          </div>
          <div style={{ ...note, color: 'var(--ink-2)' }}>
            {row.usage ? `${figure(row.usage.input_tokens)} ${t('in', 'intrare')} · ${figure(row.usage.output_tokens)} ${t('out', 'ieșire')} · ${usd(row.usage.cost_usd)} · ${figure(row.usage.calls + row.usage.unmeasured_calls)} ${t('calls', 'apeluri')}${row.usage.unmeasured_calls ? ` (${figure(row.usage.unmeasured_calls)} ${t('without token counts', 'fără număr de tokeni')})` : ''}${row.usage.unpriced_calls ? ` · ${figure(row.usage.unpriced_calls)} ${t('unpriced', 'fără preț')}` : ''}`
              : t('no recorded use', 'nicio utilizare înregistrată')}
            {row.base_url && <> · <span style={mono}>{row.base_url}</span></>}
          </div>
          {row.by_environment && !row.hold && <div style={{ ...note, color: 'var(--ink-2)' }}>{environment}</div>}
          {row.hold && <div style={{ ...note, color: 'var(--amber)' }}>{t('Not used now', 'Nefolosit acum')} · {row.hold_text}</div>}
          {!row.hold && row.last?.reason && <div style={{ ...note, color: 'var(--ink-2)' }}>{t('Last run stayed local', 'Ultima rulare a rămas locală')} · {row.last.text}</div>}
          <div style={note}><TaskFailures rows={row.failures} ro={ro} /></div>
          {!row.cloud_allowed && <div style={{ ...note, color: 'var(--ink-2)' }}>{row.local_only_reason}</div>}
        </div>)}
      </section>

      <div ref={editor} role="group" aria-label={t('Assign a model', 'Atribuie un model')} style={{ borderTop: '1px solid var(--panel-line)', marginTop: 10, paddingTop: 8, display: 'grid', gap: 6, maxWidth: 520 }}>
        <label>{t('Role', 'Rol')}
          <select value={role} disabled={busy} style={{ display: 'block', width: '100%' }} onChange={(e) => pick(e.target.value, LOCAL, '')}>
            <option value="main">{t('Main model', 'Modelul principal')}</option>
            {aux.tasks.map((row) => <option key={row.task} value={row.task}>{label(row.task)}</option>)}
          </select></label>
        <label>{t('Provider', 'Furnizor')}
          <select value={cloud ? provider : LOCAL} disabled={busy} style={{ display: 'block', width: '100%' }} onChange={(e) => pick(role, e.target.value, '')}>
            <option value={LOCAL}>{t('This machine', 'Acest calculator')}</option>
            {choices.map((p) => <option key={p.id} value={p.id}>{p.name}{p.configured ? '' : ` (${t('no key', 'fără cheie')})`}</option>)}
          </select></label>
        {!(role === 'vision' && !cloud) && <label>{t('Model', 'Model')}
          <input value={model} disabled={busy} maxLength={256} autoComplete="off" spellCheck={false} list="model-panel-local"
            placeholder={cloud ? (fallback ? `${t('default', 'implicit')}: ${fallback}` : '') : role === 'main' ? '' : t('auto', 'automat')}
            onChange={(e) => setModel(e.target.value)} style={{ display: 'block', width: '100%', boxSizing: 'border-box', ...mono }} /></label>}
        {!cloud && <datalist id="model-panel-local">{local.filter((m) => m.available !== false).map((m) => <option key={`${m.provider}:${m.id}`} value={m.id} />)}</datalist>}
        {cloud && <div style={note}><Egress ro={ro} /> {chosen!.data_policy_note || chosen!.data_policy}</div>}
        {cloud && task && <label style={{ ...note, display: 'flex', gap: 6, alignItems: 'flex-start' }}>
          <input type="checkbox" checked={agreed} disabled={busy} onChange={(e) => setAgreed(e.target.checked)} />
          <span>{t(`I agree to send this to ${chosen!.name}`, `Sunt de acord să trimit asta către ${chosen!.name}`)}: {task.sends} {t('Never for an agent that is local only.', 'Niciodată pentru un agent doar local.')}</span>
        </label>}
        {task?.by_environment && <div role="note" style={{ ...note, color: 'var(--amber)' }}>{environment}{task.saved && ` ${t('Saving “This machine” only removes the unused saved choice.', 'Salvarea „Acest calculator” doar șterge alegerea salvată, nefolosită.')}`}</div>}
        {guard.view}
        <button type="button" className="tool-btn" disabled={!canSave} onClick={() => void save()}>{t('Save', 'Salvează')}</button>
      </div>
    </Card>

    <Card title={t('MODELS · USAGE', 'MODELE · UTILIZARE')} sub={t('since the ledger began', 'de la începutul registrului')}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: 8 }}>
        {names.map((id) => {
          const row = usage.find((r) => r.model === id);
          const used = jobs.get(id) || [];
          return <article key={id} aria-label={id} style={{ border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8 }}>
            <div style={{ ...mono, overflowWrap: 'anywhere' }}>{id}</div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, margin: '4px 0' }}>
              {used.map((u) => <Tag key={u.text}>{u.text}</Tag>)}
              {used.some((u) => u.egress) && <Egress ro={ro} />}
            </div>
            <div style={note}>{row
              ? `${figure(row.input_tokens)} ${t('in', 'intrare')} · ${figure(row.output_tokens)} ${t('out', 'ieșire')} · ${figure(row.runs)} ${t('calls', 'apeluri')}`
              : t('no recorded use', 'nicio utilizare înregistrată')}</div>
            {pace.filter((p) => p.model === id).map((p) => <div key="pace" style={note}
              title={t(`Over its last ${p.answers} answers. One in ten took ${seconds(p.slow_ms)} or longer to begin.`, `Din ultimele ${p.answers} răspunsuri. Unul din zece a început după ${seconds(p.slow_ms)} sau mai târziu.`)}>
              {t(`begins after ${seconds(p.first_words_ms)}`, `începe după ${seconds(p.first_words_ms)}`)}{p.chars_per_second != null && ` · ${figure(p.chars_per_second)} ${t('characters a second', 'caractere pe secundă')}`}</div>)}
            {row && <div style={note}>{usd(row.cost_usd)}{Number(row.unpriced_calls || 0) > 0 && ` + ${figure(row.unpriced_calls!)} ${t('calls without a price', 'apeluri fără preț')}`}</div>}
            <label style={note}>{t('Use as', 'Folosește ca')}{' '}
              <select aria-label={`${t('Use as', 'Folosește ca')} · ${id}`} value="" onChange={(e) => useAs(id, e.target.value)}>
                <option value="">{t('choose…', 'alege…')}</option>
                <option value="main">{t('Main model', 'Modelul principal')}</option>
                {aux.tasks.filter((r) => !fixed(r) && (r.cloud_allowed || guessProvider(id, local) === LOCAL) && r.task !== 'vision')
                  .map((r) => <option key={r.task} value={r.task}>{label(r.task)}</option>)}
                <option value="ensemble:proposer">{t('Ensemble: reference model', 'Ansamblu: model de referință')}</option>
                <option value="ensemble:aggregator">{t('Ensemble: aggregator', 'Ansamblu: agregator')}</option>
              </select></label>
          </article>;
        })}
      </div>
    </Card>

    <MoaPresetsPanel seed={seed} />
  </>;
}
