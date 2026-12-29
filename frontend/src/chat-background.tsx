import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetchOnce, apiGet, getAdminToken, getToken } from './api/client';
import { csrfToken, isNetworkedOrigin, loadOwnerSession, onOwnerSession, ownerSession } from './api/owner-session';
import { selectableChatAgents, type ChatAgent } from './chat-routing-policy';
import { popOutChat, popoutProblem } from './chat-popout';
import { defineStrings, pick } from './frame/strings';
import { SessionPrograms } from './session-programs';

export type BackgroundItem = {
  session_id: string; session_instance: string; title: string | null;
  task: null | { revision: string; status: 'queued' | 'running' | 'done' | 'cancelled' | 'failed' | 'interrupted'; agent: string; updated_at: number; reason: string };
  notice: null | { revision: string; count: number; updated_at: number; kind: 'reply' | 'review' };
};
type BackgroundList = { items: BackgroundItem[]; more: boolean; current: BackgroundItem | null; scheduler_running: boolean };
type Action = 'start' | 'cancel' | 'dismiss';

const principal = () => JSON.stringify([getToken(), getAdminToken(), ownerSession()?.signed_in ? csrfToken() : '']);
const words = defineStrings({
  en: { title: 'Background work', close: 'Close', refresh: 'Refresh background work', empty: 'No background work or new replies.',
    newOne: 'new result', newMany: 'new results', activeOne: 'active task', activeMany: 'active tasks',
    extra: 'more elsewhere',
    unavailable: 'Background work is unavailable. Refresh to try again.', changed: 'This conversation changed elsewhere. Review the refreshed state before trying again.',
    uncertain: 'The result could not be confirmed. Refresh before another change.',
    prompt: 'Background instruction', agent: 'Agent', start: 'Start background task', cancel: 'Cancel background task', dismiss: 'Dismiss notice',
    open: 'Open conversation', saved: 'Refresh saved messages', waiting: 'Finish the active reply before refreshing saved messages.',
    needsSaved: 'Open a saved conversation to start background work.', scheduler: 'The background worker is unavailable.',
    disclosure: 'This starts one local model turn in this saved conversation. Its tools may use the network. Cancellation can take a moment and cannot undo effects already made.',
    invalid: 'Enter 1–2,000 characters, without a leading slash.', more: 'More conversations have background activity.',
    reply: 'New reply', review: 'New review', status: 'Status', reason: 'Reason',
  },
  ro: { title: 'Activitate în fundal', close: 'Închide', refresh: 'Actualizează activitatea în fundal', empty: 'Nu există activitate în fundal sau răspunsuri noi.',
    newOne: 'rezultat nou', newMany: 'rezultate noi', activeOne: 'sarcină activă', activeMany: 'sarcini active',
    extra: 'și altele',
    unavailable: 'Activitatea în fundal nu este disponibilă. Încearcă din nou după actualizare.', changed: 'Conversația s-a schimbat în altă parte. Verifică starea actualizată înainte de a încerca din nou.',
    uncertain: 'Rezultatul nu a putut fi confirmat. Actualizează înainte de altă modificare.',
    prompt: 'Instrucțiune în fundal', agent: 'Agent', start: 'Pornește sarcina în fundal', cancel: 'Anulează sarcina în fundal', dismiss: 'Respinge notificarea',
    open: 'Deschide conversația', saved: 'Actualizează mesajele salvate', waiting: 'Așteaptă încheierea răspunsului activ înainte de actualizare.',
    needsSaved: 'Deschide o conversație salvată pentru a porni o sarcină în fundal.', scheduler: 'Procesul de fundal nu este disponibil.',
    disclosure: 'Aceasta pornește o singură tură cu model local în conversația salvată. Instrumentele pot folosi rețeaua. Anularea poate dura și nu poate retrage efectele deja produse.',
    invalid: 'Introdu 1–2.000 de caractere, fără slash inițial.', more: 'Există activitate în mai multe conversații.',
    reply: 'Răspuns nou', review: 'De verificat', status: 'Stare', reason: 'Motiv',
  },
});

const STAGES = defineStrings({
  en: { queued: 'queued', running: 'running', done: 'done', cancelled: 'cancelled', failed: 'failed', interrupted: 'interrupted' },
  ro: { queued: 'în așteptare', running: 'în curs', done: 'finalizată', cancelled: 'anulată', failed: 'eșuată', interrupted: 'întreruptă' },
});

export function ChatBackground({ lang, sessionId, instance, agents, turnActive, refreshSaved }: {
  lang: string; sessionId: string; instance: string | null; agents: ChatAgent[]; turnActive: boolean; refreshSaved?: () => void;
}) {
  const k = lang === 'ro' ? words.ro : words.en;
  const [identity, setIdentity] = useState(0);
  const [view, setView] = useState<{ scope: string; data: BackgroundList } | null>(null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState({ scope: '', text: '', agent: 'jarvis' });
  const [busyScope, setBusyScope] = useState<string | null>(null);
  const [problem, setProblem] = useState<{ scope: string; text: string } | null>(null);
  const [blocked, setBlocked] = useState('');
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const serial = useRef(0);
  const pending = useRef<string | null>(null);
  const scope = JSON.stringify([sessionId, instance, principal(), identity]);
  const scopeNow = useRef(scope);
  scopeNow.current = scope;
  const selected = view?.scope === scope ? view.data : null;
  const choices = selectableChatAgents(agents, false).filter(choice => choice.id !== 'athena');
  const current = selected?.current;
  const prompt = draft.scope === scope ? draft.text : '';
  const agent = draft.scope === scope && choices.some(choice => choice.id === draft.agent) ? draft.agent : choices[0]?.id || 'jarvis';
  const busy = busyScope === scope;
  const live = (requested: string) => scopeNow.current === requested && principal() === JSON.parse(requested)[2];

  const load = useCallback(async (manual = false) => {
    if (pending.current === scope) return;
    const request = ++serial.current;
    const query = sessionId && instance ? `?session_id=${encodeURIComponent(sessionId)}&expected_session_instance=${encodeURIComponent(instance)}` : '';
    try {
      const data = await apiGet<BackgroundList>('/sessions/background' + query, { admin: true });
      if (!live(scope) || request !== serial.current) return;
      if (!data || !Array.isArray(data.items) || !('current' in data)) throw new Error('Invalid background work response');
      setView({ scope, data });
      if (manual) { setBlocked(''); setProblem(null); }
    } catch (error) {
      if (live(scope) && request === serial.current) {
        if ([401, 403].includes((error as { status?: number }).status ?? 0)) setView(null);
        setProblem({ scope, text: (error as { status?: number }).status === 409 ? k.changed : k.unavailable });
      }
    }
  }, [scope, sessionId, instance, k]);

  useEffect(() => {
    void load();
    const focus = () => { if (principal() !== JSON.parse(scope)[2]) setIdentity(value => value + 1); else void load(); };
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void load(); }, 15000);
    const unsubscribe = onOwnerSession(() => setIdentity(value => value + 1));
    window.addEventListener('focus', focus);
    window.addEventListener('storage', focus);
    return () => { ++serial.current; window.clearInterval(timer); unsubscribe(); window.removeEventListener('focus', focus); window.removeEventListener('storage', focus); };
  }, [load]);

  useEffect(() => {
    if (!open || !dialog.current) return;
    const node = dialog.current;
    if (node.showModal) node.showModal(); else node.setAttribute('open', '');
    node.querySelector<HTMLButtonElement>('button')?.focus();
    return () => { if (node.close) node.close(); else node.removeAttribute('open'); trigger.current?.focus(); };
  }, [open]);

  async function act(action: Action, item: BackgroundItem) {
    if (busy || blocked === scope || !live(scope)) return;
    const requested = scope;
    const revision = action === 'dismiss' ? item.notice?.revision : item.task?.revision;
    if (action !== 'start' && !revision) return;
    const text = prompt.trim();
    if (action === 'start' && (!text || Array.from(text).length > 2000 || text.startsWith('/') || !choices.some(choice => choice.id === agent))) return;
    pending.current = requested;
    ++serial.current;
    setBusyScope(requested); setProblem(null);
    try {
      if (isNetworkedOrigin() && !getToken() && !getAdminToken() && !ownerSession()) await loadOwnerSession();
      if (!live(requested)) return;
      const response = await apiFetchOnce(`/sessions/${encodeURIComponent(item.session_id)}/background`, { method: 'POST', admin: true,
        body: { action, expected_session_instance: item.session_instance, revision: revision ?? null,
          ...(action === 'start' ? { prompt: text, agent } : {}) } });
      if (!live(requested)) return;
      if (!response.ok) {
        if (response.status === 401 || response.status === 403) setView(null);
        setBlocked(requested);
        setProblem({ scope: requested, text: response.status === 409 ? k.changed : k.uncertain });
        return;
      }
      const updated = await response.json() as BackgroundItem;
      if (!live(requested)) return;
      setView(previous => previous?.scope === requested ? { scope: requested, data: {
        ...previous.data, current: previous.data.current?.session_id === updated.session_id && previous.data.current?.session_instance === updated.session_instance ? updated : previous.data.current,
        items: previous.data.items.map(row => row.session_id === updated.session_id && row.session_instance === updated.session_instance ? updated : row),
      } } : previous);
      if (action === 'start') setDraft(previous => previous === draft ? { ...previous, text: '' } : previous);
    } catch {
      if (live(requested)) { setBlocked(requested); setProblem({ scope: requested, text: k.uncertain }); }
    } finally {
      if (pending.current === requested) pending.current = null;
      setBusyScope(previous => previous === requested ? null : previous);
      if (live(requested) && blocked !== requested) void load();
    }
  }

  const here = (item: BackgroundItem) => !!refreshSaved && item.session_id === sessionId && item.session_instance === instance;
  function openItem(item: BackgroundItem) {
    if (!live(scope)) return;
    if (here(item)) {
      if (!turnActive) { setOpen(false); refreshSaved?.(); }
      return;
    }
    void popOutChat(item.session_id, item.session_instance, null, false).then(result => {
      if (result !== 'opened' && live(scope)) setProblem({ scope, text: popoutProblem(result, lang === 'ro') });
    });
  }

  const items = selected?.items ?? [];
  const visibleItems = current && (current.notice || current.task && ['queued', 'running'].includes(current.task.status)) &&
    !items.some(item => item.session_id === current.session_id && item.session_instance === current.session_instance)
    ? [current, ...items] : items;
  const newCount = visibleItems.reduce((total, item) => total + (item.notice?.count ?? 0), 0);
  const activeCount = visibleItems.filter(item => item.task && ['queued', 'running'].includes(item.task.status)).length;
  const summary = `${k.title}: ${newCount} ${newCount === 1 ? k.newOne : k.newMany}, ${activeCount} ${activeCount === 1 ? k.activeOne : k.activeMany}${selected?.more ? `, ${k.extra}` : ''}`;
  const valid = !!prompt.trim() && Array.from(prompt.trim()).length <= 2000 && !prompt.trim().startsWith('/') && choices.some(choice => choice.id === agent);
  return <section aria-label={k.title} style={{ margin: '4px 0' }}>
    <button ref={trigger} type="button" className="tool-btn" aria-haspopup="dialog" style={{ maxWidth: '100%', whiteSpace: 'normal', textAlign: 'left' }}
      onClick={() => { setOpen(true); void load(); }}>{summary}</button>
    <span data-visually-hidden="" role="status" aria-live="polite">{newCount > 0 ? summary : ''}</span>
    {open && <dialog ref={dialog} aria-label={k.title} aria-modal="true" onCancel={event => { event.preventDefault(); setOpen(false); }}
      onKeyDown={event => { event.stopPropagation(); if (event.key === 'Escape') { event.preventDefault(); setOpen(false); } }}
      style={{ width: 'min(650px, calc(100vw - 32px))', maxHeight: '85vh', overflowY: 'auto', boxSizing: 'border-box',
        padding: 20, border: '1px solid var(--panel-line)', borderRadius: 8, background: 'var(--void)', color: 'var(--ink)' }}>
      <header style={{ display: 'flex', justifyContent: 'space-between', gap: 12, alignItems: 'center' }}><h2>{k.title}</h2><button type="button" onClick={() => setOpen(false)}>{k.close}</button></header>
      {problem?.scope === scope && <p role="alert">{problem.text}</p>}
      <button type="button" disabled={busy} onClick={() => void load(true)}>{k.refresh}</button>
      {!selected && problem?.scope !== scope && <p role="status">{lang === 'ro' ? 'Se încarcă activitatea…' : 'Loading background work…'}</p>}
      {selected && <>
        {visibleItems.length === 0 && <p>{k.empty}</p>}
        <ul style={{ paddingInlineStart: 20 }}>{visibleItems.map(item => <li key={`${item.session_id}:${item.session_instance}`} style={{ margin: '12px 0', overflowWrap: 'anywhere' }}>
          <strong>{item.title || item.session_id}</strong>{' '}
          {item.task && <span>{k.status}: {pick(STAGES, lang)[item.task.status] ?? item.task.status} · {item.task.agent}
            {item.task.reason && (lang === 'ro' && item.task.status === 'running'
              ? ' · Dacă Nerva s-a oprit, verifică discuția și anulează rularea înainte de a porni alta.'
              : ` · ${k.reason}: ${item.task.reason}`)}</span>}
          {item.notice && <span> · {item.notice.kind === 'review' ? k.review : k.reply} ({item.notice.count})</span>}
          <div>
            <button type="button" disabled={here(item) && turnActive}
              title={here(item) && turnActive ? k.waiting : undefined}
              onClick={() => openItem(item)}>{here(item) ? k.saved : k.open}</button>{' '}
            {item.task && ['queued', 'running'].includes(item.task.status) && <button type="button" disabled={busy || blocked === scope}
              onClick={() => void act('cancel', item)}>{k.cancel}</button>}{' '}
            {item.notice && <button type="button" disabled={busy || blocked === scope} onClick={() => void act('dismiss', item)}>{k.dismiss}</button>}
          </div>
        </li>)}</ul>
        {selected.more && <p>{k.more}</p>}
        {sessionId && instance && current && <SessionPrograms key={scope} lang={lang} sessionId={sessionId} />}
        {sessionId && instance && current ? <section aria-label={k.start} style={{ borderTop: '1px solid var(--panel-line)', paddingTop: 12 }}>
          <h3>{k.start}</h3>
          <p>{k.disclosure}</p>
          <label>{k.prompt}<textarea value={prompt} maxLength={2000} style={{ maxWidth: '100%', boxSizing: 'border-box' }}
            onChange={event => setDraft({ scope, text: event.target.value, agent })} /></label>
          <label>{k.agent}<select value={agent} onChange={event => setDraft({ scope, text: prompt, agent: event.target.value })}>
            {choices.map(choice => <option key={choice.id} value={choice.id}>{choice.name || choice.id}</option>)}
          </select></label>
          {!valid && prompt && <p>{k.invalid}</p>}
          {!selected.scheduler_running && <p>{k.scheduler}</p>}
          <button type="button" disabled={!valid || busy || blocked === scope || !selected.scheduler_running || (current.task !== null && ['queued', 'running'].includes(current.task.status))}
            onClick={() => void act('start', current)}>{k.start}</button>
        </section> : <p>{sessionId && instance ? k.changed : k.needsSaved}</p>}
      </>}
    </dialog>}
  </section>;
}
