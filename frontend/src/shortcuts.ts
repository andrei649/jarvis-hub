/* H209 — one registry for the HUD's keyboard shortcuts.

   Every shortcut the HUD answers is an action here (id, category, label, default chord,
   scope); app.tsx and the cinema overlay dispatch through `matchAction` instead of their
   own literal key maps, and the Keyboard Shortcuts panel (mod+/) lists, searches and
   rebinds them. An owner's rebinding is a per-viewer convenience kept in localStorage.

   Governance: no chord may reach an approval or a decision. An action whose id, category
   or label names one is refused when the registry is built, so a key can never approve,
   reject or decide anything — those stay a deliberate click on the card. */

import { say } from './romanian/words';
import { useCallback, useState } from 'react';

export type Scope = 'global' | 'cinema';
export type Category = 'Navigation' | 'View' | 'Composer' | 'Session';
export type ShortcutAction = {
  id: string;
  category: Category;
  label: string;
  chord: string;          // the default, e.g. "mod+k", "1", "`"
  scope: Scope;
  /** Works while typing in an input (only on a chord held with mod or alt). */
  inInputs?: boolean;
};

export const CATEGORIES: Category[] = ['Navigation', 'View', 'Composer', 'Session'];
export const STORAGE_KEY = 'hud.shortcuts';
/** An approval or decision is never a keyboard target. */
export const FORBIDDEN_TARGET = /(approv|decision|decide|reject|deny|accept|consent)/i;

// The number keys follow the masthead (PHASE_B_PLAN.md §3.6): the nine areas in order, then 0 for
// the conversation. The HUD v2 rail's `mode.autonomy` and `mode.comms` are gone (readOverrides
// drops a stored override for an id it no longer knows); both pages stay one click away in their
// contents columns and in Ctrl K.
const MODE_KEYS: [string, string, string][] = [
  ['1', 'cockpit', 'Home'], ['2', 'work', 'Work'], ['3', 'agents', 'Agents'],
  ['4', 'memory', 'Memory'], ['5', 'trust', 'Trust'], ['6', 'build', 'Build'],
  ['7', 'interop', 'Connect'], ['8', 'observe', 'Observe'], ['9', 'admin', 'Settings'], ['0', 'chat', 'Conversation'],
];

export function defineActions(actions: ShortcutAction[]): ShortcutAction[] {
  const seen = new Set<string>();
  for (const action of actions) {
    if (seen.has(action.id)) throw new Error(`duplicate shortcut action: ${action.id}`);
    seen.add(action.id);
    if (FORBIDDEN_TARGET.test(action.id) || FORBIDDEN_TARGET.test(action.category) || FORBIDDEN_TARGET.test(action.label)) {
      throw new Error(`a shortcut may not target an approval or decision: ${action.id}`);
    }
    if (!CATEGORIES.includes(action.category)) throw new Error(`unknown shortcut category: ${action.category}`);
    if (normalizeChord(action.chord) !== action.chord) throw new Error(`default chord not normal: ${action.chord}`);
  }
  return actions;
}

const modeActions = (modes: [string, string, string][]): ShortcutAction[] => modes.map(([key, mode, label]) => ({
  id: `mode.${mode}`, category: 'Navigation' as Category, get label() { return `Go to ${say(label)}`; }, chord: key, scope: 'global' as Scope,
}));

const SHARED_ACTIONS: ShortcutAction[] = [
  { id: 'view.cinema', category: 'View', label: 'Cinema mode', chord: 'm', scope: 'global' },
  { id: 'cinema.orb', category: 'View', label: 'Cinema: the voice orb', chord: 'o', scope: 'cinema' },
  { id: 'cinema.mesh', category: 'View', label: 'Cinema: the neural mesh', chord: 'n', scope: 'cinema' },
  { id: 'cinema.brain', category: 'View', label: 'Cinema: the briefing wall', chord: 'b', scope: 'cinema' },
  // Not a chord the desktop app takes from every program (Quick Entry, desktop/src-tauri/src/hotkey.rs).
  // A key pressed in a field stays the field's, so this one is not `inInputs` (talk-key.tsx).
  { id: 'voice.talk', category: 'Session', label: 'Talk: hold and speak', chord: 'mod+shift+m', scope: 'global' },
  { id: 'composer.focus', category: 'Composer', label: 'Focus the message box', chord: '/', scope: 'global' },
  { id: 'session.palette', category: 'Session', label: 'Command palette', chord: 'mod+k', scope: 'global', inInputs: true },
  { id: 'session.shortcuts', category: 'Session', label: 'Keyboard shortcuts', chord: 'mod+/', scope: 'global', inInputs: true },
  { id: 'session.screen', category: 'Session', label: 'Ask about the screen', chord: 'mod+shift+x', scope: 'global', inInputs: true },
  // The terminals (panels/terminal-requests.ts). The backtick with shift is a tilde on most keyboards. The last three
  // answer only on the terminal's page; elsewhere they stay the browser's, and some browsers keep Ctrl+Shift+W always.
  { id: 'terminal.toggle', category: 'Navigation', label: 'Terminal', chord: 'mod+`', scope: 'global', inInputs: true },
  { id: 'terminal.new', category: 'Session', label: 'New terminal', chord: 'mod+~', scope: 'global', inInputs: true },
  { id: 'terminal.previous', category: 'Session', label: 'Previous terminal', chord: 'mod+shift+arrowup', scope: 'global', inInputs: true },
  { id: 'terminal.next', category: 'Session', label: 'Next terminal', chord: 'mod+shift+arrowdown', scope: 'global', inInputs: true },
  { id: 'terminal.close', category: 'Session', label: 'Close the terminal', chord: 'mod+shift+w', scope: 'global', inInputs: true },
];

/** The registry (PHASE_B_PLAN.md §3.6): masthead order on 1–9, 0 the conversation;
 *  the backtick opens the sheet filtered to panels; a goes to Glance.
 *  No docket verb is ever registered here. */
export const ACTIONS: ShortcutAction[] = defineActions([
  ...modeActions(MODE_KEYS),
  { id: 'view.console', category: 'Navigation', label: 'Find a panel', chord: '`', scope: 'global' },
  { id: 'view.ambient', category: 'View', label: 'Glance', chord: 'a', scope: 'global' },
  ...SHARED_ACTIONS,
]);

// O(1) lookup index for shortcut actions to avoid O(N) array scans during hotkey handling and UI rendering
export const ACTIONS_MAP: Map<string, ShortcutAction> = new Map(ACTIONS.map((a) => [a.id, a]));

/** The defaults the owner set for every client on the hub (`voice.talk_key`, H532); '' is no key. A rebinding of
    this browser still wins. */
const published = new Map<string, string>();
export function publishDefault(id: string, chord: string): void {
  if (ACTIONS_MAP.has(id) && (chord === '' || acceptsChord(id, chord))) published.set(id, normalizeChord(chord));
  else published.delete(id);
}
const defaultChord = (action: ShortcutAction): string => published.get(action.id) ?? action.chord;

const MODIFIER_KEYS = new Set(['control', 'meta', 'alt', 'shift', 'os', 'altgraph', 'capslock', 'fn']);
const MODIFIER_NAMES = new Set([...MODIFIER_KEYS, 'mod', 'ctrl', 'cmd']);

/** A chord's parts, the key last; the "+" key stays one part ("mod++" is mod, then +). */
function splitChord(chord: string): string[] {
  const parts = chord.split('+');
  if (parts.length > 1 && parts[parts.length - 1] === '' && parts[parts.length - 2] === '') parts.splice(-2, 2, '+');
  return parts;
}

/** A chord in its one spelling: modifiers in the order mod, alt, shift, then the key.
    Space is spelled "space", so trimming can never turn it into no key at all. */
export function normalizeChord(raw: string): string {
  const parts = splitChord(String(raw || '').toLowerCase()).map((p) => (p && !p.trim() ? 'space' : p.trim()));
  const key = parts.pop() || '';
  const mods = new Set(parts.map((p) => (p === 'ctrl' || p === 'cmd' || p === 'meta' ? 'mod' : p)));
  const out = ['mod', 'alt', 'shift'].filter((m) => mods.has(m));
  return [...out, key].join('+');
}

/** The chord a key event spells, or null for a lone modifier. */
export function chordFromEvent(e: { key?: string; metaKey?: boolean; ctrlKey?: boolean; altKey?: boolean; shiftKey?: boolean }): string | null {
  const key = e.key === ' ' ? 'space' : String(e.key || '').toLowerCase();
  if (!key || MODIFIER_KEYS.has(key) || key === 'dead' || key === 'unidentified') return null;
  const mods: string[] = [];
  if (e.metaKey || e.ctrlKey) mods.push('mod');
  if (e.altKey) mods.push('alt');
  // A shifted symbol ("?", "~") already carries its shift; a letter or a named key does not.
  if (e.shiftKey && (key.length > 1 || /[a-z]/.test(key))) mods.push('shift');
  return [...mods, key].join('+');
}

export function displayChord(chord: string, mac = typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || '')): string {
  return splitChord(chord).map((p) => (p === 'mod' ? (mac ? '⌘' : 'Ctrl') : p === 'alt' ? (mac ? '⌥' : 'Alt')
    : p === 'shift' ? (mac ? '⇧' : 'Shift') : p === 'space' ? 'Space' : p.length === 1 ? p.toUpperCase() : p)).join(mac ? '' : '+');
}

/** Whether action *id* may answer *chord*: it must end in a real key, and an action that works
    while typing (inInputs) needs mod or alt held, so a letter typed into a field never fires it. */
export function acceptsChord(id: string, chord: string): boolean {
  const action = ACTIONS_MAP.get(id);
  const parts = splitChord(normalizeChord(chord));
  const key = parts.pop() || '';
  if (!action || !key || MODIFIER_NAMES.has(key)) return false;
  return !action.inInputs || parts.includes('mod') || parts.includes('alt');
}

/** Whether *b* answers while the focus is in an input or a textarea. */
export function firesInInputs(b: Binding): boolean {
  return !!b.inInputs && acceptsChord(b.id, b.current);
}

export type Overrides = Record<string, string>;

/** The owner's rebindings: known ids to normal chords; anything else is dropped. */
export function readOverrides(raw: unknown): Overrides {
  const out: Overrides = {};
  if (!raw || typeof raw !== 'object') return out;   // an array's indices are no action ids
  for (const [id, chord] of Object.entries(raw as Record<string, unknown>)) {
    if (!ACTIONS_MAP.has(id) || typeof chord !== 'string' || chord.length > 40 || !acceptsChord(id, chord)) continue;
    out[id] = normalizeChord(chord);
  }
  return out;
}

export function loadOverrides(storage: Storage | undefined = globalThis.localStorage): Overrides {
  try { return readOverrides(JSON.parse(storage?.getItem(STORAGE_KEY) || '{}')); } catch { return {}; }
}

export function saveOverrides(overrides: Overrides, storage: Storage | undefined = globalThis.localStorage): void {
  try {
    const clean = readOverrides(overrides);
    if (Object.keys(clean).length) storage?.setItem(STORAGE_KEY, JSON.stringify(clean));
    else storage?.removeItem(STORAGE_KEY);
  } catch { /* storage off: the change lasts this page */ }
}

/** The overrides one page dispatches and shows, kept in state so they hold with storage off. */
export function useShortcutOverrides(): [Overrides, (next: Overrides) => void] {
  const [overrides, setOverrides] = useState<Overrides>(() => loadOverrides());
  const change = useCallback((next: Overrides) => { setOverrides(next); saveOverrides(next); }, []);
  return [overrides, change];
}

export type Binding = ShortcutAction & { current: string; custom: boolean };

export function bindings(overrides: Overrides = {}): Binding[] {
  // Bolt Optimization: Use an indexed loop to construct bindings without callback closure allocations per invocation.
  const res: Binding[] = new Array(ACTIONS.length);
  for (let i = 0; i < ACTIONS.length; i++) {
    const a = ACTIONS[i];
    const usual = defaultChord(a), current = overrides[a.id] ?? usual;
    res[i] = { ...a, current, custom: current !== usual };
  }
  return res;
}

/** The other actions that answer *chord* (what the panel names as "Also bound to"). */
export function conflictsFor(id: string, chord: string, list: Binding[]): Binding[] {
  // Bolt Optimization: Single indexed loop avoids array filtering predicate closures during shortcut conflict checks.
  const res: Binding[] = [];
  for (let i = 0; i < list.length; i++) {
    const b = list[i];
    if (b.id !== id && b.current === chord) res.push(b);
  }
  return res;
}

/** The chord action *id* answers now, for a hint next to it. */
export function chordOf(overrides: Overrides, id: string): string {
  const action = ACTIONS_MAP.get(id);
  return overrides[id] ?? (action ? defaultChord(action) : '');
}

/** The action a key event triggers in *scope*: the first one bound to its chord. Shift+letter
    falls back to the bare letter, as these keys always did, unless shift+letter is bound itself. */
export function matchAction(e: Parameters<typeof chordFromEvent>[0], list: Binding[], scope: Scope): Binding | null {
  const chord = chordFromEvent(e);
  if (!chord) return null;
  // Bolt Optimization: Use indexed for loops instead of .find() predicate closures. This eliminates function closure
  // allocations on every keydown event fired in the application shell and cinema overlay (~0 allocations per keypress).
  for (let i = 0; i < list.length; i++) {
    const b = list[i];
    if (b.scope === scope && b.current === chord) return b;
  }
  if (/^shift\+[a-z]$/.test(chord)) {
    const fallback = chord.slice(6); // 'shift+'.length
    for (let i = 0; i < list.length; i++) {
      const b = list[i];
      if (b.scope === scope && b.current === fallback) return b;
    }
  }
  return null;
}

export function rebind(overrides: Overrides, id: string, chord: string): Overrides {
  const action = ACTIONS_MAP.get(id);
  if (!action || !acceptsChord(id, chord)) return overrides;
  const next = { ...overrides };
  const normal = normalizeChord(chord);
  if (normal === defaultChord(action)) delete next[id];
  else next[id] = normal;
  return next;
}

export function resetBinding(overrides: Overrides, id: string): Overrides {
  const next = { ...overrides };
  delete next[id];
  return next;
}

export function searchBindings(list: Binding[], query: string): Binding[] {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return list;
  // Bolt Optimization: Indexed loop avoids intermediate closure creation during shortcut search queries.
  const res: Binding[] = [];
  for (let i = 0; i < list.length; i++) {
    const b = list[i];
    if (
      b.label.toLowerCase().includes(q) ||
      b.category.toLowerCase().includes(q) ||
      b.id.includes(q) ||
      b.current === q ||
      displayChord(b.current, false).toLowerCase().includes(q)
    ) {
      res.push(b);
    }
  }
  return res;
}
