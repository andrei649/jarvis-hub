import { appUrl } from './base-path';

export type WorkshopCardRef = { boardId: string; cardId: string; version: number };

export function savedWorkshopCard(value: unknown): WorkshopCardRef | undefined {
  if (!value || typeof value !== 'object') return;
  const { board_id, card_id, version } = value as Record<string, unknown>;
  const id = (v: unknown): v is string => typeof v === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(v);
  if (id(board_id) && id(card_id) && typeof version === 'number' && Number.isSafeInteger(version) && version > 0) {
    return { boardId: board_id, cardId: card_id, version };
  }
}

export function workshopCardHref(ref: WorkshopCardRef) {
  return appUrl('/v2/workshop#workshop-card=' + [ref.boardId, ref.cardId, ref.version].map(encodeURIComponent).join('/'));
}
