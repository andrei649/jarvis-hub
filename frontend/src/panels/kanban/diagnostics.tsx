import { useState } from 'react';
import { useKanban } from './i18n';
import { SEVERITY_TONE, type Diagnostic, type DiagnosticAction, type DiagnosticPress, type DiagnosticTab } from './types';

/** What is wrong with one card and what to press. The server says for each button what it does, what it
 *  needs and whether it can be done as the card is now; nothing here knows a rule. */
export function Diagnostics({ items, busy, showSeverity = false, onPress, onOpen, onSay }: {
  items: Diagnostic[]; busy: boolean; showSeverity?: boolean;
  /** Sends the press; true when it was done. */
  onPress: (press: DiagnosticPress) => Promise<boolean>;
  onOpen: (tab: DiagnosticTab) => void;
  onSay: (text: string) => void;
}) {
  const k = useKanban();
  // The state is the one of the moment the form was opened: what was written then is not sent about a newer card.
  const [form, setForm] = useState<{ diagnostic: string; action: string; state: string; value: string } | null>(null);
  const copy = async (command: string) => {
    try { await navigator.clipboard.writeText(command); onSay(k.commandCopied); }
    catch { onSay(k.ui.diagCopyFailed(command)); }
  };
  const press = (d: Diagnostic, a: DiagnosticAction) => {
    const id = a.id || '', state = d.state || '';
    if (a.does === 'open' && a.tab) onOpen(a.tab);
    else if (a.does === 'copy' && typeof a.payload?.command === 'string') void copy(a.payload.command);
    else if (a.needs) setForm(current => current?.diagnostic === d.kind && current.action === id ? null
      : { diagnostic: d.kind, action: id, state, value: a.needs === 'text' ? a.current || '' : '' });
    else if (a.does === 'run') void onPress({ diagnostic: d.kind, action: id, state });
  };
  return <>{items.map(d => {
    const actions = [...d.actions].sort((a, b) => Number(b.suggested || false) - Number(a.suggested || false));
    const asked = form?.diagnostic === d.kind ? actions.find(a => a.id === form.action && a.enabled) : undefined;
    return <article className="kb-diagnostic" aria-label={d.title} key={d.kind} style={{ borderLeft: `3px solid ${SEVERITY_TONE[d.severity]}` }}>
      <strong>{showSeverity ? `${d.severity}: ` : ''}{d.title}</strong><p>{d.detail}</p>
      <div className="kb-inline-actions">{actions.map((a, i) => <button key={a.id || i} type="button" disabled={busy || !a.enabled}
        aria-expanded={a.needs && a.enabled ? asked?.id === a.id : undefined} onClick={() => press(d, a)}>
        {a.enabled ? a.label : `${a.label} · ${k.ui.diagUnavailable}`}</button>)}</div>
      {actions.filter(a => !a.enabled && a.disabled_reason).map((a, i) =>
        <p className="kb-muted" key={a.id || i}>{a.label}: {a.disabled_reason}</p>)}
      {actions.filter(a => a.does === 'copy' && a.enabled).map((a, i) => <p className="kb-muted" key={a.id || i}><code>{String(a.payload?.command || '')}</code></p>)}
      {asked && form && <form className="kb-link-form" onSubmit={e => {
        e.preventDefault();
        void onPress({ diagnostic: form.diagnostic, action: form.action, state: form.state,
          ...(asked.needs === 'profile' ? { profile: form.value } : { text: form.value }) }).then(done => { if (done) setForm(null); });
      }}>
        {asked.needs === 'profile'
          ? <select aria-label={asked.label} value={form.value} onChange={e => setForm({ ...form, value: e.target.value })}>
            <option value="">{k.ui.diagChooseAgent}</option>{(asked.choices || []).map(name => <option key={name} value={name}>{name}</option>)}
          </select>
          : <textarea aria-label={asked.label} value={form.value} onChange={e => setForm({ ...form, value: e.target.value })} />}
        <button type="submit" disabled={busy || !form.value.trim()}>{asked.label}</button>
        <button type="button" onClick={() => setForm(null)}>{k.cancel}</button>
      </form>}
    </article>;
  })}</>;
}
