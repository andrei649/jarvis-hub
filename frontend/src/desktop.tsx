import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { apiGet } from './api/client';
import { readChatView } from './chat-window';
import { gatewayChannel } from './gateway';
import { defineStrings, fmt, pick } from './frame/strings';
import { TALK_STRINGS } from './home/talk/strings';
import { fmtTimeShort } from './primitives';
import { boardSources } from './board-sources';
import { cutOffReply, savedToolOutcomes } from './home/talk/tool-outcomes';
import { closeNotes, notifyOwner, noteWanted, onNotePrefs } from './notifications';
import type { SessionRecovery } from './session-recovery';
import { useAppearanceContext } from './theme/appearance-context';

type Action = 'show' | 'hide' | 'reset' | 'handoff' | 'drag' | 'resize';
type Capabilities = { compositor: string; positioning: boolean; alwaysOnTop: boolean };
function bridge() { return (window as any).__TAURI__?.core; }
export function isFloatingDesktop() { return !!bridge() && new URLSearchParams(window.location.search).get('desktop') === 'floating'; }
export function hasDesktopBridge() { return !!bridge(); }
/** The shell's one separate chat window, brought to the front. */
export async function showFloatingChat() { await bridge().invoke('desktop_action', { action: 'show' }); }
// H222: tell the shell's tray whether this window has Nerva listening (and active HUD
// language when known). Only a change is sent; a refused call is sent again next time.
let lastListening = '';
let lastListeningLang = '';
export function setDesktopListening(state: string, lang?: string) {
  const core = bridge();
  const normalizedLang = typeof lang === 'string' ? lang.trim() : '';
  if (!core || (state === lastListening && normalizedLang === lastListeningLang)) return;
  lastListening = state;
  lastListeningLang = normalizedLang;
  const payload = normalizedLang ? { state, lang: normalizedLang } : { state };
  Promise.resolve(core.invoke('desktop_listening', payload)).catch(() => { lastListening = ''; lastListeningLang = ''; });
}
export function notifyDesktopConversation() {
  if (!bridge() || typeof BroadcastChannel === 'undefined') return;
  const channel = new BroadcastChannel(gatewayChannel('nerva-desktop-conversation'));
  channel.postMessage('changed'); channel.close();
}
// Only invalidation crosses windows; credentials and messages stay in the existing
// same-origin client/server session. Cleanup prevents a slow read replacing a turn.
const noSelectedSession = () => null;
export function useDesktopConversation(setMessages: (messages: any[]) => void, busy: boolean, demo: boolean,
                                       selectedSessionId: () => string | null = noSelectedSession,
                                       recovery?: SessionRecovery,
                                       activityGeneration?: () => string | number,
                                       acceptsSnapshot?: (snapshot: any) => boolean,
                                       readSelected: (id:string) => Promise<unknown> = readChatView) {
  const sync = useRef({ busy, pending: false, generation: 0 });
  const resume = useRef<(() => void) | null>(null);
  useLayoutEffect(() => {
    sync.current.busy = busy;
    if (busy) sync.current.generation += 1;
  }, [busy]);
  useEffect(() => {
    if (!bridge() || demo) return;
    let active = true;
    const refresh = () => {
      // Keep one invalidation until an accepted read reconciles it. In particular,
      // a queued local turn cannot consume another window's completion while busy.
      sync.current.pending = true;
      if (sync.current.busy) return;
      const request = ++sync.current.generation;
      const selected = selectedSessionId();
      const capturedActivity = activityGeneration?.();
      const history = selected ? readSelected(selected) : apiGet('/memory', { admin: true });
      history.then((r: any) => {
        if (!active || sync.current.busy || request !== sync.current.generation ||
            selected !== selectedSessionId() ||
            (capturedActivity !== undefined && capturedActivity !== activityGeneration?.()) ||
            !Array.isArray(r?.turns) || (acceptsSnapshot && !acceptsSnapshot(r))) return;
        sync.current.pending = false;
        setMessages(r.turns.map((tn: any) => ({ role: tn.role === 'user' ? 'user' : 'agent', who: tn.agent_id || 'jarvis', role_label: '', text: tn.content, ts: fmtTimeShort(new Date(tn.timestamp || Date.now())),
          ...(tn.role === 'user' && !('foreign_origin' in tn) && !('tainted' in tn) ? {
            boardSources: boardSources(tn.board_sources),
            ...(cutOffReply(tn.interrupted_reply) ? { interruptedReply: cutOffReply(tn.interrupted_reply) } : {}),
            ...(tn.tool_outcomes ? { toolOutcomes: savedToolOutcomes(tn.tool_outcomes) } : {}),
          } : {}) })));
      }).catch((error: unknown) => {
        if (!selected || !recovery) return;
        void recovery.recover(selected, error, () => active && !sync.current.busy &&
          request === sync.current.generation && selected === selectedSessionId() &&
          (capturedActivity === undefined || capturedActivity === activityGeneration?.()))
          .then((healed) => {
            if (healed && active && request === sync.current.generation) sync.current.pending = false;
          });
      });
    };
    resume.current = () => { if (sync.current.pending) refresh(); };
    // Keep subscribers alive across busy changes so queued channel delivery is
    // not discarded by closing the channel during the busy-to-idle commit.
    const channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel(gatewayChannel('nerva-desktop-conversation'));
    if (channel) channel.onmessage = refresh;
    window.addEventListener('focus', refresh);
    window.addEventListener('nerva-desktop-handoff', refresh);
    resume.current();
    return () => {
      active = false; sync.current.generation += 1; resume.current = null;
      channel?.close(); window.removeEventListener('focus', refresh); window.removeEventListener('nerva-desktop-handoff', refresh);
    };
  }, [setMessages, demo, selectedSessionId, recovery, activityGeneration, acceptsSnapshot, readSelected]);
  useEffect(() => { if (!busy) resume.current?.(); }, [busy]);
}
/* The desktop controls' words, in the language the rest of their window speaks: the owner's, from
   App's appearance, which App also hands the floating window's page and Glance as their `lang`. The
   controls read it from App's AppearanceProvider (theme/CONTRACT.md §7), since neither the frame's
   foot nor the floating page passes it to them. "Open in app" is the conversation's own phrase for
   the same handoff (home/talk/strings.ts; the docket's line says it the same way), so one act reads
   the same everywhere. A refused action is shown in the bridge's own words. */
export const DESKTOP_STRINGS = defineStrings({
  en: {
    floatChat: 'Float chat',
    handle: 'NERVA · CHAT',
    move: 'Move floating chat',
    openInApp: TALK_STRINGS.en.openInApp,
    reset: 'Reset layout',
    hide: 'Hide chat',
    resize: 'Resize floating chat',
    compositor: '{compositor}: placement and topmost are controlled by your compositor.',
    compositorFallback: 'Placement and topmost are controlled by your compositor.',
    decisionTitle: 'Nerva needs a decision',
  },
  ro: {
    floatChat: 'Deschide conversația plutitoare',
    handle: 'NERVA · CONVERSAȚIE',
    move: 'Mută conversația plutitoare',
    openInApp: TALK_STRINGS.ro.openInApp,
    reset: 'Resetează poziția și mărimea',
    hide: 'Ascunde conversația',
    resize: 'Redimensionează conversația plutitoare',
    compositor: '{compositor}: poziția și afișarea deasupra celorlalte ferestre sunt controlate de compozitorul tău.',
    compositorFallback: 'Poziția și afișarea deasupra celorlalte ferestre sunt controlate de compozitorul tău.',
    decisionTitle: 'Nerva așteaptă o decizie',
  },
});

export function DesktopControls({ floating = false }: { floating?: boolean }) {
  // outside App's provider (a test that draws the controls alone) the words are English
  const appearance = useAppearanceContext();
  const s = pick(DESKTOP_STRINGS, appearance?.preferences.lang);
  const [error, setError] = useState('');
  const [caps, setCaps] = useState<Capabilities | null>(null);
  useEffect(() => { if (bridge() && floating) bridge().invoke('desktop_capabilities').then(setCaps).catch((e: unknown) => setError(String(e))); }, [floating]);
  if (!bridge()) return null;
  const act = (action: Action) => { setError(''); bridge().invoke('desktop_action', { action }).catch((e: unknown) => setError(e instanceof Error ? e.message : String(e))); };
  // The shell always names its compositor (Cocoa, Win32, Wayland or X11) and says placement and
  // topmost are out of its hands only under Wayland (desktop/src-tauri/src/main.rs Capabilities);
  // only a mock bridge that answers {} (the e2e specs' test bridge) leaves the name empty.
  const compositor = typeof caps?.compositor === 'string' ? caps.compositor.trim() : '';
  return <div className={floating ? 'desktop-controls floating-controls' : 'desktop-controls'}>
    {floating ? <>
      <button className="desktop-drag" aria-label={`${s.handle} — ${s.move}`} onMouseDown={(e) => { if (e.button === 0) act('drag'); }}>{s.handle}</button>
      <button onClick={() => act('handoff')}>{s.openInApp}</button>
      <button onClick={() => act('reset')}>{s.reset}</button>
      <button onClick={() => act('hide')}>{s.hide}</button>
      {caps && (!caps.positioning || !caps.alwaysOnTop) && <span role="status">{compositor ? fmt(s.compositor, { compositor }) : s.compositorFallback}</span>}
      <button className="desktop-resize" aria-label={s.resize} onMouseDown={(e) => { if (e.button === 0) act('resize'); }}><span aria-hidden="true">◢</span></button>
    </> : <button onClick={() => act('show')}>{s.floatChat}</button>}
    {error && <span role="alert">{error}</span>}
  </div>;
}
// H179: the shell's Quick Entry hotkey shows the floating chat and asks it to put the
// cursor in the composer. Nothing is sent: the owner types and presses Enter as usual.
export function useQuickEntryFocus() {
  useEffect(() => {
    if (!bridge()) return;
    const focus = () => { document.querySelector<HTMLInputElement>('[data-composer="1"]')?.focus(); };
    window.addEventListener('nerva-desktop-quick-entry', focus);
    return () => window.removeEventListener('nerva-desktop-quick-entry', focus);
  }, []);
}
// H181: the main HUD window watches the pending approvals it can already read and asks
// the shell for a native notification for each new one. In a browser it asks the browser
// instead, once the owner turned that on (notifications.ts). Either only says so; its
// click opens the Decision Inbox, where the owner decides on the normal card. Without
// an admin session (401/403) the watch stops: no credential, no notifications.
export const DECISION_POLL_MS = 20000;
export function useDesktopDecisionNotifications(enabled: boolean) {
  const appearance = useAppearanceContext();
  const titleRef = useRef(pick(DESKTOP_STRINGS, appearance?.preferences.lang).decisionTitle);
  titleRef.current = pick(DESKTOP_STRINGS, appearance?.preferences.lang).decisionTitle;
  const language = useRef(appearance?.preferences.lang ?? 'en');
  language.current = appearance?.preferences.lang ?? 'en';
  const inBrowser = useSyncExternalStore(onNotePrefs, () => noteWanted('approval'));
  useEffect(() => {
    const native = !!bridge();
    if (!enabled || !(native || inBrowser) || isFloatingDesktop()) return;
    let stopped = false;
    let seen: Set<string> | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const d = await apiGet<any>('/autonomy/approvals', { admin: true });
        const pending: any[] = Array.isArray(d?.pending) ? d.pending : [];
        if (stopped) return;
        if (seen === null) {
          // What was already waiting when the HUD opened is on the wall in front of the owner.
          seen = new Set(pending.map((task) => String(task?.id ?? '')));
        } else if (!native) {
          const waiting = new Set(pending.map((task) => Number(task?.id)));
          const fresh = pending.filter((task) => Number.isSafeInteger(task?.id) && task.id > 0 && !seen!.has(String(task.id)));
          for (const task of fresh) seen.add(String(task.id));
          void notifyOwner(fresh.map((task) => ({ kind: 'approval' as const, key: String(task.id), card: task.id })), language.current);
          // decided meanwhile, here or elsewhere: nothing waits behind that notification any more
          // (a full list is only the first hundred, so what it leaves out may still wait)
          if (pending.length < 100) void closeNotes((note) => note.open === 'decisions' && (note.card ? !waiting.has(note.card) : !waiting.size));
        } else {
          for (const task of pending) {
            const id = String(task?.id ?? '');
            if (!id || seen.has(id)) continue;
            seen.add(id);
            Promise.resolve(bridge()?.invoke('desktop_notify', {
              kind: 'approval', id, title: titleRef.current, body: String(task?.title || task?.kind || ''),
            })).catch(() => {});
          }
        }
      } catch (err: any) {
        if (err?.status === 401 || err?.status === 403) stopped = true;
      }
      if (!stopped) timer = setTimeout(poll, DECISION_POLL_MS);
    };
    void poll();
    return () => { stopped = true; if (timer) clearTimeout(timer); };
  }, [enabled, inBrowser]);
}
