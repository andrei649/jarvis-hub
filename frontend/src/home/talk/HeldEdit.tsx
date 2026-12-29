import React, { useEffect, useId, useRef } from 'react';
import { defineStrings, pick } from '../../frame/strings';

/* H193 — change the words of a message that waits, also while another reply runs. The message
   keeps its place, its agent and its conversation; nothing here sends it. */

/** What the hub accepts as one chat message (ChatRequest.message), in characters. */
export const HELD_LIMIT = 4096;

/** Words alone can wait: a command acts at once, and a file or page is read when it is sent. */
export const plainWords = (text: string): boolean => !text.trim().startsWith('/') && !/@(?:file|url):/.test(text);

/** The one edit this window has open. */
export interface HeldDraft {
  readonly where: 'hub' | 'tab';
  readonly id: string | number;
  readonly number: number;
  /** The words the edit started from, as they were shown. */
  readonly was: string;
  readonly text: string;
  readonly problem?: 'changed' | 'failed';
}

const HELD_EDIT_STRINGS = defineStrings({
  en: {
    edit: 'Edit', label: 'New words for message {n}', save: 'Save changes', cancel: 'Cancel',
    plain: 'Only plain text can wait. A command or a file reference is sent on its own.',
    long: 'This message is {n} characters over the limit.',
    changed: 'Its words were changed in another window meanwhile. They are shown above and yours are still here. Save again to replace them.',
    failed: 'This could not be saved. Your words are still here; the message waits as shown above.',
    gone: 'Message {n} was sent or removed somewhere else before you saved. Your new words were not used:',
    take: 'Move to composer', discard: 'Discard my words',
  },
  ro: {
    edit: 'Editează', label: 'Textul nou pentru mesajul {n}', save: 'Salvează modificările', cancel: 'Renunță',
    plain: 'Doar textul simplu poate aștepta. O comandă sau o referință la un fișier se trimite separat.',
    long: 'Mesajul depășește limita cu {n} caractere.',
    changed: 'Textul a fost schimbat între timp în altă fereastră. Îl vezi mai sus, iar al tău este încă aici. Salvează din nou ca să îl înlocuiești.',
    failed: 'Nu am putut salva. Textul tău este încă aici; mesajul așteaptă așa cum se vede mai sus.',
    gone: 'Mesajul {n} a fost trimis sau șters din altă parte înainte să salvezi. Textul tău nou nu a fost folosit:',
    take: 'Mută în caseta de mesaj', discard: 'Șterge textul meu',
  },
});
export const heldEditWords = (lang: string) => pick(HELD_EDIT_STRINGS, lang);

export function HeldEdit({ draft, lang, saving, onChange, onSave, onClose }: {
  readonly draft: HeldDraft; readonly lang: string; readonly saving: boolean;
  readonly onChange: (text: string) => void; readonly onSave: () => void; readonly onClose: () => void;
}) {
  const s = heldEditWords(lang);
  const helpId = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { field.current?.focus(); }, []);
  const over = Array.from(draft.text.trim()).length - HELD_LIMIT;
  const why = over > 0 ? s.long.replace('{n}', String(over)) : !plainWords(draft.text) ? s.plain : null;
  const said = why ?? (draft.problem ? s[draft.problem] : null);
  return <div className="n-composer__held-edit" data-held-edit="">
    <textarea ref={field} rows={3} value={draft.text} aria-label={s.label.replace('{n}', String(draft.number))}
      aria-describedby={said ? helpId : undefined} readOnly={saving} onChange={event => onChange(event.target.value)}/>
    {said && <p id={helpId} role="alert">{said}</p>}
    <div className="n-composer__held-actions">
      <button type="button" className="tool-btn" disabled={saving || !!why || !draft.text.trim()} onClick={onSave}>{s.save}</button>
      <button type="button" className="tool-btn" disabled={saving} onClick={onClose}>{s.cancel}</button>
    </div>
  </div>;
}

/** The message left the list while it was being edited: the new words are shown, not lost. */
export function HeldEditLeft({ draft, lang, onTake, onDiscard }: {
  readonly draft: HeldDraft; readonly lang: string; readonly onTake?: (text: string) => void; readonly onDiscard: () => void;
}) {
  const s = heldEditWords(lang);
  return <div className="n-composer__staged" data-staged="held-edit-left">
    <p role="alert">{s.gone.replace('{n}', `#${draft.number}`)}</p>
    <pre>{draft.text}</pre>
    <div className="n-composer__held-actions">
      {onTake && <button type="button" className="tool-btn" onClick={() => onTake(draft.text)}>{s.take}</button>}
      <button type="button" className="tool-btn" onClick={onDiscard}>{s.discard}</button>
    </div>
  </div>;
}
