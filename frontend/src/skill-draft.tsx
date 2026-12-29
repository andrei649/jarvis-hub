/* H417 — "Draft it for me": the hub's local model writes a first version of a skill from what the
   owner types and, in a chat, from this conversation (POST /api/skills/procedures/draft). It fills
   the form and saves nothing: the owner edits every word before it is proposed. The rules shown
   under it are the ones the model was given (agents/core/skills/authoring.py). */
import React, { useEffect, useRef, useState } from 'react';
import { apiFetchOnce } from './api/client';

export type SkillDraft = {
  description: string; steps: string[]; advice: string[]; standard: string[]; own_words: boolean; left_out: number;
};

const texts = (value: unknown): value is string[] => Array.isArray(value) && value.every((item) => typeof item === 'string');

export function isSkillDraft(value: any): value is SkillDraft {
  return !!value && typeof value.description === 'string' && texts(value.steps) && value.steps.length > 0
    && texts(value.advice) && texts(value.standard) && typeof value.own_words === 'boolean' && typeof value.left_out === 'number';
}

export function SkillDraftHelp({ agent, sessionId, ro, disabled, written, onDraft }: {
  agent: string; sessionId?: string; ro: boolean; disabled: boolean;
  /** The form already holds words, so a draft would take their place. */ written: boolean;
  onDraft: (draft: SkillDraft) => void;
}) {
  const [topic, setTopic] = useState('');
  const [kind, setKind] = useState<'procedure' | 'knowledge'>('procedure');
  const [chat, setChat] = useState(!!sessionId);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const [found, setFound] = useState<SkillDraft | null>(null);
  const asked = useRef<AbortController | null>(null);
  useEffect(() => () => asked.current?.abort(), []);
  // The form was sent while the model still wrote: its draft must not replace what was sent.
  useEffect(() => { if (disabled) { asked.current?.abort(); setBusy(false); } }, [disabled]);
  const useChat = !!sessionId && chat;
  const ready = !!topic.trim() || useChat;

  async function ask() {
    if (busy || disabled || !ready) return;
    const control = new AbortController();
    asked.current = control;
    setBusy(true); setProblem('');
    try {
      const response = await apiFetchOnce('/api/skills/procedures/draft', { method: 'POST', admin: true, signal: control.signal,
        body: { agent, topic: topic.trim(), kind, ...(useChat ? { session_id: sessionId } : {}) } });
      let body: any = null;
      try { body = await response.json(); } catch { /* said below */ }
      if (control.signal.aborted) return;
      if (response.ok && isSkillDraft(body)) { setFound(body); onDraft(body); }
      else if (response.status === 401 || response.status === 403) {
        setProblem(ro ? 'Este necesar accesul proprietarului pentru o ciornă.' : 'A draft needs the owner’s access.');
      } else {
        setProblem(typeof body?.error === 'string' ? body.error
          : ro ? `Nu s-a primit o ciornă (HTTP ${response.status}).` : `No draft came back (HTTP ${response.status}).`);
      }
    } catch {
      if (!control.signal.aborted) setProblem(ro ? 'Hub-ul nu a răspuns. Nu s-a salvat nimic.' : 'The hub did not answer. Nothing was saved.');
    } finally {
      if (!control.signal.aborted) setBusy(false);
    }
  }

  const off = busy || disabled;
  return <section className="skill-draft" aria-label={ro ? 'Ciornă scrisă de Nerva' : 'Draft written by Nerva'}>
    <p>{ro ? 'Modelul local poate scrie o primă versiune. Nimic nu se salvează și nimic nu pleacă de pe hub; tu editezi textul.'
      : 'The local model can write a first version. Nothing is saved and nothing leaves the hub; you edit the text.'}</p>
    <label>{ro ? 'Ce să învețe?' : 'What should it learn?'}
      <textarea className="skill-draft-topic" value={topic} maxLength={2000} rows={2} disabled={off} onChange={(event) => setTopic(event.target.value)}
        placeholder={ro ? 'De exemplu: cum verificăm de ce un serviciu e lent' : 'For example: how we check why a service is slow'} />
    </label>
    <label>{ro ? 'Ce fel de abilitate?' : 'What kind of skill?'}
      <select value={kind} disabled={off} onChange={(event) => setKind(event.target.value as 'procedure' | 'knowledge')}>
        <option value="procedure">{ro ? 'Pași de urmat' : 'Steps to follow'}</option>
        <option value="knowledge">{ro ? 'Informații pe care se bazează' : 'Facts to rely on'}</option>
      </select>
    </label>
    {sessionId && <label className="skill-draft-chat">
      <input type="checkbox" checked={chat} disabled={off} onChange={(event) => setChat(event.target.checked)} />
      {ro ? 'Folosește și această conversație' : 'Also use this conversation'}
    </label>}
    <button type="button" onClick={() => void ask()} disabled={off || !ready}>
      {busy ? (ro ? 'Modelul local scrie…' : 'The local model is writing…')
        : written ? (ro ? 'Înlocuiește textul de mai jos cu o ciornă' : 'Replace the text below with a draft')
          : (ro ? 'Scrie o ciornă' : 'Draft it for me')}
    </button>
    {problem && <p role="alert">{problem}</p>}
    {found && !busy && <div role="status">
      <p>{ro ? 'Ciorna este mai jos. Citește și editează fiecare rând.' : 'The draft is below. Read and edit every line.'}</p>
      {(found.advice.length > 0 || !found.own_words || found.left_out > 0) && <ul>
        {!found.own_words && <li>{ro ? 'Conversația conține și text care nu este al tău sau nu a fost urmărită de la început.'
          : 'The conversation also holds text that is not yours, or was not watched from its start.'}</li>}
        {found.left_out > 0 && <li>{ro ? `${found.left_out} mesaje nu au fost folosite: a luat parte un agent care nu părăsește acest calculator sau nu se știe cine.`
          : `${found.left_out} message(s) were not used: an agent that never leaves this machine took part, or it is not known who did.`}</li>}
        {found.advice.map((line) => <li key={line}>{line}</li>)}
      </ul>}
      <details><summary>{ro ? 'Regulile pentru o abilitate bună' : 'The rules for a good skill'}</summary>
        <ul>{found.standard.map((line) => <li key={line}>{line}</li>)}</ul>
      </details>
    </div>}
  </section>;
}
