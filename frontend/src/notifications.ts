/* H181 — the browser's own notifications, whose click comes back to the right place once.

   A page says what happened in its conversation while the owner looked elsewhere: a reply is ready or
   failed, Nerva asks something, an action waits for a decision. The service worker (public/sw-v2.js)
   shows it and handles the click, because the page that raised it may be closed by then. It asks the
   open pages which of them shows the conversation, brings that one forward and opens a new window
   only when none does.

   A notification only opens. It never approves, denies or sends anything, and its text names no
   conversation, request or message, because a lock screen shows it to anyone. Off until the owner
   turns it on in this browser (panels/notification-settings.tsx). The desktop shell shows its own
   (desktop.tsx), so nothing here runs inside it. */
import { appUrl } from './base-path';
import { currentGateway } from './gateway';
import { defineStrings, fmt, pick } from './frame/strings';

export const NOTE_KINDS = ['approval', 'input', 'finished', 'failed'] as const;
export type NoteKind = typeof NOTE_KINDS[number];
export type NotePrefs = { on: boolean; sound: boolean } & Record<NoteKind, boolean>;
export type NoteSubject = {
  kind: NoteKind;
  /** What makes it this event: said once, by whichever window sees it first. */
  key: string;
  session?: string | null;
  instance?: string | null;
  /** The Decisions card; an approval without one opens the list. */
  card?: number | null;
  /** How many decisions one notification stands for. */
  count?: number;
};
/** Where a click goes, as the service worker hands it to a page. */
export type NoteTarget = { open: 'chat' | 'decisions' | 'settings'; nonce: string; from: string; hub: string;
  session?: string; instance?: string; card?: number };

const PREFS_KEY = 'hud.notifications', PREFS_EVENT = 'nerva:notifications';
const SAID_KEY = 'hud.notifications.said', SAID_MAX = 200, SAID_MS = 24 * 60 * 60_000;
const OFF: NotePrefs = { on: false, sound: true, approval: true, input: true, finished: true, failed: true };

const random = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
/** This page, for a click on something that only it can show. */
let page = '';
export const thisPage = () => (page ||= random());

export const NOTE_STRINGS = defineStrings({
  en: {
    approval: 'Nerva needs a decision', approvals: 'Nerva needs {count} decisions', approvalBody: 'Open it to read the request and decide there.',
    input: 'Nerva has a question', inputBody: 'The reply waits for your answer.',
    finished: 'A reply is ready', finishedBody: 'Open the conversation to read it.',
    failed: 'A reply did not finish', failedBody: 'Open the conversation to see what happened.',
    test: 'Notifications work', testBody: 'A click brings you back to this page.',
    review: 'Review in Nerva', chat: 'Open the conversation', settings: 'Open Nerva',
  },
  ro: {
    approval: 'Nerva așteaptă o decizie', approvals: 'Nerva așteaptă {count} decizii', approvalBody: 'Deschide cererea ca să o citești și decide acolo.',
    input: 'Nerva are o întrebare', inputBody: 'Răspunsul așteaptă ce spui tu.',
    finished: 'Un răspuns este gata', finishedBody: 'Deschide conversația ca să îl citești.',
    failed: 'Un răspuns nu s-a terminat', failedBody: 'Deschide conversația ca să vezi ce s-a întâmplat.',
    test: 'Notificările funcționează', testBody: 'Un clic te aduce înapoi la această pagină.',
    review: 'Verifică în Nerva', chat: 'Deschide conversația', settings: 'Deschide Nerva',
  },
});

export function readNotePrefs(): NotePrefs {
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) || '{}');
    return Object.fromEntries(Object.entries(OFF).map(([name, value]) =>
      [name, typeof saved?.[name] === 'boolean' ? saved[name] : value])) as NotePrefs;
  } catch { return { ...OFF }; }
}
/** False when this browser keeps no settings: the choice then does not hold. */
export function saveNotePrefs(prefs: NotePrefs): boolean {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { return false; }
  window.dispatchEvent(new Event(PREFS_EVENT));
  return true;
}
export function onNotePrefs(changed: () => void): () => void {
  window.addEventListener(PREFS_EVENT, changed);
  window.addEventListener('storage', changed);
  return () => { window.removeEventListener(PREFS_EVENT, changed); window.removeEventListener('storage', changed); };
}

export type NoteSupport = 'ready' | 'shell' | 'insecure' | 'missing' | 'blocked' | 'ask';
/** Whether this browser can show one, and if not, why. */
export function noteSupport(): NoteSupport {
  if ((window as any).__TAURI__?.core) return 'shell';
  if (!window.isSecureContext) return 'insecure';
  if (typeof Notification === 'undefined' || !('serviceWorker' in navigator) || !navigator.locks) return 'missing';
  return Notification.permission === 'granted' ? 'ready' : Notification.permission === 'denied' ? 'blocked' : 'ask';
}
/** Whether this kind is wanted here and can be shown. */
export const noteWanted = (kind: NoteKind, prefs = readNotePrefs()) => prefs.on && prefs[kind] && noteSupport() === 'ready';

const registration = () => navigator.serviceWorker.getRegistration(appUrl('/'));
export const lookingAway = () => document.visibilityState === 'hidden' || !document.hasFocus();

/** What was said in the last day, by every window of this browser. */
function said(): Array<[string, number]> {
  try {
    const rows = JSON.parse(localStorage.getItem(SAID_KEY) || '[]');
    return (Array.isArray(rows) ? rows : []).filter(row => Array.isArray(row) && typeof row[0] === 'string' && Date.now() - row[1] < SAID_MS);
  } catch { return []; }
}
function remember(keys: string[]): void {
  try { localStorage.setItem(SAID_KEY, JSON.stringify([...said(), ...keys.map(key => [key, Date.now()])].slice(-SAID_MAX))); }
  catch { /* the notification's tag still replaces a repeated one */ }
}

async function show(title: string, body: string, tag: string, target: Omit<NoteTarget, 'nonce' | 'from' | 'hub'>,
  actions: Array<{ action: string; title: string }>): Promise<boolean> {
  const worker = await registration();
  if (!worker?.active) return false;
  await worker.showNotification(title, { body, tag, renotify: true, silent: !readNotePrefs().sound, actions,
    data: { ...target, nonce: random(), from: thisPage(), hub: currentGateway()?.id ?? '' } } as NotificationOptions);
  return true;
}

/** Says it once in this browser. True when it is on the screen or was said before; false when it was
 *  not shown (turned off, not allowed, the owner is looking at this page, or the browser refused). */
export async function notifyOwner(subject: NoteSubject | NoteSubject[], lang: string): Promise<boolean> {
  const all = (Array.isArray(subject) ? subject : [subject]).filter(item => noteWanted(item.kind));
  if (!all.length || !lookingAway()) return false;
  const s = pick(NOTE_STRINGS, lang);
  try {
    // Two windows can see the same decision at the same moment: one of them says it.
    return await navigator.locks.request('nerva-notify:' + (currentGateway()?.id ?? ''), async () => {
      const known = new Set(said().map(([key]) => key));
      const fresh = all.filter(item => !known.has(`${item.kind}:${item.key}`));
      if (!fresh.length) return true;
      const [{ kind, session, instance, card }] = fresh, several = fresh.length > 1;
      const chat = session && !several ? { session, ...(instance ? { instance } : {}) } : {};
      const shown = kind === 'approval'
        ? await show(several ? fmt(s.approvals, { count: fresh.length }) : s.approval, s.approvalBody,
          several ? 'nerva:decisions' : `nerva:decision:${card ?? ''}`,
          { open: 'decisions', ...(card && !several ? { card } : {}), ...chat },
          [{ action: 'review', title: s.review }, ...(session && !several ? [{ action: 'chat', title: s.chat }] : [])])
        : await show(s[kind], s[`${kind}Body`], `nerva:chat:${session ?? thisPage()}`, { open: 'chat', ...chat }, [{ action: 'chat', title: s.chat }]);
      if (shown) remember(fresh.map(item => `${item.kind}:${item.key}`));
      return shown;
    });
  } catch { return false; }
}

/** The settings page's test: shown whatever has the owner's attention, and again on every press. */
export async function testNotification(lang: string): Promise<boolean> {
  if (noteSupport() !== 'ready') return false;
  const s = pick(NOTE_STRINGS, lang);
  try { return await show(s.test, s.testBody, 'nerva:test', { open: 'settings' }, [{ action: 'settings', title: s.settings }]); }
  catch { return false; }
}

/** Takes back the notifications that no longer say anything new. */
export async function closeNotes(over: (target: NoteTarget) => boolean): Promise<void> {
  if (noteSupport() !== 'ready') return;
  try {
    const hub = currentGateway()?.id ?? '';
    for (const note of await (await registration())?.getNotifications() ?? [])
      if (note.data?.nonce && note.data.hub === hub && over(note.data)) note.close();
  } catch { /* they stay until the owner closes them */ }
}

/** Answers the service worker. `rank`: 2 shows the target now, 1 can show it without losing anything,
 *  0 cannot. `go` brings this page to it; the same click arrives here at most once. */
export function followNotes(rank: (target: NoteTarget) => 0 | 1 | 2, go: (target: NoteTarget) => void): () => void {
  if (noteSupport() === 'shell' || !('serviceWorker' in navigator)) return () => {};
  const followed = new Set<string>();
  const hear = (event: MessageEvent) => {
    const { type, target } = event.data ?? {};
    if (type === 'notification-seek') {
      event.ports[0]?.postMessage(target.hub === (currentGateway()?.id ?? '') ? rank(target) : 0);
    } else if (type === 'notification-go' && !followed.has(target.nonce)) {
      followed.add(target.nonce);
      go(target);
    }
  };
  navigator.serviceWorker.addEventListener('message', hear);
  navigator.serviceWorker.startMessages?.();
  return () => navigator.serviceWorker.removeEventListener('message', hear);
}
