import { SAFE_MODE_OFF } from './safe-mode-banner';
import { usePower } from './power-chip';
import { usePressure } from './pressure-banner';
import {describeImages,descriptionFor,isSavedQuestion,keptVisionAnswer,restoreVisionTurn,visionRequest} from './vision-turn';
import { say, usePageLanguage } from './romanian/words';
import type {VisionDraft} from './composer-images';
import type {FileReference} from './composer-files';
import type { components } from './api/schema.gen';
import { useAppearance, type AppearanceKey } from './appearance';
import { AppearanceProvider, type AppearanceApi } from './theme/appearance-context';
import { askToInstallTheme, askToReset, lookInUse, ownThemeInUse } from './theme/own-theme';
import { applyAppearanceToDocument, readPrefersDark, subscribePrefersDark } from './theme/apply';
import { resolveScheme, themeById, type SchemePreference } from './theme/registry';
/* HUD v2 · APP ROOT — the Ledger frame (docs/design/hud-next/PHASE_B_PLAN.md §2.1). Every route is a
   page inside the Frame (masthead, running head, notices, the page, running foot); Glance is drawn
   full screen; the floating desktop window is the conversation page's floating variant. App owns
   the conversation, the loader and the hub snapshot, and hands them to the pages. */
import React, { useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo, lazy } from 'react';
import { V2, restoreDemoCorpora } from './data';
import { localityFigure } from './locality';
import { useClock, fmtTimeShort, Icon, ICONS } from './primitives';
import { setClockLanguage } from './clock';
import { CinemaMesh } from './shell';
import { approvalIds, mergeToolEvent } from './turn-tools';
import { fileNotes, replyFiles } from './home/talk/ReplyFiles';
import { bindings as shortcutBindings, firesInInputs, matchAction, publishDefault, useShortcutOverrides } from './shortcuts';
import { TALK, TalkNote, useTalkKey } from './talk-key';
import { askTerminal } from './panels/terminal-requests';
import { ShortcutsPanel } from './shortcuts-panel';
import { ScreenAskBox, useScreenAsk } from './screen-ask';
import { PointerOverlay } from './pointer';
import { PetCompanionOverlay, type AgentPetState } from './panels/pets';
import { historySourceLabel, type HistoryReference } from './chat-history-search';
import { useVoice } from './voice';
import { noticeMessages } from './turn-notices';
import { HistoryRecovery, historyProblem, useHistoryRecovery } from './home/talk/HistoryRecovery';
import { toolActivity, turnOutcome, type TurnOutcome } from './turn-outcome';
import { mergeTurnEvent, savedTurnEvents, turnEventWords } from './home/talk/turn-events';
import { createLatestRefreshRunner, loadJarvisData } from './api/loaders';
import { startRefreshLoop } from './api/refresh-loop';
import { PREVIEW_MODE_LIVE_KEYS, useLiveModes } from './api/live';
import { postStream, postReconnectStream, type ReconnectEnd, apiGet, apiPost, apiFetchOnce, getToken, getAdminToken } from './api/client';
import type { CloudHistoryPreview, CloudHistorySend } from './cloud-history';
import type { TurnModel } from './composer-model';
import { csrfToken, isNetworkedOrigin, loadOwnerSession, onOwnerSession, ownerSession } from './api/owner-session';
import { pendingQuestion, PendingQuestion, type Question, type QuestionAnswer } from './pending-question';
import type { ReturnChat } from './workshop-studio/chat-return';
import type { WorkshopRef } from './workshop-projects';
import { savedWorkshopCard, type WorkshopCardRef } from './workshop-card-ref';
import type { BoardReference, BoardResultRef } from './composer-board-result';
import { boardSources } from './board-sources';
import { cutOffReply, savedToolOutcomes } from './home/talk/tool-outcomes';
import { initAnalytics, trackPageview } from './analytics';
import { useDemoMode } from './demo-mode';
import { hasDesktopBridge, notifyDesktopConversation, showFloatingChat, useDesktopConversation, useDesktopDecisionNotifications, useQuickEntryFocus } from './desktop';
import { useListeningIndicator } from './listening';
import { MicrophoneBar } from './frame/MicrophoneBar';
import { SessionRecovery } from './session-recovery';
import { ChatSessionDialog, type ChatCommand } from './chat-session-dialog';
import { plainWords } from './home/talk/HeldEdit';
import { useHeldOnHub } from './home/talk/held-on-hub';
import { HubRefusal, postStop, stopWhenBack } from './stop-turn';
import { onComposerLine } from './composer-line';
import { CHAT_RECIPIENT_KEY, CHAT_SESSION_KEY, endPopout, hadChat, isPopout, noteChatOwner, readChatView, savedCutOff, savedReconnect, saveCutOff, saveReconnect, saveSelection, sessionChange, startsNewChat, windowInstance, windowCommand } from './chat-window';
import { floatingChat, popOutChat, popoutProblem, receivePopout, type PopoutProblem } from './chat-popout';
import { chatIsMissing, watchChat } from './session-presence';
import { claimChat, type ChatClaim, type Ownership } from './chat-ownership';
import { liveReplies, withLiveReplies, type LiveReply } from './live-replies';
import { modelCalls, replyUsage } from './model-call-provenance';
import { selectableChatAgents } from './chat-routing-policy';
import { isLocalOnlyAgent } from './signals/agents-policy';

import { shouldShowFirstRun, FIRST_RUN_DISMISS_KEY } from './onboarding-state';
import { closeNotes, followNotes, lookingAway, notifyOwner, thisPage, type NoteKind } from './notifications';
import { DECISIONS_PATH, openDecisionsCard } from './docket/links';
import { chatHref, readChatAddress, type ChatAddressProblem } from './chat-address';
import { useCinemaAddress, openHudHref, pageHref, replaceHudHref, useHudRoute, navigateHud, navigatePage, closeHudOverlay, type HudRoute } from './hud-routing';
import type { HudMode } from './hud-modes';
import { RouteBoundary } from './route-boundary';
import { keepUnsent, type Unsent } from './crash-recovery';
import { Frame } from './frame/Frame';
import { AreaPage, SlotNote } from './frame/AreaPage';
import { ModePage } from './frame/ModePage';
import { PanelPage } from './frame/PanelPage';
import { SettingsScope } from './frame/SettingsScope';
import { Notices } from './frame/Notices';
import { ChatEdits } from './frame/ChatEdits';
import { useFrameAttention } from './frame/attention';
import { hubReading, hubSnapshotFrom, hubWithLocality, initialHubSnapshot, type FirstRunNotice, type FrameNavigation, type HubLoaderData } from './frame/types';
import { fmt, langOf, pick, type Lang } from './frame/strings';
import { Home } from './home/Home';
import { ChatPage } from './home/ChatPage';
import type { ComposerDraft, HeldFollowup, RecipientHold, RecipientRefusal, RecipientSwitch, RecipientSwitchDropped, TalkInput } from './home/talk/types';
import { recipientChoosable, rosterServed, switchStanding } from './home/talk/RecipientPicker';
import { DOCKET_FEED_PATH } from './docket/types';
import { AllPages } from './nav/AllPages';
import { CommandSheet } from './nav/CommandSheet';
import type { EntityTarget } from './nav/entities';
import type { SheetActions } from './nav/commands';
import type { SheetFilter } from './nav/pickers';
import { pageForRoute, type RoutePage } from './nav/routes';
import { refreshPolled } from './signals/poll';
import type { HubSnapshot, TabTurn } from './signals/types';

type ChatAttachment = components['schemas']['ChatAttachment'] | FileReference;
const passages = (items?: ChatAttachment[]) => items?.filter(item => 'text' in item) ?? [];
const keptFiles = (items?: ChatAttachment[]) => items?.flatMap(item => 'kept' in item ? [item.kept] : []) ?? [];
type HistorySend = { reference: HistoryReference; role: 'user' | 'assistant'; onResult: (ok: boolean, reason?: string) => void };
type BoardSend = { boardReferences: BoardReference[]; allowBoardCloud: boolean };

const AgentsMode = lazy(() => import('./modes').then(m => ({ default: m.AgentsMode })));
const Dossier = lazy(() => import('./modes').then(m => ({ default: m.Dossier })));
const MemoryMode = lazy(() => import('./modes').then(m => ({ default: m.MemoryMode })));
const JobsWorkspace = lazy(() => import('./panels/jobs').then(m => ({ default: m.JobsWorkspace })));
const AutonomyMode = lazy(() => import('./modes2').then(m => ({ default: m.AutonomyMode })));
const BuildMode = lazy(() => import('./modes2').then(m => ({ default: m.BuildMode })));
const ObserveMode = lazy(() => import('./modes2').then(m => ({ default: m.ObserveMode })));
const InteropMode = lazy(() => import('./modes2').then(m => ({ default: m.InteropMode })));
const CommsMode = lazy(() => import('./modes3').then(m => ({ default: m.CommsMode })));
const AdminMode = lazy(() => import('./modes3').then(m => ({ default: m.AdminMode })));
const FinanceMode = lazy(() => import('./modes4').then(m => ({ default: m.FinanceMode })));
const HealthMode = lazy(() => import('./modes4').then(m => ({ default: m.HealthMode })));
const KnowledgeMode = lazy(() => import('./modes4').then(m => ({ default: m.KnowledgeMode })));
const FamilyMode = lazy(() => import('./modes4').then(m => ({ default: m.FamilyMode })));
const FirstRunGate = lazy(() => import('./gap').then(m => ({ default: m.FirstRunGate })));
const ProjectsMode = lazy(() => import('./gap').then(m => ({ default: m.ProjectsMode })));
// The Ledger frame's own pages (PHASE_B_PLAN.md §6), loaded when their route is first visited.
const WorkOverview = lazy(() => import('./pages/WorkOverview').then(m => ({ default: m.WorkOverview })));
const Timeline = lazy(() => import('./pages/Timeline').then(m => ({ default: m.Timeline })));
const TrustOverview = lazy(() => import('./pages/TrustOverview').then(m => ({ default: m.TrustOverview })));
const ArtifactsPage = lazy(() => import('./pages/ArtifactsPage').then(m => ({ default: m.ArtifactsPage })));
const WorkshopPage = lazy(() => import('./pages/WorkshopPage').then(m => ({ default: m.WorkshopPage })));
const Glance = lazy(() => import('./pages/Glance').then(m => ({ default: m.Glance })));
/** The Ledger frame moves between pages with hud-routing's own functions. */
const FRAME_NAVIGATION: FrameNavigation = { navigate: navigateHud, closeOverlay: closeHudOverlay };
const HOME_PATH = '/v2/cockpit';
/** Settings › Personalisation (the Console panel `appearance`). */
const PERSONALISATION_PATH = '/v2/console/appearance';
/** The audit chain's verdict as signals/hooks.ts useAuditVerify reads it ("Verify the record again"). */
const AUDIT_VERIFY_PATH = '/api/security/audit/verify';

const recipientPrincipal = () => JSON.stringify([getToken(), getAdminToken(), ownerSession()?.signed_in ? csrfToken() : '']);
/** The owner's choice of recipient, kept for this tab; `name` is the display name the hub's roster
 *  gave the agent when it was chosen (a choice refused after a reload names the agent as the owner
 *  knew it, not by its id). */
type SavedRecipient = { agent: string; name?: string; session: string | null; credential: string };
function savedRecipient(): SavedRecipient | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(CHAT_RECIPIENT_KEY) || 'null');
    return value && typeof value.agent === 'string' && typeof value.credential === 'string'
      && (value.session === null || typeof value.session === 'string')
      && (value.name === undefined || typeof value.name === 'string') ? value : null;
  } catch { return null; }
}
async function recipientCredential(): Promise<string> {
  if (isNetworkedOrigin() && !getToken() && !ownerSession()) await loadOwnerSession();
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(recipientPrincipal()));
  return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
}
/** Notes the display name the hub's roster gives each agent it served (rows from GET /api/agents). */
function noteRosterNames(names: Map<string, string>, agents: readonly any[] | undefined): void {
  for (const agent of agents || []) {
    if (agent && agent.rosterSource === 'api' && typeof agent.id === 'string' && typeof agent.name === 'string' && agent.name.trim()) {
      names.set(agent.id, agent.name.trim());
    }
  }
}
function savedChatSession(): string | null {
  try { return sessionStorage.getItem(CHAT_SESSION_KEY); } catch { return null; }
}
/** The conversation this window opens on: the one its address names (H129), else the one it last had. */
function firstChatSession(floating: boolean): string | null {
  const address = floating ? null : readChatAddress();
  return address?.session || savedChatSession();
}
export function visibleTurns(turns: any[]): any[] {
  return turns.map((tn: any) => {
    const ts = fmtTimeShort(new Date(tn.timestamp || Date.now()));
    const calls = tn.role === 'assistant' ? modelCalls(tn.model_calls) : [];
    const activity = tn.role === 'assistant' && !('foreign_origin' in tn) && !('tainted' in tn)
      && typeof tn.agent_id === 'string' && tn.agent_id.trim()
      ? toolActivity(tn.tool_activity) : null;
    const files = tn.role === 'assistant' ? replyFiles(tn.attachments) : [];
    const notes = tn.role === 'assistant' ? fileNotes(tn.attachment_notes) : [];
    const ownerTurn = tn.role === 'user' && !('foreign_origin' in tn) && !('tainted' in tn);
    const interruptedReply = ownerTurn ? cutOffReply(tn.interrupted_reply) : null;
    const toolOutcomes = ownerTurn ? savedToolOutcomes(tn.tool_outcomes) : [];
    const source = ownerTurn ? historySourceLabel(tn.history_source) : null;
    const workshop = ownerTurn ? savedWorkshopCard(tn.workshop_source) : undefined;
    const events = savedTurnEvents(tn.events);
    const steps = { ...(typeof tn.exchange === 'string' && !('foreign_origin' in tn) ? { exchange: tn.exchange } : {}),
      ...(events.length ? { events, ...(Number.isSafeInteger(tn.events_left_out) ? { eventsLeftOut: tn.events_left_out } : {}) } : {}) };
    return tn.role === 'user'
      ? { role: 'user', text: tn.content, ts, ...(source ? { attachmentNames: [source] } : {}),
        ...(workshop ? { workshopCard: workshop } : {}), ...(ownerTurn ? { boardSources: boardSources(tn.board_sources) } : {}),
        ...(interruptedReply ? { interruptedReply } : {}), ...(toolOutcomes.length ? { toolOutcomes } : {}), ...steps }
      : restoreVisionTurn(tn,ts) || { role: 'agent', who: tn.agent_id || 'jarvis', role_label: '', text: tn.content, ts,
        _unattributed: tn.role !== 'assistant' || typeof tn.agent_id !== 'string' || !tn.agent_id.trim(),
        ...(calls.length ? { prov: { models: calls },
          replyUsage: !('foreign_origin' in tn) && !('tainted' in tn) ? replyUsage(tn.reply_usage) : undefined } : {}),
        ...(activity ? { toolActivity: activity } : {}),
        ...(files.length ? { files } : {}), ...(notes.length ? { fileNotes: notes } : {}), ...steps };
  });
}

type GuidanceTurn = {
  id: number; agent: string; session: string | null; instance: string | null; samePrincipal: () => boolean;
  end?: { queue?: string; consumed?: number };
};

function consumedGuidance(turn: GuidanceTurn, item: HeldFollowup) {
  const { queue, position = 0 } = item.guidance || {};
  const consumed = turn.end?.consumed ?? 0;
  return item.originTurn === turn.id && typeof queue === 'string' && !!queue && turn.end?.queue === queue &&
    Number.isSafeInteger(position) && Number.isSafeInteger(consumed) && position > 0 && position <= consumed;
}

function App({ floating = false }: {
  /** The 420 × 620 desktop window (main.tsx, `?desktop=floating` with the native bridge). */
  floating?: boolean;
} = {}) {
  const appearance = useAppearance();
  const { density, layout, scanline, dotgrid, accent } = appearance.preferences;
  // The look on screen: the owner's own theme lies over one of them (theme/own-theme.ts).
  const own = ownThemeInUse(appearance.preferences, appearance.theme);
  const lookTheme = lookInUse(appearance.preferences, appearance.theme);
  const look: string = own?.base ?? appearance.preferences.look;
  const schemePreference = appearance.preferences.scheme as SchemePreference;
  const motion = appearance.motion;
  // Theme contract v1 §7: `scheme: system` follows the OS colour scheme live; the resolved scheme
  // (never `system`) goes on .hud-root and, with the other axes, on <html> where the themes select.
  // The OS reading is followed whatever the scheme, so the first frame after choosing System is
  // already right even when the OS changed while Dark or Light was chosen.
  const [prefersDark, setPrefersDark] = useState(readPrefersDark);
  useEffect(() => {
    setPrefersDark(readPrefersDark());
    return subscribePrefersDark(setPrefersDark);
  }, []);
  const scheme = resolveScheme(lookTheme, schemePreference, prefersDark);
  useLayoutEffect(() => {
    applyAppearanceToDocument({ ...appearance.preferences, motion }, prefersDark, appearance.theme);
  }, [appearance.preferences, appearance.theme, motion, prefersDark]);
  // One owner instance (§7): every component reads and changes appearance through this provider.
  // The shared API takes a plain string key; useAppearance ignores one outside the fixed fields.
  const appearanceApi = useMemo<AppearanceApi>(() => ({
    preferences: appearance.preferences, status: appearance.status,
    setPreference: (key: string, value: string) => appearance.setPreference(key as AppearanceKey, value),
    error: appearance.error, retry: appearance.retry, motion: appearance.motion,
    resetLook: appearance.resetLook, pinned: appearance.pinned,
    theme: appearance.theme, saveTheme: appearance.saveTheme, deleteTheme: appearance.deleteTheme,
    themes: appearance.themes, useTheme: appearance.useTheme, installTheme: appearance.installTheme, removeTheme: appearance.removeTheme,
  }), [appearance.resetLook, appearance.pinned, appearance.theme, appearance.saveTheme, appearance.deleteTheme, appearance.themes, appearance.useTheme, appearance.installTheme, appearance.removeTheme, appearance.preferences, appearance.setPreference, appearance.status, appearance.error, appearance.retry, appearance.motion]);
  const setLook = useCallback((value: string) => appearance.setPreference('look', value), [appearance.setPreference]);
  const setScheme = useCallback((value: string) => appearance.setPreference('scheme', value), [appearance.setPreference]);
  const setDensity = useCallback((value: string) => appearance.setPreference('density', value), [appearance.setPreference]);
  const setLayout = useCallback((value: string) => appearance.setPreference('layout', value), [appearance.setPreference]);
  // The one shown last comes back without the hub; another one is the hub's to put on the page.
  const lastShown = appearance.theme?.id;
  const showKept = useCallback((id: string) => {
    if (id === lastShown) appearance.setPreference('own_theme', 'on');
    else void appearance.useTheme(id).catch(() => { /* api/client.ts has recorded the refusal for the notice */ });
  }, [appearance.setPreference, appearance.useTheme, lastShown]);
  const setScanline = useCallback((value: string) => appearance.setPreference('scanline', value), [appearance.setPreference]);
  const setDotgrid = useCallback((value: string) => appearance.setPreference('dotgrid', value), [appearance.setPreference]);
  const setFont = useCallback((value: string) => appearance.setPreference('font', value), [appearance.setPreference]);
  const setMotion = useCallback((value: string) => appearance.setPreference('motion', value), [appearance.setPreference]);
  const setAccent = useCallback((value: string) => appearance.setPreference('accent', value), [appearance.setPreference]);
  // H221 — the language is an appearance preference (cached + synced like the others); the
  // masthead's EN | RO radio group and the sheet's Language rows both set it by code.
  const chosenLang = appearance.preferences.lang;
  const lang = usePageLanguage(chosenLang);   // the chosen one, once its words are here
  const setLang = useCallback((value: string) => appearance.setPreference('lang', value), [appearance.setPreference]);
  // DEMO mode (opt-in, watermarked): OFF by default → the HUD shows ONLY real
  // backend data + honest empty states; ON → fills the seeded demo corpus.
  const [demo, setDemo] = useDemoMode();
  // Voice preferences (persisted): mode = hands-free | ptt; tts = server | browser | off;
  // lang = auto | ro | en; talkOver = stop | quiet | off (what talking over a reply does; a new key, because every page saved barge: off without being asked); wake = off | on (the hub listens) | browser (its own recognition, H533); cues = on | off, or left out: the owner's setting (H532)
  const [voiceCfg, setVoiceCfg] = useState(() => { const d = { mode: 'hands-free', tts: 'server', lang: 'auto', talkOver: 'stop', wake: 'off' }; try { return { ...d, ...JSON.parse(localStorage.getItem('hud.voice') || '{}') }; } catch { return d; } });
  const setVoice = (patch) => setVoiceCfg((c) => ({ ...c, ...patch }));

  // The document is titled in the owner's language (nav/routes pageTitle).
  const { route, notice, dismissNotice } = useHudRoute(floating, lang);
  // PHASE_B_PLAN.md §4.4: the route notice names the page the router fell back to when it raised
  // the notice, recorded here as the notice appears (never the page on screen later); once the
  // owner moves on to another page the notice is no longer news and is withdrawn.
  const [routeNoticeAt, setRouteNoticeAt] = useState<{ path: string; page: RoutePage } | null>(null);
  if (notice && !routeNoticeAt) setRouteNoticeAt({ path: route.path, page: pageForRoute(route) });
  if (!notice && routeNoticeAt) setRouteNoticeAt(null);
  useEffect(() => {
    if (notice && routeNoticeAt && route.path !== routeNoticeAt.path) dismissNotice();
    // useHudRoute hands a new dismissNotice on every render; the route and the notice decide
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [notice, routeNoticeAt, route.path]);
  const setMode = useCallback((next: string) => navigateHud('/v2/' + next), []);
  useEffect(() => { const handoff = () => setMode('chat'); window.addEventListener('nerva-desktop-handoff', handoff); return () => window.removeEventListener('nerva-desktop-handoff', handoff); }, []);
  const [agents, setAgents] = useState<any[]>(demo ? V2.AGENTS : []);
  // Whether a poll of the hub has completed since the page loaded (or left the demo sample): its
  // agents, from the hub's roster or not, are then in `agents`. A selected agent that still cannot be
  // confirmed after one is held for want of the roster (recipientHold), not "being checked" for ever.
  const [rosterPolled, setRosterPolled] = useState(false);
  const initialRecipient = useRef(savedRecipient());
  const [activeId, setActiveId] = useState(initialRecipient.current ? '' : 'jarvis');
  const [recipientReady, setRecipientReady] = useState(!initialRecipient.current);
  const recipientGeneration = useRef(0);
  const recipientSelected = useRef(!!initialRecipient.current);
  const recipientPrincipalAtChoice = useRef(recipientPrincipal());
  const [messages, setMessages] = useState<any[]>(demo ? V2.SEED_MESSAGES : []);
  const [reconnectChat, setReconnectChat] = useState(savedReconnect);
  const retryReconnect = useRef(new Map<number, () => void>());
  // Which window writes in this conversation (chat-ownership.ts), and what it does when that changes.
  const [ownership, setOwnership] = useState<Ownership | null>(null);
  const ownershipNow = useRef<Ownership | null>(null);
  const chatClaim = useRef<ChatClaim | null>(null);
  const composerDraft = useRef<ComposerDraft | null>(null);
  // Text of another window can arrive while no message box is on screen: it waits for one.
  const waitingDraft = useRef('');
  const addDraft = useCallback((text: string) => {
    if (composerDraft.current) composerDraft.current.add(text);
    else waitingDraft.current = waitingDraft.current ? `${waitingDraft.current}\n${text}` : text;
  }, []);
  useEffect(() => {
    if (!waitingDraft.current || !composerDraft.current) return;
    composerDraft.current.add(waitingDraft.current);
    waitingDraft.current = '';
  });
  // A command chosen in the quickbar becomes the draft. It has to start the message, so a box that
  // already holds something keeps it, and the quickbar says so.
  const toComposer = useCallback((put: () => boolean) => {
    if (!put()) return false;
    if (!document.querySelector('[data-composer]')) navigateHud(HOME_PATH);
    window.setTimeout(() => { (document.querySelector('[data-composer]') as HTMLElement | null)?.focus(); }, 0);
    return true;
  }, []);
  const takeLine = useCallback((line: string) => toComposer(() => {
    if (composerDraft.current ? !composerDraft.current.idle() : waitingDraft.current) return false;
    addDraft(line);
    return true;
  }), [addDraft, toComposer]);
  useEffect(() => onComposerLine(takeLine), [takeLine]);
  // H232: a model or a skill chosen with the keyboard begins the message; the owner sends it.
  const [pickNote, setPickNote] = useState<string | null>(null);
  useEffect(() => {
    if (!pickNote) return undefined;
    const timer = window.setTimeout(() => setPickNote(null), 8000);
    return () => window.clearTimeout(timer);
  }, [pickNote]);
  const notPlaced = () => setPickNote(langOf(lang) === 'ro' ? 'Câmpul de mesaj are deja o ciornă. Trimite-o sau șterge-o, apoi alege din nou.'
    : 'The message box already holds a draft. Send or clear it, then choose again.');
  const pickModel = (model: { provider: string; model: string }) => { if (!takeLine(`/model ${model.provider}:${model.model}`)) notPlaced(); };
  const pickSkill = (command: string) => {
    const box = composerDraft.current;
    if (!(box ? toComposer(() => box.skill(command)) : takeLine(`${command} `))) notPlaced();
  };
  const [poppedOut, setPoppedOut] = useState(false);
  const [elsewhere, setElsewhere] = useState(false);
  const liveAttempt = useRef(0);
  const continueLiveNow = useRef<(options?: { reread?: boolean; take?: boolean }) => Promise<void>>(async () => {});
  const refreshPeer = useRef<() => Promise<void>>(async () => {});
  const [saveInterruptedText, setSaveInterruptedText] = useState(savedCutOff);
  // The turns waiting for the hub, each with the seconds it is kept without a page; null while it
  // is not known whether the hub got the question.
  const [reconnectingTurns, setReconnectingTurns] = useState<ReadonlyMap<number, number | null>>(() => new Map());
  const [holdFollowups, setHoldFollowups] = useState(false);
  const holdEnabledNow = useRef(false);
  holdEnabledNow.current = holdFollowups;
  const [heldFollowups, setHeldFollowups] = useState<HeldFollowup[]>([]);
  const heldNow = useRef<HeldFollowup[]>([]);
  const heldSerial = useRef(0);
  const releasingHeld = useRef(false);
  const holdAfterStop = useRef(false);
  // Replies whose Stop the hub has not answered yet, each with its conversation: what is written
  // there meanwhile waits here (H395).
  const [unansweredStops, setUnansweredStops] = useState<ReadonlyMap<number, string | null>>(() => new Map());
  const unansweredStopsNow = useRef(unansweredStops);
  unansweredStopsNow.current = unansweredStops;
  const [heldProblem, setHeldProblem] = useState<'unsupported' | 'stale' | 'busy' | null>(null);
  const updateHeld = useCallback((change: (items: HeldFollowup[]) => HeldFollowup[]) => {
    heldNow.current = change(heldNow.current);
    setHeldFollowups(heldNow.current);
  }, []);
  const [currentOutcome, setCurrentOutcome] = useState<TurnOutcome | null>(null);
  // H191: the live outcome of an older reply, still being written while a newer message waits behind it.
  const [olderOutcome, setOlderOutcome] = useState<{ turn: number; outcome: TurnOutcome | null } | null>(null);
  // The question of a turn that ended without an answer, as it was sent; null when it cannot be sent again from its text.
  // `acted`: a tool ran, or a step waits for approval, so sending it again could do the same thing twice.
  const [unanswered, setUnanswered] = useState<{ turn: number; acted: boolean; question: HeldFollowup | null } | null>(null);
  const sessionId = useRef<string | null>(firstChatSession(floating));
  const [activeSessionId, setActiveSessionId] = useState<string | null>(() => sessionId.current);
  const sessionGeneration = useRef(0);
  const sessionInstance = useRef<string | null>(null);
  const [activeInstance, setActiveInstance] = useState<string | null>(null);
  const [heldIdentity, setHeldIdentity] = useState(0);
  const hubHeld = useHeldOnHub(activeSessionId, activeInstance, !demo, heldIdentity);   // H060
  const hubHeldNow = useRef(hubHeld);
  hubHeldNow.current = hubHeld;
  const [unconfirmed,setUnconfirmed] = useHistoryRecovery();
  const [chatCommand,setChatCommand] = useState<ChatCommand|null>(null);
  const [windowNotice, setWindowNotice] = useState<PopoutProblem|'retry'|'updated'|'opened'|'held'|'away'|'address'|'addressBusy'|ChatAddressProblem|null>(null);
  const [missingChat, setMissingChat] = useState<{
    session: string; samePrincipal: () => boolean; drafts: string[]; recovered?: boolean; failed?: boolean; early?: boolean; replaced?: boolean;
  } | null>(null);
  const recoveryAttempt = useRef(0);
  const [watchIdentity, setWatchIdentity] = useState(0);
  const selectedSessionId = useCallback(() => sessionId.current, []);
  const sessionActivityGeneration = useCallback(() =>
    `${sessionGeneration.current}:${turnEpoch.current}:${nextTextTurn.current}:${latestTextTurn.current}`, []);
  // Why App last dropped the recipient (home/talk/types.ts RecipientRefusal). It is state, not a
  // ref: a refusal must redraw at once even when the recipient was already empty and not ready (a
  // saved choice refused while it was being checked), or the composer keeps saying
  // "Checking the selected agent…" until something else redraws.
  const [recipientRefusal, setRecipientRefusal] = useState<RecipientRefusal | null>(null);
  // The last display name the hub's roster gave each agent (only rows it served: a demo or seed name
  // is not the hub's), so an agent that leaves the roster is still named as the owner knew it. Noted
  // as a poll is committed (below), so a choice made in that same frame already carries the name.
  const knownNames = useRef(new Map<string, string>());
  useEffect(() => { noteRosterNames(knownNames.current, agents); }, [agents]);
  const rememberRecipient = useCallback((id: string) => {
    const generation = ++recipientGeneration.current;
    // the owner's own choice settles a saved one still being checked: a later check (the next
    // roster poll) must neither restore over it nor refuse it
    initialRecipient.current = null;
    recipientSelected.current = id !== 'jarvis';
    recipientPrincipalAtChoice.current = recipientPrincipal();
    setActiveId(id); setRecipientReady(true); setRecipientRefusal(null);
    try { sessionStorage.removeItem(CHAT_RECIPIENT_KEY); } catch { /* storage unavailable */ }
    if (demo || id === 'jarvis') return;
    const name = knownNames.current.get(id);
    const saved = (credential: string) => JSON.stringify({ agent: id, ...(name ? { name } : {}), session: sessionId.current, credential });
    try { sessionStorage.setItem(CHAT_RECIPIENT_KEY, saved('')); } catch { /* storage unavailable */ }
    void recipientCredential().then(credential => {
      if (generation === recipientGeneration.current) {
        try { sessionStorage.setItem(CHAT_RECIPIENT_KEY, saved(credential)); } catch { /* storage unavailable */ }
      }
    }).catch(() => {});
  }, [demo]);
  // Drops the recipient, saying why. Nothing is sent until the owner chooses again: the message never
  // goes to a substitute (the composer's To reads "Choose an agent" and its line gives the reason).
  const clearRecipient = useCallback((refusal: RecipientRefusal) => {
    ++recipientGeneration.current;
    initialRecipient.current = null;
    recipientSelected.current = false;
    try { sessionStorage.removeItem(CHAT_RECIPIENT_KEY); } catch { /* storage unavailable */ }
    setActiveId(''); setRecipientReady(false); setRecipientRefusal(refusal);
  }, []);
  const selectSession = useCallback((id: string, turns?: any[], recovered = false, instance?: string) => {
    const nextInstance = typeof instance === 'string' && instance.trim() ? instance : null;
    const replaced = !!sessionInstance.current && sessionInstance.current !== nextInstance;
    // Convert a supplied snapshot before touching the selected id or its storage.
    // A malformed server response must not leave a half-applied recovery.
    const mappedTurns = turns ? visibleTurns(turns) : undefined;
    const previousId = sessionId.current;
    if (recovered) {
      const principal = recipientPrincipal();
      setMissingChat(previous => ({
        session: id, recovered: true, replaced: previous?.replaced, samePrincipal: () => recipientPrincipal() === principal,
        drafts: previous && previous.session === previousId && previous.samePrincipal() ? previous.drafts : [],
      }));
    } else if (previousId !== id) setMissingChat(null);
    else if (nextInstance && (turns || !sessionInstance.current)) setMissingChat(previous => previous?.replaced
      ? {...previous, recovered: true, failed: false} : previous);
    // Only leaving what is shown ends the page's hold on its running replies. A reply that ends
    // names the conversation it was in, which is the one shown or the first one this page has.
    if (turns || recovered || (previousId !== null && previousId !== id) || replaced) sessionGeneration.current++;
    sessionRecovery.current?.allowExplicitSelection(id);
    if (id !== sessionId.current || turns) setCurrentOutcome(null);
    if (recipientSelected.current && (id !== sessionId.current || replaced) && (sessionId.current || turns)) {
      clearRecipient({ reason: 'conversation' });
    } else if (!sessionId.current) {
      const saved = savedRecipient();
      if (saved?.session === null) {
        try { sessionStorage.setItem(CHAT_RECIPIENT_KEY, JSON.stringify({ ...saved, session: id })); } catch { /* storage unavailable */ }
      }
    }
    sessionInstance.current = nextInstance;
    sessionId.current = id;
    setActiveSessionId(id);
    setActiveInstance(nextInstance);
    saveSelection(id, nextInstance);
    setChatCommand(null);
    setWindowNotice(null);
    if (mappedTurns) setMessages(mappedTurns);
  }, [clearRecipient]);
  useEffect(() => {
    const saved = initialRecipient.current;
    if (!saved || demo || !agents.some(agent => agent.rosterSource === 'api')) return;
    const generation = recipientGeneration.current;
    void recipientCredential().then(credential => {
      if (generation !== recipientGeneration.current || !initialRecipient.current) return;
      initialRecipient.current = null;
      // A saved choice is used only by the sign-in that made it, in its conversation, while the
      // roster still offers the agent; otherwise it is refused, and the refusal says which rule held.
      if (!saved.credential) clearRecipient({ reason: 'unverified' });
      else if (saved.credential !== credential) clearRecipient({ reason: 'signin' });
      else if (saved.session !== sessionId.current && saved.session !== null) clearRecipient({ reason: 'conversation' });
      else if (!selectableChatAgents(agents, false).some(agent => agent.id === saved.agent)) {
        clearRecipient({ reason: 'unavailable', agent: saved.agent, name: knownNames.current.get(saved.agent) ?? saved.name });
      }
      else {
        recipientSelected.current = true;
        recipientPrincipalAtChoice.current = recipientPrincipal();
        setActiveId(saved.agent); setRecipientReady(true); setRecipientRefusal(null);
      }
    }).catch(() => {
      // No digest here (crypto.subtle needs a secure origin): the saved choice can never be checked,
      // so it is refused now rather than left at "Checking…" — unless the owner chose meanwhile.
      if (generation !== recipientGeneration.current || !initialRecipient.current) return;
      clearRecipient({ reason: 'unverified' });
    });
  }, [agents, demo, clearRecipient]);
  useEffect(() => {
    let credential = recipientPrincipal();
    let discoveringOwner = isNetworkedOrigin() && !getToken() && !ownerSession();
    const check = () => {
      const next = recipientPrincipal();
      if (next === credential) return;
      credential = next;
      updateHeld(() => []);
      setHeldIdentity(value => value + 1);
      void closeNotes(() => true);   // another sign-in: they were for the one before (H181)
      setHeldProblem(null);
      holdAfterStop.current = false;
      recoveryAttempt.current++;
      setWatchIdentity(value => value + 1);
      setChatCommand(null);
      setUnconfirmed([]);
      setMissingChat(null);
      if (discoveringOwner && ownerSession() && !getToken()) {
        discoveringOwner = false;
        if (recipientSelected.current && !initialRecipient.current) recipientPrincipalAtChoice.current = next;
        return;
      }
      if (initialRecipient.current) return; // first owner-session discovery is checked by restoration
      clearRecipient({ reason: 'signin' });
    };
    const off = onOwnerSession(check);
    window.addEventListener('storage', check);
    window.addEventListener('focus', check);
    return () => { off(); window.removeEventListener('storage', check); window.removeEventListener('focus', check); };
  }, [clearRecipient, updateHeld]);
  useEffect(() => {
    if (demo || initialRecipient.current || activeId === 'jarvis' || !activeId ||
      !agents.some(agent => agent.rosterSource === 'api') ||
      selectableChatAgents(agents, false).some(agent => agent.id === activeId)) return;
    clearRecipient({ reason: 'unavailable', agent: activeId, name: knownNames.current.get(activeId) });
  }, [activeId, agents, demo, clearRecipient]);
  const sessionRecovery = useRef<SessionRecovery | null>(null);
  const warnReplacement = useCallback(() => {
    const session = sessionId.current, principal = recipientPrincipal();
    if (!session) return;
    const samePrincipal = () => recipientPrincipal() === principal;
    setMissingChat(previous => previous?.session === session && previous.replaced && !previous.recovered
      ? previous : {session, samePrincipal, replaced: true,
        drafts: previous?.session === session && previous.samePrincipal() ? previous.drafts : []});
  }, []);
  const acceptsSnapshot = useCallback((snapshot: any) => {
    if (!sessionId.current) {
      if (typeof snapshot.session !== 'string' || !snapshot.session ||
          typeof snapshot.session_instance !== 'string' || !snapshot.session_instance.trim()) return false;
      selectSession(snapshot.session, undefined, false, snapshot.session_instance);
      return true;
    }
    if (snapshot.session !== sessionId.current) return false;
    if (sessionInstance.current && snapshot.session_instance !== sessionInstance.current) {
      warnReplacement();
      return false;
    }
    return true;
  }, [warnReplacement, selectSession]);
  const readSelected = useCallback(async (id:string) => {
    const address = floating ? null : readChatAddress();
    const addressed = address?.session === id && !sessionInstance.current;
    const pinned = addressed ? address.instance || windowInstance(id) : windowInstance(id);
    const generation = sessionActivityGeneration(), principal = recipientPrincipal();
    const samePrincipal = () => recipientPrincipal() === principal;
    const current = () => sessionId.current === id && generation === sessionActivityGeneration() && samePrincipal();
    try {
      const view = await readChatView(id, sessionInstance.current || pinned);
      return current() ? view : null;
    } catch (error:any) {
      if (!current()) return null;
      if (error.status === 409 && error.body?.error === 'session_replaced') {
        warnReplacement();
        return null;
      }
      // A bookmark of a deleted chat says so. It never opens another chat in its place (H129).
      if ((pinned || addressed) && error.status === 404 && error.body?.error === 'session_not_found') {
        setMissingChat(previous => previous?.session === id ? previous : {session:id, samePrincipal, drafts:[], early: addressed});
        return null;
      }
      setWindowNotice('retry');
      throw error;
    }
  }, [floating, sessionActivityGeneration, warnReplacement]);
  useEffect(() => {
    if (demo || !activeSessionId) return;
    const principal = recipientPrincipal();
    const samePrincipal = () => recipientPrincipal() === principal;
    return watchChat(activeSessionId, () => {
      if (sessionId.current !== activeSessionId || !samePrincipal()) return;
      // The chat opened for recovery can retire too. Its recovery copies are the only record of
      // the refused messages, so the new warning keeps them.
      setMissingChat(previous => previous?.session === activeSessionId && !previous.recovered
        ? previous : {session: activeSessionId, samePrincipal, early: true,
          drafts: previous?.session === activeSessionId && previous.samePrincipal() ? previous.drafts : []});
    }, instance => {
      if (sessionId.current === activeSessionId && samePrincipal() && sessionInstance.current &&
          instance !== sessionInstance.current) warnReplacement();
    });
  }, [activeSessionId, demo, watchIdentity, warnReplacement]);
  if (!sessionRecovery.current) {
    sessionRecovery.current = new SessionRecovery(
      () => apiGet('/memory', { admin: true }),
      (snapshot) => selectSession(snapshot.session, snapshot.turns, true, snapshot.session_instance),
    );
  }
  useEffect(() => {
    const selected = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (typeof detail?.sessionId === 'string' && Array.isArray(detail.turns)) {
        setCurrentOutcome(null);
        if (turnBusy.current || textTurns.current.size) {
          abortRef.current?.abort(); abortRef.current = null;
          turnEpoch.current++; turnBusy.current = false;
          // The hub keeps the replies left behind, as for a closed page; anything else stops.
          for (const turn of [...textTurns.current.values()]) if (!turn.handOver()) { turn.controller.abort(); turn.settle(''); }
          setThinking(null);
        }
        const same = sessionId.current === detail.sessionId && sessionInstance.current === detail.sessionInstance;
        selectSession(detail.sessionId, detail.turns, false, detail.sessionInstance);
        if (same) void continueLiveNow.current();
      }
    };
    window.addEventListener('nerva:session-selected', selected);
    return () => window.removeEventListener('nerva:session-selected', selected);
  }, [selectSession]);
  const [thinking, setThinking] = useState(null);
  useDesktopConversation(setMessages, !!thinking, demo, selectedSessionId,
    sessionRecovery.current, sessionActivityGeneration, acceptsSnapshot, readSelected);
  useQuickEntryFocus();
  useDesktopDecisionNotifications(!floating && !demo);
  const inspectBlend = useRef<((file: File) => boolean) | null>(null);
  const [projectForChat, setProjectForChat] = useState<WorkshopRef | null>(null);
  useLayoutEffect(() => setProjectForChat(null), [activeId, activeSessionId]);
  const [workshopCard, setWorkshopCard] = useState<WorkshopCardRef | null>(null);
  useLayoutEffect(() => { if (route.mode !== 'chat' || demo) setWorkshopCard(null); }, [route.mode, demo]);
  const [boardResultForChat, setBoardResultForChat] = useState<BoardResultRef | null>(null);
  useLayoutEffect(() => setBoardResultForChat(null), [activeId, activeSessionId, demo]);
  useLayoutEffect(() => { if (route.mode !== 'chat') setBoardResultForChat(null); }, [route.mode]);
  const discussBoardResult = (ref: BoardResultRef) => {
    setBoardResultForChat(ref);
    setMode('chat');
  };
  // bumped after every successful explicit save so Memory › Saved replies refetches
  const [artifactsRefresh, setArtifactsRefresh] = useState(0);
  const bumpArtifacts = useCallback(() => setArtifactsRefresh((n) => n + 1), []);
  // mic/voice state is owned by the useVoice loop (defined below), not a bare flag
  // `palette` opens the search and command sheet (nav/CommandSheet), which can open filtered to
  // panels (the backtick, the contents column's "Find a panel…").
  const [palette, setPalette] = useState(false);
  const [sheetFilter, setSheetFilter] = useState<SheetFilter | null>(null);
  const [cinema, setCinema] = useCinemaAddress(floating);
  const [provModal, setProvModal] = useState(null);
  const [dossier, setDossier] = useState(null);
  // Owner B0 finding: onboarding must find the user, not vice-versa. On boot
  // (never in demo mode, never after a dismiss) ask the command center whether
  // the install is usable; if not, land on it. An API error never blocks the HUD.
  const [firstRun, setFirstRun] = useState(false);
  const [setupRequested, setSetupRequested] = useState(false);
  useEffect(() => {
    if (demo) return;
    try { if (localStorage.getItem(FIRST_RUN_DISMISS_KEY) === '1') return; } catch { /* ignore */ }
    apiGet('/api/onboarding/command-center')
      .then((cc: any) => { if (shouldShowFirstRun(cc)) setFirstRun(true); })
      .catch(() => {});
  }, [demo]);
  // What Cinema's briefing wall reads (the read-only decision cards of api/loaders decisionCard()).
  const [decisions, setDecisions] = useState(() => demo ? V2.DECISIONS.map((d, i) => ({ ...d, _id: 'd' + i })) : []);
  // P1 live-data state — empty by default (honest); demo pre-seeds, backend overwrites. Cinema and
  // the pet companion read these; the frame and the pages read the hub snapshot below.
  const [tasks, setTasks] = useState([]); // the autonomy queue (/tasks)
  const [calendar, setCalendar] = useState(demo ? V2.CALENDAR : []);
  const [heartbeat, setHeartbeat] = useState(demo ? V2.HEARTBEAT : []);
  const [serverUp, setServerUp] = useState(false);
  const [safeMode, setSafeMode] = useState(SAFE_MODE_OFF);
  const power = usePower(demo);   // H182: battery, resume, keep-awake
  const [pressure, dismissPressure] = usePressure(demo);   // H161: memory/disk running out
  const [firstRunDismissed, setFirstRunDismissed] = useState(() => {
    try { return localStorage.getItem('hud.seen') === '1'; } catch { return false; }
  });
  const [llm, setLlm] = useState({ state: 'unknown', model: null, residents: [] });
  const [trust, setTrust] = useState({ mic: 'on', strict_local: false });
  const [sources, setSources] = useState({ tasks: false, trust: false });
  const [locality, setLocality] = useState(null); // {local_pct} from real runs, or null
  // The hub as one snapshot (frame/types.ts), committed beside the setters above.
  const [hub, setHub] = useState<HubSnapshot>(() => initialHubSnapshot(demo));
  // H202: a roster change (create, rename, retire, restore) refreshes the live data now,
  // not at the next 30 s poll.
  const refreshNow = useRef<() => void>(() => {});

  // PHASE_B_PLAN.md §2.3, §10.6: App keeps a minute clock and Cinema keeps the 1-second one
  // (SecondsCinema), so the frame and the pages are not re-rendered every second. The pages read
  // it as a Date that changes once a minute, on the minute.
  const clock = useMinuteClock();
  const clockMinute = Math.floor(clock.getTime() / 60_000);
  const minuteClock = useMemo(() => new Date(clockMinute * 60_000), [clockMinute]);
  setClockLanguage(lang);              // before the pages below write a date (H284)
  const t = pick<any>(V2.I18N, lang);
  // %-local is honest, in priority order: a real measured split from /api/analytics/
  // locality (the brand metric, from run-history routes) → strict-local proof (100%)
  // → demo sample → unknown (hidden, never faked).
  // …and WHERE it came from, so the wall can label it truthfully: a strict-local 100% is a
  // correct inference from governance, not a measurement, and must not display as one.
  const { pct: localPct, source: localPctSource } = localityFigure({ locality, trust, demo });
  const liveModes = useLiveModes(); // P4: stream live data into the capability modes; reports which keys are live
  // H22 — first-party page-view beacon. Fires once on load (privacy-first, no
  // cookies/PII; see analytics.ts), then once per HUD view change.
  // URL routing reports the actual mode or selected console page. initAnalytics()
  // is idempotent and already fired the initial view, so the per-mode effect skips
  // its first run to avoid a duplicate on mount.
  useEffect(() => { initAnalytics(); }, []);
  const _firstView = useRef(true);
  useEffect(() => {
    if (_firstView.current) { _firstView.current = false; return; }
    trackPageview(route.path);
  }, [route.path]);
  // `hud.lang` stays written for the v1 shell (agents/web/static/i18n.js reads it); the document
  // carries lang/dir so assistive tech and :lang() styling follow the HUD's language.
  // Not while the first hydration is pending: a stale default must not clobber a legacy choice
  // (appearance.ts journals that choice, so `lang` already holds it, but the write can wait).
  useEffect(() => {
    const entry = V2.LANGUAGES.find(l => l.code === lang);
    document.documentElement.dir = entry?.dir || 'ltr';
    if (appearance.status === 'loading') return;
    try { localStorage.setItem('hud.lang', chosenLang); } catch { /* ignore */ }
  }, [lang, chosenLang, appearance.status]);
  // v1 ↔ v2 coherence: the v1 shell's setLocale() (agents/web/static/i18n.js) writes hud.lang and
  // fires `jarvis:locale_changed`; the same write reaches other tabs as a `storage` event.
  useEffect(() => {
    const adopt = (code: unknown) => {
      if (typeof code === 'string' && code !== chosenLang && V2.LANGUAGES.some(l => l.code === code)) setLang(code);
    };
    const onLocale = (e: Event) => adopt((e as CustomEvent).detail);
    const onStorage = (e: StorageEvent) => { if (e.key === 'hud.lang') adopt(e.newValue); };
    window.addEventListener('jarvis:locale_changed', onLocale);
    window.addEventListener('storage', onStorage);
    return () => { window.removeEventListener('jarvis:locale_changed', onLocale); window.removeEventListener('storage', onStorage); };
  }, [chosenLang, setLang]);
  useEffect(() => { try { localStorage.setItem('hud.voice', JSON.stringify(voiceCfg)); } catch { /* ignore */ } }, [voiceCfg]);
  // Re-seed (or clear) the demo-only cockpit corpus when DEMO toggles at runtime.
  // Demo ON also restores the pristine ADMIN/OBSERVE fiction — the live cycles in
  // useLiveModes strip and refill those corpora in place, and demo must keep its
  // labelled complete picture even while the poller runs.
  useEffect(() => {
    setDecisions(demo ? V2.DECISIONS.map((d, i) => ({ ...d, _id: 'd' + i })) : []);
    setMessages(demo ? V2.SEED_MESSAGES : []);
    if (demo) restoreDemoCorpora();
  }, [demo]);

  // Rehydrate the visible transcript from server-persisted memory on load, so a
  // page refresh no longer drops the conversation (2026-07-24 QA finding). The
  // turns already persist server-side (ConversationMemory → disk); the HUD just
  // never re-fetched them. `GET /memory` returns the current session's last turns.
  // Runs once; never clobbers a conversation the user started before it resolved.
  const _rehydrated = useRef(false);
  useEffect(() => {
    if (demo || _rehydrated.current) return;
    _rehydrated.current = true;
    let active = true;
    const savedId = sessionId.current;
    const expectedSessionGeneration = sessionGeneration.current;
    const expectedTurnEpoch = turnEpoch.current;
    const expectedNextTextTurn = nextTextTurn.current;
    const expectedLatestTextTurn = latestTextTurn.current;
    const isCurrent = () => active && sessionGeneration.current === expectedSessionGeneration &&
      sessionId.current === savedId && turnEpoch.current === expectedTurnEpoch &&
      nextTextTurn.current === expectedNextTextTurn &&
      latestTextTurn.current === expectedLatestTextTurn &&
      !turnBusy.current && textTurns.current.size === 0;
    const history = savedId
      ? readSelected(savedId).catch(async (error) => {
          const healed = await sessionRecovery.current?.recover(savedId, error, isCurrent);
          if (healed) return null;  // the shared recovery committed the current session + transcript
          throw error;              // transient, protected or stale: preserve selection and messages
        })
      : apiGet('/memory', { admin: true });
    history
      .then((r: any) => {
        if (!r || !isCurrent()) return;
        if (typeof r?.session === 'string') selectSession(r.session, undefined, false, r.session_instance);
        const turns = (r && r.turns) || [];
        if (!turns.length) return;
        const mapped = visibleTurns(turns);
        setMessages((cur) => (cur.length ? cur : mapped));
      })
      .catch(() => {});
    return () => { active = false; _rehydrated.current = false; };
  }, [demo, selectSession, readSelected]);

  // hotkeys (H209): every shortcut is an action in shortcuts.ts, rebindable from the
  // Keyboard Shortcuts panel (mod+/); nothing here spells a key.
  const [shortcutOverrides, changeShortcuts] = useShortcutOverrides();
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const screenAsk = useScreenAsk({ demo, lang: langOf(lang) });
  const askScreen = screenAsk.ask;
  useEffect(() => {
    const list = shortcutBindings(shortcutOverrides);
    function onKey(e) {
      if (floating || shortcutsOpen) return;   // the panel owns the keyboard while it is open
      const action = matchAction(e, list, 'global');
      if (!action || action.id === TALK) return;   // held and let go: talk-key.tsx
      // A field owns its keys: only the inInputs actions answer there, on a chord held
      // with Ctrl/⌘ or Alt, so no letter typed into it (a password included) is eaten.
      // A <select> types to jump to an option (the composer's To), and an editable region takes
      // letters: both own their keys as a field does.
      const tag = (e.target && e.target.tagName ? e.target.tagName : '').toLowerCase();
      const field = tag === 'input' || tag === 'textarea' || tag === 'select' || !!(e.target && e.target.isContentEditable);
      if (field && !firesInInputs(action)) return;
      if (action.id === 'session.palette') { e.preventDefault(); setSheetFilter(null); setPalette((p) => !p); return; }
      // Not over Cinema, which paints above the panel: it would open unseen.
      if (action.id === 'session.shortcuts' && !cinema) { e.preventDefault(); setPalette(false); setShortcutsOpen(true); return; }
      // Over Cinema too: its answer paints above it. A held key asks once.
      if (action.id === 'session.screen') { e.preventDefault(); if (!e.repeat) askScreen(); return; }
      if (cinema) return;   // Cinema owns the keyboard (Esc exits it)
      // From inside the terminal too, whose output is a log and whose line is a field.
      if (action.id.startsWith('terminal.')) { if (askTerminal(action.id.slice(9))) e.preventDefault(); return; }
      // The chat transcript is in the tab order (its `role="log"` region), so it is a place a
      // keyboard user reads FROM. Without this, typing a digit while reading jumps to another
      // page and drops focus to <body>; `a` goes to Glance. Same reasoning as the input/textarea
      // bail: a surface you are reading or typing into owns its keys.
      if (e.target && e.target.closest && e.target.closest('[role="log"]')) return;
      if (action.id === 'composer.focus') {
        const box = document.querySelector('[data-composer]') as HTMLInputElement | null;
        if (box) { e.preventDefault(); box.focus(); }
        return;
      }
      e.preventDefault();   // a rebound chord (Ctrl+J, Ctrl+D) runs the HUD action, not the browser's too
      if (action.id.startsWith('mode.')) setMode(action.id.slice(5));
      // Glance is a route, the backtick opens the sheet on panels.
      else if (action.id === 'view.ambient') navigateHud('/v2/glance');
      else if (action.id === 'view.cinema') setCinema(true);   // HUD-v3 cinema mode (full-bleed mesh)
      else if (action.id === 'view.console') { setSheetFilter('panels'); setPalette((p) => !p); }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [cinema, shortcutOverrides, shortcutsOpen, askScreen]);

  // The conversation's turns. (PHASE_B_PLAN.md §2.4 retired the cockpit's cognition trace, its
  // post-turn snapshot read and its live scoring subscription: they drew routing the chat stream
  // does not report, honesty defects D11 and D15. The working reply shows only what the stream
  // says; the Observe › Cognition panel keeps its own reads.)
  const timers = useRef([]);
  const turnBusy=useRef(false), turnEpoch=useRef(0);
  const abortRef = useRef<AbortController|null>(null); // an image question sent without reconnecting
  const textTurns=useRef(new Map<number,{controller:AbortController;settle:(text:string)=>void;wireTurnId:string;guidance:GuidanceTurn;admin:boolean;stopping?:boolean;stopConfirmed?:boolean;stopTimeout?:number;markStop:(confirmed:boolean)=>void;handOver:()=>boolean;isKept:()=>boolean;attachNow:()=>void}>());
  // A state copy of the in-flight turns (textTurns is a ref), so the pages re-render; the agent
  // asked and the time are kept from the moment the reply bubble is reserved.
  const [inflight, setInflight] = useState<readonly { turnId: number; agent: string; askedAt: number }[]>([]);
  const nextTextTurn=useRef(0), latestTextTurn=useRef(0);
  const lastTypedSubmit=useRef({text:'',at:0});
  const questionTurn=useRef<number|null>(null);
  const [question,setQuestion]=useState<Question|null>(null);
  const answerQuestion=useCallback(async(answer:QuestionAnswer)=>{
    if(!question)throw new Error('Question unavailable');
    const id=question.id, owner=questionTurn.current;
    const signal=owner===null?undefined:textTurns.current.get(owner)?.controller.signal;
    if(!signal || signal.aborted)throw new Error('Question unavailable');
    const response=await apiFetchOnce(`/chat/pending/${id}/answer`,{method:'POST',body:answer,signal});
    if(!response.ok)throw new Error('Answer rejected');
    const result=await response.json();
    if(result?.ok!==true || result.status!=='resolved')throw new Error('Answer not acknowledged');
    if(questionTurn.current===owner)setQuestion(current=>current?.id===id?null:current);
  },[question]);

  // DEMO only: when the chat stream fails in the demo sample, a staged reply from the agent the
  // owner wrote to, so the conversation still demos. It invents no routing and no stages: the
  // waiting line names the agent that was asked, as a live turn's does.
  const runMock = useCallback((agent: string) => {
    timers.current.forEach(clearTimeout); timers.current = [];
    setThinking({ label: t.think, route: [agent.toUpperCase()] });
    timers.current.push(setTimeout(() => {
      setThinking(null);
      setMessages((m) => [...m, { role: 'agent', who: agent, role_label: '', ts: fmtTimeShort(new Date()), text: demoReplyFor(agent) }]);
    }, 1200));
  }, [t]);

  // P2 — real streaming turn: POST /chat/stream token-by-token. Resolves with the FINAL reply
  // text so the voice loop can speak it. On /chat/stream failure: honest system notice (or, in
  // the demo sample only, the staged demo reply).
  // H5.16: runTurn is defined before useVoice (which takes runTurn as onTurn), so
  // the token->TTS forward goes through a ref, assigned right after the hook runs.
  const voiceRef = useRef(null);
  const voiceTurn = useRef<number | null>(null);   // the last spoken question's turn, to stop when it is talked over
  /** Draws the saved conversation once the hub has the whole of a reply this page lost. */
  const lostReplies = useRef<Array<{ session: string; question: string; askedAt: number }>>([]);
  const showSavedReplies = useCallback(async () => {
    const lost = lostReplies.current, session = sessionId.current;
    if (!lost.length || textTurns.current.size || turnBusy.current) return;   // asked again when the last one ends
    lostReplies.current = [];
    if (!session || lost.some(reply => reply.session !== session)) return;
    const view = await readSelected(session).catch(() => null);
    if (!view) return;
    if (textTurns.current.size || turnBusy.current) { lostReplies.current.push(...lost); return; }
    const rows: any[] = view.turns;
    // Minutes, not seconds: this device's clock and the hub's can differ.
    const answered = ({ question, askedAt }: { question: string; askedAt: number }) => !askedAt || rows.some((row, index) =>
      row?.role === 'user' && isSavedQuestion(row.content, question) && !(Date.parse(row.timestamp || '') < askedAt - 120_000) &&
      rows[index + 1]?.role === 'assistant');
    if (lost.every(answered)) selectSession(session, rows, false, view.session_instance);
  }, [readSelected, selectSession]);
  const showSavedReply = useCallback((session: string | null, question: string, askedAt: number) => {
    if (session) lostReplies.current = [...lostReplies.current.filter(reply => reply.session === session), { session, question, askedAt }];
    return showSavedReplies();
  }, [showSavedReplies]);
  const runTurn = useCallback((text:string, origin:'typed'|'voice'|HeldFollowup='typed', excerpts?:ChatAttachment[], directReply=false, history?:HistorySend, onAdmitted?: () => void,
    board?: BoardSend & { onFinished: (ok: boolean) => void }, cloudHistory?: CloudHistoryPreview, cardSource?: WorkshopCardRef, allowWorkshopCloud = false,
    resumed?: { reply: LiveReply; row?: any; take?: boolean; earlier?: Promise<unknown> }, vision?: VisionDraft, turnModel?: TurnModel, drawn = false) => new Promise<string>((resolve) => {
    const released = typeof origin === 'object' ? origin : null;
    const source = origin === 'voice' ? 'voice' : 'typed';
    const refuse = (why: string) => { if (source === 'voice') voiceRef.current?.refuse?.(why); resolve(''); };
    // A reply this page did not start is only drawn here: its question was sent and accepted before.
    if (!resumed && ownershipNow.current === 'peer' && !startsNewChat(text)) { refuse('This chat is open in another window, so what you said was not sent. Say it there, or continue here first.'); return; }
    if (!resumed && recipientSelected.current && recipientPrincipalAtChoice.current !== recipientPrincipal()) { clearRecipient({ reason: 'signin' }); refuse('The sign-in changed, so what you said was not sent. Say it again.'); return; }
    if (!demo && !resumed && (!recipientReady || (activeId !== 'jarvis' && !selectableChatAgents(agents, false).some(agent => agent.id === activeId)))) { refuse('The chosen agent is not available right now, so what you said was not sent.'); return; }
    if (!resumed && (turnBusy.current || (source==='voice' && (thinking || textTurns.current.size>0)) || (thinking && textTurns.current.size===0))) { refuse('Nerva is still working on another message, so what you said was not sent. Say it again when that answer is done.'); return; }
    // The turn is sent, typed or hands-free voice: it ends the line about a dropped change of
    // recipient (switchDropped, below). A turn refused above sends nothing and ends nothing.
    setSwitchDropped(null);
    const image = vision && visionRequest(text, vision);
    // Nothing else is sent beside an image question: a change of the conversation would refuse it.
    const alone = !!vision || resumed?.reply.saves === false;
    if (alone) turnBusy.current = true;
    const id=++nextTextTurn.current, epoch=turnEpoch.current;
    const requestedSession=sessionId.current, requestedInstance=sessionInstance.current, requestedGeneration=sessionGeneration.current, principal=recipientPrincipal();
    const submission=source==='typed' && !resumed ? lastTypedSubmit.current : null;
    const samePrincipal=()=>recipientPrincipal()===principal;
    latestTextTurn.current=id;
    if(source==='voice')voiceTurn.current=id;
    setCurrentOutcome(null); setUnanswered(null);
    timers.current.forEach(clearTimeout); timers.current = [];
    const ctl = new AbortController();
    const turnAgent = resumed ? resumed.reply.agent : activeId;
    const wireBytes = new Uint8Array(16);
    const secureRandom = typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function';
    if (secureRandom) {
      crypto.getRandomValues(wireBytes);
    } else {
      for (let i = 0; i < 16; i++) wireBytes[i] = Math.floor(Math.random() * 256);
    }
    const wireTurnId = resumed ? resumed.reply.turnId : Array.from(wireBytes, (b) => b.toString(16).padStart(2, '0')).join('');
    let streamed='', spoken=0, keptFor: number | null=resumed ? resumed.reply.kept : null, handedOver=false, closed=false, referenceReported=false, admitted=false, boardReported=false, boardAccepted=false;
    const reportReference = (ok: boolean) => { if (history && !referenceReported) { referenceReported=true; history.onResult(ok); } };
    const reportBoard = (ok: boolean) => { if (board && !boardReported) { boardReported=true; board.onFinished(ok); } };
    const settle=(reply:string)=>{
      if(closed)return;
      closed=true;
      if (alone) turnBusy.current = false;
      const current=textTurns.current.get(id);
      if(current?.stopTimeout)clearTimeout(current.stopTimeout);
      if (board && !boardAccepted) setMessages(messages => messages.filter(message => message._turnId !== id && message._boardTurnId !== id));
      reportBoard(false);
      if (onAdmitted && !admitted) setMessages(messages => messages.flatMap(message => {
        if (message._draftTurnId === id) return []; // rejected private input stays only in the composer
        if (message._turnId !== id) return [message];
        return typeof message.text === 'string' && message.text.trim() ? [{ ...message, _complete: true }] : [];
      }));
      textTurns.current.delete(id);
      setInflight(list => list.filter(turn => turn.turnId !== id));
      if(questionTurn.current===id){questionTurn.current=null;setQuestion(null);}
      if(textTurns.current.size===0 && !turnBusy.current)setThinking(null);
      resolve(reply);
    };
    const streamAdmin=resumed ? resumed.reply.admin : image?.admin || !!history || !!board || !!cloudHistory || !!turnModel;
    const markIncomplete=(notice:string)=>{
      setMessages(messages => messages.some(message => message._turnId === id)
        ? messages.map(message => message._turnId === id ? { ...message, _complete: false, _stopPending: false, _turnNotice: notice } : message)
        : [...messages, { role: 'agent', who: 'system', text: notice, ts: fmtTimeShort(new Date()) }]);
    };
    const markStop=(confirmed:boolean)=>{
      const notice = lang === 'ro'
        ? confirmed ? 'Cererea de oprire a fost confirmată de backend. Un pas deja început se poate totuși încheia.'
          : 'Oprirea nu a putut fi confirmată. Un pas deja început se poate totuși încheia; verifică activitatea înainte să retrimiți.'
        : confirmed ? 'Stop request confirmed by the backend. An already running step may still finish.'
          : 'Stop could not be confirmed. An already running step may still finish; check activity before sending again.';
      markIncomplete(notice);
    };
    const guidance: GuidanceTurn = { id, agent: turnAgent, session: requestedSession, instance: requestedInstance, samePrincipal };
    // A question still waiting behind an earlier one has nothing to show, and a browser has few
    // connections for one hub: it is read once the earlier one ends, or when it is stopped. Half
    // the time the hub keeps it is the limit, so it never expires while this page shows it.
    let attachNow = () => {};
    const after = resumed?.earlier && new Promise<void>(go => {
      const latest = setTimeout(go, resumed.reply.kept * 500);
      attachNow = () => { clearTimeout(latest); go(); };
      void resumed.earlier!.then(attachNow);
    });
    textTurns.current.set(id,{controller:ctl,attachNow:()=>attachNow(),settle,wireTurnId,guidance,admin:streamAdmin,markStop,
      // Another window reads this reply from now on. The hub keeps it, so nothing is stopped here.
      handOver: () => {
        if (!keptFor) return false;
        handedOver = true;
        ctl.abort();
        settle('');
        markIncomplete(lang === 'ro' ? 'Răspunsul continuă în cealaltă fereastră.' : 'This reply continues in the other window.');
        return true;
      }, isKept: () => !!keptFor});
    // Reserve the reply bubble now: a queued request may emit start after a newer one.
    // Phase B stamps (home/talk/types.ts ReplyStamps, epoch ms): _askedAt here, _startedAt on the
    // first `start` frame, _firstTokenAt on the first `token` frame.
    const askedAt = Date.now();
    setInflight(list => [...list, { turnId: id, agent: turnAgent, askedAt }]);
    const saved = resumed?.row ? visibleTurns([resumed.row])[0] : undefined;
    setMessages((m) => [...m,
      ...(drawn ? [] : [{ role: 'user', text, ...(saved ? { ...saved, interruptedReply: undefined } : {}), ts: saved?.ts ?? fmtTimeShort(new Date()), ...(cardSource ? { workshopCard: cardSource } : {}), _draftTurnId: id, ...(board ? { _boardTurnId: id } : {}), ...(history ? { _historyTurnId: id, attachmentNames: [historySourceLabel({ ...history.reference, role: history.role })].filter(Boolean) } : vision ? { imageNames: [...vision.names] } : excerpts?.length ? { attachmentNames: excerpts.map(item => item.name) } : {}) }]),
      { role: 'agent', who: turnAgent, role_label: '', ts: fmtTimeShort(new Date()), text: '', _turnId:id, _askedAt:askedAt, ...(cardSource ? { workshopCard: cardSource } : {}) },
    ]);
    setThinking({ label: vision ? 'Vision analysis' : t.think + ' · routing', vision: !!vision, route: null });
    const updateBubble=(change:(message:any)=>any)=>setMessages((messages)=>messages.map(message=>message._turnId===id?change(message):message));
    let receivedFrame=false;
    // H181: said while the owner looks elsewhere, once for this turn in this browser.
    const tellAway = (kind: NoteKind, about = '', cards: number[] = [], at: Pick<GuidanceTurn, 'session' | 'instance'> = guidance) => {
      if (demo || textTurns.current.get(id)?.stopping) return;   // the owner stopped it here
      const { session, instance } = at;
      void notifyOwner(cards.length ? cards.map(card => ({ kind, key: String(card), card, session, instance })) : { kind, key: wireTurnId + about, session, instance }, lang);
    };
    const incomplete=(reason?: ReconnectEnd)=>{
      tellAway('failed');
      if (holdEnabledNow.current) holdAfterStop.current = true;
      settle('');
      const cause = reason === 'restarted'
        ? (lang==='ro' ? 'Nerva a repornit în timpul acestui răspuns.' : 'Nerva restarted while this reply was being written.')
        : reason === 'unavailable'
        ? (lang==='ro' ? 'Răspunsul nu mai poate fi reluat din acest punct.' : 'This reply is no longer available to resume from this point.')
        : reason === 'timeout'
          ? (lang==='ro' ? 'Timpul de reconectare a expirat.' : 'The reconnect window ended.')
          : (lang==='ro' ? 'Conexiunea s-a închis înainte de confirmarea rezultatului.' : 'Connection ended before completion.');
      markIncomplete(cause + (lang==='ro'
        ? ' Răspunsul poate fi incomplet. Verifică istoricul și activitatea înainte să retrimiți.'
        : ' The reply may be incomplete. Check history and activity before sending again.'));
      // The hub may have finished and saved it while this page was away.
      if (reason && !demo) void showSavedReply(requestedSession ?? sessionId.current, text, askedAt);
    };
    const ordinaryTextTurn = source === 'typed' && !demo && !resumed &&
      !excerpts?.length && !history && !board && !cloudHistory && !cardSource && !onAdmitted;
    const reconnectTurn = !!resumed || (reconnectChat && secureRandom && !demo);
    const savePartial = saveInterruptedText;
    const streamBody = image ? image.body : { message: text, agent: turnAgent, tool_events: true, turn_events: true,
      ...(released?.hub ? { held_id: released.hub } : {}),
      ...(source==='typed' && directReply && !text.trim().startsWith('/') ? { reasoning: 'none' } : {}),
      ...(passages(excerpts).length ? { attachments: passages(excerpts) } : {}),
      ...(keptFiles(excerpts).length ? { attached_files: keptFiles(excerpts) } : {}),
      ...(onAdmitted && excerpts?.length ? { require_full_attachments: true } : {}),
      ...(cardSource ? { workshop_source: { board_id: cardSource.boardId, card_id: cardSource.cardId, version: cardSource.version },
        allow_workshop_cloud: allowWorkshopCloud } : {}),
      ...(board ? { board_references: board.boardReferences, ...(board.allowBoardCloud ? { allow_board_cloud: true } : {}) } : {}),
      ...(history ? { history_reference: history.reference } : {}),
      ...(cloudHistory ? { cloud_history: cloudHistory } : {}),
      ...(turnModel ? { provider: turnModel.provider, model: turnModel.model } : {}),
      ...(requestedSession ? { session_id: requestedSession, expected_session_instance: requestedInstance } : {}) };
    // H060: the hub did not run this message. It waits there, or it was sent before.
    const notRun = (receipt: { state?: string }, said: string) => {
      const kept = receipt.state === 'held' || receipt.state === 'already_held';
      const line = { role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()), text: said };
      setMessages(messages => [...messages.filter(message => message._turnId !== id &&
        // A message the hub neither ran nor kept stays readable here.
        (message._draftTurnId !== id || (!kept && !released && !onAdmitted))), ...(kept ? [] : [line])]);
      if (submission === lastTypedSubmit.current) lastTypedSubmit.current = { text: '', at: 0 };
      reportReference(false);
      hubHeldNow.current.refresh();
      settle(source === 'voice' ? said : '');
    };
    const refusedSession = (replaced: boolean) => {
      if (source === 'voice') voiceRef.current?.refuse?.('This chat was replaced or removed, so what you said was not sent. Open a chat and say it again.');
      reportReference(false);
      if (submission===lastTypedSubmit.current) lastTypedSubmit.current={text:'',at:0};
      if (released?.hub) hubHeldNow.current.refresh();
      else if (released && samePrincipal()) {
        updateHeld(items => items.includes(released) ? items : [...items, released].sort((a,b) => a.id-b.id));
        setHeldProblem('stale');
      }
      if (requestedSession && requestedSession===sessionId.current && requestedInstance===sessionInstance.current && samePrincipal()) {
        const draft=!released && !resumed && source==='typed' && !onAdmitted && !history && !board && !excerpts?.length ? [text] : [];
        setMissingChat(previous=>({session:requestedSession,samePrincipal,replaced,
          drafts:[...(previous?.session===requestedSession && previous.samePrincipal() ? previous.drafts : []),...draft]}));
        setMessages(messages=>messages.filter(message=>message._draftTurnId!==id && message._turnId!==id));
      }
      settle('');
    };
    if (!demo && requestedSession && !requestedInstance) { refusedSession(true); return; }
    const onStreamEvent = (evt: any) => {
      if(closed||epoch!==turnEpoch.current||ctl.signal.aborted)return;
      if (evt.type === 'session_replaced') { refusedSession(true); return; }
      if (evt.type === 'replay') {
        // The reply is drawn again from its first word.
        streamed = '';
        if (questionTurn.current === id) { questionTurn.current = null; setQuestion(null); }
        updateBubble(message => ({ ...message, text: '', tools: undefined, events: undefined, _status: undefined, _turnNotice: evt.shortened
          ? (lang === 'ro' ? 'Începutul răspunsului apare când se termină.' : 'The start of this reply appears when it finishes.') : undefined }));
        return;
      }
      receivedFrame=true;
      // An authoritative end may win the race with a pending interrupt.
      if(textTurns.current.get(id)?.stopping && evt.type !== 'end')return;
      const interrupted = Array.isArray(evt.notices) && evt.notices.some((notice:any)=>notice?.code==='turn_interrupted');
      // `start` is pre-lease, and a token may be a synthetic refusal. Reviewed input is
      // accepted only when the server reports a successful terminal completion. A model for one
      // message (H364) is checked before the stream opens, so any frame says it was taken.
      if (onAdmitted && !admitted && ((turnModel && !cloudHistory) || (evt.type === 'end' &&
          ['answered','command','pending_approval'].includes(evt.outcome?.completion?.kind) && !interrupted))) {
        admitted = true;
        onAdmitted();
      }
      if (evt.type === 'start') {
        if(id===latestTextTurn.current && !vision)setThinking({ label: t.think, route: [String(evt.agent || turnAgent).toUpperCase()] });
        const startedAt=Date.now();
        updateBubble(message=>({...message,who:evt.agent||turnAgent,_startedAt:message._startedAt??startedAt}));
      } else if (evt.type === 'clarify') {
        const prompt=pendingQuestion(evt);
        if(prompt){questionTurn.current=id;setQuestion(prompt);tellAway('input',':'+prompt.id);}
      } else if (evt.type === 'token') {
        streamed += evt.text || '';
        // H5.16: forward the delta to the voice loop's streaming-speak session so
        // sentence #1 is synthesized while the model is still writing sentence #2.
        // No-op unless a voice turn opened a session (typed turns stay silent).
        try { if(source==='voice' && streamed.length>spoken)voiceRef.current?.pushSpeakDelta(streamed.slice(spoken)); } catch { /* never break the stream over TTS */ }
        spoken=Math.max(spoken,streamed.length);   // a replayed start is not said twice
        const tokenAt=Date.now();
        updateBubble(message=>({...message,text:streamed,_status:undefined,_firstTokenAt:message._firstTokenAt??tokenAt}));
      } else if (evt.type === 'tool') {
        // H137 — one card per tool call, updated in place (no arguments or results ride here).
        updateBubble(message=>({...message,tools:mergeToolEvent(message.tools,evt.event)}));
      } else if (evt.type === 'turn_event') {
        // H194 — a step of this reply, in its place: a tool call, a thought, an approval.
        updateBubble(message=>({...message,events:mergeTurnEvent(message.events,evt.event)}));
      } else if (evt.type === 'status') {
        // H412 — what the hub does before there is an answer: a compaction, a page being read.
        const line=evt.status;
        if (typeof line?.text === 'string') updateBubble(message=>({...message,
          _status:line.kind === 'page' && line.phase === 'done' ? undefined : line.text.slice(0,300)}));
      } else if (evt.type === 'outcome_progress') {
        if (id === latestTextTurn.current) setCurrentOutcome(turnOutcome(evt.outcome));
        else if (id === Math.min(...textTurns.current.keys())) setOlderOutcome({ turn: id, outcome: turnOutcome(evt.outcome) });
      } else if (evt.type === 'end' && evt.held && typeof evt.held === 'object') {
        if (typeof evt.session_id === 'string' && !requestedSession) selectSession(evt.session_id, undefined, false, evt.session_instance);
        notRun(evt.held, typeof evt.text === 'string' ? evt.text : '');
      } else if (evt.type === 'end' && evt.image) {
        const ts = fmtTimeShort(new Date());
        let shown: any;
        try { shown = { role: 'vision', ...keptVisionAnswer(evt), ts }; }
        catch (error) { shown = { role: 'agent', who: 'system', text: `Vision analysis failed: ${(error as Error).message}`, ts }; }
        updateBubble(() => ({ ...shown, _turnId: id }));
        tellAway(shown.role === 'vision' ? 'finished' : 'failed');
        settle(shown.role === 'vision' ? shown.text : '');
      } else if (evt.type === 'end') {
        const problem = historyProblem(evt);
        // A refused snapshot can end the stream with a generic error after visible tokens.
        const incomplete = interrupted || (!!problem && evt.session_id === null);
        const finalText = incomplete && streamed ? streamed : typeof evt.text === 'string' ? evt.text : streamed;
        if (problem && samePrincipal()) {
          const session = typeof evt.session_id === 'string' ? evt.session_id : requestedSession || '';
          setUnconfirmed(items => [...items,{id,session,full:problem === 'history_disk_full',incomplete,question:text,reply:finalText}]);
        }
        // The stream can finish before the separate Steer request returns.
        guidance.end = evt.steering;
        if (!requestedSession && typeof evt.session_id === 'string') {
          guidance.session = evt.session_id;
          guidance.instance = evt.session_instance || null;
        }
        if (guidance.end) updateHeld(items => items.filter(item => !consumedGuidance(guidance, item)));
        if (board) {
          const recorded = boardSources(evt.board_sources);
          const used = Array.isArray(evt.board_sources) && recorded.length === board.boardReferences.length &&
            recorded.every((item, index) => item.board === board.boardReferences[index].board &&
              item.task_id === board.boardReferences[index].task_id && item.source === board.boardReferences[index].source &&
              item.sha256 === board.boardReferences[index].sha256);
          if (!used) {
            setMessages(messages => [...messages.filter(message => message._turnId !== id && message._boardTurnId !== id),
              { role: 'agent', who: 'system', text: lang === 'ro' ? '⚠ Sursa din tablou nu a fost folosită. Pasajele rămân pregătite.' : '⚠ The board source was not used. Your reviewed passages remain staged.', ts: fmtTimeShort(new Date()) }]);
            reportBoard(false); settle(''); return;
          }
          setMessages(messages => messages.map(message => message._boardTurnId === id ? { ...message, boardSources: recorded } : message));
          boardAccepted = true;
          reportBoard(true);
        }
        const referenceUsed = evt.history_source_used === true && typeof evt.session_id === 'string';
        reportReference(referenceUsed);
        if (history && !referenceUsed) {
          setMessages(messages => [...messages.filter(message => message._turnId !== id && message._historyTurnId !== id), { role: 'agent', who: 'system',
            role_label: '', ts: fmtTimeShort(new Date()), text: lang === 'ro'
              ? '⚠ Sursa conversației nu a putut fi folosită. Ciorna și pasajul sunt păstrate; revizuiește sursa înainte de o nouă trimitere.'
              : '⚠ The chat source could not be used. Your draft and passage are preserved; review the source before sending again.' }]);
          settle(''); return;
        }
        const activity = text.trim().startsWith('/') || evt.agent === 'system' ? null : toolActivity(evt.outcome?.tools);
        const calls = modelCalls(evt.model_calls);
        const receipt = calls.length ? { prov: { models: calls }, replyUsage: replyUsage(evt.reply_usage) } : {};
        const changed = typeof evt.session_id === 'string' && evt.session_id !== sessionId.current;
        if (typeof evt.session_id === 'string') {
          if (!requestedSession) updateHeld(items => items.map(item => item.session === null && item.originTurn === id ? { ...item, session: evt.session_id, instance: evt.session_instance || null } : item));
          if (requestedSession && evt.session_id === requestedSession && requestedInstance &&
              evt.session_instance !== requestedInstance) warnReplacement();
          else selectSession(evt.session_id, undefined, false, evt.session_instance);
        }
        if(id===latestTextTurn.current) setCurrentOutcome(changed && sessionChange(text)
          ? null : turnOutcome(evt.outcome));
        // The hub's own words for a call that failed: no model answered, and nothing follows by itself.
        if (id===latestTextTurn.current && ['failed','unavailable','timeout'].includes(evt.outcome?.completion?.kind) && /^(⚠|\[)/.test(finalText)) {
          const tools = evt.outcome.tools;
          const acted = !!tools && (tools.executed !== 0 || tools.queued !== 0);   // executed is null when the hub cannot tell
          setUnanswered({ turn: id, acted, question: !acted && ordinaryTextTurn && !text.trimStart().startsWith('/') ? { id: ++heldSerial.current, text,
            agent: turnAgent, session: evt.session_id ?? null, instance: evt.session_instance ?? null, samePrincipal, originTurn: id } : null });
        }
        // H674: what the owner should know beside the reply (e.g. the summary was deferred).
        const notes = noticeMessages(evt, fmtTimeShort(new Date())).filter(note => note.notice !== problem);
        if (changed && sessionChange(text)) {
          const said = { role: 'agent', who: evt.agent || turnAgent, role_label: '', ts: fmtTimeShort(new Date()), text: finalText, _complete: true,
            toolActivity: activity, ...receipt, files: replyFiles(evt.attachments) };
          if (sessionChange(text) === 'copy') {
            const commandEpoch = turnEpoch.current;
            readSelected(evt.session_id)
              .then((r: any) => {
                if (sessionId.current === evt.session_id && turnEpoch.current === commandEpoch && Array.isArray(r?.turns)) {
                  if (acceptsSnapshot(r)) {
                    selectSession(evt.session_id, r.turns, false, r.session_instance);
                    // The transcript replaces the page, and what the command said (the session's
                    // state, a prompt to edit) is not in it. A retry's reply is already its last turn,
                    // unless the turn failed: that end event has no outcome.
                    const stored = /^\/retry\b/i.test(text.trim()) && evt.outcome !== null;
                    setMessages(m => [...m, ...(stored ? [] : [said]), ...notes]);
                  }
                }
              })
              .catch(() => {});
          }
          setMessages([said]);
        } else {
          // H194: the hub's name for this question and its reply, so either can be gone back to.
          const named = typeof evt.exchange === 'string' ? { exchange: evt.exchange } : {};
          if (named.exchange) setMessages(messages => messages.map(message => message._draftTurnId === id ? { ...message, ...named } : message));
          updateBubble(message=>({...message,...named,text:finalText,who:evt.agent||turnAgent,_turnNotice:undefined,_status:undefined,approvals:approvalIds(evt.pending_approvals),files:replyFiles(evt.attachments),
            toolActivity:activity,_complete:!incomplete,_stopPending:false,...receipt}));
        }
        if (notes.length) setMessages((m) => [...m, ...notes]);
        const cards = approvalIds(evt.pending_approvals);
        // a command such as /retry answers in another conversation than the one it was sent from
        const at = typeof evt.session_id === 'string' && evt.session_id !== guidance.session
          ? { session: evt.session_id, instance: evt.session_instance || null } : guidance;
        if (cards.length) tellAway('approval', '', cards, at);
        else tellAway(incomplete || ['failed','unavailable','timeout'].includes(evt.outcome?.completion?.kind) ? 'failed' : 'finished', '', [], at);
        settle(finalText);
      }
    };
    const streamCall = reconnectTurn
      ? postReconnectStream(image?.path ?? '/chat/stream', streamBody, onStreamEvent, { signal: ctl.signal, admin: streamAdmin,
        savePartial, session: requestedSession, instance: requestedInstance, onKept: seconds => { keptFor = seconds; }, handedOver: () => handedOver,
        ...(resumed ? { attach: { take: resumed.take, after } } : {}),
        turnId: wireTurnId, isCurrent: () => samePrincipal() && (closed ||
          (epoch === turnEpoch.current && requestedGeneration === sessionGeneration.current &&
            (requestedSession === null || requestedSession === sessionId.current))),
        onReconnectStateChange: (active, retry) => {
          if (active && retry) retryReconnect.current.set(id, retry); else retryReconnect.current.delete(id);
          setReconnectingTurns(current => {
            const next = new Map(current);
            if (active) next.set(id, keptFor); else next.delete(id);
            return next;
          });
        } })
      : postStream('/chat/stream', streamBody, onStreamEvent,
        { signal: ctl.signal, admin: streamAdmin, headers: { 'X-Nerva-Turn-Id': wireTurnId,
          'X-Nerva-Save-Partial': savePartial ? 'auto' : '0' } });
    streamCall.then(() => {
      // EOF without an end frame must still release the composer and voice promise.
      if(closed || textTurns.current.get(id)?.stopping)return;
      reportReference(false);
      if(epoch===turnEpoch.current && !ctl.signal.aborted)incomplete();
      else settle('');
    }).catch((err) => {
      if(textTurns.current.get(id)?.stopping)return;
      reportReference(false);
      if(closed||epoch!==turnEpoch.current){settle(streamed);return;}
      if (holdEnabledNow.current && err?.name === 'TypeError') holdAfterStop.current = true;
      if(!closed && epoch===turnEpoch.current && id===latestTextTurn.current)setCurrentOutcome(null);
      if (requestedSession && err?.status===409 && err?.body?.error==='session_replaced') { refusedSession(true); return; }
      if (requestedSession && err?.status===404 && err?.body?.error==='session_not_found') { refusedSession(false); return; }
      if (released?.hub && err?.status === 409 && err?.body?.detail === 'held_message_changed') {
        notRun({}, lang === 'ro' ? 'Mesajul reținut s-a schimbat pe hub, așa că nu a fost trimis. Verifică lista de mai jos.'
          : 'The held message changed on the hub, so it was not sent. Check the list below.');
        return;
      }
      if (err?.reconnectEnd === 'moved') {
        settle('');
        markIncomplete(lang === 'ro' ? 'Răspunsul continuă în altă fereastră.' : 'This reply continues in another window.');
        void continueLiveNow.current();
        return;
      }
      if (resumed && !receivedFrame && err?.name !== 'AbortError') {
        // Gone before it could be drawn: the saved conversation is what there is.
        settle('');
        setMessages(messages => messages.filter(message => message._turnId !== id));
        void showSavedReply(requestedSession, text, 0);
        return;
      }
      if((receivedFrame || err?.reconnectUncertain) && !err?.neverAccepted && err?.name!=='AbortError'){
        const unavailable = err?.reconnectUncertain && (err.status===404 || err.status===409);
        incomplete(err?.reconnectEnd ?? (unavailable ? 'unavailable' : undefined));
        return;
      }
      if (vision && err?.name !== 'AbortError') {
        updateBubble(() => ({ role: 'agent', who: 'system', ts: fmtTimeShort(new Date()), _turnId: id,
          text: `Vision analysis failed: ${String(err?.body?.error ?? err?.message).slice(0, 240)}` }));
        settle(''); return;
      }
      if (history && err?.name !== 'AbortError') {
        setMessages(messages => [...messages.filter(message => message._turnId !== id && message._historyTurnId !== id), { role: 'agent', who: 'system',
          role_label: '', ts: fmtTimeShort(new Date()), text: lang === 'ro'
            ? '⚠ Sursa conversației a fost refuzată sau s-a schimbat. Ciorna și pasajul sunt păstrate; revizuiește din nou.'
            : '⚠ The chat source was refused or changed. Your draft and passage are preserved; review it again.' }]);
        settle(''); return;
      }
      if (turnModel && err?.body?.error === 'message_model_unavailable') {
        setMessages(messages => [...messages.filter(message => message._turnId !== id && message._draftTurnId !== id), {
          role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()), text: `⚠ ${String(err.body.detail).slice(0, 600)}` }]);
        settle(''); return;
      }
      if (cloudHistory && err?.name !== 'AbortError') {
        setMessages(messages => [...messages.filter(message => message._turnId !== id && message._draftTurnId !== id), {
          role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()), text: lang === 'ro'
            ? '⚠ Trimiterea cu mesaje anterioare a fost refuzată sau conversația s-a schimbat. Ciorna este păstrată; revizuiește din nou.'
            : '⚠ Sending earlier turns was refused or the conversation changed. Your draft is kept; review again.' }]);
        settle(''); return;
      }
      // A user Stop (AbortError) is a clean outcome, not a failure: the partial
      // text already streamed into the bubble stays, no error notice — and the
      // server's disconnect path guarantees no partial is persisted to memory.
      if (err && err.name === 'AbortError') { settle(streamed); return; }
      if (onAdmitted && err?.body?.detail === 'attachment_not_kept') {
        setMessages(m => [...m, { role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()),
          text: lang === 'ro' ? 'Un fișier ales nu mai este păstrat, așa că mesajul nu a fost trimis. Atașează fișierul din nou.'
            : 'A chosen file is no longer kept, so the message was not sent. Attach the file again.' }]);
        settle(''); return;
      }
      if (onAdmitted && err?.status === 413 && err?.body?.detail === 'attachment_limit') {
        setMessages(m => [...m, { role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()),
          text: keptFiles(excerpts).length ? (lang === 'ro' ? 'Textul fișierelor depășește ce duce un mesaj, așa că nu s-a trimis nimic. Scoate un fișier sau o referință @file și retrimite.'
            : 'The text of the files is more than one message carries, so nothing was sent. Leave out a file or an @file reference and send again.') : lang === 'ro' ? 'Pasajele depășesc limita pentru atașamente. Scurtează selecția sau elimină o referință @file și retrimite.'
            : 'The passages exceed the attachment limit. Shorten a selection or remove an @file reference and send again.' }]);
        settle(''); return;
      }
      if (err?.body?.detail === 'chat_agent_unavailable') {
        setMessages((m) => [...m, { role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()),
          text: lang === 'ro'
            ? '⚠ Agentul selectat nu mai este disponibil. Reîmprospătează pagina, alege un agent activ și trimite din nou.'
            : '⚠ The selected agent is no longer available. Refresh the page, choose an enabled agent, and send again.' }]);
        settle('');return;
      }
      // HONESTY: never fabricate a reply. The staged mock is for DEMO only; otherwise
      // surface the real failure (e.g. no model loaded / backend offline).
      if (demo && textTurns.current.size===1) {
        settle('');setMessages(messages=>messages.filter(message=>message._turnId!==id));runMock(activeId);return;
      }
      tellAway('failed');
      // In the owner's language, and naming controls the Ledger frame has (the classic ◐ DEMO badge is gone)
      setMessages((m) => [...m, { role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()), text: lang === 'ro'
        ? '⚠ Niciun răspuns — backendul de model nu poate fi accesat sau niciun model nu este încărcat. Încarcă un model (Setări › Configurarea modelului) sau, pentru a previzualiza interfața, activează exemplul demo din căutare (Ctrl K).'
        : '⚠ No reply — the model backend is unreachable or no model is loaded. Load a model (Settings › Model setup), or turn the demo sample on from search (Ctrl K) to preview the interface.' }]);
      settle('');
    });
  }).finally(() => { if (!demo) { hubHeldNow.current.refresh(); void showSavedReplies(); notifyDesktopConversation(); chatClaim.current?.changed(); } }), [t, activeId, agents, recipientReady, runMock, demo, thinking, selectSession, lang, clearRecipient, reconnectChat, saveInterruptedText, updateHeld, warnReplacement, acceptsSnapshot, showSavedReply, showSavedReplies]);

  /** Continues the replies of this conversation that no page is reading: after a reload, or when
   *  the window that had them closed. One that another page still reads is offered, not taken. */
  const continueLive = useCallback(async ({ reread = false, take = false }: { reread?: boolean; take?: boolean } = {}) => {
    const id = sessionId.current, instance = sessionInstance.current, principal = recipientPrincipal();
    if (demo || !id || !instance) return;
    const attempt = ++liveAttempt.current;
    const current = () => attempt === liveAttempt.current && sessionId.current === id && sessionInstance.current === instance &&
      recipientPrincipal() === principal && ownershipNow.current !== 'peer';
    const idle = () => !textTurns.current.size && !turnBusy.current;
    let watched: string[] = [];
    for (let round = 0; ; round++) {
      const listed = (await liveReplies(id)).filter(reply => reply.instance === instance);
      if (!current()) return;
      const own = new Set(Array.from(textTurns.current.values(), turn => turn.wireTurnId));
      const live = listed.filter(reply => !own.has(reply.turnId));
      const waiting = take ? [] : live.filter(reply => reply.attached);
      const ready = live.filter(reply => !waiting.includes(reply));
      reread ||= watched.some(turn => !live.some(reply => reply.turnId === turn));   // it ended elsewhere
      if (reread || ready.length) {
        let replies: Array<{ reply: LiveReply; row?: any }> = ready.map(reply => ({ reply }));
        if (idle()) {
          const view = await readSelected(id).catch(() => null);
          if (!current()) return;
          if (view && idle()) {
            const merged = withLiveReplies(view.turns, ready);
            selectSession(id, merged.rows, false, view.session_instance);
            replies = merged.replies;
          }
        }
        let earlier: Promise<unknown> | undefined;
        for (const { reply, row } of replies) earlier = runTurn(reply.question, 'typed', undefined, false, undefined, undefined, undefined, undefined,
          undefined, false, { reply, row, take, earlier: reply.beganAt === null && reply.saves && !take ? earlier : undefined });
      }
      reread = false;
      watched = waiting.map(reply => reply.turnId);
      // A page that is reloading or closing lets go within a moment.
      setElsewhere(round >= 4 && waiting.length > 0);
      if (!waiting.length) return;
      await new Promise(resolve => setTimeout(resolve, round < 4 ? 1000 : 4000));
      if (!current()) return;
    }
  }, [demo, readSelected, selectSession, runTurn]);
  continueLiveNow.current = continueLive;
  const handedBack = useRef(() => {});
  // Unsent text goes from window to window with the agent it was written to (set below).
  const draftRecipient = useRef<() => string>(() => '');
  const draftArrived = useRef<(text: string, recipient: string) => void>(addDraft);
  const draftLeft = useRef<(text: string) => void>(() => {});
  const returning = useRef<string | null>(null);   // the chat being opened here for that
  useEffect(() => {
    ownershipNow.current = null;
    setOwnership(null); setElsewhere(false);
    if (demo || !activeSessionId || !activeInstance) return;
    const claim = claimChat({ principal: recipientPrincipal(), session: activeSessionId, instance: activeInstance,
      popout: isPopout(), hadIt: hadChat(activeSessionId),
      preferred: hasDesktopBridge() && !floating }, {
      onState: state => {
        const before = ownershipNow.current;
        ownershipNow.current = state;
        setOwnership(state);
        noteChatOwner(state === 'owner' ? activeSessionId : null);
        if (state === 'peer') {
          liveAttempt.current++;
          setElsewhere(false);
          setWindowNotice(notice => notice === 'opened' ? null : notice);
          endPopout();
          for (const turn of [...textTurns.current.values()]) turn.handOver();
          return;
        }
        setPoppedOut(false);
        void continueLiveNow.current({ reread: before === 'peer' });
      },
      canMove: () => !abortRef.current && Array.from(textTurns.current.values()).every(turn => turn.isKept()),
      yields: () => !turnBusy.current && !textTurns.current.size && !heldNow.current.length && !isPopout()
        && !(composerDraft.current?.read() ?? waitingDraft.current).trim(),
      release: () => { for (const turn of [...textTurns.current.values()]) turn.handOver(); },
      draft: () => composerDraft.current?.read() ?? waitingDraft.current,
      recipient: () => draftRecipient.current(),
      draftMoved: text => {
        if (composerDraft.current) composerDraft.current.clear(text);
        else if (waitingDraft.current === text) waitingDraft.current = '';
        draftLeft.current(text);
      },
      onDraft: (text, recipient) => draftArrived.current(text, recipient),
      onChanged: () => { void refreshPeer.current(); },
    });
    chatClaim.current = claim;
    if (returning.current === activeSessionId) void claim.ready.then(() => { if (chatClaim.current === claim) handedBack.current(); });
    returning.current = null;
    return () => {
      liveAttempt.current++;
      if (chatClaim.current === claim) chatClaim.current = null;
      claim.stop();
    };
  }, [demo, activeSessionId, activeInstance, watchIdentity]);
  // "Open in app" brings the floating window's chat into this one, with its reply and unsent text.
  useEffect(() => {
    if (floating || demo || !hasDesktopBridge()) return;
    const back = () => handedBack.current();
    window.addEventListener('nerva-desktop-handoff', back);
    return () => window.removeEventListener('nerva-desktop-handoff', back);
  }, [floating, demo]);
  // The floating window is given a chat by the main one, unless that would lose something it holds.
  const popoutOffered = useRef<Parameters<typeof receivePopout>[0]>(() => 'busy');
  useEffect(() => floating && !demo ? receivePopout(offer => popoutOffered.current(offer), () =>
    isPopout() && sessionId.current && sessionInstance.current ? { session: sessionId.current, instance: sessionInstance.current } : null) : undefined, [floating, demo]);

  const runVision=useCallback(async(text:string,draft:VisionDraft)=>{
    if(turnBusy.current||thinking||textTurns.current.size>0)return;
    if(!demo&&reconnectChat&&sessionInstance.current&&typeof crypto.getRandomValues==='function'){
      await runTurn(text,'typed',undefined,false,undefined,undefined,undefined,undefined,undefined,false,undefined,draft);
      return;
    }
    turnBusy.current=true;
    setSwitchDropped(null);   // a sent turn ends the line about a dropped change of recipient (runTurn)
    setCurrentOutcome(null);
    const epoch=++turnEpoch.current,controller=new AbortController();abortRef.current=controller;
    setMessages(messages=>[...messages,{role:'user',text,imageNames:[...draft.names],ts:fmtTimeShort(new Date())}]);
    setThinking({label:'Vision analysis',vision:true,route:null});
    try {
      const answer=await describeImages(text,draft,controller.signal);
      if(epoch!==turnEpoch.current||controller.signal.aborted)return;
      setMessages(messages=>[...messages,{role:'vision',...answer,ts:fmtTimeShort(new Date())}]);
    } catch(error){
      if(epoch!==turnEpoch.current||controller.signal.aborted)return;
      setMessages(messages=>[...messages,{role:'agent',who:'system',text:`Vision analysis failed: ${(error as Error).message}`,ts:fmtTimeShort(new Date())}]);
    } finally {
      if(epoch===turnEpoch.current){turnBusy.current=false;abortRef.current=null;setThinking(null);}
    }
  },[thinking,demo,reconnectChat,runTurn]);
  /** H522: a vision model describes the pictures, then the agent answers from that text. */
  const runDescribed=useCallback(async(text:string,draft:VisionDraft,directReply:boolean)=>{
    if(turnBusy.current||thinking||textTurns.current.size>0)return;
    turnBusy.current=true;
    setSwitchDropped(null);setCurrentOutcome(null);
    const epoch=++turnEpoch.current,chat=sessionId.current,controller=new AbortController();abortRef.current=controller;
    const say=(message:object)=>setMessages(messages=>[...messages,{...message,ts:fmtTimeShort(new Date())}]);
    say({role:'user',text,imageNames:[...draft.names]});
    setThinking({label:'Vision analysis',route:null});
    let seen:Awaited<ReturnType<typeof describeImages>>|null=null;
    try { seen=await describeImages(text,draft,controller.signal); }
    catch(error){
      if(epoch===turnEpoch.current&&!controller.signal.aborted)say({role:'agent',who:'system',text:`Vision analysis failed: ${(error as Error).message}`});
    }
    if(epoch!==turnEpoch.current)return;
    turnBusy.current=false;abortRef.current=null;setThinking(null);
    if(!seen||controller.signal.aborted)return;
    if(chat!==sessionId.current){
      say({role:'agent',who:'system',text:lang==='ro'?'Ai deschis altă conversație cât timp se descriau imaginile, așa că întrebarea nu a ajuns la agent.'
        :'Another chat was opened while the images were described, so the question did not reach the agent.'});
      return;
    }
    say({role:'vision',...seen});
    void runTurn(text,'typed',[descriptionFor(draft.names,seen)],directReply,undefined,undefined,undefined,undefined,undefined,false,undefined,undefined,undefined,true);
  },[thinking,runTurn,lang]);
  const stopTurn=useCallback(()=>{
    questionTurn.current=null;setQuestion(null);
    turnEpoch.current++;
    for(const turn of textTurns.current.values()){turn.controller.abort();turn.settle('');}
    abortRef.current?.abort();abortRef.current=null;turnBusy.current=false;
    setCurrentOutcome(null);
    timers.current.forEach(clearTimeout);timers.current=[];setThinking(null);
  },[]);
  /** *talkedOver*: the owner says the next thing already, so nothing is held back for them (H611). */
  const stopTextTurn=useCallback((id:number,talkedOver=false)=>{
    const turn=textTurns.current.get(id);
    if(!turn || turn.stopping)return;
    if (holdFollowups && !talkedOver) holdAfterStop.current = true;
    turn.stopping=true;
    turn.attachNow();   // only a page that reads a reply can end it for certain
    if(questionTurn.current===id){questionTurn.current=null;setQuestion(null);}
    setMessages(messages=>messages.map(message=>message._turnId===id?{...message,_stopPending:true}:message));
    const epoch=turnEpoch.current, interrupt=new AbortController();
    const finish=(confirmed:boolean)=>{
      if(turn.stopTimeout)clearTimeout(turn.stopTimeout);
      if(epoch!==turnEpoch.current || textTurns.current.get(id)!==turn)return;
      turn.controller.abort();
      turn.settle('');
      if(id===latestTextTurn.current){
        latestTextTurn.current=Math.max(0,...textTurns.current.keys());
        setCurrentOutcome(null);
        if(textTurns.current.size)setThinking({label:'',route:null});
      }
      turn.markStop(confirmed);
    };
    turn.stopTimeout=window.setTimeout(()=>{interrupt.abort();finish(turn.stopConfirmed===true);},2500);
    const stop = (signal?: AbortSignal) => postStop(turn.wireTurnId, turn.admin, signal, !talkedOver).then(result => {
      if (result.held) hubHeldNow.current.refresh();
      return result.stopped;
    });
    const stoppedIn = sessionId.current;
    const waits = (on: boolean) => {
      const next = new Map(unansweredStopsNow.current);
      if (on) next.set(id, stoppedIn); else next.delete(id);
      setUnansweredStops(unansweredStopsNow.current = next);
    };
    waits(true);
    // What was written before the hub answered joins its own list, still unsent. A message being
    // sent by hand stays out of that, and none is sent by hand while it moves.
    const answered = async () => {
      waits(false);
      if (releasingHeld.current) return;
      releasingHeld.current = true;
      try {
        for (const item of heldNow.current.filter(entry => entry.forStop && entry.session === sessionId.current
          && entry.instance === sessionInstance.current && entry.samePrincipal())) {
          if (await hubHeldNow.current.hold(item.text, item.agent)) updateHeld(items => items.filter(entry => entry !== item));
        }
      } finally { releasingHeld.current = false; }
    };
    void stop(interrupt.signal).then(stopped => { void answered(); return stopped; }, error => {
        // No answer from the hub. It goes on with a reply nobody reads, so the Stop is offered
        // again until it answers (H060); a page that closes meanwhile gives that up.
        if (error instanceof HubRefusal || demo) { void answered(); return false; }
        void stopWhenBack(stop).then(async stopped => {
          await answered();
          if (stopped !== null) setMessages(messages => messages.map(message => message._turnId === id ? { ...message,
            _turnNotice: lang === 'ro'
              ? stopped ? 'Hubul a răspuns din nou și a oprit răspunsul. Un pas deja început se poate totuși încheia.'
                : 'Hubul a răspuns din nou; nu mai era nimic de oprit. Verifică istoricul și activitatea.'
              : stopped ? 'The hub answered again and stopped this reply. An already running step may still finish.'
                : 'The hub answered again; there was nothing left to stop. Check history and activity.' } : message));
        });
        return false;
      }).then(confirmed=>{
        if(epoch!==turnEpoch.current || textTurns.current.get(id)!==turn)return;
        if(confirmed){turn.stopConfirmed=true;return;} // wait for a queued terminal end
        if(turn.stopTimeout)clearTimeout(turn.stopTimeout);
        turn.stopTimeout=window.setTimeout(()=>finish(false),250);
      });
  },[holdFollowups, demo, lang]);
  // Whom the owner may choose: the hub's roster offers them (selectableChatAgents); without that
  // roster, Jarvis alone — App's own default, which needs none (runTurn and submit take it so). The
  // To reads the same rule (home/talk/RecipientPicker.tsx recipientChoosable) to hold its switch.
  const canChooseRecipient = useCallback((id: string) => recipientChoosable(id, agents, demo), [agents, demo]);
  // The recipient changes; the Dossier does not open (opening an agent never changes who the owner
  // writes to, PHASE_B_PLAN.md §3.2). It stops a reply being written, so while one is in flight it is
  // called only once the owner has answered the To's question (RecipientPicker); "Write to <Agent>"
  // from the sheet or the Dossier calls it at once only when no reply is being written (writeTo).
  const selectChatAgent=useCallback((id:string)=>{
    if(!canChooseRecipient(id)) return;
    if(id!==activeId)stopTurn();
    rememberRecipient(id);
  },[activeId,canChooseRecipient,stopTurn,rememberRecipient]);
  // A change of recipient the owner asked for while a reply was being written, waiting for the
  // answer in the composer's To (home/talk/types.ts RecipientSwitch; PHASE_B_PLAN.md §12 item 11).
  // App keeps it, so the question outlives the composer: leaving Home and coming back shows it
  // again. Nothing switches by itself. It belongs to the recipient it would replace, to the side of
  // the demo boundary it was asked on, and to an agent a roster the hub served still offers: when
  // any of those moves it is dropped, in the same frame (liveSwitch) and then from the state. A poll
  // the hub did not serve (GET /api/agents failed once; the loader's /status rows are not the
  // roster) drops nothing, as it drops no recipient (the effect that refuses one waits for a served
  // roster): the question stays until the owner answers it, Send stays held, and the To holds only
  // its switch, saying why, until a served roster offers the agent (switchStanding 'held').
  const [recipientSwitch, setRecipientSwitch] = useState<RecipientSwitch | null>(null);
  const switchStands = !!recipientSwitch && recipientSwitch.from === activeId && recipientSwitch.demo === demo
    && recipientSwitch.id !== activeId;
  const liveSwitch = switchStands && switchStanding(recipientSwitch!.id, agents, demo) !== 'gone' ? recipientSwitch : null;
  // A question dropped because a roster the hub served no longer offers the agent asked for is not
  // dropped in silence: the composer says so on one line (recipientSwitchDropped) until the next turn
  // sent, typed or hands-free voice (runTurn and runVision end it once they send; a turn they refuse
  // ends nothing), a change of recipient (`from`), the demo boundary, or the owner's Dismiss. Send is
  // free meanwhile. A voice turn goes to the recipient kept, as ever (PHASE_B_PLAN.md §12 item 12).
  const [switchDropped, setSwitchDropped] = useState<RecipientSwitchDropped | null>(null);
  const switchGone = switchStands && !liveSwitch;
  useLayoutEffect(() => {
    if (!recipientSwitch || liveSwitch) return;
    if (switchGone) {
      const name = knownNames.current.get(recipientSwitch.id) ?? recipientSwitch.name;
      // Text written to an agent that is gone does not go to the one shown here instead.
      if (recipientSwitch.moved) clearRecipient({ reason: 'unavailable', agent: recipientSwitch.id, name });
      else setSwitchDropped({ id: recipientSwitch.id, ...(name ? { name } : {}), from: recipientSwitch.from, demo: recipientSwitch.demo });
    }
    setRecipientSwitch(null);
  }, [recipientSwitch, liveSwitch, switchGone, clearRecipient]);
  const liveDropped = switchDropped && switchDropped.from === activeId && switchDropped.demo === demo ? switchDropped : null;
  useLayoutEffect(() => { if (switchDropped && !liveDropped) setSwitchDropped(null); }, [switchDropped, liveDropped]);
  const askRecipientSwitch = useCallback((id: string | null) => {
    // the last name the hub's roster gave the agent goes with the question, so it names the agent as
    // the owner knew it if the roster is then not served
    const name = id === null ? undefined : knownNames.current.get(id);
    setRecipientSwitch(id === null ? null : { id, from: activeId, demo, at: Date.now(), ...(name ? { name } : {}) });
  }, [activeId, demo]);
  // Text another window hands over keeps the agent it was written to. An empty message box takes that
  // agent too, checked as any choice is. A box that already holds something asks who gets it all, and
  // Send waits for the answer. Text that comes with no agent, or to words here that have none, waits
  // until the owner chooses one.
  const arrived = useRef<{ text: string; before: string; generation: number } | null>(null);
  draftRecipient.current = () => liveSwitch ? '' : initialRecipient.current?.agent ?? activeId;
  draftArrived.current = (text, recipient) => {
    const here = initialRecipient.current?.agent ?? activeId;
    const empty = composerDraft.current?.idle() !== false && !waitingDraft.current && !textTurns.current.size && !liveSwitch;
    addDraft(text);
    arrived.current = null;
    if (recipient && recipient === here) return;
    if (recipient && empty) {
      rememberRecipient(recipient);
      arrived.current = { text, before: here, generation: recipientGeneration.current };
    } else if (recipient && activeId) {
      const name = knownNames.current.get(recipient);
      setRecipientSwitch({ id: recipient, from: activeId, demo, at: Date.now(), moved: true, ...(name ? { name } : {}) });
    } else {
      clearRecipient({ reason: 'window', ...(recipient ? { agent: recipient, name: knownNames.current.get(recipient) } : {}) });
      arrived.current = { text, before: here, generation: recipientGeneration.current };
    }
  };
  // The window it came from was only reloaded and takes it back: the message box is as it was before.
  draftLeft.current = text => {
    const last = arrived.current;
    arrived.current = null;
    setRecipientSwitch(current => current?.moved ? null : current);
    if (last?.before && last.text === text && last.generation === recipientGeneration.current) rememberRecipient(last.before);
  };
  const submit=useCallback((text:string,vision?:VisionDraft,excerpts?:ChatAttachment[],directReply=false,options?:HistorySend | { awaitAdmission: true; workshopCard?: WorkshopCardRef; allowWorkshopCloud?: boolean } | BoardSend | CloudHistorySend | { turnModel: TurnModel; awaitAdmission: true }, releasing?: HeldFollowup, holdNow=false)=>{
    const local = windowCommand(text);
    if (local && !demo) {
      if (vision || excerpts?.length || options || releasing || thinking || turnBusy.current || textTurns.current.size) return false;
      const generation = sessionGeneration.current, principal = recipientPrincipal();
      setChatCommand({
        kind: local[1].toLowerCase() === 'open' ? 'open' : 'branch',
        selector: local[2]?.trim() || '', session: sessionId.current, instance: sessionInstance.current,
        current: () => generation === sessionGeneration.current && principal === recipientPrincipal() &&
          !turnBusy.current && !textTurns.current.size,
      });
      return true;
    }
    if (!demo && ownershipNow.current === 'peer' && !startsNewChat(text)) return false;   // the composer says where to write
    if (!demo && !vision && sessionId.current && !sessionInstance.current) {
      warnReplacement();
      return false;
    }
    const forStop = !demo && [...unansweredStopsNow.current.values()].includes(sessionId.current) && !text.trim().startsWith('/');
    if (!releasing && (forStop || holdNow || (holdFollowups && (turnBusy.current || textTurns.current.size > 0 || thinking ||
        reconnectingTurns.size || holdAfterStop.current || heldNow.current.some(item => !item.guidance))))) {
      const ordinary = !vision && !excerpts?.length && !options && !directReply && plainWords(text);
      if (!ordinary) { setHeldProblem('unsupported'); return false; }
      if (text.trim()) {
        if (!activeId || recipientPrincipalAtChoice.current !== recipientPrincipal()) { setHeldProblem('stale'); return false; }
        const principal = recipientPrincipal();
        const inThisTab = { text, agent: activeId, session: sessionId.current, instance: sessionInstance.current,
          samePrincipal: () => recipientPrincipal() === principal, originTurn: latestTextTurn.current, ...(forStop ? { forStop } : {}) };
        const keepHere = () => {
          updateHeld(items => [...items, { id: ++heldSerial.current, ...inThisTab }]);
          holdAfterStop.current = false;
          setHeldProblem(null);
          return true;
        };
        // The hub keeps it for every window (H060). A chat it has not named yet, an older hub or
        // one out of reach leaves it in this tab.
        if (forStop || !inThisTab.session || !inThisTab.instance || !hubHeldNow.current.list) return keepHere();
        return hubHeldNow.current.hold(text, activeId).then(kept => {
          if (kept === null) return keepHere();
          if (kept) { holdAfterStop.current = false; setHeldProblem(null); }
          return kept;
        });
      }
    }
    if (!demo && !releasing && hubHeldNow.current.list?.paused && (vision || excerpts?.length || options)) {
      setHeldProblem('unsupported');      // it cannot wait on the hub, which would refuse it
      return false;
    }
    const history = options && 'reference' in options ? options : undefined;
    if (recipientSelected.current && recipientPrincipalAtChoice.current !== recipientPrincipal()) { clearRecipient({ reason: 'signin' }); return false; }
    if (!demo && (!recipientReady || (activeId !== 'jarvis' && !selectableChatAgents(agents, false).some(agent => agent.id === activeId)))) return false;
    if(turnBusy.current || (vision && (thinking||textTurns.current.size>0)) || (thinking && textTurns.current.size===0))return false;
    if(!demo&&vision?.review_token && (vision.session_id!==sessionId.current || vision.agent!==activeId))return false;
    const cloud = options && 'cloudHistory' in options ? options : undefined;
    if (cloud && (demo || vision || excerpts?.length || isLocalOnlyAgent(activeId) ||
      cloud.cloudHistory.agent !== activeId || cloud.cloudHistory.session_id !== sessionId.current ||
      cloud.reviewedMessage !== text)) return false;
    // runVision and runTurn end the line about a dropped change of recipient once they send
    if(vision?.described)void runDescribed(text,vision,directReply);
    else if(vision)void runVision(text,vision);
    else {
      const now=Date.now();
      if(lastTypedSubmit.current.text===text && now-lastTypedSubmit.current.at<500)return false;
      lastTypedSubmit.current={text,at:now};
      if (cloud) return new Promise<boolean>(resolve => {
        let admitted = false;
        void runTurn(text, 'typed', undefined, directReply, undefined, () => { admitted = true; resolve(true); },
          undefined, cloud.cloudHistory, undefined, false, undefined, undefined, cloud.turnModel).then(() => {
            if (!admitted) {
              if (lastTypedSubmit.current.at === now && lastTypedSubmit.current.text === text) lastTypedSubmit.current = {text:'',at:0};
              resolve(false);
            }
          }, () => resolve(false));
      });
      if (options && 'turnModel' in options && options.turnModel) return new Promise<boolean>(resolve => {
        let admitted = false;
        const finish = () => {
          if (!admitted && lastTypedSubmit.current.at === now && lastTypedSubmit.current.text === text) lastTypedSubmit.current = {text:'',at:0};
          resolve(admitted);
        };
        void runTurn(text, 'typed', undefined, directReply, undefined, () => { admitted = true; resolve(true); },
          undefined, undefined, undefined, false, undefined, undefined, options.turnModel).then(finish, finish);
      });
      if (options && 'boardReferences' in options) return new Promise<boolean>(resolve => {
        const finish = (ok: boolean) => {
          if (!ok && lastTypedSubmit.current.at === now && lastTypedSubmit.current.text === text) lastTypedSubmit.current = {text:'',at:0};
          resolve(ok);
        };
        void runTurn(text, 'typed', undefined, directReply, undefined, undefined,
          { ...options, onFinished: finish }).catch(() => finish(false));
      });
      if (options && 'awaitAdmission' in options && excerpts?.length) return new Promise<boolean>(resolve => {
        let admitted = false;
        const finish = () => {
          if (!admitted && lastTypedSubmit.current.at === now && lastTypedSubmit.current.text === text) lastTypedSubmit.current = {text:'',at:0};
          resolve(admitted);
        };
        void runTurn(text, 'typed', excerpts, directReply, history, () => { admitted = true; resolve(true); },
          undefined, undefined, 'workshopCard' in options ? options.workshopCard : undefined,
          'allowWorkshopCloud' in options && options.allowWorkshopCloud === true).then(finish, finish);
      });
      void runTurn(text, releasing ?? 'typed', excerpts, directReply, history);
    }
    return true;
  },[runTurn,runVision,runDescribed,thinking,activeId,agents,demo,recipientReady,clearRecipient,holdFollowups,reconnectingTurns,updateHeld,warnReplacement]);
  /** H193: this one message waits, whether or not the owner holds every follow-up. */
  const holdNow = useCallback((text: string) => submit(text, undefined, undefined, false, undefined, undefined, true), [submit]);
  /** H193: new words for a message that waits in this tab. One being sent, or that reads otherwise by
      now, keeps its words. */
  const editHeld = useCallback((id: number, was: string, text: string): boolean => {
    const item = heldNow.current.find(entry => entry.id === id);
    if (!item || item.guidance || item.text !== was || releasingHeld.current || !item.samePrincipal() || !text.trim() || !plainWords(text)) return false;
    updateHeld(items => items.map(entry => entry === item ? { ...item, text } : entry));
    return true;
  }, [updateHeld]);
  const releaseHeld = useCallback(async (id: number): Promise<boolean> => {
    const item = heldNow.current.find(entry => entry.id === id);
    if (!item || item.guidance || releasingHeld.current) return false;
    releasingHeld.current = true;
    const recipient = recipientGeneration.current, session = sessionGeneration.current;
    try {
      if (isNetworkedOrigin() && !getToken() && !ownerSession()) await loadOwnerSession();
      const currentItem = heldNow.current.find(entry => entry.id === id);
      const stale = currentItem !== item || demo || !item.session || !item.samePrincipal() ||
        recipient !== recipientGeneration.current || session !== sessionGeneration.current ||
        item.agent !== activeId || item.session !== sessionId.current || !item.instance || item.instance !== sessionInstance.current || !recipientReady ||
        (recipientSelected.current && recipientPrincipalAtChoice.current !== recipientPrincipal());
      if (stale || turnBusy.current || textTurns.current.size > 0 || !!thinking || reconnectingTurns.size > 0) {
        setHeldProblem(stale ? 'stale' : 'busy');
        return false;
      }
      const accepted = submit(item.text, undefined, undefined, false, undefined, item);
      if (accepted !== true) { setHeldProblem('busy'); return false; }
      updateHeld(items => items.filter(entry => entry.id !== id));
      setHeldProblem(null);
      return true;
    } catch { setHeldProblem('stale'); return false; }
    finally { releasingHeld.current = false; }
  }, [activeId, demo, recipientReady, thinking, reconnectingTurns, submit, updateHeld]);
  // "Ask again" goes the way of a waiting message: the same agent and conversation or not at all, and
  // a question that cannot go now waits there with the reason.
  const askAgain = useCallback(() => {
    const question = unanswered?.question;
    if (!question || heldNow.current.some(item => item.id === question.id)) return;
    lastTypedSubmit.current = {text:'',at:0};   // the same words on purpose, not one press counted twice
    updateHeld(items => [...items, question]);
    void releaseHeld(question.id);
  }, [unanswered, updateHeld, releaseHeld]);
  const runTurnNow = useRef(runTurn);
  runTurnNow.current = runTurn;
  /** H194: goes back to one message of this chat. The hub copies what came before it; the owner goes on
      in the copy, where the message is sent like any other. Resolves with what went wrong, or null. */
  const reviseTurn = useCallback(async (exchange: string, text: string | null): Promise<string | null> => {
    const words = turnEventWords(lang);
    const from = sessionId.current, instance = sessionInstance.current;
    if (demo || !from || !instance) return words.failed;
    if (ownershipNow.current === 'peer') return words.elsewhere;
    if (thinking || turnBusy.current || textTurns.current.size > 0 || reconnectingTurns.size > 0) return words.busy;
    const principal = recipientPrincipal(), generation = sessionGeneration.current, turns = nextTextTurn.current;
    const here = () => sessionId.current === from && generation === sessionGeneration.current && recipientPrincipal() === principal &&
      turns === nextTextTurn.current;
    try {
      const made = await apiPost<{ session_id: string; session_instance: string; text: string }>(`/sessions/${encodeURIComponent(from)}/revise`,
        { exchange, expected_session_instance: instance, ...(text === null ? {} : { text }) }, { admin: true });
      if (!here()) return words.movedOn;
      const view = await readChatView(made.session_id, made.session_instance);
      if (!here()) return words.movedOn;
      const recipient = recipientSelected.current ? activeId : '';
      selectSession(made.session_id, view.turns, false, made.session_instance);
      if (recipient) rememberRecipient(recipient);        // the same conversation, so the same agent answers
      setMessages(messages => [...messages, { role: 'agent', who: 'system', role_label: '', ts: fmtTimeShort(new Date()),
        text: fmt(words.wentBack, { id: from }) }]);
      void runTurnNow.current(made.text);
      return null;
    } catch (error: any) {
      const said = error?.body?.detail;
      return typeof said === 'string' && said && error.status !== 422 ? said : words.failed;
    }
  }, [lang, demo, thinking, reconnectingTurns, activeId, selectSession, rememberRecipient]);
  /** H060: sends one message the hub keeps. The hub decides whether it still waits, once. */
  const sendHubHeld = useCallback(async (hub: string): Promise<boolean> => {
    const { list } = hubHeldNow.current;
    const item = list?.items.find(entry => entry.id === hub && entry.state === 'held');
    if (!item || !list || list.session !== sessionId.current || list.instance !== sessionInstance.current) return false;
    if (item.agent !== activeId || turnBusy.current || textTurns.current.size > 0 || !!thinking || reconnectingTurns.size > 0) {
      setHeldProblem(item.agent !== activeId ? 'stale' : 'busy');
      return false;
    }
    setHeldProblem(null);
    const principal = recipientPrincipal();
    return await submit(item.text, undefined, undefined, false, undefined, { id: -1, hub, text: item.text, agent: item.agent,
      session: list.session, instance: list.instance, samePrincipal: () => recipientPrincipal() === principal, originTurn: -1 }) === true;
  }, [activeId, thinking, reconnectingTurns, submit]);
  // Hands-free voice loop: mic → local Whisper → runTurn → speak the reply, repeat.
  const voice = useVoice({ lang: voiceCfg.lang === 'auto' ? lang : voiceCfg.lang, mode: voiceCfg.mode, ttsSource: voiceCfg.tts, micMuted: trust.mic === 'off', barge: voiceCfg.talkOver !== 'off', wakeWord: voiceCfg.wake === 'on' || voiceCfg.wake === 'browser', wakeBy: voiceCfg.wake === 'browser' ? 'browser' : 'hub',
    cues: voiceCfg.cues ? voiceCfg.cues === 'on' : undefined, onStop: () => { if (voiceTurn.current !== null) stopTextTurn(voiceTurn.current, true); }, onTurn: (text:string)=>runTurn(text,'voice'),
    onInterrupt: voiceCfg.talkOver === 'quiet' ? undefined : () => { if (voiceTurn.current !== null) stopTextTurn(voiceTurn.current, true); } });
  const microphoneState = useListeningIndicator(demo, voice.active && voice.micLive !== false, voice.standby);   // H222: the tray and the title say so
  // H602: which microphone is open, with its stop, on every page and over the full-screen views.
  const ownMicrophone = { open: voice.active && voice.micLive !== false, waiting: !!voice.standby,
    stop: () => { voice.stop(); if (voiceCfg.wake !== 'off') setVoice({ wake: 'off' }); } };
  const microphoneBar = (over = false) => <MicrophoneBar lang={frameLang} demo={demo} state={microphoneState} own={ownMicrophone} over={over} />;
  voiceRef.current = voice;
  if (voice.config) publishDefault(TALK, voice.config.talk_key);
  const talkNote = useTalkKey({ voice, overrides: shortcutOverrides, mic: trust.mic, trusted: sources?.trust === true, room: cinema, disabled: shortcutsOpen, lang: langOf(lang) });

  // Leaving DEMO is a provenance boundary, not just a URL toggle. Clear every
  // demo-owned surface in the same event before the banner disappears; the
  // next live refresh may then publish only a current evidence snapshot.
  const clearDemoDerivedState = useCallback(() => {
    setQuestion(null);
    timers.current.forEach(clearTimeout);
    timers.current = [];
    for(const turn of textTurns.current.values()){turn.controller.abort();turn.settle('');}
    questionTurn.current=null;
    abortRef.current?.abort();
    abortRef.current = null;
    turnEpoch.current++;turnBusy.current=false;
    setCurrentOutcome(null);
    setAgents([]);
    setRosterPolled(false);
    setActiveId('jarvis');
    setRecipientReady(true);
    setRecipientRefusal(null);
    setRecipientSwitch(null);
    setSwitchDropped(null);
    recipientSelected.current = false;
    setMessages([]);
    setThinking(null);
    setProvModal(null);
    setDossier(null);
    setDecisions([]);
    setTasks([]);
    setCalendar([]);
    setHeartbeat([]);
    setServerUp(false);
    setLlm({ state: 'unknown', model: null, residents: [] });
    setTrust({ mic: 'on', strict_local: false });
    setSources({ tasks: false, trust: false });
    setLocality(null);
    // The hub snapshot the frame and the pages read is demo-owned too (it holds the demo loader's
    // corpus), so it goes back to Checking… in the same event, not an effect later.
    setHub(initialHubSnapshot(false));
  }, []);
  // Popstate can also take the HUD out of DEMO. A layout effect closes that
  // path before paint; the explicit Exit control clears in its event handler.
  const previousDemo = useRef(demo);
  useLayoutEffect(() => {
    if (previousDemo.current && !demo) clearDemoDerivedState();
    else if (!previousDemo.current && demo) {
      stopTurn(); ++recipientGeneration.current;
      try { sessionStorage.removeItem(CHAT_RECIPIENT_KEY); } catch { /* storage unavailable */ }
      initialRecipient.current = null;
      recipientSelected.current = false;
      setRecipientRefusal(null);
      setRecipientSwitch(null);
      setSwitchDropped(null);
    }
    previousDemo.current = demo;
  }, [clearDemoDerivedState, demo, stopTurn]);
  const exitDemo = useCallback(() => {
    clearDemoDerivedState();
    setDemo(false);
  }, [clearDemoDerivedState, setDemo]);

  useEffect(() => () => {timers.current.forEach(clearTimeout);turnEpoch.current++;for(const turn of textTurns.current.values()){turn.controller.abort();turn.settle('');}abortRef.current?.abort();turnBusy.current=false;}, []);

  // Re-seed the hub snapshot when demo toggles (Checking…, or the demo sample), before the loader
  // below commits the new cycle.
  useEffect(() => { setHub(initialHubSnapshot(demo)); }, [demo]);

  // P1 — load live data and read it again every 30s, sooner while the hub does not answer
  // (api/refresh-loop.ts). A generation guard prevents a slower, older read from replacing a
  // newer evidence snapshot.
  useEffect(() => {
    let active = true;
    let lifecycle = 0;
    let reached = false;
    const makeRunner = () => createLatestRefreshRunner({
      loadData: () => {
        const id = lifecycle;
        return loadJarvisData(demo, () => active && id === lifecycle);
      },
      loadLocality: demo ? undefined : () => apiGet<any>('/api/analytics/locality'),
      commitData: (d) => {
        reached = demo || !!d.serverUp;
        noteRosterNames(knownNames.current, d.agents);
        setAgents(d.agents); setRosterPolled(true);
        setTasks(Array.isArray(d.tasks) ? d.tasks : []); setCalendar(d.calendar);
        setHeartbeat(d.heartbeat);
        setServerUp(!!d.serverUp); setSafeMode(d.safeMode || SAFE_MODE_OFF); setLlm(d.llm || { state: 'unknown', model: null, residents: [] });
        setSources(d.sources || { tasks: false, trust: false });
        /* Live approvals REPLACE the list only when the feed actually answered.
           `/autonomy/approvals` is admin-guarded, so on the common token-configured
           install it refuses — and an unconditional set would then wipe the demo cards
           and render an empty queue as "queue clear ✓", an all-clear derived from a 401.
           The conditional is the fail-closed half of the same rule the loader applies:
           absence of evidence never becomes evidence of absence. */
        if (d.sources && d.sources.decisions === true) {
          setDecisions((d.decisions || []).map((it, i) => ({ ...it, _id: 'live' + (it.id != null ? it.id : i) })));
        }
        if (d.trust) setTrust(d.trust);
        setHub((prev) => hubSnapshotFrom(d as HubLoaderData, prev));
      },
      commitLocality: (nextLocality) => {
        setLocality(nextLocality);
        setHub((prev) => hubWithLocality(prev, nextLocality));
      },
    });
    let runner = makeRunner();
    const poll = () => startRefreshLoop(async () => { reached = false; await runner.refresh(); return reached; });
    let loop = poll();
    const stop = () => { active = false; lifecycle++; runner.stop(); loop.stop(); };
    const invalidate = () => { lifecycle++; runner.stop(); runner = makeRunner(); };
    const resume = (event: PageTransitionEvent) => {
      if (event.persisted && !active) {
        active = true;
        lifecycle++;
        runner = makeRunner();
        loop = poll();
      }
    };
    window.addEventListener('beforeunload', invalidate);
    window.addEventListener('pagehide', stop);
    window.addEventListener('pageshow', resume);
    refreshNow.current = () => { void runner.refresh(); };
    return () => {
      refreshNow.current = () => {};
      stop();
      window.removeEventListener('beforeunload', invalidate);
      window.removeEventListener('pagehide', stop);
      window.removeEventListener('pageshow', resume);
    };
  }, [demo]);

  const rootAttrs = {
    className: 'hud-root',
    'data-look': look, 'data-scheme': scheme, 'data-accent': accent, 'data-density': density,
    'data-font': appearance.preferences.font, 'data-motion': motion, 'data-scanline': scanline, 'data-dotgrid': dotgrid,
  };

  // Theme contract §8: while Personalisation is open, its own status line (localised, with its own
  // retry) is the one live region that announces an appearance sync failure; the shell keeps quiet.
  const personalisationOpen = route.mode === 'console' && route.panel === 'appearance';
  const appearanceNotice = appearance.error && !personalisationOpen && <div role="status" style={{fontSize:'var(--n-fs-meta)', color:'var(--amber)', padding:'4px 8px'}}>
    {say(appearance.error)} <button className="tool-btn" onClick={appearance.retry}>Retry sync</button>
  </div>;
  const questionPanel=question && <PendingQuestion key={question.id} question={question} onAnswer={answerQuestion} lang={lang}/>;

  const petAgentState: AgentPetState = safeMode.enabled
    ? 'failing'
    : thinking
      ? (String(thinking.label || '').toLowerCase().includes('tool') ? 'tool' : 'thinking')
      : tasks.some((tk: any) => tk?.status === 'running')
        ? 'tool'
        : currentOutcome
          ? 'finishing'
          : 'idle';
  const petStandalone = typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('pet_overlay') === '1';
  const principalChanged = recipientSelected.current && recipientPrincipalAtChoice.current !== recipientPrincipal();
  // 'checking' only while there is a selected agent to check: a saved choice being verified, or the
  // one chosen while the hub does not serve the roster that could confirm it. With no agent
  // selected (one was dropped), it is 'choose' whatever the roster: "Checking the selected agent…"
  // would name an agent there is not.
  const recipientStatus = demo || (recipientReady && !principalChanged &&
    (activeId === 'jarvis' || selectableChatAgents(agents, false).some(agent => agent.id === activeId)))
    ? 'ready' : (initialRecipient.current || (activeId && !principalChanged && !agents.some(agent => agent.rosterSource === 'api')))
      ? 'checking' : 'choose';
  // Why there is no recipient to send to, from the first frame it is so: a recipient App still holds
  // is refused before the effect that drops it has run (a changed sign-in, an agent the roster no
  // longer offers); one already dropped carries the reason clearRecipient recorded.
  const recipientNotice: RecipientRefusal | null = recipientStatus !== 'choose' ? null
    : principalChanged ? { reason: 'signin' }
      : activeId && activeId !== 'jarvis' ? { reason: 'unavailable', agent: activeId, name: knownNames.current.get(activeId) }
        : recipientRefusal;
  // A selected agent still not confirmed once a poll has completed without the hub serving the
  // roster (a saved choice, or one chosen before the roster stopped being served): "checking" is no
  // longer what is true. The choice is kept, and confirmed when a served roster offers the agent (the
  // effects above); meanwhile nothing is sent to it, the composer says why, and the To offers Jarvis,
  // which needs no roster. Nothing switches by itself.
  const heldAgent = initialRecipient.current ? initialRecipient.current.agent : activeId;
  const recipientHold: RecipientHold | null = recipientStatus === 'checking' && !demo && rosterPolled && !rosterServed(agents) && heldAgent
    ? (() => {
      const name = knownNames.current.get(heldAgent) ?? initialRecipient.current?.name;
      return { agent: heldAgent, ...(name ? { name } : {}) };
    })() : null;
  const canContinueHistory = () => !turnBusy.current && textTurns.current.size === 0;

  // ---- What the pages read ----------------------------------------------------------------------
  // This tab's in-flight turns with their reply stamps (home/talk/types.ts): the working reply and
  // the running foot read them. A stopped turn leaves the list; its bubble keeps its stamps.
  const turns = useMemo<TabTurn[]>(() => inflight.map((turn) => {
    const bubble: any = messages.find((m: any) => m && m._turnId === turn.turnId);
    const stamp = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
    return { turnId: turn.turnId, agent: turn.agent, askedAt: stamp(bubble?._askedAt) ?? turn.askedAt,
      startedAt: stamp(bubble?._startedAt), firstTokenAt: stamp(bubble?._firstTokenAt) };
  }), [inflight, messages]);
  // The foot follows the reply that is being written: the oldest one, which the others wait behind.
  const writing = turns.length ? Math.min(...turns.map(turn => turn.turnId)) : null;
  const footOutcome = writing === null || writing === latestTextTurn.current ? currentOutcome
    : olderOutcome?.turn === writing ? olderOutcome.outcome : null;
  // A session, project or skill found in the sheet: each opens at its own address. A chat is opened as
  // Back to it is, so one with unsent text or a running reply stays, and says why (openAddress).
  const openFound = useCallback((target: EntityTarget) => openHudHref(
    target.kind === 'session' ? chatHref({ session: target.id, instance: target.instance }, window.location.origin + pageHref('/v2/chat'))
      : target.kind === 'project' ? `${pageHref('/v2/workshop')}#workshop-board=${encodeURIComponent(target.id)}`
        : `${pageHref('/v2/console/skills')}#skill=${encodeURIComponent(target.name)}`), []);
  const openFind = useCallback((filter?: SheetFilter) => { setSheetFilter(filter ?? null); setPalette(true); }, []);
  const openGlance = useCallback(() => navigateHud('/v2/glance'), []);
  const frameLang: Lang = langOf(lang);

  if (petStandalone) return (
    <AppearanceProvider value={appearanceApi}>
      <div {...rootAttrs} style={{ padding: 12, minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <PetCompanionOverlay enabled={!demo} agentState={petAgentState} standalone />
      </div>
    </AppearanceProvider>
  );

  const steerTurn = useCallback(async (text: string, stillInComposer: () => boolean, now = false): Promise<boolean> => {
    const trimmed = text.trim();
    if (demo || !trimmed || turnBusy.current || textTurns.current.size === 0) return false;
    const entries = Array.from(textTurns.current.values()).filter(turn=>!turn.stopping);
    const activeTurn = (textTurns.current.get(latestTextTurn.current)?.stopping ? null : textTurns.current.get(latestTextTurn.current))
      ?? entries[entries.length - 1];
    if (!activeTurn || activeTurn.stopping || !activeTurn.guidance.samePrincipal()) return false;
    const turn = activeTurn.guidance;
    const id = ++heldSerial.current;
    // Keep a copy even if the request reached the hub but its response was lost.
    updateHeld(items => [...items, { id, text: trimmed, originTurn: turn.id, agent: turn.agent,
      session: turn.session, instance: turn.instance, samePrincipal: turn.samePrincipal, guidance: {} }]);
    try {
      const response = await apiFetchOnce('/chat/steer', {
        method: 'POST', admin: activeTurn.admin,
        body: { message: trimmed, turn_id: activeTurn.wireTurnId, ...(turn.session ? { session_id: turn.session } : {}), ...(now ? { now: true } : {}) },
      });
      const res = await response.json();
      if (!turn.samePrincipal()) return false;
      if (!response.ok || res?.ok !== true) {
        if ((res?.ok === false || response.status === 422) && stillInComposer()) {
          updateHeld(items => items.filter(item => item.id !== id));
        }
        return false;
      }
      if (!heldNow.current.some(item => item.id === id)) return false;
      updateHeld(items => items.flatMap(item => {
        if (item.id !== id) return [item];
        const queued = { ...item, guidance: { queue: res.steering?.queue, position: res.steering?.position } };
        return consumedGuidance(turn, queued) ? [] : [queued];
      }));
      if (sessionId.current === turn.session && sessionInstance.current === turn.instance) setMessages((m) => [...m, {
        role: 'user',
        text: now ? `[Redirect] ${trimmed}` : `[Steer] ${trimmed}`,
        ts: fmtTimeShort(new Date()),
      }]);
      return true;
    } catch {
      return false;
    }
  }, [demo, updateHeld]);

  // What App owns for the conversation, handed to the pages as `talk` (home/talk/types.ts).
  const openCurrentChat = async () => {
    const rejected=missingChat;
    if (!rejected || rejected.recovered) return;
    const attempt=++recoveryAttempt.current, generation=sessionActivityGeneration();
    const current=()=>attempt===recoveryAttempt.current && generation===sessionActivityGeneration() &&
      sessionId.current===rejected.session && rejected.samePrincipal() && !textTurns.current.size && !turnBusy.current;
    const confirmed=!rejected.early || await chatIsMissing(rejected.session);
    const opened=confirmed && await sessionRecovery.current?.recoverMissing(rejected.session,current,
      rejected.replaced ? sessionInstance.current || windowInstance(rejected.session) : undefined);
    if (!opened && current()) setMissingChat({...rejected,failed:true});
  };
  const refreshSaved = async () => {
    const id = sessionId.current;
    if (!id || textTurns.current.size || turnBusy.current) return;
    try {
      const view = await readSelected(id);
      if (!view || textTurns.current.size || turnBusy.current) return;
      selectSession(id, view.turns, false, view.session_instance);
      setWindowNotice('updated');
    } catch { setWindowNotice('retry'); }
  };
  /** Whether another chat can be shown here without losing something that only this window holds. */
  const canLeaveChat = () => !abortRef.current && !heldNow.current.length && composerDraft.current?.idle() !== false && !waitingDraft.current &&
    Array.from(textTurns.current.values()).every(turn => turn.isKept());
  // H129: on the Chat page the address names the conversation shown. A new selection renames the entry
  // it is made on; an entry that names another conversation (Back, Forward) opens that one.
  const shownAddress = useRef<string | null>(null);
  const addressProblem = useRef<ChatAddressProblem | null>(null);
  const addressRead = useRef(0);
  const openAddress = useRef<(address: { session: string; instance: string | null }) => Promise<void>>(async () => {});
  openAddress.current = async address => {
    const attempt = ++addressRead.current, from = sessionId.current, principal = recipientPrincipal();
    const view = canLeaveChat() ? await readChatView(address.session, address.instance).catch(() => null) : null;
    if (attempt !== addressRead.current || sessionId.current !== from || recipientPrincipal() !== principal) return;
    const free = canLeaveChat();
    if (view && free) {
      window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: {
        sessionId: address.session, turns: view.turns, sessionInstance: view.session_instance } }));
      return;
    }
    if (from) replaceHudHref(chatHref({ session: from, instance: sessionInstance.current }));
    setWindowNotice(free ? 'address' : 'addressBusy');
  };
  const search = window.location.search;   // a new history entry renders this component (useHudRoute)
  useEffect(() => {
    if (demo || floating) return;
    if (route.mode !== 'chat') { shownAddress.current = null; addressRead.current++; return; }
    const address = readChatAddress();
    if (address?.problem) addressProblem.current = address.problem;
    else if (address) {
      const named = JSON.stringify([address.session, address.instance]);
      const here = address.session === sessionId.current &&
        (!address.instance || !sessionInstance.current || address.instance === sessionInstance.current);
      if (!here && named !== shownAddress.current) {
        shownAddress.current = named;
        void openAddress.current(address);
        return;
      }
      shownAddress.current = named;
    }
    if (!activeSessionId || !activeInstance) return;
    addressRead.current++;
    shownAddress.current = JSON.stringify([activeSessionId, activeInstance]);
    replaceHudHref(chatHref({ session: activeSessionId, instance: activeInstance }));
    if (addressProblem.current) { setWindowNotice(addressProblem.current); addressProblem.current = null; }
  }, [demo, floating, route.mode, search, activeSessionId, activeInstance]);
  // H181: a click on a notification comes to the window that shows its conversation, or, for a decision,
  // to one on the Decisions page or the one that raised it. Nothing is decided or sent by it.
  const noteRank = useRef<Parameters<typeof followNotes>[0]>(() => 0);
  noteRank.current = target => {
    if (demo || floating) return 0;
    if (target.open === 'settings') return target.from === thisPage() ? 2 : 0;
    if (target.open === 'decisions') return route.panel === 'decision-inbox' ? 2
      : target.from === thisPage() && canLeaveChat() ? 1 : 0;
    if (!target.session) return target.from === thisPage() ? 2 : 0;
    return target.session === sessionId.current && (!target.instance || target.instance === sessionInstance.current) ? 2 : 0;
  };
  useEffect(() => followNotes(target => noteRank.current(target), target => {
    if (target.open === 'settings') navigatePage(PERSONALISATION_PATH);
    else if (target.open === 'chat') openHudHref(target.session
      ? chatHref({ session: target.session, instance: target.instance ?? null }, window.location.origin + pageHref('/v2/chat')) : pageHref('/v2/chat'));
    else if (target.card) openDecisionsCard(target.card);
    else navigatePage(DECISIONS_PATH);
  }), []);
  // Seen here: the notification about this conversation has said what it had to.
  useEffect(() => {
    if (demo || floating || !activeSessionId || !['chat', 'cockpit'].includes(route.mode)) return;
    const seen = () => { if (!lookingAway()) void closeNotes(note => note.open === 'chat' && note.session === activeSessionId); };
    seen();
    window.addEventListener('focus', seen);
    document.addEventListener('visibilitychange', seen);
    return () => { window.removeEventListener('focus', seen); document.removeEventListener('visibilitychange', seen); };
  }, [demo, floating, route.mode, activeSessionId]);
  refreshPeer.current = async () => {
    const id = sessionId.current;
    if (!id || ownershipNow.current !== 'peer' || textTurns.current.size) return;
    const view = await readSelected(id).catch(() => null);
    if (view && ownershipNow.current === 'peer' && !textTurns.current.size) selectSession(id, view.turns, false, view.session_instance);
  };
  const takeChat = async (soft: boolean) => {
    const claim = chatClaim.current;
    if (!claim) return;
    const taken = await claim.take(soft ? { soft } : { draft: true });
    if (!soft && chatClaim.current === claim) setWindowNotice(taken ? null : 'held');
  };
  /** Opens the chat of the floating window here, unless that would lose something of the chat shown. */
  const openFloatingChat = async () => {
    const held = await floatingChat();
    if (!held || (held.session === sessionId.current && held.instance === sessionInstance.current)) return;
    const view = canLeaveChat() ? await readChatView(held.session, held.instance).catch(() => null) : null;
    if (!view || !canLeaveChat()) {
      setWindowNotice('away');
      void showFloatingChat().catch(() => {});   // the shell hid it with the chat still in it
      return;
    }
    returning.current = held.session;
    window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: {
      sessionId: held.session, turns: view.turns, sessionInstance: view.session_instance } }));
  };
  handedBack.current = () => { if (ownershipNow.current === 'peer') void takeChat(false); else void openFloatingChat(); };
  popoutOffered.current = offer => {
    const here = sessionId.current === offer.session && sessionInstance.current === offer.instance;
    if (!turnBusy.current && !textTurns.current.size && !heldNow.current.length && composerDraft.current?.idle() === true) return 'load';
    if (!here) return 'busy';
    void chatClaim.current?.take();
    return 'keep';
  };
  // H210: what only this window holds. A page that broke is not reloaded over it, and gives it back.
  const heldHere = useRef<() => Unsent>(() => ({ busy: false, texts: [] }));
  heldHere.current = () => ({
    busy: turnBusy.current || textTurns.current.size > 0 || !!abortRef.current || composerDraft.current?.idle() === false,
    texts: [composerDraft.current?.read() ?? '', waitingDraft.current, ...heldNow.current.map(item => item.text),
      ...unconfirmed.map(item => [item.question, item.reply].filter(Boolean).join('\n\n'))],
  });
  useEffect(() => keepUnsent(() => heldHere.current()), []);
  const talkInput = (): TalkInput => ({
    historyRecovery: !demo && <HistoryRecovery items={unconfirmed} ro={lang === 'ro'}
      dismiss={id => setUnconfirmed(items => items.filter(item => item.id !== id))}/>,
    chatWindow: !demo && activeSessionId ? {
      open: !floating && sessionInstance.current && (!missingChat || missingChat.recovered) ? () => {
        const id = sessionId.current, instance = sessionInstance.current, recipient = savedRecipient();
        if (!id || !instance) return;
        const choice = recipient?.session === id ? JSON.stringify({
          session:id, agent:recipient.agent, name:recipient.name, credential:recipient.credential,
        }) : null;
        void popOutChat(id, instance, choice).then(result => {
          if (sessionId.current !== id || sessionInstance.current !== instance) return;
          setWindowNotice(result);
          if (result === 'opened') { setPoppedOut(true); chatClaim.current?.handOver(); }
        });
      } : undefined,
      floats: hasDesktopBridge(),
      peer: ownership === 'peer' ? { poppedOut, take: () => { void takeChat(false); }, focus: () => { void takeChat(true); } } : undefined,
      elsewhere: elsewhere ? () => { void continueLive({ take: true }); } : undefined,
      refresh: refreshSaved,
      notice: windowNotice ? {
        blocked: popoutProblem('blocked', lang === 'ro'),
        busy: popoutProblem('busy', lang === 'ro'),
        unavailable: popoutProblem('unavailable', lang === 'ro'),
        retry: lang === 'ro' ? 'Nu am putut citi conversația. În Opțiuni, actualizează mesajele salvate.' : 'Could not load this chat. In Options, refresh saved messages.',
        updated: lang === 'ro' ? 'Mesajele salvate au fost actualizate.' : 'Saved messages refreshed.',
        opened: lang === 'ro' ? 'Ciorna rămâne aici. Pentru răspunsurile din cealaltă fereastră, actualizează mesajele din Opțiuni.' : 'Your draft stays here. Use Options to refresh replies from the other window.',
        away: lang === 'ro' ? 'Conversația din fereastra plutitoare rămâne acolo. Fie nu a putut fi citită, fie aici există text netrimis, un atașament sau ceva ce nu poate fi mutat. Termină aici, apoi alege din nou Deschide în aplicație.'
          : 'The chat from the floating window stays there. It could not be read, or this window has unsent text, an attachment or work that cannot be moved. Finish here, then choose Open in app again.',
        address: lang === 'ro' ? 'Conversația de la acea adresă nu a putut fi deschisă: a fost ștearsă, înlocuită sau nu a putut fi citită. Ai în față conversația de dinainte.'
          : 'The chat at that address could not be opened: it was deleted, replaced or could not be read. This is the chat you had before.',
        addressBusy: lang === 'ro' ? 'Conversația de la acea adresă nu a fost deschisă, fiindcă aici există text netrimis, un atașament sau ceva ce nu poate fi mutat. Termină aici, apoi deschide-o din nou.'
          : 'The chat at that address was not opened, because this window has unsent text, an attachment or work that cannot be moved. Finish here, then open it again.',
        malformed: lang === 'ro' ? 'Adresa deschisă nu numește o conversație. Ai în față conversația curentă.'
          : 'The address you opened does not name a chat. This is the current chat.',
        otherHub: lang === 'ro' ? 'Adresa deschisă este a unei conversații de pe alt hub. Alege acel hub la Gateway-uri, apoi deschide adresa din nou. Ai în față o conversație de pe acest hub.'
          : 'The address you opened is a chat on another hub. Choose that hub under Gateways, then open the address again. This is a chat on this hub.',
        held: lang === 'ro' ? 'Cealaltă fereastră lucrează la ceva ce nu poate fi mutat. Încearcă din nou după ce termină.' : 'The other window is working on something that cannot be moved. Try again when it finishes.',
      }[windowNotice] : undefined,
    } : undefined,
    missingChat: !demo && missingChat?.session===activeSessionId && missingChat?.samePrincipal() ? {
      drafts: missingChat.drafts, replaced: missingChat.replaced, failed: !!missingChat.failed, early: !!missingChat.early,
      open: missingChat.recovered ? undefined : openCurrentChat,
      canRestore: () => missingChat.samePrincipal() && sessionId.current===missingChat.session,
      dismiss: () => { recoveryAttempt.current++; setMissingChat(null); },
    } : undefined,
    messages, thinking, onStop: (id?:number) => {
      if (typeof id === 'number') stopTextTurn(id);
      else {
        if (holdFollowups) holdAfterStop.current = true;
        stopTurn();
      }
    }, onProv: setProvModal, onArtifactSaved: demo ? undefined : bumpArtifacts,
    exportAllowed: !demo, messageActionsAllowed: !demo, messageScope: `${activeId}:${activeSessionId || ''}`, lang, t,
    onSubmit: submit, mic: voice.active, setMic: voice.toggle, voice, cfg: voiceCfg, onCfg: setVoice, micMuted: trust.mic === 'off',
    reconnectChat, reconnectingChat: reconnectingTurns.size > 0,
    reconnectKept: [...reconnectingTurns.values()].reduce<number | null>((least, seconds) =>
      least === null || seconds === null ? null : Math.min(least, seconds), Infinity),
    onReconnectNow: () => { for (const retry of [...retryReconnect.current.values()]) retry(); },
    onReconnectChatChange: enabled => { setReconnectChat(enabled); saveReconnect(enabled); }, composerDraft,
    draftInstance: sessionInstance.current, saveInterruptedText, onSaveInterruptedTextChange: enabled => { setSaveInterruptedText(enabled); saveCutOff(enabled); },
    holdFollowups, heldFollowups: heldFollowups.filter(item => item.samePrincipal()),
    holdAfterStop: holdAfterStop.current, stopUnanswered: !demo && [...unansweredStops.values()].includes(activeSessionId),
    heldBusy: !!thinking || textTurns.current.size > 0 || turnBusy.current || reconnectingTurns.size > 0,
    heldProblem, onHoldFollowupsChange: enabled => { holdEnabledNow.current = enabled; setHoldFollowups(enabled); if (!enabled) holdAfterStop.current = false; setHeldProblem(null); },
    hubHeld, onSendHubHeld: sendHubHeld, onReleaseHeld: releaseHeld, onDiscardHeld: id => { updateHeld(items => items.filter(item => item.id !== id)); setHeldProblem(null); },
    onHoldNow: demo ? undefined : holdNow, onEditHeld: editHeld,
    motion, demo, agent: activeId, agents, recipientStatus, sessionId: activeSessionId || '', selectedTurn: !demo,
    outcome: currentOutcome, unanswered: unanswered && { turn: unanswered.turn, acted: unanswered.acted, resend: !!unanswered.question }, onAskAgain: askAgain, onRevise: reviseTurn, power, projectForChat, onProjectReviewed: () => setProjectForChat(null),
    workshopCard, onDismissWorkshopCard: () => setWorkshopCard(null),
    boardResultForChat, onBoardResultReviewed: () => setBoardResultForChat(null), inspectBlend,
    turnActive: !!thinking, canContinue: canContinueHistory, onSteer: demo ? undefined : steerTurn, onSelectAgent: selectChatAgent,
    recipientSwitch: liveSwitch, onRecipientSwitch: askRecipientSwitch, recipientRefusal: recipientNotice,
    recipientHold, recipientSwitchDropped: liveDropped, onRecipientSwitchDropped: () => setSwitchDropped(null),
  });

  const sessionDialog = !demo && chatCommand && <ChatSessionDialog command={chatCommand} ro={frameLang === 'ro'}
    close={() => setChatCommand(null)} select={view => selectSession(view.session, view.turns, false, view.session_instance)}/>;

  // The floating desktop window: the conversation page's floating variant.
  if (floating) return <AppearanceProvider value={appearanceApi}><RouteBoundary routeKey={`floating:${demo}`}>
    <div {...rootAttrs} className="hud-root desktop-floating" data-frame-root="ledger">
      {questionPanel}
      {sessionDialog}
      <ChatPage variant="floating" talk={talkInput()} turns={turns} hub={hub} lang={frameLang} demo={demo} navigate={navigateHud}
        awaitingAnswer={!!question}
        notices={<>{microphoneBar()}<SettingsScope lang={frameLang} demo={demo} route={route} />{appearanceNotice}<Notices lang={frameLang} hub={hub} page={pageForRoute(route)} demo={demo} onExitDemo={exitDemo} />
          <ChatEdits lang={frameLang} demo={demo} signs={false} /></>} />
      <TalkNote text={talkNote} />
      {provModal && <ProvModal prov={provModal} onClose={() => setProvModal(null)} />}
    </div></RouteBoundary></AppearanceProvider>;

  // Every other page (PHASE_B_PLAN.md §2.1): the Frame, or Glance full screen; over both, the
  // search and command sheet (Ctrl K, the backtick, the masthead's Find).
  const page = pageForRoute(route);
  // The async setup check must not cover the Home links or an active Workshop draft.
  const offerSetup = page.kind === 'home'
    || ('entry' in page && page.entry.ref.kind === 'mode' && page.entry.ref.id === 'workshop');
  const firstRunNotice: FirstRunNotice = {
    dismissed: firstRunDismissed,
    onDismiss: () => { setFirstRunDismissed(true); try { localStorage.setItem('hud.seen', '1'); } catch { /* ignore */ } },
    onDemo: () => setDemo(true),
  };
  function workshopReturnChat(): ReturnChat | undefined {
    const session = sessionId.current, instance = sessionInstance.current;
    if (demo || recipientStatus !== 'ready' || !session || !instance || (missingChat && !missingChat.recovered)) return;
    const principal = recipientPrincipal(), recipient = recipientGeneration.current, generation = sessionGeneration.current;
    const samePrincipal = () => recipientPrincipal() === principal;
    return {
      session, instance, principal, agent: activeId,
      current: () => samePrincipal() && recipientGeneration.current === recipient && sessionGeneration.current === generation &&
        sessionId.current === session && sessionInstance.current === instance,
      hold: text => {
        const id = ++heldSerial.current;
        updateHeld(items => [...items, { id, text, agent: activeId, session, instance, samePrincipal,
          originTurn: -1, guidance: { workshop: true } }]);
        navigatePage('/v2/chat');
      },
    };
  }
  const modeBody = (id: string) => ledgerModeBody(id, t, {
    demo, lang, frameLang, agents, localPct, artifactsRefresh,
    onOpenAgent: (agentId: string) => setDossier(agentId),
    onChanged: () => refreshNow.current(),
    returnChat: id === 'workshop' ? workshopReturnChat() : undefined,
    onDiscussCard: demo ? undefined : (ref: WorkshopCardRef) => { setWorkshopCard(ref); navigatePage('/v2/chat'); },
    onDiscussResult: demo ? undefined : discussBoardResult,
    // Saved replies goes to the conversation itself once the project is staged.
    onDiscussProject: (project: WorkshopRef) => setProjectForChat(project),
    // No composer is mounted beside Saved replies, so this is false and the panel says why.
    onInspectBlend: (file: File) => !!inspectBlend.current?.(file),
  });
  // "Write to <Agent>" (the sheet, the Dossier): the recipient changes, never the Dossier; then the
  // composer takes the focus. A page without a composer goes to Home first. As a pick in the
  // composer's To is: at once when no reply is being written (there is nothing to stop); while one
  // is, which a change of recipient would stop, it becomes the To's question (recipientSwitch) and
  // nothing changes until the owner answers. Writing to the recipient already chosen answers an open
  // question "stay".
  const writeTo = (id: string) => {
    if (!canWriteTo(id)) return;
    if (thinking && id !== activeId) askRecipientSwitch(id);
    else {
      setRecipientSwitch(null);
      if (id !== activeId) selectChatAgent(id);
    }
    if (!document.querySelector('[data-composer]')) navigateHud(HOME_PATH);
    window.setTimeout(() => { (document.querySelector('[data-composer]') as HTMLElement | null)?.focus(); }, 0);
  };
  // Whether App takes this agent as the recipient (selectChatAgent's own rule, as the sheet asks it).
  const canWriteTo = (id: string) => demo || selectableChatAgents(agents, false).some((agent) => agent.id === id);
  // What the sheet may do beyond navigating: open a surface, re-read, or toggle the demo
  // sample. Nothing here decides, signs, stops or changes a mode (nav/commands.ts).
  const sheetActions: SheetActions = {
    onPick: openFind,
    onGlance: openGlance,
    onCinema: () => setCinema(true),
    onShortcuts: () => setShortcutsOpen(true),
    onVerifyRecord: () => { if (!demo) void refreshPolled(AUDIT_VERIFY_PATH); },
    onRefresh: () => { refreshNow.current(); if (!demo) void refreshPolled(DOCKET_FEED_PATH, { admin: true }); },
    demo,
    setDemo: (on: boolean) => { if (on) setDemo(true); else exitDemo(); },
    onPersonalisation: () => navigateHud(PERSONALISATION_PATH),
    onInstallTheme: () => { askToInstallTheme(); navigateHud(PERSONALISATION_PATH); },
    onResetLook: () => { askToReset(); navigateHud(PERSONALISATION_PATH); },
  };
  return (
    <AppearanceProvider value={appearanceApi}>
    <div {...rootAttrs} data-frame-root="ledger">
      {questionPanel}
      <div className="tex-layer tex-glow"></div>
      <div className="tex-layer tex-dotgrid"></div>
      <div className="tex-layer tex-scan"></div>
      <div className="tex-scanbar"></div>
      {page.kind === 'glance' ? (
        <RouteBoundary routeKey={`${route.path}:${demo}`}>
          <Glance hub={hub} lang={frameLang} demo={demo} clock={minuteClock} turns={turns} onExit={closeHudOverlay} navigate={navigateHud}
            scope={<>{!cinema && microphoneBar()}<SettingsScope lang={frameLang} demo={demo} route={route} /></>} />
        </RouteBoundary>
      ) : (
        <Frame route={route} page={page} hub={hub} adminSettled={liveModes.adminSettled} lang={frameLang} setLang={setLang} scheme={scheme} schemePreference={schemePreference}
          setScheme={setScheme} theme={lookTheme} navigation={FRAME_NAVIGATION} onFind={openFind} onGlance={openGlance}
          demo={demo} onExitDemo={exitDemo} turns={turns} outcome={footOutcome} shortcutOverrides={shortcutOverrides} voiceStatus={voice.status}
          power={power} pressure={pressure} onDismissPressure={dismissPressure} routeNotice={notice}
          routeNoticePage={routeNoticeAt?.page ?? null} onDismissRouteNotice={dismissNotice}
          appearanceNotice={appearanceNotice} firstRun={firstRunNotice} sessionId={activeSessionId} microphone={cinema ? null : microphoneBar()}>
          {firstRun && offerSetup && <button type="button" className="n-btn" onClick={() => setSetupRequested(true)}>
            {frameLang === 'ro' ? 'Deschide configurarea asistentului' : 'Open assistant setup'}
          </button>}
          <LedgerPage route={route} page={page} lang={frameLang} demo={demo} hub={hub} clock={minuteClock} talk={talkInput()}
            turns={turns} question={question} live={liveModes.live} onDemo={() => setDemo(true)} onFind={openFind} modeBody={modeBody} />
        </Frame>
      )}
      {sessionDialog}
      {provModal && <ProvModal prov={provModal} onClose={() => setProvModal(null)} />}
      {dossier && <RouteBoundary overlay><Dossier id={dossier} onClose={() => setDossier(null)} onOpen={setDossier} agents={agents}
        onChanged={() => refreshNow.current()} onWriteTo={canWriteTo(dossier) ? writeTo : undefined} lang={lang} demo={demo} /></RouteBoundary>}
      {firstRun && (!offerSetup || setupRequested) && <RouteBoundary overlay><FirstRunGate onClose={() => setFirstRun(false)}
        scope={<SettingsScope lang={frameLang} demo={demo} route={route} />} /></RouteBoundary>}
      <PointerOverlay enabled={!demo} lang={frameLang} tips={appearance.preferences.tips !== 'off'}
        busy={!!thinking || !!question || reconnectingTurns.size > 0 || voice.active || !!voice.busy || !!voice.sounding || firstRun || cinema || !!dossier || !!provModal}
        onTipsOff={appearance.pinned.includes('tips') ? undefined : () => appearance.setPreference('tips', 'off')} />
      <PetCompanionOverlay enabled={!demo} agentState={petAgentState} />
      <CommandSheet open={palette} filter={sheetFilter} onClose={() => setPalette(false)} lang={frameLang} navigate={navigateHud}
        agents={agents} onOpenAgent={(id) => setDossier(id)} onWriteTo={writeTo} actions={sheetActions}
        ui={{ font: appearance.preferences.font, setFont, look, setLook, scheme: schemePreference, setScheme, density, setDensity, layout, setLayout, themes: appearance.themes.map((one) => ({ id: one.id, name: one.name || 'Your theme', on: one.id === own?.id })), showTheme: showKept, motion: appearance.preferences.motion, setMotion, scanline, setScanline, dotgrid, setDotgrid }}
        accent={accent} setAccent={setAccent} setLang={setLang} shortcutOverrides={shortcutOverrides}
        entities={{ open: openFound, demo }} pick={{ agent: activeId || 'jarvis', onModel: pickModel, onSkill: pickSkill }} />
      {shortcutsOpen && <ShortcutsPanel overrides={shortcutOverrides} onChange={changeShortcuts} onClose={() => setShortcutsOpen(false)} />}
      {cinema && microphoneBar(true)}
      {cinema && <CinemaWithClock agents={agents} tasks={tasks} llm={llm} trust={trust} sources={sources} demo={demo} localPct={localPct} voice={voice} decisions={decisions} calendar={calendar} heartbeat={heartbeat} serverUp={serverUp} motion={motion} localPctSource={localPctSource} shortcutOverrides={shortcutOverrides} onExit={() => setCinema(false)} t={t} />}
      <TalkNote text={talkNote ?? pickNote} />
      <ScreenAskBox screen={screenAsk} lang={frameLang} onPanel={(path) => { setCinema(false); navigatePage(path); }} />
    </div>
    </AppearanceProvider>
  );
}

/** The demo sample's staged replies (runMock), by the agent the owner wrote to. */
function demoReplyFor(agent: string): string {
  const map: Record<string, string> = {
    pepper: 'Pepper has it — your calendar is reconciled and the **14:00 Northwind review** is protected with prep at 13:15.',
    stark: 'Stark pulled the numbers — **Digitaholic MRR is +6.2% WoW**; I flagged the missing churn-cohort slide for the review.',
    vision: "Vision is on it — indexing sources now; I'll have a cited brief in your queue within the hour.",
    veronica: 'Veronica drafted it — held for your review since Ultron flagged a **client name** as sensitive.',
    gecko: "Gecko's watching the markets — EUR/RON steady at 4.97; idle cash is **€4.2k over buffer**, sweep available.",
    hercules: "Hercules logged it — your sleep was 7h12m; tonight's plan is a light mobility session.",
    frigga: 'Frigga keeps that local — noted privately, nothing left the device.',
    friday: 'Friday compiled your brief — **6 items ranked**, weather clear, good day to cycle in.',
    jerome: 'Jerome cued the soundtrack — focus playlist matched to your morning.',
    jarvis: "Understood. I'll handle that directly and keep everything on-device.",
  };
  return map[agent] || map.jarvis;
}

function ProvModal({ prov, onClose }) {
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    return () => previous?.focus();
  }, []);
  return (
    <div className="pal-scrim" onClick={onClose} onKeyDown={(event) => { if (event.key === 'Escape') onClose(); }} style={{ alignItems: 'center', paddingTop: 0 }}>
      <div className="pal" role="dialog" aria-modal="true" aria-labelledby="model-calls-title" onClick={(e) => e.stopPropagation()} style={{ width: 'min(440px,92vw)' }}>
        <div className="pal-input" style={{ borderBottom: '1px solid var(--panel-line)' }}><span className="pc"><Icon d={ICONS.shield} size={16} /></span><span id="model-calls-title" style={{ fontSize: 'var(--n-fs-ui)', letterSpacing: '.04em' }}>MODELS CALLED</span><button ref={closeRef} type="button" className="tool-btn" onClick={onClose} aria-label="Close model call details" style={{marginLeft:'auto'}}><span aria-hidden="true">×</span></button></div>
        <div style={{ padding: 18 }}>
          <p style={{margin:'0 0 12px',color:'var(--ink-2)',fontSize:'var(--n-fs-label)'}}>Measured provider and model for this reply. Physical execution location was not reported.</p>
          <ul style={{margin:0,paddingLeft:20,overflowWrap:'anywhere'}}>{prov.models.map(({provider,model}) => <li key={provider+'\0'+model}><b>{provider}</b> / {model}</li>)}</ul>
        </div>
      </div>
    </div>
  );
}

// Which V2 keys must carry REAL backend data for a capability mode to be "live": ModePage draws a
// mode only when one of them is live, or in demo, and the area-page empty state otherwise.
export const MODE_LIVE_KEYS = {
  trust: ['AUDIT_CHAIN', 'PAYMENTS'], memory: ['MEMORY_STATS'], autonomy: ['AUTONOMY'],
  observe: ['OBSERVE'], interop: ['INTEROP'], admin: ['ADMIN'],
  ...PREVIEW_MODE_LIVE_KEYS,
};

/* ---- The Ledger frame's pages --------------------------------------------------------------- */

/** App's clock (PHASE_B_PLAN.md §2.3): a Date that changes once a minute, on the minute. What
 *  shows seconds keeps a clock of its own (Cinema below, the working reply). */
function useMinuteClock(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const untilNextMinute = () => 60_000 - (Date.now() % 60_000);
    const tick = () => { setNow(new Date()); timer = setTimeout(tick, untilNextMinute()); };
    timer = setTimeout(tick, untilNextMinute());
    return () => { if (timer !== null) clearTimeout(timer); };
  }, []);
  return now;
}

/** Cinema with the 1-second clock it shows: only Cinema re-renders each second, not the frame and
 *  the conversation around it. */
function CinemaWithClock(props: Record<string, unknown>) {
  const clock = useClock();
  return <CinemaMesh {...props} clock={clock} />;
}

type LedgerModeContext = {
  demo: boolean; lang: string; frameLang: Lang; agents: any[]; localPct: number | null; artifactsRefresh: number;
  onOpenAgent: (id: string) => void; onChanged: () => void;
  returnChat?: ReturnChat;
  onDiscussCard?: (ref: WorkshopCardRef) => void;
  onDiscussResult?: (ref: BoardResultRef) => void; onDiscussProject: (project: WorkshopRef) => void;
  onInspectBlend: (file: File) => boolean;
};

/* A mode's body inside its ModePage. ModePage decides whether a mode with live sources is drawn
   (the area-page empty state otherwise), so nothing here is gated. Work, Timeline and Trust are
   LedgerPage's (they read the hub, the clock and this tab's turns). */
function ledgerModeBody(mode: string, t: any, ctx: LedgerModeContext): React.ReactNode {
  switch (mode) {
    case 'projects': return <ProjectsMode t={t} demo={ctx.demo} lang={ctx.frameLang} onDiscussResult={ctx.onDiscussResult as any} />;
    case 'jobs': return <JobsWorkspace />;
    // The roster opens the Dossier without changing who the owner writes to (§3.2).
    case 'agents': return <AgentsMode agents={ctx.agents} onOpen={ctx.onOpenAgent} t={t} onChanged={ctx.onChanged} />;
    // Saved replies: the Artifacts panel as a page; "Discuss in chat" stages the project and goes Home.
    case 'artifacts': return <ArtifactsPage lang={ctx.frameLang} demo={ctx.demo} refreshKey={ctx.artifactsRefresh}
      onInspectBlend={ctx.onInspectBlend} onDiscussProject={ctx.onDiscussProject} />;
    case 'workshop': return <WorkshopPage lang={ctx.frameLang} demo={ctx.demo} onDiscussCard={ctx.onDiscussCard} returnChat={ctx.returnChat} />;
    case 'memory': return <MemoryMode t={t} demo={ctx.demo} />;
    // demo (§1.4) disables its mode control; lang words its looser-mode confirmation as the running head does
    case 'autonomy': return <AutonomyMode t={t} demo={ctx.demo} lang={ctx.frameLang} />;
    case 'build': return <BuildMode t={t} />;
    case 'observe': return <ObserveMode t={t} />;
    case 'interop': return <InteropMode t={t} />;
    case 'comms': return <CommsMode t={t} />;
    case 'admin': return <AdminMode t={t} />;
    case 'finance': return <FinanceMode t={t} />;
    case 'health': return <HealthMode t={t} />;
    case 'knowledge': return <KnowledgeMode t={t} />;
    case 'family': return <FamilyMode t={t} />;
    default: return <SlotNote lang={ctx.frameLang} />;
  }
}

interface LedgerPageProps {
  route: HudRoute;
  page: RoutePage;
  lang: Lang;
  demo: boolean;
  hub: HubSnapshot;
  clock: Date;
  talk: TalkInput;
  turns: readonly TabTurn[];
  /** App's open mid-turn question (the Work overview's "Needs you", the working reply's wait). */
  question: Question | null;
  live: Readonly<Record<string, boolean>>;
  onDemo: () => void;
  onFind: (filter?: 'panels') => void;
  modeBody: (mode: string) => React.ReactNode;
}

/* The Ledger frame's own pages: every section carries its own source label and its own refused,
   unknown and empty states, so the page is drawn whatever the V2 live keys say (no empty-state
   gate: Trust's MODE_LIVE_KEYS would hide its honest per-section states behind one). */
const OWN_PAGES: ReadonlySet<string> = new Set(['work', 'timeline', 'trust', 'artifacts', 'workshop']);

/* The page body inside the Frame (PHASE_B_PLAN.md §2.1): pageForRoute decides. Its own component,
   so the attention readings are asked only where a page body is drawn (not in Glance or the
   floating window). */
function LedgerPage({ route, page, lang, demo, hub, clock, talk, turns, question, live, onDemo, onFind, modeBody }: LedgerPageProps) {
  const attention = useFrameAttention({ demo, hub });
  // a page's links (its contents column, All pages, its own) leave the Decisions card and the hash
  // of the page being left behind, as their hrefs do (hud-routing.ts navigatePage)
  const common = { page, lang, attention, navigate: navigatePage, onFind };
  const awaitingAnswer = !!question;
  if (page.kind === 'home') {
    return <Home hub={hub} clock={clock} lang={lang} demo={demo} navigate={navigatePage} talk={talk} turns={turns} awaitingAnswer={awaitingAnswer} />;
  }
  if (page.kind === 'chat') return <ChatPage variant="chat" {...common} talk={talk} turns={turns} hub={hub} demo={demo} awaitingAnswer={awaitingAnswer} />;
  if (page.kind === 'allPages') return <AreaPage {...common}><AllPages lang={lang} navigate={navigatePage} attention={attention} /></AreaPage>;
  if (page.kind === 'panel' && route.panel) return <PanelPage panelId={route.panel} {...common} />;
  const mode = (page.entry.ref.kind === 'mode' ? page.entry.ref.id : 'cockpit') as HudMode;
  const body = mode === 'work' ? <WorkOverview hub={hub} lang={lang} demo={demo} navigate={navigatePage} turns={turns} question={question} />
    : mode === 'timeline' ? <Timeline hub={hub} lang={lang} demo={demo} clock={clock} navigate={navigatePage} turns={turns} />
      : mode === 'trust' ? <TrustOverview hub={hub} lang={lang} demo={demo} navigate={navigatePage} />
        : modeBody(mode);
  return (
    <ModePage mode={mode} {...common} demo={demo} live={live} onDemo={onDemo} hubState={hubReading(hub).state}
      emptyReason={V2.MODE_NOTES[mode]}
      liveKeys={OWN_PAGES.has(mode) ? null : MODE_LIVE_KEYS[mode] ?? null}>
      {body}
    </ModePage>
  );
}

export default App;
