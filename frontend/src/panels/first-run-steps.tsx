/* H630 — the steps of the first run that are done inside the first-run card (gap.tsx CommandCenterPanel):
   choose one of the models on this computer, let it do a first task, choose how much of Nerva is on,
   and see every optional integration with the state it is in.
   What is shown comes from GET /api/onboarding/command-center; the models from GET /api/models/local
   (the owner's). The hub decides whether the task is done: it answers 409 until a reply that a model
   wrote is in the conversation the task ran in. */
import React, { useRef, useState } from 'react';
import { apiPost } from '../api/client';
import { navigatePage, pageHref } from '../hud-routing';
import { arr, inpS, note, notDone, SaidLine, Tag, useApi, type Said } from '../panel-kit';
import { IDENT } from '../theme/type';

export type TaskAction = { key: 'first_task'; title: string; ready: boolean; reason: string | null; ask: string; note: string };
export type Integration = { id: string; name: string; state: 'connected' | 'set_up' | 'disconnected'; reason: string | null; page: string };
type LocalModel = { id: string; provider: string; available: boolean | null; active: boolean; resident: boolean | null; cloud?: boolean; embedding?: boolean };
type Changed = { name: string; before: unknown; after: unknown; changed: boolean; source: string };

const FUNNEL = '/api/onboarding/funnel';
const AT_END: React.CSSProperties = { marginLeft: 'auto', flexShrink: 0, whiteSpace: 'nowrap' };
const box: React.CSSProperties = { ...note, border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, margin: '8px 0', overflowWrap: 'anywhere' };

function PageLink({ page, name, onLeave, children }: { page: string; name: string; onLeave?: () => void; children: React.ReactNode }) {
  return <a className="console-link" href={pageHref(page)} aria-label={name} onClick={(ev) => {
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;   // a new tab: the browser opens it
    ev.preventDefault();
    navigatePage(page);
    if (onLeave) onLeave();
  }}>{children}</a>;
}

/** The models on this computer that can answer a message; the one that is chosen is pressed. */
export function ModelChoice({ done, onChosen, onLeave }: { done: boolean; onChosen: () => void; onLeave?: () => void }) {
  const { d, e, status, loading, reload } = useApi('/api/models/local', true, true);
  const models = (arr(d, 'models') as LocalModel[]).filter((m) => m.available === true && !m.cloud && !m.embedding);
  const [busy, setBusy] = useState('');
  const [said, setSaid] = useState<Said>(null);
  const choose = async (m: LocalModel) => {
    setBusy(m.id);
    setSaid(null);
    try {
      await apiPost('/api/models/local/switch', { model: m.id, provider: m.provider }, { admin: true });
      setSaid({ text: `${m.id} answers from now on.` });
      await apiPost(FUNNEL, { step: 'model', event: 'complete' }).catch(() => {});
    } catch (err) {
      setSaid({ bad: true, text: notDone(`${m.id} was not chosen`, err) });
    } finally {
      setBusy('');
      reload();
      onChosen();
    }
  };
  return <section role="region" aria-label="Choose a model" style={box}>
    <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
      <strong>1. Choose a model on this computer</strong>
      <button type="button" className="tool-btn" style={AT_END} disabled={loading} onClick={reload}>look again</button>
    </div>
    {!d && (e ? <div>{status === 401 || status === 403 ? 'Only the owner can choose the model. Sign in as the owner first.'
      : 'The models could not be read. Look again in a moment.'}</div> : <div>…</div>)}
    {d && models.length === 0 && <div>No model was found. Start LM Studio or Ollama and get a model, then look again.{' '}
      <PageLink page="/v2/console/model-setup" name="open Model setup" onLeave={onLeave}>Which one fits this computer →</PageLink></div>}
    {models.map((m) => {
      const chosen = m.active && done;      // the hub may have taken one by itself: that is no choice yet
      return <div key={`${m.provider}:${m.id}`} style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 4 }}>
        <span style={IDENT}>{m.id}</span><span>{m.provider}</span>
        <button type="button" className="tool-btn" style={AT_END} aria-pressed={m.active} aria-label={chosen ? `${m.id} is chosen` : `use ${m.id}`}
          disabled={!!busy || chosen} onClick={() => void choose(m)}>{chosen ? 'chosen' : busy === m.id ? '…' : m.active ? 'keep' : 'use'}</button>
      </div>;
    })}
    <SaidLine said={said} />
  </section>;
}

/** One real task on a note the person can change. Done means that the hub kept a model's reply. */
export function FirstTask({ action, done, onDone }: { action: TaskAction; done: boolean; onDone: () => void }) {
  const [text, setText] = useState(action.note);
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<{ text: string; by: string } | null>(null);
  const [said, setSaid] = useState<Said>(null);
  const sending = useRef(false);
  const run = async () => {
    if (sending.current || !text.trim()) return;
    sending.current = true;
    setBusy(true);
    setReply(null);
    setSaid(null);
    let answered = false;
    try {
      await apiPost(FUNNEL, { step: 'test_chat', event: 'start' }).catch(() => {});
      const r: any = await apiPost('/chat', { message: `${action.ask}\n\n${text.trim()}` });
      answered = true;
      const call = arr(r?.model_calls)[0];
      setReply({ text: String(r?.reply ?? ''), by: call ? `${call.model} (${call.provider})` : '' });
      await apiPost(FUNNEL, { step: 'test_chat', event: 'complete', session_id: r?.session_id });
      setSaid({ text: 'Done. The answer is kept in your conversation.' });
      onDone();
    } catch (err) {
      setSaid({ bad: true, text: notDone(answered ? 'The task does not count as done' : 'The task was not run', err) });
    } finally {
      sending.current = false;
      setBusy(false);
    }
  };
  return <section role="region" aria-label="Your first task" style={box}>
    <strong>2. Your first task</strong>
    {done && !reply && <div role="status">✓ A model has done it.</div>}
    {(!done || reply) && <>
      <div>{action.ask}</div>
      <textarea aria-label="The note" value={text} rows={4} maxLength={3000} onChange={(ev) => setText(ev.target.value)}
        style={{ ...inpS, width: '100%', boxSizing: 'border-box', margin: '6px 0', resize: 'vertical' }} />
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <button type="button" className="tool-btn" disabled={busy || !action.ready || !text.trim()} onClick={() => void run()}>{busy ? 'working…' : 'do it'}</button>
        {!action.ready && <span>Not yet: {action.reason || 'no model can answer'}.</span>}
      </div>
    </>}
    {reply && <>
      <pre aria-label="Answer" style={{ ...note, fontFamily: 'inherit', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '6px 0',
        borderLeft: '2px solid var(--panel-line)', paddingLeft: 8 }}>{reply.text}</pre>
      {reply.by && <div>Written by <span style={IDENT}>{reply.by}</span></div>}
    </>}
    <SaidLine said={said} />
  </section>;
}

const POSTURES = [
  { id: 'off', name: 'The cautious one', what: 'What Nerva starts with. It switches no extra memory or learning on.' },
  { id: 'companion_wave1', name: 'Companion', what: 'It remembers across conversations, learns from them and keeps a personality.' },
  { id: 'design_partner', name: 'Design partner', what: 'The same as Companion, for the people who test Nerva with us.' },
] as const;

/** How much of Nerva is on, with the receipt of every setting the choice can change. */
export function PostureChoice({ onChosen }: { onChosen: () => void }) {
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState<{ posture: string; saved: string; settings: Changed[]; audited: boolean } | null>(null);
  const [said, setSaid] = useState<Said>(null);
  const choose = async (posture: string) => {
    setBusy(true);
    setSaid(null);
    setReceipt(null);
    try {
      setReceipt(await apiPost('/api/onboarding/posture', { posture }, { admin: true }));
      await apiPost(FUNNEL, { step: 'product_posture', event: 'complete' }).catch(() => {});
      onChosen();
    } catch (err) {
      setSaid({ bad: true, text: notDone('Nothing was changed', err) });
    } finally {
      setBusy(false);
    }
  };
  const moved = receipt ? receipt.settings.filter((row) => row.changed) : [];
  return <section role="region" aria-label="How much is on" style={box}>
    <strong>3. How much of Nerva is on</strong>
    {POSTURES.map((p) => <div key={p.id} style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 4 }}>
      <span><strong>{p.name}.</strong> {p.what}</span>
      <button type="button" className="tool-btn" style={AT_END} disabled={busy} aria-pressed={receipt?.posture === p.id}
        aria-label={`choose ${p.name}`} onClick={() => void choose(p.id)}>{receipt?.posture === p.id ? 'chosen' : 'choose'}</button>
    </div>)}
    {receipt && <div role="status" style={{ marginTop: 6 }}>
      {receipt.posture !== receipt.saved && <div>Saved, and not in effect: safe mode keeps the cautious one until a normal start.</div>}
      {moved.length === 0 ? 'Saved. No setting changed.' : receipt.audited ? 'Saved. These settings changed, and the audit log has the list:'
        : 'Saved. These settings changed. The audit log could not take the list:'}
      {moved.map((row) => <div key={row.name}><span style={IDENT}>{row.name}</span> {String(row.before ?? 'not set')} → {String(row.after)}</div>)}
      {receipt.settings.filter((row) => row.source === 'managed').map((row) => <div key={`m-${row.name}`}>
        <span style={IDENT}>{row.name}</span> is set by your administrator and stays as it is.</div>)}
    </div>}
    <SaidLine said={said} />
  </section>;
}

const STATES = {
  connected: { word: 'CONNECTED', c: 'var(--green)' },
  set_up: { word: 'SET UP', c: 'var(--green)' },
  disconnected: { word: 'NOT CONNECTED', c: undefined },
};
const SHOWN = 5;

export function OptionalIntegrations({ rows, onLeave }: { rows: Integration[]; onLeave?: () => void }) {
  if (!rows.length) return null;
  const line = (row: Integration) => {
    const state = STATES[row.state] || STATES.disconnected;
    return <li key={row.id} style={{ marginTop: 4 }}>
      <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <span>{row.name}</span><Tag c={state.c}>{state.word}</Tag>
        <span style={{ marginLeft: 'auto' }}><PageLink page={row.page} name={`set up ${row.name}`} onLeave={onLeave}>{row.state === 'disconnected' ? 'set up' : 'open'} →</PageLink></span>
      </span>
      {row.reason && <span>{row.reason}</span>}
    </li>;
  };
  const list: React.CSSProperties = { listStyle: 'none', margin: 0, padding: 0 };
  const on = rows.filter((row) => row.state !== 'disconnected').length;
  return <section role="region" aria-label="Optional integrations" style={box}>
    <strong>Optional integrations</strong>
    <div>{on === 0 ? 'None is connected, and Nerva works without them.' : `${on} of ${rows.length} are set up. Nerva works without the others.`}</div>
    <ul style={list}>{rows.slice(0, SHOWN).map(line)}</ul>
    {rows.length > SHOWN && <details style={{ marginTop: 6 }}>
      <summary>{`${rows.length - SHOWN} more`}</summary>
      <ul style={list}>{rows.slice(SHOWN).map(line)}</ul>
    </details>}
  </section>;
}
