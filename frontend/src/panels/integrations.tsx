/* Integrations — one place for everything that needs the owner's setup.

   Before this panel, turning on a search backend or a model provider meant editing `.env`
   and restarting, the providers sat in a long settings select, the search backends in an
   environment variable and the Hermes skills catalog inside Skills Import. Here they are
   one list (`GET /api/admin/integrations`): name, kind, where it comes from (native or
   adopted from Hermes), status, and the facts the owner weighs before using it — the host,
   its country when Nerva knows it, the data policy, whether a price is known.

   - A key is typed here once (`PUT …/{id}/key`), stored encrypted by the hub, and in effect
     without a restart. It is never shown again: only "set" and at most its last four
     characters. A key set in `.env` wins and is edited there.
   - "Test" asks the hub to try that one provider (`POST …/{id}/test`) and says what happened
     in plain words.
   - "Use" chooses it (`POST …/{id}/use`). When the hub asks for acknowledgements (an
     unverified data policy, an unknown price) one consent card shows the facts and one
     "I understand, use it" sends the same acknowledgements the hub's selection guards
     require; the hub records the consent in the audit log and stays the one that decides.
   - The Hermes skills catalog is summarised and opens in Skills Import, where it lives.

   H360: "try it without choosing it" (`POST …/{id}/try`) shows whose chats a model would answer
   and can send one test message through it, while the current choice keeps answering.
   H158 / H208: the page starts with the models in use now and the proof that one uses its
   saved key (model-in-use.tsx); account sign-ins are rows of the same list (accounts.tsx,
   chatgpt-plan.tsx); what every tool's key is worth now (tool-credentials.tsx, H290), local
   servers and your own endpoints follow (local-endpoints.tsx); the
   rarely needed panels are under Advanced. */
import React, { useMemo, useRef, useState } from 'react';
import { opensWith, say } from '../romanian/words';
import { readDemoMode } from '../demo-mode';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { navigateHud } from '../hud-routing';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Card, Tag, inpS, mono, note, refusalReason, useApi } from '../panel-kit';
import { guardFlags, guardRefusal, type GuardFlags, type GuardRefusal } from '../selection-guard';
import { AccountRows, accountsMatch, type AccountApps } from './accounts';
import { ChatGptPlan, ClaudePlanNote } from './chatgpt-plan';
import { NousPortal, PORTAL_WORDS } from './nous-portal';
import { LocalEndpoints, type LocalServer } from './local-endpoints';
import { OwnBackends } from './own-backends';
import { ProviderFamilies } from './provider-families';
import { ModelFinder } from './model-finder';
import { modelFacts, type ModelAbout } from '../model-facts';
import { ProviderModels, type ModelRow } from './provider-models';
import { ModelInUse, ProofResult, ProveRoute, sentence, type Proof, type RouteInUse } from './model-in-use';
import { SecretSources } from './secret-sources';
import { StoredSecrets } from './stored-secrets';
import { ToolCredentials } from './tool-credentials';

export const INTEGRATIONS_PATH = '/api/admin/integrations';

type KeyState = { names: string[]; name: string; primary?: string; set: boolean; source: 'env' | 'hub' | 'managed' | 'external' | null; hint: string | null;
  editable: boolean; own: boolean; shared_with: string[]; primary_shared_with?: string[]; stored_copy?: boolean };
type Facts = { host: string; host_country: string | null; data_policy: string; data_policy_note: string;
  price_known: 'yes' | 'some' | 'no'; price_note: string; receives: string };
export type Integration = {
  id: string; kind: 'search' | 'model' | 'video' | 'image' | 'voice'; name: string; display_name: string; origin: 'native' | 'hermes';
  status: 'not_set_up' | 'key_set' | 'shared' | 'active' | 'error'; key: KeyState; facts: Facts;
  selectable: boolean; selected: boolean; choice_editable: boolean; models: string[];
  /** What the model field starts with; empty when the list is several vendors' models. */
  default_model?: string;
  last_test?: { ok: boolean; message: string } | null; key_page?: string; used?: string; key_label?: string; problem?: string;
  /** H377: the provider's models with their price and abilities, as the hub knows them offline. */
  model_facts?: ModelRow[]; chosen_model?: string; any_model?: boolean;
  /** Several keys of the hub's environment that chats use instead of a key saved here. */
  pool?: { name: string; count: number } | null;
};

const STATUS: Record<string, [string, string]> = {
  not_set_up: ['not set up', 'var(--ink-2)'],
  key_set: ['key set', 'var(--amber)'],
  shared: ['shared key', 'var(--ink-2)'],
  active: ['active', 'var(--green)'],
  error: ['error', 'var(--red)'],
};
const POLICY: Record<string, string> = {
  'no-training': 'does not train on your data (vendor terms)',
  'trains-on-inputs': 'may train on your data',
  unknown: 'not verified',
  local: 'stays on this machine',
};

function policyText(f: Facts) { return POLICY[f.data_policy] || f.data_policy; }
function priceText(f: Facts) { return f.price_known === 'yes' ? 'known' : f.price_known === 'some' ? 'partly known' : 'unknown'; }

/** One card, the facts, one action: the acknowledgements the hub asked for, nothing more. */
export function ConsentCard({ item, refusal, onConfirm, onCancel }: {
  item: Integration; refusal: GuardRefusal; onConfirm: (flags: GuardFlags) => void; onCancel: () => void;
}) {
  const f = item.facts;
  const titleId = `consent-${item.id}`;
  return (
    <div role="alertdialog" aria-labelledby={titleId} style={{ marginTop: 8, padding: 8, border: '1px solid var(--amber)', borderRadius: 4, background: 'var(--surface)' }}>
      <div id={titleId} style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 4 }}>before you use {item.display_name}</div>
      <dl style={{ margin: 0, fontSize: 'var(--n-fs-meta)', display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '2px 8px' }}>
        <dt>Who receives {f.receives}</dt><dd style={{ margin: 0 }}>{item.display_name}{f.host ? ` (${f.host})` : ''}</dd>
        <dt>Host country</dt><dd style={{ margin: 0 }}>{f.host_country || 'not recorded'}</dd>
        <dt>Data policy</dt><dd style={{ margin: 0 }}>{policyText(f)}</dd>
        <dt>Price</dt><dd style={{ margin: 0 }}>{priceText(f)} · {f.price_note}</dd>
      </dl>
      <ul style={{ margin: '6px 0 6px 16px', padding: 0, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
        {refusal.guards.map((g, i) => <li key={i}>{g.message}</li>)}
      </ul>
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>Your acknowledgement is written to the audit log. Nerva asks again the next time you choose.</div>
      <div style={{ display: 'flex', gap: 6 }}>
        <button className="tool-btn" onClick={() => onConfirm(guardFlags(refusal))}>I understand, use it</button>
        <button className="tool-btn" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

export function IntegrationDetail({ item, route, wanted, onChanged }: { item: Integration; route?: RouteInUse; wanted?: string; onChanged: () => void }) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [testMsg, setTestMsg] = useState<string | null>(item.last_test ? item.last_test.message : null);
  const [model, setModel] = useState(wanted || item.chosen_model || (item.default_model ?? item.models[0]) || '');
  const [consent, setConsent] = useState<{ refusal: GuardRefusal; forKey: boolean } | null>(null);
  const [shared, setShared] = useState<string | null>(null);
  // The key waiting for the owner's answer (same key for the siblings? the consent card),
  // never rendered and dropped on cancel or once sent.
  const pending = useRef('');
  const inputId = `key-${item.id}`;
  const modelId = `model-${item.id}`;
  const f = item.facts;

  const run = (p: Promise<unknown>, done: string) => {
    setBusy(true); setMsg(null);
    return p.then(() => { setMsg(done); onChanged(); })
      .catch((err: any) => setMsg(`not done · ${refusalReason(err, String(err?.status || 'error'))}`))
      .finally(() => setBusy(false));
  };
  const drop = () => { pending.current = ''; setShared(null); setConsent(null); };
  const saveKey = (extra: { same_key?: true; acknowledge_training?: true } = {}) => {
    const v = value.trim() || pending.current;
    if (!v) return;
    pending.current = v;
    setValue('');   // the typed key leaves the input at once
    setBusy(true); setMsg(null); setShared(null); setConsent(null);
    apiPut(`/api/admin/integrations/${item.id}/key`, { value: v, ...extra }, { admin: true })
      .then((r: any) => {
        pending.current = '';
        setMsg(r?.pool ? `key saved · chats go on with the keys in ${r.pool.name}, not with this one`
          : r?.applied === 'now' ? 'key saved · in effect now' : 'key saved');
        onChanged();
      })
      .catch((err: any) => {
        const refusal = guardRefusal(err);
        if (refusal) { setConsent({ refusal, forKey: true }); return; }
        if (err?.status === 409 && err?.body?.error === 'shared_key') { setShared(String(err.body.detail || '')); return; }
        pending.current = '';
        // The hub says why a value cannot be a key; its code alone would not.
        const why = err?.body?.error === 'invalid_key' && typeof err.body.detail === 'string' ? err.body.detail : '';
        setMsg(`not saved · ${why || refusalReason(err, String(err?.status || 'error'))}`);
      })
      .finally(() => setBusy(false));
  };
  const sameKeyFlags = useRef<{ same_key?: true }>({});
  const removeKey = () => run(apiDelete(`/api/admin/integrations/${item.id}/key`, { admin: true }), 'key removed');
  // With a model: also whether the provider's own list has it (H377). Nothing is generated.
  const test = (chosen = '') => {
    setBusy(true); setTestMsg('testing…');
    return apiPost(`/api/admin/integrations/${item.id}/test`, chosen ? { model: chosen } : {}, { admin: true })
      .then((r: any) => { setTestMsg(String(r?.test?.message || 'no answer')); onChanged(); })
      .catch((err: any) => setTestMsg(`the test could not run · ${refusalReason(err, String(err?.status || 'error'))}`))
      .finally(() => setBusy(false));
  };
  const use = (flags: GuardFlags = {}) => {
    setBusy(true); setMsg(null); setConsent(null);
    const body: any = { ...flags };
    if (item.kind === 'model') body.model = model;
    // The hub's "this needs your say-so" (409 selection_guard) is the expected first answer,
    // not a failed action: it opens the consent card instead of the failure banner.
    // So is "that is a name, not a model" (H359): nothing is chosen until the exact one is agreed on.
    const asksConsent = (status: number, b: any) => status === 409 && !!b && ['selection_guard', 'model_alias', 'model_ambiguous'].includes(b.error);
    apiPost(`/api/admin/integrations/${item.id}/use`, body, { admin: true, accept: asksConsent })
      .then((r: any) => {
        const refusal = guardRefusal({ status: r?.error === 'selection_guard' ? 409 : 200, body: r });
        if (refusal) { setConsent({ refusal, forKey: false }); return; }
        if (r?.error === 'model_alias') { setModel(r.model); setMsg(`not chosen yet · ${model.trim()} means ${r.model} here. Press the button again to choose it.`); return; }
        if (r?.error === 'model_ambiguous') { setMsg(`not chosen · ${r.detail}`); return; }
        setMsg(item.kind === 'search' ? 'searches use it now' : item.kind === 'video'
          ? 'videos use it now · each video still asks your approval with its cost'
          : item.selectable ? `in use now · ${r?.model || model}` : `saved · ${item.display_name} uses ${r?.model || model} from now on`);
        onChanged();
        return item.kind === 'model' ? test(r?.model || model.trim()) : undefined;
      })
      .catch((err: any) => setMsg(`not chosen · ${refusalReason(err, String(err?.status || 'error'))}`))
      .finally(() => setBusy(false));
  };

  return (
    <div style={{ padding: '6px 0 8px 10px', borderLeft: '2px solid var(--panel-line)', marginBottom: 6 }}>
      <dl style={{ margin: '0 0 6px', fontSize: 'var(--n-fs-meta)', display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '2px 8px' }}>
        <dt>Receives</dt><dd style={{ margin: 0 }}>{f.receives}</dd>
        {/* A host is an address (mono); "not recorded" is words. */}
        <dt>Host</dt><dd style={{ margin: 0, ...(f.host ? mono : note) }}>{f.host || 'not recorded'}</dd>
        <dt>Host country</dt><dd style={{ margin: 0 }}>{f.host_country || 'not recorded'}</dd>
        <dt>Data policy</dt><dd style={{ margin: 0 }}>{policyText(f)}{f.data_policy_note ? ` · ${f.data_policy_note}` : ''}</dd>
        <dt>Price</dt><dd style={{ margin: 0 }}>{priceText(f)} · {f.price_note}</dd>
      </dl>

      <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>
        {item.key.set && !item.key.own
          ? <>Key <b>shared</b>: <span style={mono}>{item.key.name}</span> was set for {item.key.shared_with.join(', ') || 'another use'}, not for {item.display_name}.
              It is not tested here, and using {item.display_name} asks for its own consent.</>
          : item.key.set
            ? <>Key <b>set</b>{item.key.hint ? <span style={mono}> ({item.key.hint})</span> : null}
                {item.key.source === 'managed'
                  ? <span data-testid="key-managed"> · 🔒 managed by your administrator ({item.key.name})</span>
                  : item.key.source === 'env' ? <> · in <span style={mono}>.env</span>, edit it there ({item.key.name})</>
                    : item.key.source === 'external' ? <> · from your external secret source ({item.key.name}), change it there</> : ' · stored encrypted by Nerva'}</>
            : item.key.source === 'external'
              ? <span data-testid="key-external">Key <b>refused</b> by your external secret source ({item.key.name}). No other copy is used.</span>
            : <>No key yet{item.key.names.length ? <> · <span style={mono}>{item.key.names.join(' / ')}</span></> : null}</>}
      </div>
      {item.pool && <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>
        Chats use the {item.pool.count === 1 ? 'key' : `${item.pool.count} keys`} in <span style={mono}>{item.pool.name}</span> (the hub's environment), not a key saved here. To change that, edit it there and restart the hub.
      </div>}
      {item.problem && <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 4, color: 'var(--amber)' }}>It cannot be used now: {item.problem}</div>}
      {item.key.stored_copy && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>
          Nerva still holds an older copy of this key from this panel; {item.key.source === 'external' ? 'your external secret source' : 'the .env key'} is the one in use.
          <button className="tool-btn" style={{ marginLeft: 6 }} disabled={busy} onClick={() => void removeKey()}>remove the stored copy</button>
        </div>
      )}
      {item.key.editable && (
        <form onSubmit={(ev) => { ev.preventDefault(); saveKey(sameKeyFlags.current); }} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <label htmlFor={inputId} style={{ fontSize: 'var(--n-fs-meta)' }}>{item.key.set && item.key.own ? 'Replace the key' : item.key_label || 'API key'} for {item.display_name}</label>
          <input id={inputId} type="password" autoComplete="off" spellCheck={false} value={value}
            onChange={(ev) => setValue(ev.target.value)} style={{ ...inpS, minWidth: 180 }} />
          <button className="tool-btn" type="submit" disabled={busy || !value.trim()}>save key</button>
          {item.key.set && item.key.own && item.key.source === 'hub' && (
            <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="remove key" armedLabel="yes, remove the key" busy={busy}
              onConfirm={removeKey} prompt={item.pool ? `Nerva forgets this key. Chats go on with the keys in ${item.pool.name}. The key itself stays valid at the provider.`
                : `${item.display_name} stops working at once${route || item.selected ? ', and chats that use it with it' : ''}. The key itself stays valid at the provider.`} />
          )}
        </form>
      )}
      {item.kind === 'model' && item.key.source !== 'managed' && (
        <div data-testid="what-a-key-sends" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{whatAKeySends(item)}</div>
      )}
      {item.key_page && item.key.source !== 'managed' && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
          <a href={item.key_page} target="_blank" rel="noopener noreferrer">get or end a key at {item.display_name}</a>
        </div>
      )}
      {shared && (
        <div role="alertdialog" aria-label="the same key for other providers" style={{ marginTop: 6, padding: 6, border: '1px solid var(--amber)', borderRadius: 4, fontSize: 'var(--n-fs-meta)' }}>
          <div>{shared}</div>
          <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
            <button className="tool-btn" onClick={() => { sameKeyFlags.current = { same_key: true }; saveKey({ same_key: true }); }}>yes, it is the same key</button>
            <button className="tool-btn" onClick={drop}>Cancel</button>
          </div>
        </div>
      )}

      <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 6, flexWrap: 'wrap' }}>
        <button className="tool-btn" disabled={busy || !item.key.set} onClick={() => void test()} aria-label={`test ${item.display_name}`}>test</button>
        {item.kind === 'model' && (item.selectable || !!item.model_facts) && (
          <>
            <label htmlFor={modelId} style={{ fontSize: 'var(--n-fs-meta)' }}>Model</label>
            <input id={modelId} list={`${modelId}-list`} value={model} onChange={(ev) => setModel(ev.target.value)} style={{ ...inpS, minWidth: 160 }} />
            <datalist id={`${modelId}-list`}>{item.models.map((m) => <option key={m} value={m} />)}</datalist>
          </>
        )}
        {(item.selectable || item.kind === 'search' || !!item.model_facts) && (
          <button className="tool-btn" disabled={busy || !item.key.set || ((item.kind === 'search' || item.kind === 'video') && !item.choice_editable)
            || (item.kind === 'model' && !model.trim())} onClick={() => use()}>
            {item.kind === 'search' ? 'use for searches' : item.kind === 'video' ? 'use for videos'
              : item.selectable ? 'use this provider' : 'use this model'}
          </button>
        )}
        {!item.selectable && item.kind === 'model' && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>used as soon as its key is set</span>}
        {!item.selectable && !item.model_facts && wanted && <span style={{ fontSize: 'var(--n-fs-meta)' }}>To use {wanted}, set it as this provider's model in the Admin settings, or run nerva model --pick.</span>}
        {item.kind === 'search' && !item.choice_editable && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>the search choice is set in .env (JARVIS_WEB_BACKEND)</span>}
        {item.kind === 'video' && !item.choice_editable && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>the video choice is set in .env (JARVIS_VIDEO_PROVIDER)</span>}
      </div>
      {item.kind === 'model' && item.model_facts && <ProviderModels id={item.id} name={item.display_name} rows={item.model_facts}
        chosen={item.selected ? item.chosen_model || '' : ''} value={model} readable={item.key.set || item.name === 'openrouter'}
        anyModel={item.any_model !== false} onPick={setModel} />}
      {item.kind === 'model' && item.selectable && !item.selected && <TryChoice item={item} model={model} />}
      {item.used && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{item.used}</div>}
      {route && <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
        In the running hub now, model <span style={mono}>{route.model}</span>. {route.when} {route.behind}
        <ProveRoute route={route} onDone={onChanged} />
      </div>}
      {testMsg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>{testMsg}</div>}
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4, color: opensWith(msg, 'not ') ? 'var(--amber)' : 'var(--ink-2)' }}>{msg}</div>}
      {consent && <ConsentCard item={item} refusal={consent.refusal} onCancel={drop}
        onConfirm={(flags) => (consent.forKey
          ? saveKey({ ...sameKeyFlags.current, ...(flags.acknowledge_training ? { acknowledge_training: true as const } : {}) })
          : use(flags))} />}
    </div>
  );
}

type Trial = { name: string; model: string; host: string; when: string; key: { name: string; hint: string | null };
  data_policy: string; about?: ModelAbout | null; guards: { message: string }[]; now: { name: string; model: string } | null; proof: Proof | null };

/** H360: what choosing this provider and model would do, before it is chosen (`POST …/{id}/try`).
    Looking sends nothing; the test message is one real call. Neither changes the choice. */
function TryChoice({ item, model }: { item: Integration; model: string }) {
  const [seen, setSeen] = useState<{ model: string; trial: Trial } | null>(null);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState('');
  const wanted = model.trim();
  const ask = (send: boolean) => {
    setBusy(true); setRefused('');
    apiPost(`/api/admin/integrations/${item.id}/try`, { model: wanted, send }, { admin: true })
      .then((r: any) => setSeen({ model: wanted, trial: r.trial }))
      .catch((err: any) => { if (!send) setSeen(null); setRefused(`nothing was sent · ${sentence(err)}`); })
      .finally(() => setBusy(false));
  };
  const trial = seen && seen.model === wanted ? seen.trial : null;   // it says nothing about another model
  const small = { fontSize: 'var(--n-fs-meta)', marginTop: 4 } as const;
  return (
    <div style={{ marginTop: 6 }}>
      <button className="tool-btn" disabled={busy || !item.key.set || !wanted} onClick={() => ask(false)}
        aria-label={`see what choosing ${item.display_name} would do`}>try it without choosing it</button>
      {trial && <div role="group" aria-label={`${item.display_name}, if you choose it`} style={small}>
        <b>If you choose it:</b> model <span style={mono}>{trial.model}</span> at <span style={mono}>{trial.host}</span> with{' '}
        <span style={mono}>{trial.key.name}{trial.key.hint ? ` (${trial.key.hint})` : ''}</span>. {trial.when}
        {trial.about && <> {modelFacts(trial.about)}.</>}
        {trial.now && <> Now {trial.now.name} (<span style={mono}>{trial.now.model}</span>) answers there.</>}
        {trial.guards.map((g) => <div key={g.message} style={{ color: 'var(--amber)' }}>Choosing it asks you first: {g.message}</div>)}
        <div>
          <button className="tool-btn" disabled={busy} onClick={() => ask(true)}
            aria-label={`send one test message to ${item.display_name}`}>{busy ? 'waiting for the answer…' : 'send one test message'}</button>{' '}
          It is one short fixed sentence and is billed like any other message. Your choice stays as it is.
        </div>
        {!busy && trial.proof && <ProofResult proof={trial.proof} />}
      </div>}
      {refused && <div role="status" style={{ ...small, color: 'var(--amber)' }}>{refused}</div>}
    </div>
  );
}

const KINDS = [['all', 'all'], ['account', 'accounts'], ['model', 'models'], ['search', 'search'], ['image', 'images'],
  ['video', 'video'], ['voice', 'voice']] as const;
type Kind = typeof KINDS[number][0];
/** What saving a key does by itself, as shipped (`hybrid_router._select_backend_inner`): for a provider that no
    one has to choose, the key alone is enough for a message to leave this computer. */
function whatAKeySends(item: Pick<Integration, 'name' | 'selectable'>): string {
  if (item.name === 'anthropic') {
    return 'A key here is enough for messages to leave this computer: the agents made for Claude, as shipped Vision and Steve, ask it first.';
  }
  if (!item.selectable) {
    return 'A key here is enough for messages to leave this computer: Athena, and Vision and Steve when they have no Claude, ask this provider at once, and most other agents do when no local model runs or a message is too long for it. Cloud LLM fallback set to never, in Settings, stops all of them but Athena.';
  }
  return 'A key alone sends no message there. Once you press "use this provider", Athena, and Vision and Steve when they have no Claude, ask it at once, and most other agents do when no local model runs or a message is too long for it. Cloud LLM fallback set to never, in Settings, stops all of them but Athena.';
}

/** The heading of each group of keys; the hub sends the rows group by group. */
const GROUPS: Record<Integration['kind'], string> = {
  search: 'Web search', model: 'Model providers', video: 'Video services', image: 'Image services', voice: 'Voice services' };
const SECTIONS = [['in-use', 'In use now'], ['keys', 'Accounts and keys'], ['states', 'State of your keys'], ['endpoints', 'Local and your own endpoints'], ['advanced', 'Advanced']] as const;
const ADVANCED = [
  ['provider-check', 'Provider check', 'asks every provider whether its key works'],
  ['auth-profiles', 'Several keys per provider', 'shows the pools of GEMINI_API_KEYS and ANTHROPIC_API_KEYS'],
  ['llm-routing', 'Routing', 'when a chat goes to the cloud'],
  ['provider-packages', 'Provider packages', 'providers installed as signed packages'],
  ['model-setup', 'Model setup', 'chooses a model for each role'],
] as const;

function Heading({ children }: { children: React.ReactNode }) {
  return <li><h3 style={{ margin: '10px 0 2px', fontSize: 'var(--n-fs-label)' }}>{children}</h3></li>;
}

export function IntegrationsPanel() {
  const { d, e, reload } = useApi(INTEGRATIONS_PATH, true, true);
  const [kind, setKind] = useState<Kind>('all');
  const [q, setQ] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [wanted, setWanted] = useState<{ id: string; model: string } | null>(null);
  const pick = (provider: string, model: string) => {
    const id = `model.${provider}`;
    setWanted({ id, model }); setKind('all'); setQ(''); setOpen(id);
    window.setTimeout(() => document.getElementById(`integration-${id}`)?.scrollIntoView({ block: 'start' }), 0);
  };
  const [note, setNote] = useState<string | null>(null);
  const rows: Integration[] = Array.isArray((d as any)?.integrations) ? (d as any).integrations : [];
  const skills = (d as any)?.skills;
  const search = (d as any)?.search;
  const video = (d as any)?.video;
  const shown = useMemo(() => rows.filter((r) => (kind === 'all' || r.kind === kind)
    && (!q.trim() || `${r.display_name} ${r.name} ${r.facts.host}`.toLowerCase().includes(q.trim().toLowerCase()))), [rows, kind, q]);
  const demo = readDemoMode(window.location.search);
  const routes: RouteInUse[] = Array.isArray((d as any)?.in_use) ? (d as any).in_use : [];
  const servers: LocalServer[] = Array.isArray((d as any)?.local) ? (d as any).local : [];
  const showAccounts = !demo && (kind === 'all' || kind === 'account') && accountsMatch(q);
  const showChatGptPlan = !demo && (kind === 'all' || kind === 'model' || kind === 'account')
    && (!q.trim() || 'chatgpt plan account connection model cont conectare'.includes(q.trim().toLowerCase()));
  const showClaudePlan = !demo && (kind === 'all' || kind === 'model' || kind === 'account')
    && (!q.trim() || 'claude plan pro max anthropic account sign-in cont conectare'.includes(q.trim().toLowerCase()));
  const showPortal = !demo && (kind === 'all' || kind === 'model' || kind === 'account')
    && (!q.trim() || PORTAL_WORDS.includes(q.trim().toLowerCase()));
  const counts = rows.reduce((acc: Record<string, number>, r) => { acc[r.status] = (acc[r.status] || 0) + 1; return acc; }, {});
  const auto = () => apiDelete('/api/admin/integrations/search-choice', { admin: true })
    .then(() => { setNote('searches choose automatically again'); reload(); })
    .catch((err: any) => setNote(`not changed · ${refusalReason(err, String(err?.status || 'error'))}`));
  const videoOff = () => apiDelete('/api/admin/integrations/video-choice', { admin: true })
    .then(() => { setNote('video generation is off'); reload(); })
    .catch((err: any) => setNote(`not changed · ${refusalReason(err, String(err?.status || 'error'))}`));

  return (<>
    <nav aria-label="sections of this page" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
      {SECTIONS.map(([id, label]) => (
        <button key={id} className="tool-btn" onClick={() => document.getElementById(`integrations-${id}`)?.scrollIntoView({ block: 'start' })}>{label}</button>
      ))}
    </nav>
    <section id="integrations-in-use" aria-label="In use now">
      {routes.length > 0 && <ModelInUse routes={routes} fallbacks={Array.isArray((d as any)?.fallbacks) ? (d as any).fallbacks : []} onChanged={reload} />}
    </section>
    <section id="integrations-keys" aria-label="Accounts and keys">
    <Card title="INTEGRATIONS" live={d ? 'live' : undefined} onReload={reload}
      sub={d ? `${counts.active || 0} active · ${counts.key_set || 0} key set · ${counts.error || 0} error` : null}>
      {e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>not loaded · {String(e)}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
        Keys are stored encrypted by Nerva and take effect without a restart. A key in <span style={mono}>.env</span> wins over one typed here; a key bound to an external secret source comes only from there. Keys are never shown again.
      </div>
      {search && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
          Searches use <b>{search.answers || 'nothing configured'}</b> · choice <span style={mono}>{search.backend}</span>
          {search.choice_source === 'env' ? ' (set in .env)' : search.choice_source === 'managed' ? ' (🔒 managed by your administrator)' : null}
          {search.choice_source === 'hub' && <button className="tool-btn" style={{ marginLeft: 6 }} onClick={() => void auto()}>choose automatically</button>}
          {note && <span role="status" style={{ marginLeft: 6, color: 'var(--ink-2)' }}>{note}</span>}
        </div>
      )}
      {video && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
          Videos use <b>{video.provider || 'nothing (off)'}</b>
          {video.choice_source === 'env' ? ' (set in .env)' : null}
          {video.choice_source === 'hub' && <button className="tool-btn" style={{ marginLeft: 6 }} onClick={() => void videoOff()}>turn video off</button>}
        </div>
      )}
      {skills && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '5px 0', borderBottom: '1px solid var(--panel-line)', fontSize: 'var(--n-fs-meta)' }}>
          <span>{skills.display_name}</span><Tag>skills</Tag><Tag>from Hermes</Tag>
          {skills.available
            ? <span style={{ color: 'var(--ink-2)' }}>{skills.installable} installable{skills.commit ? ` · @${skills.commit}` : ''} · no key needed</span>
            : <Tag c="var(--red)">unavailable</Tag>}
          <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => navigateHud('/v2/console/skills-import')}>open the catalog</button>
        </div>
      )}
      <div role="group" aria-label="filter integrations" style={{ display: 'flex', gap: 6, alignItems: 'center', margin: '6px 0' }}>
        {KINDS.map(([k, label]) => (
          <button key={k} className="tool-btn" aria-pressed={kind === k} onClick={() => setKind(k as any)}>{say(label)}</button>
        ))}
        <label htmlFor="integrations-filter" style={{ fontSize: 'var(--n-fs-meta)', marginLeft: 6 }}>Find</label>
        <input id="integrations-filter" value={q} onChange={(ev) => setQ(ev.target.value)} style={{ ...inpS, minWidth: 120 }} />
      </div>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="integrations">
        {(showChatGptPlan || showClaudePlan || showPortal || showAccounts) && <Heading>Accounts you sign in to</Heading>}
        {showChatGptPlan && <ChatGptPlan onChanged={reload} />}
        {showClaudePlan && <ClaudePlanNote />}
        {showPortal && <NousPortal onChanged={reload} />}
        {showAccounts && <AccountRows q={q} apps={((d as any)?.apps || {}) as AccountApps} onChanged={reload} />}
        {shown.map((r, i) => {
          const [label, color] = STATUS[r.status] || [r.status, 'var(--ink-2)'];
          const expanded = open === r.id;
          return (
            <React.Fragment key={r.id}>
            {(i === 0 || shown[i - 1].kind !== r.kind) && <Heading>{GROUPS[r.kind] || r.kind}</Heading>}
            {r.kind === 'model' && (i === 0 || shown[i - 1].kind !== 'model') && <li style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', padding: '2px 0 4px' }}>
              A model on this computer has no price per message.{' '}
              <button className="tool-btn" onClick={() => navigateHud('/v2/console/lm-studio')}>choose a local model</button>
            </li>}
            <li id={`integration-${r.id}`} style={{ borderBottom: '1px solid var(--panel-line)' }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '5px 0', flexWrap: 'wrap' }}>
                <span style={{ fontSize: 'var(--n-fs-meta)' }}>{r.display_name}</span>
                <Tag>{r.kind}</Tag>
                <Tag>{r.origin === 'hermes' ? 'from Hermes' : 'native'}</Tag>
                <Tag c={color}>{label}</Tag>
                {r.selected && r.status !== 'not_set_up' && <Tag c="var(--green)">in use</Tag>}
                <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{r.facts.host}{r.facts.host_country ? ` · ${r.facts.host_country}` : ''}</span>
                <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>data {policyText(r.facts)} · price {priceText(r.facts)}</span>
                <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={expanded}
                  aria-label={`${expanded ? 'close' : r.status === 'not_set_up' ? 'set up' : 'manage'} ${r.display_name}`}
                  onClick={() => setOpen(expanded ? null : r.id)}>{expanded ? 'close' : r.status === 'not_set_up' ? 'set up' : 'manage'}</button>
              </div>
              {expanded && <IntegrationDetail key={wanted?.id === r.id ? wanted.model : ''} item={r} onChanged={reload}
                wanted={wanted?.id === r.id ? wanted.model : undefined}
                route={r.kind === 'model' ? routes.find((used) => used.provider === r.name && used.ready) : undefined} />}
            </li>
            </React.Fragment>
          );
        })}
      </ul>
      {d && !shown.length && !showChatGptPlan && !showClaudePlan && !showPortal && !showAccounts && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>nothing matches</div>}
      {d && <StoredSecrets onChanged={reload} />}
      {d && <SecretSources onChanged={reload} />}
    </Card>
    {!demo && <ModelFinder onPick={pick} />}
    </section>
    <section id="integrations-states" aria-label="State of your keys">
      <ToolCredentials fresh={d} />
    </section>
    <section id="integrations-endpoints" aria-label="Local and your own endpoints">
      {servers.length > 0 && <LocalEndpoints servers={servers} onChanged={reload} />}
      {d && !demo && <OwnBackends onChanged={reload} />}
      {d && !demo && <ProviderFamilies />}
    </section>
    <section id="integrations-advanced" aria-label="Advanced">
      <details>
        <summary style={{ fontSize: 'var(--n-fs-label)' }}>Advanced</summary>
        <ul style={{ margin: '6px 0 0', padding: 0, listStyle: 'none', fontSize: 'var(--n-fs-meta)' }}>
          {ADVANCED.map(([id, label, says]) => (
            <li key={id} style={{ padding: '3px 0' }}>
              <button className="tool-btn" onClick={() => navigateHud(`/v2/console/${id}`)}>{label}</button> {says}
            </li>
          ))}
        </ul>
      </details>
    </section>
  </>);
}
