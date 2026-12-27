/* H445 — edit and remove one learned entry from the memory map, by its exact id.
   A note, a profile fact, a stored fact and a learned skill all go through
   /api/dashboard/today/entries/{id}: the same admin route, kernel check and store path
   `nerva journey edit|delete` and the TODAY card use. There is no second way to delete. */
import React, { useEffect, useState } from 'react';
import { loadEntry, removeEntry, updateEntry } from '../api/memory-graph';
import { inpS } from '../panel-kit';
import { say } from '../romanian/words';
import { Modal, describeError } from './memory-graph-dialogs';

export type LearnedTarget = { id: string; store: 'memory' | 'user' | 'facts' | 'skill'; name: string; pinned?: boolean; pending?: boolean };

const LIMIT = { memory: 300, user: 300, facts: 2000, skill: 100_000 } as const;
export const LEARNED_WHERE = { memory: 'agent notes', user: 'user profile', facts: 'stored facts', skill: 'learned skills' } as const;

function explain(error: any, action: string): string {
  if (error?.code === 'notfound') return 'Not found: this entry was changed or removed meanwhile, or the hub restarted. Nothing was changed. Refresh the map and try again.';
  return describeError(error, action);
}

export function EditLearnedDialog({ target, onClose, onSaved, onRefresh }: { target: LearnedTarget; onClose: () => void; onSaved: (message: string) => void; onRefresh: () => void }) {
  const [state, setState] = useState<'loading' | 'ready' | 'stopped'>('loading');
  const [stored, setStored] = useState('');
  const [text, setText] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [gone, setGone] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    loadEntry(target.id, controller.signal).then(entry => {
      if (controller.signal.aborted) return;
      if (entry.text === null) { setError(entry.withheld || 'The text of this entry could not be read.'); setState('stopped'); return; }
      setStored(entry.text); setText(entry.text); setState('ready');
    }).catch(err => { if (!controller.signal.aborted) { setError(explain(err, 'Reading this entry')); setState('stopped'); } });
    return () => controller.abort();
  }, [target.id]);

  const save = async () => {
    if (!text.trim()) { setError('The new text is empty. To remove the entry, use its remove action.'); return; }
    if (text === stored) { setError('Nothing to save: the text is the same.'); return; }
    setSaving(true); setError('');
    try {
      const changed = await updateEntry(target.id, text);
      onSaved(changed ? `Saved ${target.name}.` : `${target.name} already said that. Nothing was changed.`);
    } catch (err: any) {
      setError(explain(err, 'Changing what was learned')); setSaving(false);
      if (err?.code === 'notfound') setGone(true);
      if (err?.code === 'unknown') onRefresh();
    }
  };
  const skill = target.store === 'skill';
  return <Modal title={`Edit ${target.name}`} role="dialog" onClose={onClose} busy={saving}>
    {state === 'loading' && <div role="status">Reading the stored text…</div>}
    {state === 'ready' && <>
      <label style={{ display: 'block' }}>{skill ? 'The whole SKILL.md' : `Text (${LEARNED_WHERE[target.store]})`}
        <textarea aria-label={skill ? 'SKILL.md' : 'Learned text'} value={text} rows={skill ? 12 : 4} maxLength={LIMIT[target.store]} spellCheck={false}
          onChange={event => setText(event.target.value)} style={{ ...inpS, display: 'block', width: '100%', boxSizing: 'border-box', marginTop: 3, resize: 'vertical' }} />
      </label>
      <p style={{ color: 'var(--ink-2)', margin: '6px 0' }}>{skill
        ? 'The hub checks the file before it replaces the old one, and keeps the old folder in the skill archive.'
        : target.store === 'facts' ? 'The old text is not kept.' : 'One line. The old text can be brought back with Undo in Long-Term Memory.'} Needs the admin token.</p>
    </>}
    {error && <div role="alert" style={{ color: 'var(--amber)', margin: '6px 0', overflowWrap: 'anywhere' }}>{error}</div>}
    <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end', marginTop: 8 }}>
      <button className="tool-btn" onClick={onClose} disabled={saving}>Cancel</button>
      {gone && <button className="tool-btn" onClick={() => { onRefresh(); onClose(); }}>Refresh map</button>}
      {state === 'ready' && !gone && <button className="tool-btn on" onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>}
    </div>
  </Modal>;
}

/* What removing one entry is called, and what it costs. */
function removal(target: LearnedTarget) {
  if (target.store === 'skill') {
    return target.pending
      ? { verb: say('Discard'), done: say('Discarded'), note: 'It awaits your review and was never loaded. Its folder is kept in the discard archive.' }
      : { verb: say('Archive'), done: say('Archived'), note: 'The skill stops loading. Its folder is moved to the skill archive and can be put back from there.' };
  }
  return target.store === 'facts'
    ? { verb: say('Forget'), done: say('Forgot'), note: 'This stored fact is erased for good. There is no undo.' }
    : { verb: say('Forget'), done: say('Forgot'), note: 'It leaves every later prompt. Undo in Long-Term Memory brings it back.' };
}

export const removalVerb = (target: LearnedTarget): string => removal(target).verb;

export function RemoveLearnedDialog({ target, onClose, onRemoved, onRefresh }: { target: LearnedTarget; onClose: () => void; onRemoved: (message: string, references: unknown[]) => void; onRefresh: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [gone, setGone] = useState(false);
  const [typed, setTyped] = useState('');
  const { verb, done, note } = removal(target);
  const irreversible = target.store === 'facts';
  const confirm = async () => {
    setBusy(true); setError('');
    try {
      const result = await removeEntry(target.id);
      onRemoved(`${done} ${target.name}.${result.archivedTo ? ` Its folder is in ${result.archivedTo}.` : ''}`, result.references);
    } catch (err: any) {
      setError(explain(err, 'Removing what was learned')); setBusy(false);
      if (err?.code === 'notfound') setGone(true);
      if (err?.code === 'unknown') onRefresh();
    }
  };
  return <Modal title={`${verb} ${target.name}?`} role="alertdialog" onClose={onClose} busy={busy}>
    <p style={{ margin: '0 0 6px' }}>{note} Needs the admin token.</p>
    {target.pinned && <p style={{ margin: '0 0 6px', color: 'var(--amber)' }}>This skill is pinned, so the hub will refuse. Unpin it first in Skills, or with <code>nerva skills unpin</code>.</p>}
    {irreversible && <label style={{ display: 'block', margin: '6px 0' }}>Type FORGET to confirm
      <input aria-label="Type FORGET to confirm" value={typed} onChange={event => setTyped(event.target.value)} style={{ ...inpS, display: 'block', marginTop: 3 }} /></label>}
    {error && <div role="alert" style={{ color: 'var(--amber)', margin: '6px 0', overflowWrap: 'anywhere' }}>{error}</div>}
    <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end', marginTop: 8 }}>
      <button className="tool-btn" onClick={onClose} disabled={busy}>Cancel</button>
      {gone
        ? <button className="tool-btn" onClick={() => { onRefresh(); onClose(); }}>Refresh map</button>
        : <button className="tool-btn danger" onClick={confirm} disabled={busy || (irreversible && typed !== 'FORGET')} style={{ color: 'var(--red)', borderColor: 'var(--red)' }}>{busy ? 'Working…' : verb}</button>}
    </div>
  </Modal>;
}
