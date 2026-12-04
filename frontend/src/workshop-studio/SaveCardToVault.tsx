import React, { useRef, useState } from 'react';
import { internalLink } from '../base-path';
import { ObsidianChatNote, type NoteReceipt, type NoteSubmission, type Target } from '../obsidian-chat-note';
import type { WorkshopCard } from './types';

type Snapshot = {
  boardId: string;
  cardId: string;
  version: number;
  title: string;
  content: string;
};

function markdownSnapshot(boardId: string, card: WorkshopCard): Snapshot | null {
  const latest = card.versions[card.versions.length - 1];
  if (!latest?.content.trim()) return null;
  const source = latest.content;
  const fenced = card.kind === 'diagram' || card.kind === 'code' || card.kind === 'data';
  const longestTicks = Math.max(2, ...Array.from(source.matchAll(/`+/g), match => match[0].length));
  const fence = '`'.repeat(longestTicks + 1);
  const body = fenced ? `${fence}${card.kind === 'diagram' ? 'mermaid' : ''}\n${source}\n${fence}` : source;
  return {
    boardId, cardId: card.id, version: latest.version,
    title: Array.from(card.title).slice(0, 120).join(''),
    content: `# ${card.title}\n\n> Workshop board: ${boardId} · card: ${card.id} · version: ${latest.version} · kind: ${card.kind}\n\n${body}\n`,
  };
}

export function SaveCardToVault({ card, boardId, ro, disabled }: {
  card: WorkshopCard; boardId: string; ro: boolean; disabled: boolean;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [open, setOpen] = useState(false);
  const [submission, setSubmission] = useState<NoteSubmission | null>(null);
  const [saved, setSaved] = useState<{ receipt: NoteReceipt; target: Target; version: number } | null>(null);
  const latest = card.versions[card.versions.length - 1];
  const sameCard = snapshot?.boardId === boardId && snapshot.cardId === card.id;
  const pending = sameCard && submission && !saved;
  const currentSaved = sameCard && saved && saved.version === latest?.version;

  function review() {
    if (disabled || !trigger.current || !latest?.content.trim()) return;
    // An uncertain write must retain its exact body and request ID on retry.
    if (!pending) {
      setSnapshot(markdownSnapshot(boardId, card));
      setSubmission(null);
      setSaved(null);
    }
    setOpen(true);
  }

  const galaxy = sameCard && saved
    ? internalLink('/os/?note=' + encodeURIComponent(saved.receipt.relPath)) : null;
  return <>
    <button ref={trigger} type="button" className="n-btn" disabled={disabled || !latest?.content.trim() || !!currentSaved}
      onClick={review}>{ro ? 'Salvează în Obsidian' : 'Save to Obsidian'}</button>
    {galaxy && saved && <span role="status">
      {ro ? 'Salvat' : 'Saved'} v{saved.version}: {saved.receipt.relPath} · <a href={galaxy}>
        {ro ? 'Deschide în Galaxy' : 'Open in Galaxy'}</a>
    </span>}
    {open && sameCard && snapshot && trigger.current && <ObsidianChatNote
      text={snapshot.content} initialTitle={snapshot.title} lang={ro ? 'ro' : 'en'} opener={trigger.current}
      isCurrent={() => !disabled && snapshot.boardId === boardId && snapshot.cardId === card.id}
      initialSubmission={submission} onSubmitted={setSubmission} onClose={() => setOpen(false)}
      onSaved={(receipt, target) => setSaved({ receipt, target, version: snapshot.version })} />}
  </>;
}
