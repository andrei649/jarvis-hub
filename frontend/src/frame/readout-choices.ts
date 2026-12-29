/* H191 — which readouts the running foot shows. One entry per readout: its id, whether it is
   shown before the owner chooses, and the page that holds the detail. The owner's choice is kept
   in this browser and holds for every tab of it.

   `version` cannot be hidden: it also says that the page, the hub and the code on disk differ.
   The running head above the page (what leaves the machine, the microphone, the approval mode)
   is not in this list; it is shown at every width and nothing here changes it. */
import { useSyncExternalStore } from 'react';
import type { PageRef } from '../nav/areas';
import { pathOf } from '../nav/routes';

export const STORAGE_KEY = 'hud.readouts';

export const READOUT_IDS = ['agents', 'machine', 'channels', 'sessions', 'reply', 'context', 'chat-time',
  'next-job', 'webhooks', 'keys', 'interface', 'version'] as const;
export type ReadoutId = typeof READOUT_IDS[number];

export interface Readout { readonly id: ReadoutId; readonly shown: boolean; readonly fixed?: true; readonly page?: string }

const page = (kind: 'mode' | 'panel', id: string) => pathOf({ kind, id } as PageRef);
export const READOUTS: readonly Readout[] = [
  { id: 'agents', shown: true, page: page('mode', 'agents') },
  { id: 'machine', shown: true },
  { id: 'channels', shown: true, page: page('panel', 'channels-config') },
  { id: 'sessions', shown: true, page: page('panel', 'sessions') },
  { id: 'reply', shown: false, page: page('mode', 'chat') },
  { id: 'context', shown: false, page: page('mode', 'chat') },
  { id: 'chat-time', shown: false, page: page('mode', 'chat') },
  { id: 'next-job', shown: false, page: page('mode', 'jobs') },
  { id: 'webhooks', shown: false, page: page('panel', 'webhooks') },
  { id: 'keys', shown: true },
  { id: 'interface', shown: false },
  { id: 'version', shown: true, fixed: true },
];

/** The owner's explicit choices; a readout without one keeps its default. */
export type ReadoutChoices = Readonly<Partial<Record<ReadoutId, boolean>>>;

/** Known, hideable readouts with a yes or no; anything else in the browser's storage is dropped. */
export function readChoices(raw: string | null): ReadoutChoices {
  try {
    const found = JSON.parse(raw || '{}');
    if (!found || typeof found !== 'object') return {};
    return Object.fromEntries(READOUTS.flatMap((item) => (!item.fixed && typeof found[item.id] === 'boolean' ? [[item.id, found[item.id]]] : [])));
  } catch { return {}; }
}

// Set while the browser refuses to store: the choice then lasts as long as the page.
let unsaved: string | null = null;
let last: { raw: string | null; choices: ReadoutChoices } = { raw: null, choices: {} };
const listeners = new Set<() => void>();

function snapshot(): ReadoutChoices {
  let raw = unsaved;
  if (raw === null) try { raw = localStorage.getItem(STORAGE_KEY); } catch { /* storage off: the defaults */ }
  if (raw !== last.raw) last = { raw, choices: readChoices(raw) };
  return last.choices;
}

function subscribe(listener: () => void) {
  const changed = (event: StorageEvent) => { if (!event.key || event.key === STORAGE_KEY) listener(); };
  listeners.add(listener);
  window.addEventListener('storage', changed);   // another tab
  return () => { listeners.delete(listener); window.removeEventListener('storage', changed); };
}

/** Shows or hides one readout; `null` for all of them back to how they were at first. */
export function chooseReadout(id: ReadoutId | null, shown = true): void {
  const next = JSON.stringify(id === null ? {} : { ...snapshot(), [id]: shown });
  try {
    if (id === null) localStorage.removeItem(STORAGE_KEY); else localStorage.setItem(STORAGE_KEY, next);
    unsaved = null;
  } catch { unsaved = next; }
  for (const listener of [...listeners]) listener();
}

export function useReadoutChoices(): ReadoutChoices { return useSyncExternalStore(subscribe, snapshot, snapshot); }

export const isShown = (item: Readout, choices: ReadoutChoices): boolean => item.fixed || (choices[item.id] ?? item.shown);
