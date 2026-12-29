/* Deleting a room from this hub: a room this hub holds, or the copy it keeps of another hub's
   room. The words say which of the two goes, and the owner types DELETE for either. */
import React from 'react';
import { apiDelete } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { refusalReason } from '../panel-kit';

export function DeleteRoom({ room, role, onDeleted, onRefused }: {
  room: string; role?: string; onDeleted: () => void; onRefused: (why: string) => void;
}) {
  const held = !role || role === 'owner';
  return <ConfirmAction key={room} tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} phrase="DELETE" repeatConfirms={false}
    label={held ? 'delete the room…' : 'delete the copy…'} armedLabel="delete"
    prompt={held ? 'All messages of this room are deleted for good. Type DELETE' : 'The copy here is deleted, with anything only this hub has of the room. Type DELETE'}
    onConfirm={() => apiDelete(`/api/rooms/${encodeURIComponent(room)}`, { admin: true })
      .then(() => { onDeleted(); return true; })
      .catch((err: any) => { onRefused(refusalReason(err, String(err?.status || 'error'))); return false; })} />;
}
