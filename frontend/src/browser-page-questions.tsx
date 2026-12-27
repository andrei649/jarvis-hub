/* What the open page of a browser session asks, and the steps that need words instead of an element: a script
   and a question to the image model. Everything here only queues a card; the Decision Inbox approves it. */
import React, { useEffect, useState } from 'react';

import { note } from './panel-kit';
import { LABEL, LABEL_STRONG } from './theme/type';

export interface PageDialog { kind: string; message: string; offered_text: string; message_truncated: boolean }

export const WRITTEN_STEPS = {
  read_js: { label: 'Expression to read', hint: 'Chrome ends the script if it would change anything on the page.', limit: 4_000 },
  execute_js: { label: 'Script to run', hint: 'A function body. It may change the page, so read it again on the card.', limit: 4_000 },
  vision: { label: 'Question about the visible page', hint: 'A picture of the page goes to the image model of this computer. The card names it.', limit: 1_000 },
} as const;
export type WrittenStep = keyof typeof WRITTEN_STEPS;

export const isWritten = (action: string): action is WrittenStep => action in WRITTEN_STEPS;
export const writtenStep = (action: WrittenStep, words: string): Record<string, unknown> =>
  ({ action, [action === 'vision' ? 'question' : 'script']: words });

const KINDS: Record<string, string> = {
  confirm: 'The page asks', prompt: 'The page asks for a text', beforeunload: 'The page asks whether to leave it',
};

export function pageDialog(value: unknown): PageDialog | null {
  if (typeof value !== 'object' || value === null) return null;
  const raw = value as Record<string, unknown>;
  if (typeof raw.kind !== 'string' || !(raw.kind in KINDS) || typeof raw.message !== 'string' || raw.message.length > 1_000) return null;
  return { kind: raw.kind, message: raw.message, message_truncated: raw.message_truncated === true,
    offered_text: typeof raw.offered_text === 'string' ? raw.offered_text.slice(0, 200) : '' };
}

export function PageQuestion({ dialog, disabled, onAnswer }: {
  dialog: PageDialog; disabled: boolean; onAnswer: (step: Record<string, unknown>) => void;
}) {
  const [text, setText] = useState(dialog.offered_text);
  useEffect(() => setText(dialog.offered_text), [dialog.kind, dialog.message, dialog.offered_text]);
  const step = (answer: 'accept' | 'dismiss') => onAnswer({
    action: 'dialog', kind: dialog.kind, message: dialog.message, answer,
    ...(dialog.kind === 'prompt' && answer === 'accept' ? { text } : {}),
  });
  const leaving = dialog.kind === 'beforeunload';
  return (
    <section aria-label="open page dialog" style={{ ...note, border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, margin: '6px 0' }}>
      <strong style={LABEL_STRONG}>{KINDS[dialog.kind]}</strong>
      {dialog.message && <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '4px 0' }}>{dialog.message}</p>}
      <p style={{ margin: '4px 0' }}>These are the page&apos;s words. The page stands still until an approved answer.</p>
      {dialog.message_truncated && <p style={{ margin: '4px 0' }}>The text is longer than a card can show, so only Cancel can be asked for.</p>}
      {dialog.kind === 'prompt' && <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', display: 'block' }}>Your answer{' '}
        <input value={text} maxLength={1_000} onChange={(event) => setText(event.target.value)} /></label>}
      <div style={{ display: 'flex', gap: 6 }}>
        <button className="tool-btn" type="button" disabled={disabled || dialog.message_truncated}
          onClick={() => step('accept')}>{leaving ? 'Ask to leave the page' : 'Ask to answer OK'}</button>
        <button className="tool-btn" type="button" disabled={disabled}
          onClick={() => step('dismiss')}>{leaving ? 'Ask to stay' : 'Ask to answer Cancel'}</button>
      </div>
    </section>
  );
}

export function WrittenStepField({ action, value, onChange }: { action: WrittenStep; value: string; onChange: (value: string) => void }) {
  const field = WRITTEN_STEPS[action];
  return (
    <>
      <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-session-words">{field.label}</label>
      <textarea id="operator-browser-session-words" rows={3} value={value} maxLength={field.limit} spellCheck={false}
        style={{ width: '100%', fontFamily: 'var(--font-mono)', fontSize: 'var(--n-fs-meta)' }}
        onChange={(event) => onChange(event.target.value)} />
      <div>{field.hint}</div>
    </>
  );
}
