/* H218 — the Decision Inbox's view of a request to erase the kept copies of deleted chats:
   which chats, how many copies, and what cannot be done after. The hub writes the card and
   compares the copies again before it erases them. */
import React from 'react';
import { useRomanian } from '../page-lang';

export const ERASE_CHATS_KIND = 'session.purge';

export function ErasedChats({ task }: { task: any }) {
  const ro = useRomanian();
  const card = task?.payload?.preview;
  const titles: unknown[] = Array.isArray(card?.titles) ? card.titles : [];
  return <div role="region" aria-label={ro ? 'Conversațiile șterse care dispar definitiv' : 'Deleted chats to erase'} style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>
    {!titles.length ? <p role="alert">{ro ? 'Cererea nu spune ce conversații șterge definitiv. Nu o aproba.' : 'This request does not say which chats it erases. Do not approve it.'}</p> : <>
      <div>{ro ? `conversații șterse: ${card.chats}, copii păstrate: ${card.copies} (${card.set})`
        : `${card.chats} deleted ${card.chats === 1 ? 'chat' : 'chats'}, ${card.copies} kept ${card.copies === 1 ? 'copy' : 'copies'} (${card.set})`}</div>
      <ul style={{ maxHeight: 240, overflow: 'auto', margin: '4px 0', paddingLeft: 16 }}>{titles.map((title, i) => <li key={i}>{String(title)}</li>)}</ul>
      <div style={{ color: 'var(--amber)' }}>{String(card.after || '')}</div>
    </>}
  </div>;
}
