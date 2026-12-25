/* H417 — the owner's own words in a skill that still waits for review: its description and its
   steps (POST /api/skills/pending/{name}/edit). Saving approves nothing: the skill goes on waiting,
   and what is approved afterwards is the text as it was read after the edit. Shown only for a skill
   made of instructions alone; the hub says so with `words`. */
import React, { useState } from 'react';
import { apiPost } from '../api/client';
import { inpS, note as noteS, refusalReason } from '../panel-kit';

export type SkillWords = { description: string; steps: string[] };
const COLUMN: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', display: 'flex', flexDirection: 'column', gap: 3 };

export const editableWords = (value: any): value is SkillWords => !!value && typeof value.description === 'string'
  && Array.isArray(value.steps) && value.steps.every((step: unknown) => typeof step === 'string');

export function PendingSkillEdit({ name, words, fingerprint, onSaved, onStale, onClose }: {
  name: string; words: SkillWords; fingerprint: string;
  onSaved: (advice: string[]) => void; onStale: () => void; onClose: () => void;
}) {
  const [description, setDescription] = useState(words.description);
  const [text, setText] = useState(words.steps.join('\n'));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const steps = text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  const long = steps.findIndex((step) => Array.from(step).length > 300);
  const wrong = !description.trim() ? 'say when the skill is useful'
    : Array.from(description.trim()).length > 300 ? 'shorten the description to 300 characters'
      : !steps.length ? 'write at least one step' : steps.length > 20 ? `at most 20 steps; these are ${steps.length}`
        : long >= 0 ? `shorten step ${long + 1} to 300 characters` : '';
  const same = description.trim() === words.description && steps.join('\n') === words.steps.join('\n');

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (busy || wrong || same) return;
    setBusy(true); setProblem('');
    try {
      const reply: any = await apiPost(`/api/skills/pending/${encodeURIComponent(name)}/edit`,
        { description: description.trim(), steps, expected_fingerprint: fingerprint }, { admin: true });
      onSaved(Array.isArray(reply?.advice) ? reply.advice.map(String) : []);
    } catch (error: any) {
      setProblem(refusalReason(error, error?.status ? `HTTP ${error.status}` : 'the hub did not answer; read the skill again before you decide'));
      if (error?.status === 409) onStale();
      setBusy(false);
    }
  }

  return <form aria-label={`edit ${name}`} onSubmit={(event) => void save(event)} style={{ display: 'grid', gap: 6, margin: '6px 0' }}>
    <label style={COLUMN}>when to use it
      <input value={description} disabled={busy} style={inpS} onChange={(event) => setDescription(event.target.value)} />
    </label>
    <label style={COLUMN}>steps, one on each line, without numbers
      <textarea value={text} rows={Math.min(14, Math.max(4, steps.length + 1))} disabled={busy} style={inpS} onChange={(event) => setText(event.target.value)} />
    </label>
    {(problem || wrong) && <div role={problem ? 'alert' : 'status'} style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
      {problem ? `not saved · ${problem}` : wrong}</div>}
    <div style={{ display: 'flex', gap: 6 }}>
      <button type="submit" className="tool-btn" disabled={busy || !!wrong || same}>{busy ? 'saving…' : 'save my text'}</button>
      <button type="button" className="tool-btn" disabled={busy} onClick={onClose}>cancel</button>
    </div>
  </form>;
}
