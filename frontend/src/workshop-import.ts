import { navigatePage } from './hud-routing';
import { historyOwnerKey } from './chat-history-search';
import type { WorkshopCardRef } from './workshop-card-ref';

type WorkshopImport = {
  id: string;
  fromChat?: boolean;
  source?: WorkshopCardRef;
  title: string;
  content: string;
  kind: 'markdown' | 'code' | 'data' | 'note';
};

// Keep unsaved source text in this tab's memory, out of URLs and browser storage.
let pending: WorkshopImport | null = null;
let sequence = 0;
let owner = '';

export function openWorkshopImport(draft: Omit<WorkshopImport, 'id'>): void {
  owner = draft.fromChat ? historyOwnerKey() : '';
  pending = { ...draft, id: String(++sequence) };
  navigatePage('/v2/workshop');
}

export function readWorkshopImport(): WorkshopImport | null {
  if (pending?.fromChat && owner !== historyOwnerKey()) clearWorkshopImport(pending.id);
  return pending;
}

export function editWorkshopImport(id: string, patch: Partial<Pick<WorkshopImport, 'title' | 'content'>>) {
  const current = readWorkshopImport();
  if (current?.id !== id) return null;
  pending = { ...current, ...patch };
  return pending;
}

export function clearWorkshopImport(id: string): void {
  if (pending?.id === id) { pending = null; owner = ''; }
}
