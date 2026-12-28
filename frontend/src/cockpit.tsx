import {startsNewChat, windowCommand} from './chat-window';
import { appUrl } from './base-path';
import { UnsentCopies, recoveryTitle } from './home/talk/UnsentCopies';
import {ComposerImages,IMAGE_ACCEPT,useComposerImages} from './composer-images';
import { ChatFiles, ChatFilesInput, useChatFiles } from './composer-files';
import { ImageMentions } from './image-mentions';
import { seedWords, takeLearnSeed, type LearnSeed } from './composer-seed';
import { useVaultNotes, VaultNoteReview } from './composer-vault';
import { ComposerModel, turnModelWords, type TurnModel } from './composer-model';
import { ComposerSkills, selectedSkillInstruction, skillDraftWarning } from './composer-skills';
import { OfficeAttached, OfficeButton, OfficeReview, useOfficeDocument } from './composer-office';
import { openWorkshopImport } from './workshop-import';
import { useWorkshopCard, WorkshopReturn } from './composer-workshop-card';
import type { WorkshopCardRef } from './workshop-card-ref';
import { BoardResultReview, useBoardResult, type BoardResultRef } from './composer-board-result';
import { BoardSources } from './board-sources';
import type { WorkshopRef } from './workshop-projects';
import { ContextRefHints, acceptRef, useContextRefs } from './context-refs';
import { SlashHints, useSlashComplete } from './slash-complete';
/* HUD v2 · COCKPIT — conversation + cognition trace + input */
import React, { useState, useEffect, useLayoutEffect, useRef, useMemo, useId } from 'react';
import { createPortal } from 'react-dom';
import { playTts } from './api/actions';
import { SaveArtifactButton } from './artifacts';
import { VoiceOrb } from './orb';
import { Markdown } from './markdown';
import { godotDownload } from './godot-download';
import { BlenderModel, blenderCodeExport, blenderMeshRequest, blenderSourceFromReply } from './blender-export';
import './blender-export.css';
import { OfficeExportButton } from './office-export';
import { TurnApprovals } from './turn-tools';
import { MicLeases } from './mic-leases';
import { TurnFailureNote } from './turn-failure';
import { StatusStrip, type TurnOutcome } from './turn-outcome';
import type { PowerState } from './power-chip';
import { RememberMessageDialog } from './remember-message';
import { ChatTaskDialog } from './chat-task-dialog';
import { ChatJobsDialog } from './chat-jobs-dialog';
import { ChatBackground } from './chat-background';
import { CompareAgentsDialog } from './compare-agents';
import { ChatHistorySearch, historyOwnerKey, historySourceLabel, type HistoryReference } from './chat-history-search';
import { selectableChatAgents, type ChatAgent } from './chat-routing-policy';
import { TeachProcedureDialog } from './teach-procedure-dialog';
import { ObsidianChatNote, noteCredential, type NoteReceipt, type NoteSubmission, type Target } from './obsidian-chat-note';
import { onOwnerSession } from './api/owner-session';
import { obsidianOpenUri } from '../../apps/jarvis-os/public/js/obsidian-source.js';
import { LABEL } from './theme/type';
import { isLocalOnlyAgent } from './signals/agents-policy';
import { apiGet, apiPost } from './api/client';
import { saveChatWire, savedChatWire } from './api/chat-wire';
import { cloudHistoryPreview, type CloudHistoryPreview } from './cloud-history';
import type { TabTurn } from './signals/types';
import { fmt, plural } from './frame/strings';
import { TalkMenu } from './home/talk/TalkMenu';
import { HeldOnHub } from './home/talk/HeldOnHub';
import { HeldEdit, HeldEditLeft, heldEditWords, plainWords, type HeldDraft } from './home/talk/HeldEdit';
import { RecipientPicker, agentDisplayName, recipientRefusalText } from './home/talk/RecipientPicker';
import { openChatEditsForm } from './frame/ChatEdits';
import { ComposerMode, type ApprovalModeInput } from './home/talk/ComposerMode';
import { talkStrings } from './home/talk/strings';
import { internalLink } from './base-path';
import { HTTPS_STEPS, micNeedsHttps } from './mic-secure';
import type { RecipientHold, RecipientRefusal, RecipientSwitch, RecipientSwitchDropped, TalkMessage, TalkVariant } from './home/talk/types';
import { WorkingReply, PendingReply } from './home/talk/WorkingReply';
import { ReplyFiles, type ReplyFile } from './home/talk/ReplyFiles';
import { ReplyFootnote } from './home/talk/ReplyFootnote';
import { ReplyActions, OwnerActions } from './home/talk/ReplyActions';
import { ReviseTurn } from './home/talk/ReviseTurn';
import { TurnEvents } from './home/talk/TurnEvents';
import { acted, turnEventWords } from './home/talk/turn-events';
import { RecalledFactSourceDialog, mayFindSavedSource } from './home/talk/RecalledFactSourceDialog';
import { Mark } from './frame/kit';
import './home/talk/talk.css';

/** The hub refuses a chat message longer than this (agents/web.py ChatRequest.message). */
const MAX_MESSAGE = 4096;
/** …and an image question longer than this (agents/core/routers/composer_vision.py, every route's `prompt`). */
const MAX_IMAGE_PROMPT = 4000;
/** The composer shows its count from here on. */
const COUNT_FROM = 3500;

/* Per-message TTS replay (🔊) — POST /tts {text,lang} → audio. Honest states: while
   speaking shows ◼ (stop is best-effort via re-click), errors fall back silently to
   the icon. voice.ts owns the live mic loop; this is just on-demand playback of a
   single past reply, which the prototype was missing. */
function TtsButton({ text, lang, words }: { text: string; lang?: string; words: { idle: string; playing: string; failed: string } }) {
  const [state, setState] = useState('idle'); // idle | playing | err
  const play = () => {
    if (state === 'playing' || !text) return;
    setState('playing');
    playTts(text, lang || 'en').then(() => setState('idle')).catch(() => setState('err'));
  };
  // The reply actions name the control in words ("Read aloud").
  return (
    <button type="button" className="n-acts__btn" onClick={play} data-state={state}>
      {state === 'playing' ? words.playing : state === 'err' ? words.failed : words.idle}
    </button>
  );
}

/* The transcript. Today's props, logic and dialogs, plus what the Ledger's conversation register
   passes (all optional; ConversationProps in home/talk/types.ts is unchanged):
     variant          set by TalkRegister ('home' | 'chat' | 'floating'; 'home' when left out): the
                      floating window's approval slips say to sign in the main window. The classic
                      `.convo` bubbles were deleted with ChatMode at the stage 5 cleanup
                      (PHASE_B_PLAN.md §9.3, §8.3): every transcript is the Ledger's.
     turns            this tab's in-flight turns: a reply whose _turnId is here is drawn as a
                      working reply; one that left it (stopped) is drawn as written so far
     agents           names for the agents who reply
     outcome, power   App's outcome of its newest turn: that turn's footnote and "Turn details"
                      (the old status strip under the composer), drawn only on that turn's reply
     outcomeTurnId    the turn `outcome` belongs to, when App says so (null: none drawn)
     awaitingAnswer   a mid-turn question waits for the owner ("Waiting for your answer"): the
                      turn id that asked, or true (drawn only when one turn is in flight) */
function Conversation({ messages, thinking, onStop, onProv, onArtifactSaved, exportAllowed = false, messageActionsAllowed = false, messageScope, sessionId, agent, lang, t,
  variant = 'home', turns = [], agents = [], outcome = null, outcomeTurnId, power, awaitingAnswer = false, unanswered = null, onAskAgain, onRevise, demo = false }: any) {
  const [revising, setRevising] = useState<{ message: any; edit: boolean; scope: string } | null>(null);
  const endRef = useRef(null);
  const following = useRef(true);
  const [action, setAction] = useState<{ kind: 'remember' | 'task' | 'teach' | 'obsidian' | 'saved-source'; message: any; scope: string; opener: HTMLElement; credential?: string } | null>(null);
  const [sourceAllowed, setSourceAllowed] = useState(mayFindSavedSource);
  const [meshReview, setMeshReview] = useState<{ source: string; message: any; scope: string; opener: HTMLElement } | null>(null);
  const meshClose = useRef<HTMLButtonElement>(null);
  const visibleMeshReview = meshReview && exportAllowed && meshReview.scope === messageScope && messages.includes(meshReview.message) ? meshReview : null;
  useEffect(() => { if (meshReview && !visibleMeshReview) setMeshReview(null); }, [meshReview, visibleMeshReview]);
  useEffect(() => { if (visibleMeshReview) meshClose.current?.focus(); }, [visibleMeshReview]);
  const [noteReceipts, setNoteReceipts] = useState<{ message: any; scope: string; receipt: NoteReceipt; target: Target; credential: string }[]>([]);
  const [pendingNotes, setPendingNotes] = useState<{ message: any; scope: string; submission: NoteSubmission; credential: string }[]>([]);
  const selected = action && messageActionsAllowed && action.scope === messageScope && messages.includes(action.message)
    && (action.kind !== 'remember' || action.credential === noteCredential())
    && (action.kind !== 'saved-source' || (action.credential === historyOwnerKey() && sourceAllowed && mayFindSavedSource())) ? action : null;
  useEffect(() => {
    if (action && !selected) setAction(null);
  }, [action, selected]);
  useEffect(() => {
    const valid = (entry: { message: any; scope: string; credential: string }) =>
      messageActionsAllowed && entry.scope === messageScope && entry.credential === noteCredential() && messages.includes(entry.message);
    setNoteReceipts(previous => previous.every(valid) ? previous : previous.filter(valid));
    setPendingNotes(previous => previous.every(valid) ? previous : previous.filter(valid));
  }, [messageScope, messageActionsAllowed, messages]);
  useEffect(() => onOwnerSession(() => {
    setSourceAllowed(mayFindSavedSource());
    setAction(previous => previous?.kind === 'saved-source' ? null : previous);
    setAction(previous => previous?.kind === 'remember' && previous.credential !== noteCredential() ? null : previous);
    setNoteReceipts(previous => previous.filter(entry => entry.credential === noteCredential()));
    setPendingNotes(previous => previous.filter(entry => entry.credential === noteCredential()));
  }), []);
  useEffect(() => {
    const changed = (event: StorageEvent) => {
      if (event.key === 'hud.admin_token' || event.key === 'hud.user_token') {
        setSourceAllowed(mayFindSavedSource());
        setAction(previous => previous?.kind === 'saved-source' ? null : previous);
      }
    };
    window.addEventListener('storage', changed);
    return () => window.removeEventListener('storage', changed);
  }, []);
  useEffect(()=>{ if(endRef.current) endRef.current.scrollTop = endRef.current.scrollHeight; following.current = true; }, [messages, thinking]);
  // The newest reply, with its Stop, stays in view when the conversation gets lower without a new word
  // (a message starts to wait). Who scrolled up to read stays there.
  useEffect(() => {
    const log = endRef.current as HTMLElement | null;
    if (!log || typeof ResizeObserver === 'undefined') return undefined;
    let last = log.scrollTop;
    const moved = () => {
      if (log.scrollHeight - log.clientHeight - log.scrollTop < 2) following.current = true;
      else if (log.scrollTop < last) following.current = false;
      last = log.scrollTop;
    };
    const observer = new ResizeObserver(() => { if (following.current) log.scrollTop = log.scrollHeight; });
    log.addEventListener('scroll', moved, { passive: true });
    observer.observe(log);
    return () => { observer.disconnect(); log.removeEventListener('scroll', moved); };
  }, []);
  // Explicit save-to-artifacts (never auto): only completed, non-system, non-empty
  // assistant replies get the control — while a turn streams, its (last) message is
  // still in flight — and only on surfaces that opt in by passing onArtifactSaved
  // (App's conversation register does; its demo does not).
  const canSave = (m, i) => !!onArtifactSaved && !!m.text && m.who !== 'system'
    && !(thinking && i === messages.length - 1);
  const completedReply = (m, i) => m.role === 'agent' && typeof m.text === 'string' && !!m.text.trim() && m.who !== 'system'
    && (!m._turnId || m._complete) && !(thinking && !m._turnId && i === messages.length - 1);
  const canExport = (m, i) => exportAllowed && completedReply(m, i);
  /* The transcript scrolls (talk.css `.n-transcript`), so it is a scrollable region — and a
     scrollable region a keyboard user cannot enter is a WCAG 2.1.1 failure. A run of owner turns
     whose replies never came (an unreachable model, an aborted turn) has no focusable child of its
     own, and axe reports `serious · scrollable-region-focusable` in exactly that state; so the
     region itself takes `tabIndex={0}`. Chromium makes overflow scrollers focusable on its own,
     so a tab walk proves nothing there: e2e/a11y.spec.ts asserts the axe rule and `tabIndex`, and
     test/convo-keyboard-access.test.tsx pins the attributes.

     `role="log"` is the ARIA APG role for a chat transcript and is what gives the focused region
     an accessible name (`aria-label` alone would sit on a `generic` element, which prohibits
     naming); it also makes the region `aria-live="polite"`. The working reply's steps change
     several times per turn, so WorkingReply marks them `aria-live="off"`. Not measured with a real
     screen reader: the `GET /memory` rehydration (app.tsx) injects a whole restored transcript into
     an already-mounted live region, which an AT may announce in bulk. */
  const s = talkStrings(lang);
  const eventWords = turnEventWords(lang);
  // H194: only a message the hub has named, by the owner, while no reply is being written here.
  const canRevise = (m: TalkMessage) => !!onRevise && messageActionsAllowed && sourceAllowed && mayFindSavedSource() && !thinking
    && typeof m.exchange === 'string';
  const placeOf = (m: TalkMessage) => sessionId && typeof m.exchange === 'string' ? { session: sessionId, exchange: m.exchange } : null;
  const ofExchange = (m: TalkMessage, role: string) => messages.find((other: TalkMessage) => other.exchange === m.exchange && other.role === role);
  const revisePanel = (m: TalkMessage) => {
    if (revising?.message !== m || revising.scope !== messageScope || !canRevise(m)) return null;
    const reply = m.role === 'user' ? ofExchange(m, 'agent') : m;
    const used = reply?.toolActivity as TurnOutcome['tools'] | undefined;
    return <ReviseTurn text={revising.edit ? String(m.text ?? '') : undefined} lang={lang}
      acted={acted(reply?.events) || acted(m.events) || !!m.toolOutcomes?.length || (!!used && (used.executed !== 0 || used.queued !== 0))}
      onRevise={text => onRevise(m.exchange, text)} onClose={() => setRevising(null)} />;
  };
  const flying: TabTurn[] = Array.isArray(turns) ? turns : [];
  const flyingIds = new Set(flying.map(turn => turn.turnId));
  const inFlight = (m: TalkMessage) => m.role === 'agent' && typeof m._turnId === 'number' && flyingIds.has(m._turnId);
  const workingIndexes = messages.flatMap((m, i) => inFlight(m) ? [i] : []);
  /* Whose outcome. App's `outcome` always belongs to App's newest turn: runTurn clears it when a
     turn starts, the turn's outcome_progress frames set it while it is in flight, its end frame
     sets it last. So it is drawn on that turn's reply only, once the reply is written — never on
     an earlier reply (a reply in flight shows only the model it reported). The newest turn is the
     highest turn id this transcript has seen: a reply bubble's, a turn in flight, or one drawn
     before and since removed (App drops a turn's bubble when the hub did not use its board or
     chat source, and that turn's outcome stays). When App names the turn, that is used instead. */
  const seenTurn = useRef(-Infinity);
  const latestTurnId = Math.max(seenTurn.current,
    messages.reduce((latest, m) => typeof m._turnId === 'number' && m._turnId > latest ? m._turnId : latest, -Infinity),
    flying.reduce((latest, turn) => turn.turnId > latest ? turn.turnId : latest, -Infinity));
  useLayoutEffect(() => { seenTurn.current = latestTurnId; }, [latestTurnId]);
  const outcomeTurn: number | null = typeof outcomeTurnId === 'number' || outcomeTurnId === null ? outcomeTurnId : latestTurnId;
  const outcomeOf = (m: TalkMessage) => outcome && outcomeTurn !== null && m._turnId === outcomeTurn && !inFlight(m) ? outcome : null;
  // A question waits on the turn that asked it; with only "a question is open", on the one turn in flight.
  const askingTurn = typeof awaitingAnswer === 'number' ? awaitingAnswer
    : awaitingAnswer === true && flying.length === 1 ? flying[0].turnId : null;
  const newestReply = messages.reduce((last, m, i) => m.role === 'agent' && m.who !== 'system' && !inFlight(m)
    && ((typeof m.text === 'string' && m.text.trim()) || outcomeOf(m)) ? i : last, -1);
  const turnTime = (m: TalkMessage) => m.ts ? <time className="n-turn__time">{m.ts}</time> : <span className="n-turn__time" aria-hidden="true" />;
  /* The Ledger transcript (PHASE_B_PLAN.md §5.3): one log region, a grid per turn (time · who ·
     words), the owner's words as typed, a reply in the reading face with its footnote, slip and
     action budget. The test hooks are data-turn="owner|reply|system|vision" and data-turn-body
     on the words. */
  const transcript = (
    <div className="n-transcript" ref={endRef} tabIndex={0} role="log" data-transcript=""
         aria-label={(t && t.convoRegion) || 'Conversation transcript'}>
      {messages.map((m: TalkMessage, i: number) => {
        if (m.role === 'user') {
          const text = typeof m.text === 'string' ? m.text : '';
          const sources = m.attachmentNames || m.vaultNames;
          return (
            <div className="n-turn n-turn--owner" data-turn="owner" key={i}>
              {turnTime(m)}
              <span className="n-turn__who">{s.you}</span>
              <div className="n-turn__body">
                <p className="n-turn__said" data-turn-body="">{text}</p>
                {m.interruptedReply && <aside className="n-turn__saved-fragment" data-saved-fragment="">
                  <strong>{m.interruptedReply.live ? s.liveFragment : m.interruptedReply.text ? s.savedFragment : s.lostFragment}</strong>
                  <p>{m.interruptedReply.live ? s.liveFragmentHelp : s.savedFragmentHelp}{m.interruptedReply.truncated ? ` ${s.savedFragmentTruncated}` : ''}</p>
                  {m.interruptedReply.text && <pre>{m.interruptedReply.text}</pre>}
                </aside>}
                {!!m.toolOutcomes?.length && <aside className="n-turn__tool-outcomes" data-tool-outcomes="">
                  <strong>{s.toolOutcomesTitle}</strong>
                  <p>{s.toolOutcomesHelp}</p>
                  <ul>{m.toolOutcomes.map((item, index) => <li key={index}>
                    <span>{item.tool}</span>{item.taskId ? ` (${fmt(s.toolOutcomeTask, { id: item.taskId })})` : ''}
                    {' — '}{item.outcome === 'read_only' ? s.toolOutcomeReadOnly
                      : item.outcome === 'applied' ? s.toolOutcomeApplied
                      : item.outcome === 'refused' ? s.toolOutcomeRefused
                      : item.outcome === 'pending' ? s.toolOutcomePending
                      : item.outcome === 'not_run' ? s.toolOutcomeNotRun
                      : item.outcome === 'started' ? s.toolOutcomeStarted : s.toolOutcomeUnknown}
                  </li>)}</ul>
                </aside>}
                {Array.isArray(m.imageNames) && m.imageNames.length > 0 && <p className="n-turn__attach">{fmt(s.imagesSent, { names: m.imageNames.join(', ') })}</p>}
                {Array.isArray(sources) && sources.length > 0 && <ul className="n-turn__sources" aria-label={lang === 'ro' ? 'Surse atașate' : 'Attached sources'}>
                  {sources.map(name => <li key={name}>{name}</li>)}</ul>}
                {m.workshopCard && <WorkshopReturn source={m.workshopCard} ro={lang === 'ro'}/>}
                {messageActionsAllowed && Array.isArray(m.boardSources) && !!m.boardSources.length &&
                  <BoardSources key={messageScope} sources={m.boardSources} lang={lang}/>}
                {!!m.events?.length && <TurnEvents events={m.events} leftOut={m.eventsLeftOut} unanswered place={placeOf(m)}
                  floating={variant === 'floating'} demo={demo} lang={lang} />}
                {revisePanel(m)}
                {messageActionsAllowed && text.trim() && <OwnerActions lang={lang} editLabel={eventWords.edit}
                  onEdit={canRevise(m) && !text.trimStart().startsWith('/') ? () => setRevising({ message: m, edit: true, scope: messageScope }) : undefined}
                  onRemember={opener => setAction({ kind: 'remember', message: m, scope: messageScope, opener, credential: noteCredential() })}
                  onTask={opener => setAction({ kind: 'task', message: m, scope: messageScope, opener })}/>}
              </div>
            </div>
          );
        }
        if (m.role === 'vision') {
          const ran = [m.model, m.backend, m.destination].filter((part): part is string => typeof part === 'string' && part !== '');
          return (
            <div className="n-turn n-turn--vision" data-turn="vision" key={i}>
              {turnTime(m)}
              <span className="n-turn__who" title={s.vision}>{s.visionWho}</span>
              <div className="n-turn__body">
                <div className="n-turn__said" data-turn-body=""><Bubble text={m.text as string} /></div>
                <p className="n-turn__ran">{ran.map((part, n) => <React.Fragment key={n}><code>{part}</code>{' · '}</React.Fragment>)}{m.local ? s.loopback : s.remote}</p>
                {typeof m.warning === 'string' && m.warning && <p className="n-turn__warn"><Mark kind="attn" size="sm" lang={lang}/><span>{m.warning}</span></p>}
              </div>
            </div>
          );
        }
        if (m.who === 'system') {
          return (
            <div className="n-turn n-turn--system" data-turn="system" key={i}>
              {turnTime(m)}
              <span className="n-turn__who">{s.system}</span>
              <div className="n-turn__body"><div className="n-turn__said" data-turn-body=""><Bubble text={m.text as string} lang={lang} /></div></div>
            </div>
          );
        }
        const working = inFlight(m);
        const hasText = typeof m.text === 'string' && m.text.trim() !== '';
        const tools = Array.isArray(m.tools) ? m.tools : [];
        // a reserved bubble that was stopped before a word or a tool arrived carries nothing to read
        if (!working && !hasText && !tools.length && !m._complete && !m._turnNotice && typeof m._turnId === 'number') return null;
        const name = agentDisplayName(String(m.who || 'jarvis'), agents);
        const receipt = messageActionsAllowed ? noteReceipts.find(entry => entry.message === m && entry.scope === messageScope && entry.credential === noteCredential())?.receipt : undefined;
        const mesh = canExport(m, i) ? blenderSourceFromReply(m.text) : null;
        const actionable = messageActionsAllowed && completedReply(m, i);
        const canFindSource = actionable && hasText && sourceAllowed && mayFindSavedSource();
        const own = outcomeOf(m);
        return (
          <div className="n-turn n-turn--reply" data-turn="reply" key={i} data-working={working ? '' : undefined} data-newest={i === newestReply ? '' : undefined}>
            {turnTime(m)}
            <span className="n-turn__who" title={m.role_label ? `${name} — ${m.role_label}` : name}>{name}</span>
            <div className="n-turn__body">
              {working ? (
                <WorkingReply message={m} turn={flying.find(turn => turn.turnId === m._turnId) || null} agentName={name}
                  onStop={onStop} outcome={outcome}
                  latest={outcomeTurn !== null && m._turnId === outcomeTurn} awaitingAnswer={askingTurn !== null && m._turnId === askingTurn}
                  floating={variant === 'floating'} demo={demo} lang={lang}>
                  {hasText && <div className="n-turn__said" data-turn-body=""><Bubble text={m.text as string} lang={lang} /></div>}
                </WorkingReply>
              ) : (
                <div className="n-turn__said" data-turn-body=""><Bubble text={m.text as string} tableExport={canExport(m, i)} codeExport={canExport(m, i)} lang={lang} /></div>
              )}
              {!working && <ReplyFiles files={m.files as ReplyFile[] | undefined} notes={m.fileNotes as string[] | undefined} lang={lang} />}
              {!working && !!m.events?.length && <TurnEvents events={m.events} leftOut={m.eventsLeftOut} place={placeOf(m)}
                floating={variant === 'floating'} demo={demo} lang={lang} />}
              <TurnApprovals ids={(m.approvals as number[] | undefined)?.filter(id =>
                !m.events?.some(row => row.kind === 'approval' && row.taskId === id))} slip floating={variant === 'floating'} lang={lang} />
              {typeof m._turnNotice === 'string' && <p className="n-turn__warn" role="status">{m._turnNotice}</p>}
              {own && <TurnFailureNote failure={own.failure} lang={lang} />}
              {own && unanswered && unanswered.turn === m._turnId && <div className="n-turn__unanswered" role="group" aria-label={s.unansweredTitle}>
                <p>{s.unansweredTitle} {unanswered.acted ? s.unansweredHelpActed : unanswered.resend ? s.unansweredHelp : s.unansweredHelpResend}</p>
                <div>
                  {unanswered.resend && onAskAgain && <button type="button" className="n-btn" onClick={onAskAgain}>{s.askAgain}</button>}
                  <a className="n-btn" href={appUrl('/v2/console/model-setup')} target="_blank" rel="noreferrer">{s.openModelSetup}</a>
                </div>
              </div>}
              {revisePanel(m)}
              {receipt && <div role="status" className="n-turn__receipt">{lang === 'ro' ? 'Salvat în Obsidian: ' : 'Saved to Obsidian: '}{receipt.relPath}
                {receipt.source && <> · <a href={obsidianOpenUri(receipt.source) || undefined}>
                  {lang === 'ro' ? 'Deschide în Obsidian' : 'Open in Obsidian'}</a></>}</div>}
              {!working && <div className="n-turn__foot">
                <ReplyFootnote message={m} onProv={onProv} outcome={own} lang={lang} />
                {/* a reply written empty still carries its turn's details (a completion warning lives there) */}
                {(hasText || own) && <ReplyActions lang={lang} text={hasText ? m.text as string : ''} newest={i === newestReply}
                  save={hasText && canSave(m, i) ? <SaveArtifactButton message={m} onSaved={onArtifactSaved} lang={lang} /> : undefined}
                  readAloud={hasText ? <TtsButton text={m.text as string} lang={lang} words={{ idle: s.readAloud, playing: s.reading, failed: s.readFailed }} /> : undefined}
                  onTask={actionable ? opener => setAction({ kind: 'task', message: m, scope: messageScope, opener }) : undefined}
                  more={[
                    ...(canFindSource ? [{ key: 'saved-source', label: s.findSavedSource,
                      onPick: (opener: HTMLElement) => setAction({ kind: 'saved-source', message: m, scope: messageScope, opener, credential: historyOwnerKey() }) }] : []),
                    ...(canExport(m, i) ? [
                      { key: 'word', node: <OfficeExportButton data={{ format: 'docx', text: m.text as string }} lang={lang} /> },
                      { key: 'powerpoint', node: <OfficeExportButton data={{ format: 'pptx', text: m.text as string }} lang={lang} /> },
                    ] : []),
                    ...(actionable && !m._unattributed && variant !== 'floating' ? [{
                      key: 'workshop', label: lang === 'ro' ? 'Deschide răspunsul în Workshop' : 'Open reply in Workshop',
                      onPick: () => {
                        const previous = messages[i - 1];
                        const source = m.workshopCard ?? (!m._turnId && previous?.role === 'user' ? previous.workshopCard : undefined);
                        openWorkshopImport({ fromChat: true, source, kind: 'markdown', content: m.text as string,
                          title: lang === 'ro' ? `Răspuns de la ${name}` : `Reply from ${name}` });
                      },
                    }] : []),
                    ...(actionable && !m._unattributed ? [{ key: 'obsidian', label: s.saveObsidian,
                      onPick: (opener: HTMLElement) => setAction({ kind: 'obsidian', message: m, scope: messageScope, opener }) }] : []),
                    ...(actionable && !m._unattributed ? [{ key: 'teach', label: s.teach,
                      onPick: (opener: HTMLElement) => setAction({ kind: 'teach', message: m, scope: messageScope, opener }) }] : []),
                    ...(mesh ? [{ key: 'blender', label: s.reviewBlender,
                      onPick: (opener: HTMLElement) => setMeshReview({ source: mesh, message: m, scope: messageScope, opener }) }] : []),
                    ...(canRevise(m) && !String(ofExchange(m, 'user')?.text ?? '/').trimStart().startsWith('/') ? [{ key: 'again', label: eventWords.regenerate,
                      onPick: () => setRevising({ message: m, edit: false, scope: messageScope }) }] : []),
                  ]}
                  details={own ? <StatusStrip outcome={own} power={power} receipt={m.replyUsage} /> : undefined} />}
              </div>}
            </div>
          </div>
        );
      })}
      {thinking && !workingIndexes.length && <PendingReply lang={lang} onStop={onStop} inFlight={Math.max(1, flying.length)}
        {...(thinking.vision ? { who: s.visionWho, whoTitle: s.vision }
          : { who: Array.isArray(thinking.route) && thinking.route[0] ? agentDisplayName(String(thinking.route[0]).toLowerCase(), agents) : '' })} />}
    </div>
  );
  return <>
    {transcript}
    {selected?.kind === 'remember' && <RememberMessageDialog text={selected.message.text}
      source={{ sessionId, text: selected.message.text, role: 'user', agentId: agent }}
      opener={selected.opener} onClose={() => setAction(null)} />}
    {selected?.kind === 'saved-source' && <RecalledFactSourceDialog reply={selected.message.text} lang={lang}
      opener={selected.opener} onClose={() => setAction(null)} />}
    {visibleMeshReview && createPortal(<div className="blender-review-overlay"><section className="blender-review-dialog" role="dialog" aria-modal="true"
      aria-label={lang === 'ro' ? 'Revizuiește modelul Blender' : 'Review Blender model'}
      onKeyDown={event => {
        if (event.key === 'Escape') { event.preventDefault(); setMeshReview(null); visibleMeshReview.opener.focus(); }
        if (event.key === 'Tab') {
          const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')];
          if (event.shiftKey && document.activeElement === buttons[0]) { event.preventDefault(); buttons[buttons.length - 1]?.focus(); }
          else if (!event.shiftKey && document.activeElement === buttons[buttons.length - 1]) { event.preventDefault(); buttons[0]?.focus(); }
        }
      }}>
      <div className="blender-review-head"><strong>{lang === 'ro' ? 'Model Blender editabil' : 'Editable Blender model'}</strong>
        <button ref={meshClose} type="button" className="tool-btn" aria-label={lang === 'ro' ? 'Închide revizuirea modelului' : 'Close model review'}
          onClick={() => { setMeshReview(null); visibleMeshReview.opener.focus(); }}>×</button></div>
      <BlenderModel source={visibleMeshReview.source} lang={lang}/>
    </section></div>, document.body)}
    {selected?.kind === 'task' && <ChatTaskDialog text={selected.message.text} opener={selected.opener} lang={lang} onClose={() => setAction(null)} />}
    {selected?.kind === 'teach' && <TeachProcedureDialog message={selected.message} agent={selected.message.who || 'jarvis'} sessionId={sessionId} lang={lang} opener={selected.opener} onClose={() => setAction(null)} />}
    {selected?.kind === 'obsidian' && <ObsidianChatNote text={selected.message.text} lang={lang} opener={selected.opener}
      onClose={() => setAction(null)} onTarget={(target: Target | null) => {
        const matches = (value: Target) => !!target && value.id === target.id && value.vault === target.vault && value.inbox === target.inbox;
        setNoteReceipts(previous => previous.filter(entry => matches(entry.target)));
        if (target) setPendingNotes(previous => previous.filter(entry => matches(entry.submission.target)));
      }}
      initialSubmission={pendingNotes.find(entry => entry.message === selected.message && entry.scope === selected.scope &&
        entry.credential === noteCredential())?.submission || null}
      onSubmitted={(submission: NoteSubmission | null) => setPendingNotes(previous => [
        ...previous.filter(entry => entry.message !== selected.message),
        ...(submission ? [{ message: selected.message, scope: selected.scope, submission, credential: noteCredential() }] : []),
      ])}
      onSaved={(receipt: NoteReceipt, target: Target) => setNoteReceipts(previous => [
        ...previous.filter(entry => entry.message !== selected.message),
        { message: selected.message, scope: selected.scope, receipt, target, credential: noteCredential() },
      ])} />}
  </>;
}
/* H168 — agent text is Markdown, rendered by the one shared, React-only renderer
   (markdown.tsx): lists, fences, tables and http(s)/same-origin links render; raw HTML
   and any other link stay text; a single newline is a line break. Memoised on the
   text, so a streamed token re-parses only the bubble it lands in. The owner's own
   turns are shown as typed. */
const Bubble = React.memo(function Bubble({ text, tableExport = false, codeExport = false, lang }: { text: string; tableExport?: boolean; codeExport?: boolean; lang?: string }) {
  return <Markdown text={text} className="md md-inline" breaks
    tableExport={tableExport ? rows => <OfficeExportButton data={{ format: 'xlsx', rows }} lang={lang} /> : undefined}
    codeExport={codeExport ? (language, source, index) => blenderCodeExport(language, source, lang) || godotDownload(language, source, index, lang) : undefined} />;
});

/* segmented toggle for the voice settings popover */
function Seg({ cur, opts, on }) {
  return (
    <span style={{display:'inline-flex',gap:3}}>
      {opts.map(o=>(
        <button key={o.v} onClick={()=>on(o.v)}
          style={{...LABEL, padding:'3px 8px',borderRadius:6,border:'1px solid '+(cur===o.v?'var(--accent)':'var(--panel-line)'),background:cur===o.v?'var(--accent)':'transparent',color:cur===o.v?'var(--n-on-accent)':'var(--ink-2)',fontSize:'var(--n-fs-meta)',cursor:'pointer'}}>{o.l}</button>
      ))}
    </span>
  );
}

/* The composer (PHASE_B_PLAN.md §5.3), re-laid in place: a head (To, Mode) above a multi-line
   field and a bar with exactly Attach ▾ · Voice · Options ▾ · the `/` and `@` hints · Send. The
   classic layout without that head (and with the turn's outcome lines under the bar) was deleted
   with ChatMode at the stage 5 cleanup: the outcome lines are the newest reply's "Turn details".
   Every control the input bar had is kept with its logic; those outside the fixed set moved into
   the Attach and Options menus, which stay mounted while closed. Enter sends, Shift+Enter adds a
   line, nothing sends while an IME is composing, and Tab still accepts an @file: completion. The
   hub takes at most 4,096 characters (code points); longer text stays in the field, counted,
   and Send says why it is off. When Send is disabled, a line under the bar says why (or Send
   points at the message above that already does).

   Additive props, all optional (InputBarProps in home/talk/types.ts is unchanged):
     onSelectAgent  the "To" picker (App's selectChatAgent); without it the recipient is shown
     approvalMode   the reading the "Mode" shows (home/talk/recipient-mode.ts: the recipient's
                    own mode); without it: "Mode unknown — not read on this page"
     variant        the register that holds it ('home' | 'chat' | 'floating'; 'home' when left
                    out): the floating window's field starts at one line
     openHistory    filled with an opener for the chat-history search, so the register head's
                    "Search earlier conversations" opens the same dialog the Options item does
     recipientSwitch, onRecipientSwitch
                    the change of recipient waiting for the owner's answer, when App keeps it (so
                    the To's question outlives the composer); without it the To keeps its own
     recipientRefusal
                    why App holds no recipient (home/talk/types.ts RecipientRefusal): the line
                    above the composer says it, and that nothing is sent until a new choice
     recipientHold  the selected agent App keeps but cannot confirm (a poll completed without the
                    hub serving the roster): the line says so in the hub's terms, the To names the
                    agent "not confirmed" and offers Jarvis
     recipientSwitchDropped, onRecipientSwitchDropped
                    a change of recipient App dropped because a served roster no longer offers the
                    agent: one line in the head says so until the next send, a new recipient or
                    Dismiss; without them the composer says it of the To's own question
   `outcome` and `power` stay in the props (InputBarProps) and are not drawn here: the turn's
   outcome lines are its reply's "Turn details" (Conversation). */
const keptTime = (seconds: number) => seconds < 60 ? `${Math.round(seconds)} s` : `${Math.floor(seconds / 60)} min`;
function InputBar({ chatWindow, composerDraft, onReconnectNow, missingChat, onSubmit, mic, setMic, voice, cfg, onCfg, micMuted, motion, t, lang='en', demo=false, agent='jarvis', agents=[], recipientStatus='ready', sessionId='', selectedTurn=false, projectForChat, onProjectReviewed, workshopCard, onDismissWorkshopCard, boardResultForChat, onBoardResultReviewed, inspectBlend, turnActive=false, canContinue, onSteer, onSelectAgent, approvalMode, variant='home', openHistory, recipientSwitch, onRecipientSwitch, recipientRefusal = null, recipientHold = null, recipientSwitchDropped, onRecipientSwitchDropped, reconnectChat, reconnectingChat, reconnectKept, onReconnectChatChange, draftInstance, saveInterruptedText=false, onSaveInterruptedTextChange, holdFollowups=false, heldFollowups=[], heldBusy=false, holdAfterStop=false, stopUnanswered=false, heldProblem=null, onHoldFollowupsChange, onReleaseHeld, onDiscardHeld, onHoldNow, onEditHeld, hubHeld, onSendHubHeld }: { chatWindow?: import('./home/talk/types').InputBarProps['chatWindow']; composerDraft?: import('./home/talk/types').InputBarProps['composerDraft']; onReconnectNow?: () => void; missingChat?: import('./home/talk/types').InputBarProps['missingChat']; onSubmit?: any; mic?: any; setMic?: any; voice?: any; cfg?: any; onCfg?: any; micMuted?: any; motion?: any; t?: any; lang?: string; demo?: boolean; agent?: string; agents?: ChatAgent[]; recipientStatus?: 'ready' | 'checking' | 'choose'; sessionId?: string; selectedTurn?: boolean; outcome?: TurnOutcome | null; power?: PowerState; projectForChat?: WorkshopRef | null; onProjectReviewed?: () => void; workshopCard?: WorkshopCardRef | null; onDismissWorkshopCard?: () => void; boardResultForChat?: BoardResultRef | null; onBoardResultReviewed?: () => void; inspectBlend?: React.RefObject<((file: File) => boolean) | null>; turnActive?: boolean; canContinue?: () => boolean; onSteer?: (text: string, stillInComposer: () => boolean, now?: boolean) => Promise<boolean>; onSelectAgent?: (id: string) => void; approvalMode?: ApprovalModeInput | null; variant?: TalkVariant; openHistory?: React.MutableRefObject<((opener: HTMLElement) => boolean) | null>; recipientSwitch?: RecipientSwitch | null; onRecipientSwitch?: (id: string | null) => void; recipientRefusal?: RecipientRefusal | null; recipientHold?: RecipientHold | null; recipientSwitchDropped?: RecipientSwitchDropped | null; onRecipientSwitchDropped?: () => void; reconnectChat?: boolean; reconnectingChat?: boolean; reconnectKept?: number | null; onReconnectChatChange?: (enabled: boolean) => void; draftInstance?: string | null; saveInterruptedText?: boolean; onSaveInterruptedTextChange?: (enabled: boolean) => void; holdFollowups?: boolean; heldFollowups?: import('./home/talk/types').InputBarProps['heldFollowups']; heldBusy?: boolean; holdAfterStop?: boolean; stopUnanswered?: boolean; heldProblem?: import('./home/talk/types').InputBarProps['heldProblem']; onHoldFollowupsChange?: (enabled: boolean) => void; onReleaseHeld?: (id: number) => Promise<boolean>; onDiscardHeld?: (id: number) => void; onHoldNow?: import('./home/talk/types').InputBarProps['onHoldNow']; onEditHeld?: import('./home/talk/types').InputBarProps['onEditHeld']; hubHeld?: import('./home/talk/types').InputBarProps['hubHeld']; onSendHubHeld?: import('./home/talk/types').InputBarProps['onSendHubHeld'] }) {
  const [val,setVal]=useState('');
  const draftEdit=useRef(0);
  const [blenderMode, setBlenderMode] = useState(false);
  const blenderRequest = blenderMode && val.trim() ? blenderMeshRequest(val) : '';
  // the hub counts characters as code points (ChatRequest.message), as composer-skills does
  const blenderTooLong = Array.from(blenderRequest).length > MAX_MESSAGE;
  // The Blender option is offered only on a live, selected turn; leaving one turns the mode off,
  // so Send is never held by a mode whose switch is not on screen.
  useLayoutEffect(() => { if (!selectedTurn || demo) setBlenderMode(false); }, [selectedTurn, demo]);
  const [pickedSkill, setPickedSkill] = useState<{ commands: string[]; agent: string; sessionId: string; owner: string } | null>(null);
  const [skillOwner, setSkillOwner] = useState(historyOwnerKey);
  useEffect(() => {
    const check = () => setSkillOwner(historyOwnerKey());
    const unsubscribe = onOwnerSession(check);
    window.addEventListener('storage', check);
    return () => { unsubscribe(); window.removeEventListener('storage', check); };
  }, []);
  const skillArgs = pickedSkill ? selectedSkillInstruction(val, pickedSkill.commands) : null;
  const skillScopeMatches = pickedSkill && pickedSkill.agent === agent && pickedSkill.sessionId === sessionId
    && pickedSkill.owner === skillOwner && selectedTurn;
  const selectedSkills = skillScopeMatches && skillArgs !== null ? pickedSkill.commands : [];
  const skillWarning = selectedSkills.length ? skillDraftWarning(selectedSkills.join(' '), ' ' + skillArgs, lang) : '';
  useLayoutEffect(() => {
    if (!pickedSkill) return;
    if (skillArgs === null) { setPickedSkill(null); return; }
    if (!skillScopeMatches) {
      setPickedSkill(null);
      setVal(skillArgs);
    }
  }, [pickedSkill, skillArgs, skillScopeMatches]);
  function changeSkillStack(commands: string[]) {
    if (skillArgs === null || !pickedSkill) return;
    setVal(commands.length ? commands.join(' ') + ' ' + skillArgs : skillArgs);
    setPickedSkill(commands.length ? { ...pickedSkill, commands } : null);
    composerInput.current?.focus();
  }
  const [sentCount,setSentCount]=useState(0);
  const [releasingFollowup, setReleasingFollowup] = useState<number | null>(null);
  const [heldReviewEpoch, setHeldReviewEpoch] = useState(0);
  const [cfgOpen,setCfgOpen]=useState(false);
  const [directReplyScope,setDirectReplyScope]=useState('');
  const directReplyHelpId = useId();
  const recipientHintId = useId();
  // Checking while the selected agent is verified (the register head says the same sentence); once
  // a poll has completed without the hub serving the roster, that it cannot be confirmed and why;
  // once App has dropped a recipient, why, and that nothing goes to a substitute (the generic line
  // only when App gave no reason)
  const recipientWords = talkStrings(lang);
  const hold = recipientStatus === 'checking' && !demo ? recipientHold : null;
  const holdName = hold ? agentDisplayName(hold.agent, agents, hold.name) : '';
  const recipientHint = hold ? fmt(recipientWords.recipientNotServed, { agent: holdName, fallback: agentDisplayName('jarvis', agents) })
    : recipientStatus === 'checking' ? recipientWords.recipientChecking
      : recipientRefusalText(recipientRefusal, agents, lang) ?? recipientWords.recipientChoose;
  // A change of recipient waiting on the To's question: Send holds meanwhile, so a message written
  // now does not go to the recipient being replaced. App keeps the question when it passes one
  // (`recipientSwitch`, null when none is open); a composer drawn without App learns of the To's
  // own question from the To.
  const [ownSwitch, setOwnSwitch] = useState(false);
  const switchKept = recipientSwitch !== undefined;
  const switchPending = switchKept ? !!recipientSwitch : ownSwitch;
  const onSwitchChange = (id: string | null) => { if (switchKept) onRecipientSwitch?.(id); else setOwnSwitch(id !== null); };
  const switchWhyId = useId();
  // …and one dropped because a roster the hub served no longer offers the agent: said on one line
  // until the next send, a change of recipient or Dismiss. App keeps it with the question; drawn
  // without App, the composer keeps what the To tells it of its own.
  const [ownDropped, setOwnDropped] = useState<RecipientSwitchDropped | null>(null);
  useLayoutEffect(() => { setOwnDropped(null); }, [sentCount, agent, demo]);
  const dropped = switchKept ? recipientSwitchDropped ?? null : ownDropped;
  const dismissDropped = () => { if (switchKept) onRecipientSwitchDropped?.(); else setOwnDropped(null); };
  const draft=useComposerImages(val.trim(),agent,sessionId,selectedTurn,lang==='ro');
  const vault = useVaultNotes(val.trim(), agent, sessionId, selectedTurn && !draft.enabled);
  const command = val.trim().startsWith('/');
  // What the hub runs as a command (commands.py): `/home/me/shot.png` at the start of a message is a path.
  const hubCommand = /^\/[A-Za-z][\w-]*(?:@\w+)?(?:\s|$)/.test(val.trim());
  const office = useOfficeDocument(agent, sessionId, demo, draft.enabled || vault.open || command, lang);
  const [officeSending, setOfficeSending] = useState(false);
  const passageActive = !!office.file || !!office.status || office.attachments.length > 0;
  const files = useChatFiles(agent, sessionId, !selectedTurn || demo || draft.enabled || vault.open || command || passageActive, lang);
  // A passage, or whole files: whatever else a message can carry waits for either in the same way.
  const officeActive = passageActive || files.active;
  const officeReady = office.attachments.length > 0 && !office.busy && (!office.expanded || !!office.attachment);
  const [historyReference, setHistoryReference] = useState<{ reference: HistoryReference; role: 'user' | 'assistant'; scope: string } | null>(null);
  const historyScope = JSON.stringify([agent, sessionId, historyOwnerKey()]);
  const currentHistory = historyReference?.scope === historyScope ? historyReference : null;
  const [historySending, setHistorySending] = useState(false);
  const [historyError, setHistoryError] = useState('');
  const canStartAttachment = selectedTurn && !demo && !command && !draft.enabled && !vault.open && !officeActive && !currentHistory;
  const boardResult = useBoardResult(agent, sessionId, canStartAttachment, lang);
  const workshop = useWorkshopCard(demo ? null : workshopCard, agent, sessionId, lang === 'ro', onDismissWorkshopCard);
  const taskInUse = boardResult.active || boardResult.reviewing || boardResult.busy;
  const boardInUse = !!workshopCard || taskInUse;
  // What the encrypted copy of the draft names as lost after a reload: it never holds the contents.
  const attachedNames = [...office.attachments.map(item => item.name), ...files.chosen.map(item => item.name), ...(draft.images || []).map(image => image.name), ...vault.selected,
    ...(workshopCard || currentHistory || boardResult.active ? [lang === 'ro' ? 'Un pasaj din Workshop sau dintr-o conversație salvată' : 'A passage from Workshop or a saved chat'] : [])];
  const cardCompatible = canStartAttachment && !taskInUse && !vault.selected.length && !blenderMode && !val.includes('@file:') && !val.includes('@diff') && !val.includes('@url:');
  // A strictly local agent (signals/agents-policy.ts, the hub's LOCAL_ONLY_AGENTS) never sends
  // board passages to a cloud provider, so it needs no cloud consent.
  const boardCloudCapable = !isLocalOnlyAgent(agent);
  const [boardCloudConsent, setBoardCloudConsent] = useState(false);
  const boardConsentNow = useRef(false);
  boardConsentNow.current = boardCloudConsent;
  useLayoutEffect(() => setBoardCloudConsent(false), [agent, sessionId, boardResult.staged]);
  useEffect(() => onOwnerSession(() => setBoardCloudConsent(false)), []);
  const choices = selectableChatAgents(agents, demo);
  const canCompare = canStartAttachment && !boardInUse && !vault.selected.length && choices.length >= 2;
  const [comparison, setComparison] = useState<{ question: string; opener: HTMLElement; agent: string; sessionId: string } | null>(null);
  const [historyOpener, setHistoryOpener] = useState<{ node: HTMLElement; scope: string } | null>(null);
  const historyUseCurrent = useRef({ scope: historyScope, allowed: false });
  historyUseCurrent.current = { scope: historyScope, allowed: recipientStatus === 'ready' && !turnActive && !historySending
    && !draft.enabled && !vault.selected.length && !officeActive && !boardInUse && !currentHistory };
  useLayoutEffect(() => { setHistoryReference(null); setHistoryOpener(null); setHistorySending(false); setHistoryError(''); }, [historyScope]);
  useEffect(() => onOwnerSession(() => { setHistoryReference(null); setHistoryOpener(null); setHistorySending(false); setHistoryError(''); }), []);
  const showComparison = comparison && canCompare && comparison.agent === agent && comparison.sessionId === sessionId;
  useLayoutEffect(() => { if (comparison && !showComparison) setComparison(null); }, [comparison, showComparison]);
  useLayoutEffect(() => {
    if (!inspectBlend) return;
    inspectBlend.current = file => {
      if (!canStartAttachment || boardInUse) return false;
      office.choose(file);
      return true;
    };
    return () => { inspectBlend.current = null; };
  }, [inspectBlend, canStartAttachment, boardInUse, office.choose]);
  const canUseSkill = selectedTurn && !draft.enabled && !boardInUse;
  const putSkill = (command: string, isSkill: boolean): boolean => {
    const instruction = selectedSkills.length ? skillArgs : val;
    if (instruction === null) return false;
    const commands = [...selectedSkills, command];
    draftEdit.current++;
    setPickedSkill(isSkill ? { commands, agent, sessionId, owner: skillOwner } : null);
    setVal(isSkill ? commands.join(' ') + ' ' + instruction : command + ' ' + val);
    return true;
  };
  const nothingStaged = useRef(true);
  const [heldEdit, setHeldEdit] = useState<HeldDraft | null>(null);   // H193: one message that waits, being edited
  useLayoutEffect(() => {
    if (!composerDraft) return;
    composerDraft.current = {
      read: () => val,
      idle: () => nothingStaged.current && !val.trim() && !heldEdit,
      clear: text => setVal(current => current === text ? '' : current.endsWith(`\n${text}`) ? current.slice(0, -text.length - 1) : current),
      add: text => setVal(current => current.trim() ? `${current}\n${text}` : text),
      skill: command => {
        if (!canUseSkill || (!selectedSkills.length && val.trimStart().startsWith('/'))) return false;
        if (!selectedSkills.includes(command)) putSkill(command, true);
        return true;
      },
    };
    return () => { composerDraft.current = null; };
  }, [composerDraft, val, heldEdit, canUseSkill, pickedSkill, agent, sessionId, skillOwner]);
  const directReply = selectedTurn && !draft.enabled && !val.trim().startsWith('/') && directReplyScope === `${agent}\u0000${sessionId}`;
  // H364: a model for the next message only. It belongs to one recipient, chat and owner.
  const [pickedModel, setPickedModel] = useState<{ model: TurnModel; scope: string } | null>(null);
  const [modelSending, setModelSending] = useState(false);
  const turnModel = selectedTurn && !demo && pickedModel?.scope === historyScope ? pickedModel.model : null;
  const modelBlocked = !!turnModel && !command && (draft.enabled || officeActive || boardInUse || !!currentHistory || !!vault.selected.length || blenderMode);
  const modelWords = turnModelWords(lang);
  const latestDraft = useRef({ val, directReply, onSubmit, scope: historyScope });
  latestDraft.current = { val, directReply, onSubmit, scope: historyScope };
  useLayoutEffect(() => { setDirectReplyScope(''); }, [agent, sessionId, selectedTurn, draft.enabled, val.trim().startsWith('/')]);
  const composerInput = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!projectForChat || !selectedTurn || draft.enabled || command || boardInUse || currentHistory || officeActive) return;
    vault.reviewProject(projectForChat.path);
    composerInput.current?.focus();
    onProjectReviewed?.();
  }, [projectForChat, selectedTurn, draft.enabled, command, boardInUse, officeActive, currentHistory]);
  useEffect(() => {
    if (!boardResultForChat || !canStartAttachment || workshopCard) return;
    boardResult.open(boardResultForChat);
    onBoardResultReviewed?.();
  }, [boardResultForChat, canStartAttachment, workshopCard]);
  const fileInput=useRef<HTMLInputElement>(null);
  // H139: a link may bring a learning request. It is a draft here; only the owner sends it.
  const [taken, setTaken] = useState<(LearnSeed & { before: number }) | null>(null);
  const seed = taken?.before === sentCount ? taken : null;
  useEffect(() => {
    if (!selectedTurn && !demo) return;
    const found = takeLearnSeed();
    if (!found) return;
    setTaken({ ...found, before: sentCount });
    setVal(current => current.trim() ? current : found.text);
  }, [selectedTurn, demo]);
  const learn = seedWords(lang);
  // A description goes to the agent with the message; a command would run without it.
  const describesForCommand = draft.enabled && draft.destination?.input_mode === 'described' && hubCommand;
  // What holds the message already and takes nothing beside it, in the words that say so.
  const carriesOther = passageActive || boardInUse || !!currentHistory;
  const filesWait = carriesOther ? files.words.other : vault.open ? files.words.vault : '';
  useEffect(() => () => { if (filesWait) files.unsay(filesWait); }, [filesWait]);
  // What is dropped or pasted: images to their review, any other file to the whole files.
  const takeTransfer = (event: React.DragEvent | React.ClipboardEvent, data: DataTransfer) => {
    const given = Array.from(data.files || []).filter(file => !file.type.startsWith('image/'));
    if (!given.length || !selectedTurn || demo) return false;
    event.preventDefault();
    if (draft.enabled || Array.from(data.files).length > given.length) files.say(files.words.images);
    else if (command) files.say(files.words.command);
    else if (filesWait) files.say(filesWait);
    else void files.add(given);
    return true;
  };
  const onTransfer = (event: React.DragEvent | React.ClipboardEvent, data: DataTransfer, dropped: boolean) => {
    // Some browsers name a pasted picture only among the items.
    const some = !!data.files?.length || Array.from(data.items || []).some(item => item.kind === 'file');
    if (dropped && (some || carriesOther)) event.preventDefault();
    if (!some) return;
    if (carriesOther) files.say(files.words.other);
    else if (takeTransfer(event, data)) return;
    else if (files.active) files.say(files.words.images);
    else if (dropped) draft.onDrop(event as React.DragEvent);
    else draft.onPaste(event as React.ClipboardEvent);
  };
  const refs=useContextRefs(val);   // H579: @file: completion
  const slash = useSlashComplete(val, next => { draftEdit.current++; setVal(next); }, { agent, on: selectedTurn && !demo && !draft.enabled });   // H243
  /* What the hub would receive, counted as it counts (code points): a chat message takes 4,096, an
     image question 4,000 (the routes images go to). Text over the limit stays in the field — a
     paste is never cut — and is not sent. The Blender instruction has its own check
     (blenderTooLong), since it wraps the description in a longer request. */
  const typedLength = Array.from(val.trim()).length;
  const limit = draft.enabled ? MAX_IMAGE_PROMPT : MAX_MESSAGE;
  const tooLong = !blenderMode && typedLength > limit;
  // This review belongs to one draft, recipient and retained session. A changed scope cannot
  // inherit its preview, even if a response to an older preview arrives later.
  const cloudScope = JSON.stringify([agent, sessionId, val.trim(), demo, selectedTurn, turnModel]);
  const cloudScopeNow = useRef(cloudScope);
  cloudScopeNow.current = cloudScope;
  const [cloudReview, setCloudReview] = useState<{ scope: string; message: string; preview: CloudHistoryPreview } | null>(null);
  const [cloudReviewBusy, setCloudReviewBusy] = useState(false);
  const [cloudReviewError, setCloudReviewError] = useState('');
  const [cloudSending, setCloudSending] = useState(false);
  const cloudReviewButton = useRef<HTMLButtonElement>(null);
  const cloudCancelButton = useRef<HTMLButtonElement>(null);
  useEffect(() => onOwnerSession(() => { cloudScopeNow.current = ''; setCloudReview(null); }), []);
  const cloudEligible = !demo && selectedTurn && !isLocalOnlyAgent(agent) && !!sessionId && !command &&
    !draft.enabled && !vault.selected.length && !officeActive && !boardInUse && !currentHistory && !blenderMode;
  const visibleCloudReview = cloudEligible && cloudReview?.scope === cloudScope ? cloudReview : null;
  useLayoutEffect(() => {
    if (!visibleCloudReview) return;
    cloudCancelButton.current?.focus();
    return () => {
      const trigger = cloudReviewButton.current;
      if (trigger?.isConnected) trigger.focus();
      else composerInput.current?.focus();
    };
  }, [visibleCloudReview]);
  useLayoutEffect(() => {
    if (cloudReview && !visibleCloudReview) setCloudReview(null);
    setCloudReviewError('');
  }, [cloudScope, cloudEligible]);
  const reviewCloudHistory = async () => {
    if (!cloudEligible || !val.trim() || cloudReviewBusy || cloudSending || turnActive || tooLong || recipientStatus !== 'ready' || switchPending) return;
    const scope = cloudScope, message = val.trim();
    setCloudReviewBusy(true); setCloudReviewError('');
    try {
      const result = cloudHistoryPreview(await apiPost('/api/chat/cloud-history/preview',
        { session_id: sessionId, agent, message, ...turnModel }, { admin: true }), sessionId, agent);
      if (cloudScopeNow.current !== scope) return;
      if (!result) throw new Error('invalid preview');
      setCloudReview({ scope, message, preview: result });
    } catch {
      if (cloudScopeNow.current === scope) setCloudReviewError(lang === 'ro'
        ? 'Istoricul nu poate fi revizuit acum. Ciorna este păstrată.'
        : 'Earlier turns cannot be reviewed now. Your draft is kept.');
    } finally { setCloudReviewBusy(false); }
  };
  const sendCloudHistory = async () => {
    const review = visibleCloudReview;
    if (!review || cloudSending || turnActive || review.message !== val.trim() || tooLong || recipientStatus !== 'ready' || switchPending) return;
    const sentValue=val, sentEdit=draftEdit.current;
    setCloudReview(null); setCloudSending(true);
    try {
      const accepted = await onSubmit(review.message, undefined, undefined, directReply,
        { cloudHistory: review.preview, reviewedMessage: review.message, awaitAdmission: true, ...(turnModel ? { turnModel } : {}) });
      if (accepted !== false && cloudScopeNow.current === review.scope &&
          latestDraft.current.val === sentValue && draftEdit.current === sentEdit) {
        vault.clear(); setDirectReplyScope(''); setPickedModel(null); setVal(''); setSentCount(n => n + 1);
      } else if (accepted === false && cloudScopeNow.current === review.scope) {
        setCloudReviewError(lang === 'ro' ? 'Trimiterea a fost refuzată. Ciorna este păstrată.' : 'Send was refused. Your draft is kept.');
      }
    } catch {
      if (cloudScopeNow.current === review.scope) setCloudReviewError(lang === 'ro' ? 'Trimiterea a fost refuzată. Ciorna este păstrată.' : 'Send was refused. Your draft is kept.');
    } finally { setCloudSending(false); }
  };
  const cardReady = cardCompatible && !turnActive && recipientStatus === 'ready' && !switchPending && !skillWarning;
  const cardReadyNow = useRef(false);
  cardReadyNow.current = cardReady;
  nothingStaged.current = !draft.enabled && !officeActive && !boardInUse && !currentHistory && !vault.selected.length &&
    !blenderMode && !visibleCloudReview && !cloudSending;
  const plainChat = selectedTurn && !demo && !turnActive && nothingStaged.current;
  const localCommand = plainChat && !!windowCommand(val);
  const submit=()=>{
    if (localCommand) {
      if (!tooLong && onSubmit(val.trim()) !== false) { setVal(''); setDirectReplyScope(''); }
      return;
    }
    if (visibleCloudReview || cloudSending) return;
    if (recipientStatus !== 'ready' || switchPending) return;
    if (officeSending || vault.busy || boardResult.busy || boardResult.reviewing || skillWarning) return;
    if (tooLong || modelBlocked || modelSending) return;
    if (workshopCard) {
      if (!cardReady || !val.trim() || workshop.blocked) return;
      void workshop.send(async (passage, allowWorkshopCloud) => {
        const latest = latestDraft.current;
        if (!cardReadyNow.current || latest.val !== val || latest.directReply !== directReply ||
            latest.scope !== historyScope || !latest.onSubmit) return false;
        return (await latest.onSubmit(val.trim(), undefined, [passage], directReply,
          { awaitAdmission: true, workshopCard, allowWorkshopCloud })) === true;
      }).then(accepted => {
        if (!accepted || latestDraft.current.scope !== historyScope) return;
        setVal(current => current === val ? '' : current);
        setDirectReplyScope(''); setSentCount(n => n + 1);
      });
      return;
    }
    if (blenderMode) {
      if (!canStartAttachment || boardInUse || !val.trim() || blenderTooLong) return;
      if ((directReply ? onSubmit(blenderRequest, undefined, undefined, true) : onSubmit(blenderRequest)) === false) return;
      setBlenderMode(false); setDirectReplyScope(''); setVal(''); setSentCount(n => n + 1); return;
    }
    if (currentHistory) {
      if (currentHistory.scope !== JSON.stringify([agent, sessionId, historyOwnerKey()])) {
        setHistoryReference(null); setHistoryError(lang === 'ro' ? 'Accesul s-a schimbat. Caută și revizuiește sursa din nou.' : 'Owner access changed. Search and review the source again.');
        return;
      }
      if (!val.trim() || historySending || turnActive) return;
      const submitted = val.trim();
      const selected = currentHistory;
      setHistorySending(true); setHistoryError('');
      const accepted = onSubmit(submitted, undefined, undefined, directReply, {
        reference: selected.reference, role: selected.role,
        onResult: (ok: boolean, reason?: string) => {
          if (selected.scope !== historyUseCurrent.current.scope || selected.scope !== JSON.stringify([agent, sessionId, historyOwnerKey()])) return;
          setHistorySending(false);
          if (ok) { setHistoryReference(null); setVal(current => current === val ? '' : current); setDirectReplyScope(''); setSentCount(n => n + 1); }
          else setHistoryError(reason || (lang === 'ro' ? 'Sursa nu a fost acceptată. Revizuiește pasajul și încearcă din nou.' : 'The source was not accepted. Review the passage and try again.'));
        },
      });
      if (accepted === false) { setHistorySending(false); setHistoryError(lang === 'ro' ? 'Mesajul nu a fost acceptat. Ciorna și pasajul sunt păstrate.' : 'The message was not accepted. Your draft and passage are still here.'); }
      return;
    }
    if (boardResult.active) {
      if (boardCloudCapable && !boardCloudConsent) return;
      void boardResult.send(async references => {
        const latest = latestDraft.current;
        if (latest.val !== val || latest.directReply !== directReply || !latest.onSubmit ||
            (boardCloudCapable && !boardConsentNow.current)) return false;
        const message = val.trim() || (references.length === 1
          ? (lang === 'ro' ? 'Rezumă rezultatul sarcinii.' : 'Summarize this task result.')
          : (lang === 'ro' ? 'Compară rezultatele și indică sursa fiecărei concluzii.' : 'Compare the task results and identify the source of each conclusion.'));
        const accepted = await latest.onSubmit(message, undefined, undefined, directReply,
          { boardReferences: references, allowBoardCloud: boardCloudCapable && boardConsentNow.current });
        if (accepted === false) return false;
        if (latestDraft.current.scope === latest.scope && latestDraft.current.val === val && latestDraft.current.directReply === directReply) {
          setDirectReplyScope(''); setBoardCloudConsent(false); setVal(''); setSentCount(n => n + 1);
        }
        return true;
      });
      return;
    }
    if (files.active) {
      if (files.why || files.blocked) return;
      const sentEdit = draftEdit.current;
      const message = val.trim() || (lang === 'ro' ? 'Rezumă fișierele atașate.' : 'Summarize the attached files.');
      setOfficeSending(true);
      const finish = (accepted?: boolean) => {
        setOfficeSending(false);
        if (latestDraft.current.scope !== historyScope) return;
        if (accepted === false) { void files.show(false); return; }     // one of them may be gone
        files.clear();
        if (latestDraft.current.val !== val || draftEdit.current !== sentEdit) return;
        setDirectReplyScope(''); setVal(current => current === val ? '' : current); setSentCount(n => n + 1);
      };
      void Promise.resolve(onSubmit(message, undefined, files.references(), directReply, { awaitAdmission: true })).then(finish, () => finish(false));
      return;
    }
    if (officeActive) {
      if (!officeReady || draft.enabled || vault.open || command || !office.readyToSend()) return;
      const sentEdit=draftEdit.current;
      const passages = office.attachments;
      const message = val.trim() || (passages.length > 1
        ? (lang === 'ro' ? 'Compară pasajele și indică documentul pentru fiecare constatare.' : 'Compare the passages and identify the document for each finding.')
        : (lang === 'ro' ? 'Analizează acest pasaj.' : 'Review this passage.'));
      const finish = (accepted?: boolean) => {
        setOfficeSending(false);
        if (accepted === false || latestDraft.current.scope !== historyScope ||
            latestDraft.current.val !== val || draftEdit.current !== sentEdit) return;
        office.clear(); setDirectReplyScope(''); setVal(current => current === val ? '' : current);
        setSentCount(n => n + 1);
      };
      if (office.kind !== 'blend' && office.kind !== 'godot') {
        setOfficeSending(true);
        const accepted = onSubmit(message, undefined, passages, directReply, { awaitAdmission: true });
        if (accepted?.then) void accepted.then(finish, () => finish(false));
        else finish(accepted);
      } else {
        finish(directReply ? onSubmit(message, undefined, passages, true) : onSubmit(message, undefined, passages));
      }
      return;
    }
    if (vault.selected.length) {
      void vault.lookup((notes, message) => {
        if ((directReply ? onSubmit(message, undefined, notes, true) : onSubmit(message, undefined, notes)) === false) return false;
        setDirectReplyScope('');
        setVal(''); setSentCount(n=>n+1);
        return true;
      });
      return;
    }
    if(draft.enabled){const vision=draft.submission();if(!vision||describesForCommand)return;
      if(onSubmit(val.trim()||'Describe these images.',vision)===false)return;
      draft.clear();setVal('');setSentCount(n=>n+1);return;}
    if (turnModel && !command) {
      if (!val.trim()) return;
      const sentValue = val, sentEdit = draftEdit.current, scope = historyScope;
      setModelSending(true);
      void Promise.resolve(onSubmit(val.trim(), undefined, undefined, directReply, { turnModel, awaitAdmission: true })).then(accepted => {
        if (accepted === false || latestDraft.current.scope !== scope) return;
        setPickedModel(null); setDirectReplyScope('');
        if (latestDraft.current.val === sentValue && draftEdit.current === sentEdit) { setVal(''); setSentCount(n => n + 1); }
      }, () => {}).finally(() => setModelSending(false));
      return;
    }
    if(!val.trim())return;if((directReply ? onSubmit(val.trim(), undefined, undefined, true) : onSubmit(val.trim()))===false)return;vault.clear();setDirectReplyScope('');setVal('');setSentCount(n=>n+1);
  };
  const showPill = voice && (voice.active || voice.error || voice.status === 'interrupted');
  // the hook refuses every start on such a page; said here in the interface's language
  const needsHttps = !!voice && voice.supported === false && micNeedsHttps();
  const noStt = voice?.caps?.stt === false;
  const label = voice && voice.error ? (needsHttps ? talkStrings(lang).voiceNeedsHttpsFull : voice.error)
    : voice && voice.status==='interrupted' ? 'interrupted — listening…'
    : voice && voice.waiting ? 'heard you · waiting for the last answer to end…'
    : voice && voice.status==='listening' ? (voice.heardItself ? 'heard only itself · listening…' : voice.bargeInterrupted ? 'barge-in interrupted · listening…' : 'listening…')
    : voice && voice.status==='transcribing' ? 'transcribing…'
    : voice && voice.status==='speaking' ? 'speaking…' : 'voice on';
  const row = (lbl,node) => (
    <div style={{display:'flex',alignItems:'center',justifyContent:'space-between',gap:12,padding:'4px 0'}}>
      <span style={{...LABEL, color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>{lbl}</span>{node}
    </div>
  );

  /* ---- the re-laid composer (§5.3) ---- */
  const s = talkStrings(lang);
  const [attachOpen, setAttachOpen] = useState(false);
  const [copiesOpen, setCopiesOpen] = useState(false);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [jobsOpen, setJobsOpen] = useState(false);
  const [heartbeatExists, setHeartbeatExists] = useState(false);
  const heartbeatVersion = useRef(0);
  useEffect(() => { setHeartbeatExists(false); }, [sessionId, draftInstance]);
  // A chat command can start or clear an instruction without opening Jobs.
  useEffect(() => {
    let current = true;
    const version = ++heartbeatVersion.current;
    if (selectedTurn && !demo && (variant === 'chat' || variant === 'floating') && sessionId && draftInstance)
      void apiGet<{ heartbeat: unknown }>(`/sessions/${encodeURIComponent(sessionId)}/heartbeat?expected_session_instance=${encodeURIComponent(draftInstance)}`,
        { admin: true }).then(result => { if (current && version === heartbeatVersion.current) setHeartbeatExists(!!result.heartbeat); }).catch(() => {});
    return () => { current = false; };
  }, [sessionId, draftInstance, selectedTurn, demo, variant, turnActive]);
  const attachButton = useRef<HTMLButtonElement | null>(null);
  const optionsButton = useRef<HTMLButtonElement | null>(null);
  const [chatWire, setChatWire] = useState(savedChatWire);
  const whyId = useId(), skillWarningId = useId(), officeSendingId = useId(), blenderAlertId = useId(), countId = useId(), inputId = useId(), reconnectHelpId = useId(), wireHelpId = useId(), peerId = useId(), partialHelpId = useId(), holdHelpId = useId();
  // A document or task-result review returns focus to its trigger inside the Attach menu, so the
  // menu opens with the review (behind its dialog) and is there when the review closes.
  useEffect(() => { if (office.expanded || boardResult.reviewing) setAttachOpen(true); }, [office.expanded, boardResult.reviewing]);
  // The register head's "Search earlier conversations" opens the same dialog as the Options item.
  useLayoutEffect(() => {
    if (!openHistory) return undefined;
    openHistory.current = node => {
      if (!selectedTurn || demo) return false;
      setHistoryOpener({ node, scope: historyScope });
      return true;
    };
    return () => { openHistory.current = null; };
  }, [openHistory, selectedTurn, demo, historyScope]);
  // The field grows with what is written (one to six lines, set in talk.css), then scrolls.
  useLayoutEffect(() => {
    const field = composerInput.current;
    if (!field) return;
    field.style.height = '';
    if (field.scrollHeight > 0) field.style.height = `${field.scrollHeight}px`;
  }, [val, variant]);
  // the recipient the field is written for: App's, or the one it keeps without confirming it
  const recipientName = hold ? holdName : agentDisplayName(agent, agents);
  const template = typeof t?.placeholder === 'string' && t.placeholder ? t.placeholder : s.placeholder;
  // the change of recipient dropped (see above), named as the hub's roster named it
  const droppedNotice = dropped ? (() => {
    const name = agentDisplayName(dropped.id, agents, dropped.name);
    const now = agentDisplayName(agent, agents);
    return fmt(now ? s.switchDropped : s.switchDroppedNone, { agent: name, current: now });
  })() : null;
  const placeholder = voice && voice.active ? (cfg && cfg.mode==='ptt' ? 'listening — speak now' : 'listening — just speak (or type)')
    : recipientName ? fmt(template, { agent: recipientName }) : s.toChoose;
  const heldCount = heldFollowups?.filter(item => !item.guidance).length || 0;
  const hubPaused = hubHeld?.list?.paused === true && !demo;
  const willHold = ((hubPaused || stopUnanswered) && !val.trimStart().startsWith('/')) || (holdFollowups && (heldBusy || holdAfterStop || !!heldCount));
  const sendLabel = willHold ? s.holdSend : typeof t?.transmit === 'string' && t.transmit ? t.transmit : s.send;
  const locale = lang === 'ro' ? 'ro-RO' : 'en-US';
  /* Send's existing twelve conditions, in their order, with the To's open question after the
     recipient's, then the length limit. The first that holds says why Send is off: either a
     message above already says it (the recipient hint, the To's question, the skill warning, the
     passages being sent, the Blender length alert) and Send points at it, or the line under the
     bar does. */
  const blenderBlocked = blenderMode && (!val.trim() || blenderTooLong || !canStartAttachment || boardInUse || !!vault.selected.length);
  // the Blender length alert above says it when it is drawn (Blender mode shows only on a selected live turn)
  const blenderAlertShown = selectedTurn && !demo && blenderMode && blenderTooLong;
  // Blender mode is held by a / command, or by something attached (images, a passage, notes, a task result)
  const blenderWhy = !val.trim() ? s.whyBlenderEmpty : blenderAlertShown ? null : blenderTooLong ? s.whyBlenderLong
    : command ? s.whyBlenderCommand : s.whyBlenderBlocked;
  const blockers: Array<[boolean, string | null, string | null]> = [
    [!!chatWindow?.peer && !startsNewChat(val), null, peerId],
    [recipientStatus !== 'ready', null, recipientHintId],
    [switchPending, null, switchWhyId],
    [!!skillWarning, null, skillWarningId],
    [!!workshopCard && !cardCompatible, lang === 'ro' ? 'Folosește cardul singur, cu un mesaj obișnuit.' : 'Use this card by itself with a regular message.', null],
    [!!workshopCard && turnActive, lang === 'ro' ? 'Așteaptă răspunsul curent.' : 'Wait for the current reply.', null],
    [!!workshopCard && (workshop.blocked || !val.trim()), lang === 'ro' ? 'Verifică pasajul și scrie un mesaj.' : 'Review the passage and write a message.', null],
    [officeSending, null, officeSendingId],
    [modelBlocked, modelWords.blocked, null],
    [modelSending, modelWords.sending, null],
    [vault.busy, s.whyVaultBusy, null],
    [boardResult.busy, s.whyBoardBusy, null],
    [boardResult.reviewing, s.whyBoardReview, null],
    [historySending, s.whyHistorySending, null],
    [boardResult.active && boardCloudCapable && !boardCloudConsent, s.whyBoardConsent, null],
    [blenderBlocked, blenderWhy, val.trim() && blenderAlertShown ? blenderAlertId : null],
    [!!currentHistory && !val.trim(), s.whyHistoryText, null],
    [draft.enabled && !draft.ready, s.whyImages, null],
    [passageActive && !officeReady, s.whyOffice, null],
    [!!files.why, files.why, null],
    [files.active && command || describesForCommand, files.words.command, null],
    [tooLong, plural(lang, s.whyTooLong, typedLength - limit,
      { n: (typedLength - limit).toLocaleString(locale), max: limit.toLocaleString(locale) }), null],
  ];
  const blocker = localCommand && !tooLong ? null : blockers.find(([on]) => on) || null;
  const sendDisabled = !!blocker;
  const why = blocker ? blocker[1] : null;
  const describedBy = blocker ? (blocker[2] || (why ? whyId : undefined)) : undefined;
  const ready = !sendDisabled && (!!val.trim() || draft.enabled || officeActive || boardResult.active || !!vault.selected.length);
  // the staged images and their review show only while there is something to show
  const previousImageDisabled = boardInUse || officeActive || !!currentHistory;
  const hasAttachment = draft.enabled || !!vault.selected.length || officeActive || boardInUse || !!currentHistory;
  const showImages = draft.enabled || !!draft.note || draft.activeState !== 'idle' || draft.xaiUnsupported;
  const keyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (slash.onKey(e)) return;
    if (e.key === 'Tab' && refs.length) { e.preventDefault(); setVal(acceptRef(val, refs[0].ref)); return; }
    if (e.key !== 'Enter' || e.shiftKey) return;   // Shift+Enter adds a line
    // An IME uses Enter to pick its candidate: nothing is sent while it composes.
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    submit();
  };
  const [steeringBusy, setSteeringBusy] = useState(false);
  const [unconfirmedEdit, setUnconfirmedEdit] = useState<number | null>(null);
  const canSteer = !!onSteer && turnActive && !chatWindow?.peer && !demo && recipientStatus === 'ready' && !switchPending
    && !!val.trim() && !command && !tooLong && !blenderMode && !draft.enabled && !officeActive
    && !boardInUse && !vault.selected.length && !currentHistory && !visibleCloudReview;
  const steerActiveTurn = async (now = false) => {
    if (!canSteer || steeringBusy || !onSteer) return;
    const text = val.trim();
    const edit = draftEdit.current;
    setSteeringBusy(true);
    try {
      const unchanged = () => composerInput.current?.value === val;
      const ok = await (now ? onSteer(text, unchanged, true) : onSteer(text, unchanged));
      setUnconfirmedEdit(ok ? null : edit);
      if (ok && draftEdit.current === edit) {
        setVal(current => current === val ? '' : current);
        setSentCount(n => n + 1);
      }
    } finally {
      setSteeringBusy(false);
    }
  };
  // H193: keep this one message for later, or change the words of one that waits, while a reply runs.
  const canHoldNow = !!onHoldNow && !willHold && turnActive && !chatWindow?.peer && !demo && recipientStatus === 'ready' && !switchPending
    && !!val.trim() && plainWords(val) && !tooLong && !directReply && !turnModel && !workshopCard && !blenderMode && !draft.enabled && !officeActive
    && !boardInUse && !vault.selected.length && !currentHistory && !visibleCloudReview;
  const holdThis = async () => {
    if (!canHoldNow || steeringBusy || !onHoldNow) return;
    const edit = draftEdit.current;
    setSteeringBusy(true);
    try {
      if (await onHoldNow(val.trim()) !== true || draftEdit.current !== edit) return;
      setVal(current => current === val ? '' : current);
      setSentCount(n => n + 1);
    } finally { setSteeringBusy(false); }
  };
  const editedInTab = heldEdit?.where === 'tab' ? heldFollowups.find(item => item.id === heldEdit.id && !item.guidance) : undefined;
  const editedOnHub = heldEdit?.where === 'hub' ? hubHeld?.list?.items.find(item => item.id === heldEdit.id && item.state === 'held') : undefined;
  // An edit belongs to the conversation and the sign-in whose message it changes: it closes with them.
  const editOver = !!heldEdit && (heldEdit.where === 'tab' ? !editedInTab : !hubHeld?.list);
  useLayoutEffect(() => { if (editOver) setHeldEdit(null); }, [editOver]);
  const [savingEdit, setSavingEdit] = useState(false);
  /** *shown*: the words on screen above the box; after a change elsewhere the next save starts from them. */
  const saveHeldEdit = async (shown: string) => {
    if (!heldEdit || savingEdit) return;
    const open = heldEdit, text = open.text.trim(), was = open.problem === 'changed' ? shown : open.was;
    if (open.where === 'tab') {
      setHeldEdit(onEditHeld?.(open.id as number, was, text) ? null : { ...open, problem: 'failed' });
      return;
    }
    if (!hubHeld) return;
    setSavingEdit(true);
    const done = await hubHeld.edit(open.id as string, was, text);
    setSavingEdit(false);
    setHeldEdit(current => !current || current.id !== open.id ? current : done === 'saved' ? null : { ...current, problem: done });
  };
  const steerHeld = onSteer && turnActive && !chatWindow?.peer && !demo && recipientStatus === 'ready' && !switchPending
    ? (text: string) => onSteer(text, () => true) : undefined;
  const closeOptions = () => { setOptionsOpen(false); optionsButton.current?.focus(); };
  const closeAttach = () => { setAttachOpen(false); attachButton.current?.focus(); };
  const chevron = <svg className="n-composer__chev-sm" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3.5 6l4.5 4.5L12.5 6" /></svg>;
  return (
    <div className={`n-composer-wrap n-composer-wrap--${variant}`} data-composer-root="" data-composer-variant={variant} data-attached={hasAttachment ? '' : undefined}
      style={{position:'relative',display:'flex',flexDirection:'column',minHeight:0,flexShrink:1}} onPaste={event => onTransfer(event, event.clipboardData, false)} onDrop={event => onTransfer(event, event.dataTransfer, true)} onDragOver={event=>{if(Array.from(event.dataTransfer.types).includes('Files'))event.preventDefault();}}>
      {selectedTurn && !demo && <UnsentCopies instance={draftInstance} draft={val} agent={agent} session={sessionId || ''} held={heldFollowups || []} attached={attachedNames}
        lang={lang} open={copiesOpen} onClose={() => { setCopiesOpen(false); if (copiesOpen) optionsButton.current?.focus(); }}/>}
      {jobsOpen && !demo && (variant === 'chat' || variant === 'floating') && <ChatJobsDialog lang={lang} opener={optionsButton.current} onClose={() => setJobsOpen(false)}
        sessionId={sessionId} instance={draftInstance || null} agent={agent} agents={agents} onHeartbeatChange={exists => { heartbeatVersion.current++; setHeartbeatExists(exists); }}/>}
      {selectedTurn && !demo && (variant === 'chat' || variant === 'floating') && <ChatBackground lang={lang} sessionId={sessionId}
        instance={draftInstance || null} agents={agents} turnActive={turnActive} refreshSaved={chatWindow?.refresh}/>}
      {heartbeatExists && !jobsOpen && chatWindow && <div className="n-composer__reconnect-status" role="status">
        {lang === 'ro' ? 'Instrucțiunea recurentă poate adăuga răspunsuri.' : 'The recurring instruction may add replies.'}{' '}
        <button type="button" disabled={turnActive} onClick={() => chatWindow.refresh()}>{lang === 'ro' ? 'Actualizează mesajele salvate' : 'Refresh saved messages'}</button>
      </div>}
      {/* What waits above the message box. On Home and in the floating window this part scrolls when the
          conversation and the message box need the room (talk.css). What failed, and why no recipient can be
          written to, stay below it, in view. */}
      <div className="n-composer__above">
      {!demo && <HeldOnHub held={hubHeld} lang={lang} agent={agent} agents={agents} busy={heldBusy || recipientStatus !== 'ready'} onSend={onSendHubHeld}
        editing={heldEdit} onEdit={setHeldEdit} saving={savingEdit} onSaveEdit={shown => { void saveHeldEdit(shown); }} onSteer={steerHeld}/>}
      {heldEdit?.where === 'hub' && !editOver && !editedOnHub && <HeldEditLeft draft={heldEdit} lang={lang} onDiscard={() => setHeldEdit(null)}
        onTake={val ? undefined : text => { draftEdit.current++; setVal(text); setHeldEdit(null); composerInput.current?.focus(); }}/>}
      {!!heldFollowups?.length && <section className="n-composer__staged" data-staged="held-followups" aria-label={s.heldTitle}>
        {!!heldCount && <p role="status">{heldCount === 1 ? s.heldCountOne : fmt(s.heldCount, { n: heldCount })}</p>}
        {heldFollowups.some(item => item.guidance && !item.guidance.workshop) && <p role="status">{s.guidanceReview}</p>}
        {heldFollowups.map(item => <div key={item.id} className="n-composer__held-item">
          <details key={heldReviewEpoch} data-held-guidance={item.guidance ? '' : undefined}>
            <summary>{item.guidance?.workshop ? s.workshopCorrection : item.guidance ? s.guidanceCopy : s.heldReview} {item.id}</summary><pre>{item.text}</pre><small>{agentDisplayName(item.agent, agents)} · {item.session || s.heldNewSession}</small>
            {item.guidance && <p>{s.guidanceHint}</p>}
            {editedInTab === item && heldEdit && <HeldEdit draft={heldEdit} lang={lang} saving={false} onChange={text => setHeldEdit({ ...heldEdit, text })}
              onSave={() => { void saveHeldEdit(item.text); }} onClose={() => setHeldEdit(null)}/>}
            <div className="n-composer__held-actions">
              {item.guidance ? <button type="button" className="tool-btn" data-edit-guidance=""
                disabled={heldBusy || !!val || recipientStatus !== 'ready' || item.agent !== agent || !item.session ||
                  item.session !== sessionId || !item.instance || item.instance !== draftInstance || !onDiscardHeld}
                onClick={() => {
                  if (!item.samePrincipal()) return;
                  draftEdit.current++;
                  setVal(item.text);
                  onDiscardHeld?.(item.id);
                  composerInput.current?.focus();
                }}>{s.guidanceEdit}</button> :
                <button type="button" className="tool-btn" disabled={heldBusy || releasingFollowup !== null || recipientStatus !== 'ready' || editedInTab === item}
                  onClick={() => { if (!onReleaseHeld) return; setReleasingFollowup(item.id); void onReleaseHeld(item.id).then(ok => { if (ok) setHeldReviewEpoch(n => n + 1); }).finally(() => setReleasingFollowup(null)); }}>{s.heldRelease}</button>}
              {!item.guidance && onEditHeld && <button type="button" className="tool-btn" data-held-edit-open="" disabled={releasingFollowup === item.id || !!heldEdit}
                onClick={() => setHeldEdit({ where: 'tab', id: item.id, number: item.id, was: item.text, text: item.text })}>{heldEditWords(lang).edit}</button>}
              {!item.guidance && steerHeld && <button type="button" className="tool-btn" data-held-steer=""
                disabled={steeringBusy || editedInTab === item || item.agent !== agent || (item.session || '') !== (sessionId || '')}
                onClick={() => { setSteeringBusy(true); void steerHeld(item.text).then(ok => { if (ok) onDiscardHeld?.(item.id); }).finally(() => setSteeringBusy(false)); }}>{s.heldSteer}</button>}
              <button type="button" className="tool-btn" disabled={releasingFollowup === item.id || editedInTab === item} onClick={() => onDiscardHeld?.(item.id)}>{item.guidance ? s.guidanceDiscard : s.heldDiscard}</button>
            </div>
          </details>
        </div>)}
        <p>{s.heldLifetime}</p>
      </section>}
      {missingChat && <div className="n-composer__staged" data-staged="missing-chat">
        <p role="status">{missingChat.failed
          ? lang==='ro' ? 'Nu am putut deschide altă conversație. Poți alege una din istoric.' : 'Could not open another chat. You can choose one from history.'
          : missingChat.replaced
            ? missingChat.open
              ? lang==='ro' ? 'Conversația a fost înlocuită sau identitatea ei nu poate fi confirmată. Deschide conversația curentă și verifică mesajul.' : 'This chat was replaced or its identity could not be confirmed. Open the current chat and review your message.'
              : lang==='ro' ? 'Ai deschis conversația curentă. Verifică mesajul și destinatarul înainte de trimitere.' : 'Current chat opened. Check your message and recipient before sending.'
          : missingChat.early
            ? lang==='ro' ? 'Conversația nu mai este disponibilă. Poți deschide conversația curentă și verifica ciorna înainte să trimiți.' : 'This chat is no longer available. Open the current chat and review your draft before sending.'
          : missingChat.open
            ? lang==='ro' ? 'Conversația selectată nu mai există. Mesajul a fost refuzat. Nimic nu se retrimite automat.' : 'The selected chat is gone. The message was refused. Nothing will be resent automatically.'
            : lang==='ro' ? 'Conversația anterioară nu mai există. Am deschis conversația curentă. Verifică destinatarul și atașamentele înainte să trimiți.' : 'The previous chat is gone. Current chat opened. Check the recipient and attachments before sending.'}</p>
        {missingChat.open && <button type="button" className="tool-btn" disabled={turnActive} onClick={missingChat.open}>
          {lang==='ro' ? 'Deschide conversația curentă' : 'Open current chat'}
        </button>}
        {missingChat.drafts.map((text,index)=><div key={index}>
          <details><summary>{lang==='ro' ? 'Vezi mesajul' : 'View message'} {index+1}</summary><pre>{text}</pre></details>
          <button type="button" className="tool-btn"
          disabled={!!val || turnActive} onClick={()=>{
            if(val || !missingChat.canRestore())return;
            draftEdit.current++; setVal(text); composerInput.current?.focus();
          }}>{lang==='ro' ? 'Recuperează mesajul' : 'Restore message'} {index+1}</button></div>)}
        {!!val && missingChat.drafts.length>0 && <span>{missingChat.drafts.includes(val)
          ? lang==='ro' ? 'Mesajul este în câmpul de scriere. Verifică-l înainte de trimitere.' : 'The message is in the composer. Review it before sending.'
          : lang==='ro' ? 'Păstrează ciorna și golește câmpul înainte de recuperare.' : 'Save your draft and empty the field before restoring a message.'}</span>}
        <button type="button" className="tool-btn" onClick={missingChat.dismiss}>{missingChat.drafts.length
          ? lang==='ro' ? 'Șterge copiile de recuperare' : 'Discard recovery copies'
          : lang==='ro' ? 'Închide' : 'Dismiss'}</button>
      </div>}
      {cloudEligible && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
        {lang === 'ro' ? 'Se trimite doar mesajul curent. Verifică destinația înainte de a include istoricul.'
          : 'Current message only. Check the destination before including history.'}{' '}
        <button ref={cloudReviewButton} type="button" className="tool-btn" disabled={!val.trim() || cloudReviewBusy || cloudSending || turnActive || tooLong}
          onClick={() => { void reviewCloudHistory(); }}>{lang === 'ro' ? 'Revizuiește mesajele anterioare' : 'Review earlier turns'}</button>
        {cloudReviewBusy && <span role="status">{lang === 'ro' ? 'Se verifică destinația…' : 'Checking destination…'}</span>}
        {cloudReviewError && <span role="alert">{cloudReviewError}</span>}
      </div>}
      {visibleCloudReview && <div className="pal-scrim" onClick={() => setCloudReview(null)} onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setCloudReview(null); } }}>
        <div className="pal" role="dialog" aria-modal="true" aria-label={lang === 'ro' ? 'Trimite mesajele anterioare' : 'Send earlier turns'}
          onClick={event => event.stopPropagation()} style={{ width: 'min(440px,92vw)' }}>
          <div style={{ padding: 18 }}>
            <p>{lang === 'ro' ? 'Mesajele anterioare din această conversație vor fi trimise la' : 'Earlier turns from this chat will be sent to'} <b>{visibleCloudReview.preview.provider} / {visibleCloudReview.preview.model}</b>.</p>
            <p>{lang === 'ro' ? 'Această alegere se aplică doar mesajului curent.' : 'This choice applies only to this message.'}</p>
            <button ref={cloudCancelButton} type="button" className="tool-btn" onClick={() => setCloudReview(null)}>{lang === 'ro' ? 'Anulează' : 'Cancel'}</button>{' '}
            <button type="button" className="tool-btn" onClick={() => { void sendCloudHistory(); }}>{lang === 'ro' ? 'Include și trimite' : 'Include and send'}</button>
          </div>
        </div>
      </div>}
      {showImages && <ComposerImages draft={draft} disabled={!!currentHistory} ro={lang === 'ro'}/>}
      {seed && <div className="n-composer__staged" data-staged="learn-seed">
        <p role="status">{val.trim() === seed.text || !val.trim() ? learn.from : learn.waits}{seed.cut && ` ${learn.cut}`}</p>
        {val !== seed.text && <><pre>{seed.text}</pre>
          <button type="button" className="tool-btn" disabled={!!val.trim()} onClick={() => { draftEdit.current++; setVal(seed.text); composerInput.current?.focus(); }}>{learn.use}</button>{' '}</>}
        <button type="button" className="tool-btn" onClick={() => { setVal(current => current === seed.text ? '' : current); setTaken(null); }}>{learn.drop}</button>
      </div>}
      {selectedTurn && !demo && <ImageMentions text={val} draft={draft} scope={historyScope} ro={lang === 'ro'}
        disabled={hubCommand || officeActive || boardInUse || !!currentHistory || vault.open || blenderMode}/>}
      <ChatFiles draft={files} lang={lang}/>
      {officeSending
        ? <p role="status" id={officeSendingId}>{lang === 'ro' ? 'Se trimit pasajele selectate…' : 'Sending selected passages…'}</p>
        : <><OfficeReview draft={office}/><OfficeAttached draft={office}/></>}
      {workshop.panel}
      <BoardResultReview draft={boardResult}/>
      {boardResult.active && boardCloudCapable && <label className="board-cloud-consent">
        <input type="checkbox" checked={boardCloudConsent} disabled={boardResult.busy} onChange={event => setBoardCloudConsent(event.target.checked)}/>
        {lang === 'ro' ? 'Permit trimiterea pasajelor revizuite către furnizorul cloud al acestui agent.' : 'Allow these reviewed passages to reach this agent’s cloud provider.'}
      </label>}
      {boardResult.active && (val.includes('@file:') || val.includes('@url:')) && <p role="status">{lang === 'ro'
        ? 'Fișierele @file, paginile @url și rezultatele împart limita de 128.000 de octeți. Dacă nu încap toate, selectează pasaje mai scurte înainte de trimitere.'
        : 'Files named with @file, pages named with @url and task results share 128,000 bytes. If they do not fit together, select shorter passages before sending.'}</p>}
      {showComparison && <CompareAgentsDialog question={comparison.question} agent={agent} agents={choices}
        lang={lang} opener={comparison.opener} onClose={() => setComparison(null)}/>}
      {historyOpener?.scope === historyScope && <ChatHistorySearch lang={lang} opener={historyOpener.node} onClose={() => setHistoryOpener(null)}
        hasDraft={!!val.trim()} hasAttachment={hasAttachment}
        turnActive={turnActive} canContinue={canContinue} recipient={agent}
        canUse={() => historyOpener.scope === historyUseCurrent.current.scope && historyUseCurrent.current.allowed}
        onUse={(reference, role) => {
          if (historyOpener.scope !== historyUseCurrent.current.scope || !historyUseCurrent.current.allowed) return false;
          setHistoryReference({ reference, role, scope: historyScope }); setHistoryError(''); return true;
        }}/>}
      {currentHistory && <div className="chat-history-selected" role="status"><strong>{historySourceLabel({ ...currentHistory.reference, role: currentHistory.role })}</strong>
        <pre style={{fontFamily:'inherit'}}>{currentHistory.reference.excerpt}</pre><button type="button" className="tool-btn" disabled={historySending}
          onClick={() => { setHistoryReference(null); setHistoryError(''); }}>{lang === 'ro' ? 'Elimină pasajul' : 'Remove passage'}</button></div>}
      {boardResultForChat && !canStartAttachment && <p role="status">
        {lang === 'ro' ? 'Încheie ciorna curentă pentru a deschide rezultatul sarcinii.' : 'Finish or clear this draft to review the task result.'}
        <button type="button" className="tool-btn" onClick={onBoardResultReviewed}>{lang === 'ro' ? 'Închide' : 'Dismiss'}</button></p>}
      {projectForChat && (draft.enabled || command || boardInUse || currentHistory) &&
        <p role="status">Finish or clear this draft to review the saved project in a text message.
          <button type="button" className="tool-btn" onClick={onProjectReviewed}>Dismiss</button></p>}
      <VaultNoteReview draft={vault}/>
      {selectedTurn && !demo && blenderMode && <div className="n-composer__staged" data-staged="blender">
        <p>{s.blenderOn}</p>
        <details><summary>{lang === 'ro' ? 'Revizuiește instrucțiunea trimisă' : 'Review instruction to send'}</summary>
          <pre style={{fontFamily:'inherit'}}>{blenderRequest || (lang === 'ro' ? 'Scrie o descriere în câmpul de mesaj.' : 'Write a description in the message field.')}</pre></details>
        {blenderTooLong && <p role="alert" id={blenderAlertId}>{lang === 'ro' ? 'Instrucțiunea depășește 4.096 de caractere. Scurtează descrierea sau dezactivează modul Blender.'
          : 'The instruction exceeds 4,096 characters. Shorten your description or turn off Blender mode.'}</p>}
      </div>}
      </div>
      {heldProblem && <p className="n-composer__why" role="alert">{s[`heldProblem_${heldProblem}`]}</p>}
      {val && unconfirmedEdit === draftEdit.current && <p className="n-composer__why" role="alert">{lang === 'ro'
        ? 'Nu am confirmarea că îndrumarea a intrat în coadă. Verifică răspunsul înainte să retrimiți.'
        : 'Queuing this correction could not be confirmed. Check the reply before sending again.'}</p>}
      {historyError && <p role="alert">{historyError} <button type="button" className="tool-btn"
        onClick={event => { setHistoryReference(null); setHistoryOpener({ node: event.currentTarget, scope: historyScope }); setHistoryError(''); }}>
        {lang === 'ro' ? 'Revizuiește din nou' : 'Review again'}</button></p>}
      {skillWarning && <p role="status" id={skillWarningId}>{skillWarning}</p>}
      {recipientStatus !== 'ready' && <p id={recipientHintId} role="status" className="n-composer__recipient"
        data-recipient-state={hold ? 'unconfirmed' : recipientStatus} data-recipient-reason={recipientStatus === 'choose' && recipientRefusal ? recipientRefusal.reason : undefined}>{recipientHint}</p>}
      {showPill && (
        <div style={{display:'flex',alignItems:'center',gap:8,padding:'5px 10px',marginBottom:6,borderRadius:8,fontSize:'var(--n-fs-meta)',background:'var(--void-2)',border:'1px solid var(--panel-line)',color:voice.error?'var(--amber)':'var(--accent-light)'}}>
          {!voice.error && <VoiceOrb status={voice.status} level={voice.level||0} motion={motion} density="compact" showLabel={false} className="vorb-inline" />}
          <span style={voice.error ? {flex:'0 1 auto',minWidth:0,overflowWrap:'anywhere'} : {flex:'none'}}>{voice.error ? '⚠ ' : ''}{label}
            {voice.error && needsHttps && <>{' '}<a href={internalLink(HTTPS_STEPS)} target="_blank" rel="noopener noreferrer">{talkStrings(lang).voiceHttpsSteps}</a></>}</span>
          {/* H247: another surface on this machine holds the microphone — the owner may take it. */}
          {voice.error && voice.micHolder && typeof voice.takeOver === 'function' && (
            <button className="tool-btn" style={{padding:'0 6px',fontSize:'var(--n-fs-meta)'}} onClick={() => voice.takeOver()}
              aria-label={`take the microphone from ${voice.micHolder}`}>take over</button>
          )}
          {!voice.error && voice.status==='listening' && (
            <span style={{flex:1,height:4,borderRadius:4,background:'var(--panel-line)',overflow:'hidden'}}>
              <span style={{display:'block',height:'100%',width:Math.min(100,Math.round((voice.level||0)*400))+'%',background:'var(--green)',transition:'width .08s'}}/>
            </span>
          )}
          {!voice.error && voice.transcript && <span style={{color:'var(--ink-2)',whiteSpace:'nowrap',overflow:'hidden',textOverflow:'ellipsis',maxWidth:220}}>“{voice.transcript}”</span>}
        </div>
      )}
      <input ref={fileInput} type="file" accept={IMAGE_ACCEPT} multiple aria-label="Attach images" style={{display:'none'}} onChange={event=>{if(!currentHistory)draft.addFiles(Array.from(event.target.files||[]));event.target.value='';}}/>
      <ChatFilesInput draft={files}/>
      <div className="n-composer" data-composer-frame="" aria-label={recipientName ? fmt(s.composerLabel, { agent: recipientName }) : undefined} role="group">
        <div className="n-composer__head">
          <RecipientPicker agent={agent} agents={agents} demo={demo} recipientStatus={recipientStatus}
            onSelectAgent={onSelectAgent} inFlight={turnActive} lang={lang}
            pending={switchKept ? (recipientSwitch ? recipientSwitch.id : null) : undefined}
            pendingName={switchKept && recipientSwitch ? recipientSwitch.name : undefined} pendingMoved={!!recipientSwitch?.moved} unconfirmed={hold}
            onDropped={(id) => setOwnDropped({ id, from: agent, demo })}
            onPendingChange={onSwitchChange} whyId={switchWhyId} onChosen={() => composerInput.current?.focus()}/>
          <ComposerMode reading={approvalMode} agentName={recipientName} lang={lang}/>
          {/* on its own line under the head, where the question was: Send is free (nothing waits on it) */}
          {droppedNotice && <p className="n-composer__dropped" role="status" data-recipient-dropped={dropped!.id}>
            <span>{droppedNotice}</span>{' '}
            <button type="button" className="n-btn n-btn--sm n-btn--bare" onClick={dismissDropped}>{s.dismiss}</button>
          </p>}
        </div>
        {chatWindow?.notice && <div className="n-composer__reconnect-status" role="status">{chatWindow.notice}</div>}
        {chatWindow?.peer && <div className="n-composer__reconnect-status" role="status" id={peerId} data-chat-peer="">
          <span>{s.peer}</span>{' '}
          <button type="button" className="n-btn n-btn--sm n-btn--bare" onClick={chatWindow.peer.take}>{chatWindow.peer.poppedOut ? s.bringBack : s.continueHere}</button>
        </div>}
        {chatWindow?.elsewhere && <div className="n-composer__reconnect-status" role="status">
          <span>{s.elsewhere}</span>{' '}
          <button type="button" className="n-btn n-btn--sm n-btn--bare" onClick={chatWindow.elsewhere}>{s.continueHere}</button>
        </div>}
        {reconnectingChat && <div className="n-composer__reconnect-status" role="status"><span>{reconnectKept === null ? s.reconnectUnsure : s.reconnecting}{reconnectKept ? ` ${fmt(s.reconnectKept, { time: keptTime(reconnectKept) })}` : ''}</span>
          {onReconnectNow && <>{' '}<button type="button" className="n-btn n-btn--sm n-btn--bare" onClick={onReconnectNow}>{s.reconnectNow}</button></>}
        </div>}
        <div className="n-composer__field" style={{position:'relative'}}>
          <ContextRefHints items={refs} onPick={ref=>setVal(acceptRef(val,ref))}/>
          <SlashHints of={slash}/>
          <label className="n-composer__label" htmlFor={inputId} data-visually-hidden="">{recipientName ? fmt(s.composerLabel, { agent: recipientName }) : s.toChoose}</label>
          <textarea id={inputId} ref={composerInput} data-composer="1" data-anchor="composer" className="n-composer__input" rows={1}
            value={val} onChange={e=>{draftEdit.current++;setVal(e.target.value);}} placeholder={placeholder} onKeyDown={keyDown} onFocus={chatWindow?.peer?.focus}
            aria-autocomplete="list" aria-controls={slash.activeId && slash.listId} aria-activedescendant={slash.activeId}
            aria-describedby={typedLength > COUNT_FROM ? countId : undefined}/>
          {typedLength > COUNT_FROM && <span className="n-composer__count" id={countId} data-over={typedLength > limit ? '' : undefined}>
            {fmt(s.count, { n: typedLength.toLocaleString(locale), max: limit.toLocaleString(locale) })}</span>}
        </div>
        {selectedSkills.length > 0 && <div role="region" aria-label={lang === 'ro' ? 'Abilități selectate' : 'Selected skills'}>
          <strong>{lang === 'ro' ? 'Abilități selectate' : 'Selected skills'}</strong>
          <ol>{selectedSkills.map((command, index) => <li key={command}>
            <code>{command}</code>{' '}
            <button type="button" className="n-btn n-btn--sm n-btn--bare" disabled={index === 0}
              aria-label={lang === 'ro' ? `Mută ${command.slice(1)} mai sus` : `Move ${command.slice(1)} up`}
              onClick={() => { const next = [...selectedSkills]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; changeSkillStack(next); }}>↑</button>
            <button type="button" className="n-btn n-btn--sm n-btn--bare" disabled={index === selectedSkills.length - 1}
              aria-label={lang === 'ro' ? `Mută ${command.slice(1)} mai jos` : `Move ${command.slice(1)} down`}
              onClick={() => { const next = [...selectedSkills]; [next[index], next[index + 1]] = [next[index + 1], next[index]]; changeSkillStack(next); }}>↓</button>
            <button type="button" className="n-btn n-btn--sm n-btn--bare"
              aria-label={lang === 'ro' ? `Elimină ${command.slice(1)}` : `Remove ${command.slice(1)}`}
              onClick={() => changeSkillStack(selectedSkills.filter(value => value !== command))}>×</button>
          </li>)}</ol>
        </div>}
        {turnModel && <p className="n-composer__dropped" role="status" data-turn-model="">
          <span>{modelWords.only}: {turnModel.provider} · {turnModel.model}</span>{' '}
          <button type="button" className="n-btn n-btn--sm n-btn--bare" aria-label={modelWords.drop} onClick={() => setPickedModel(null)}>×</button>
        </p>}
        <div className="n-composer__bar" data-composer-bar="">
          <TalkMenu hook="attach" menuLabel={s.attach} open={attachOpen} onOpenChange={setAttachOpen} buttonRef={attachButton}
            hold={office.expanded || boardResult.reviewing} buttonClassName="n-btn n-btn--bare n-composer__tool"
            label={<><svg className="n-composer__ico" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 3v10M3 8h10" /></svg>{s.attach}{chevron}</>}>
            <button type="button" className="n-tmenu__item" aria-label="Choose images" title="Attach images" disabled={boardInUse || officeActive || !!currentHistory}
              onClick={() => { closeAttach(); fileInput.current?.click(); }}>{s.images}</button>
            <button type="button" className="n-tmenu__item" disabled={previousImageDisabled}
              onClick={() => { closeAttach(); void draft.loadActiveImages(); }}>{s.usePreviousImage}</button>
            {selectedTurn && !demo && <button type="button" className="n-tmenu__item" disabled={files.blocked || boardInUse || !!currentHistory || officeSending}
              onClick={() => { closeAttach(); files.input.current?.click(); }}>{files.words.whole}</button>}
            {selectedTurn && !demo && <button type="button" className="n-tmenu__item" disabled={files.blocked || boardInUse || !!currentHistory || officeSending}
              onClick={() => { closeAttach(); void files.show(); }}>{files.words.saved}</button>}
            <div className="n-tmenu__item n-tmenu__item--embed" data-embed="office">
              <OfficeButton draft={office} disabled={officeSending || files.active || demo || draft.enabled || vault.open || command || boardInUse || !!currentHistory}/>
            </div>
            {selectedTurn && !draft.enabled && <button className="n-tmenu__item" type="button"
              aria-label="Find vault notes" title="Find Obsidian notes for this message" aria-expanded={vault.open}
              disabled={!val.trim() || command || officeActive || boardInUse || !!currentHistory}
              onClick={() => { closeAttach(); if (vault.open) vault.clear(); else void vault.lookup(); }}>
              {s.vaultNotes}{!val.trim() && <small className="n-tmenu__hint"> · {s.vaultNeedsText}</small>}
            </button>}
            {selectedTurn && !demo && !draft.enabled && <button ref={boardResult.trigger} type="button" className="n-tmenu__item"
              aria-label={lang === 'ro' ? 'Atașează rezultatul unei sarcini' : 'Attach board result'}
              disabled={!canStartAttachment || !!workshopCard || boardResult.busy} onClick={() => boardResult.open()}>
              {lang === 'ro' ? 'Rezultat sarcină' : 'Board result'}
            </button>}
          </TalkMenu>
          {/* Voice: its title keeps the legacy hints (e2e and §8.2 row 32 find it by "push-to-talk" /
              "hands-free voice"); a muted or unsupported microphone, and a hub that cannot recognise
              speech, are said in words before the click, so they are in the button's name and never
              shown by fading alone. */}
          <button type="button" className={'n-btn n-btn--bare n-composer__tool n-composer__voice' + (mic ? ' is-on' : '')} aria-pressed={!!mic}
            data-muted={micMuted ? '' : undefined} onClick={()=>setMic && setMic()}
            title={micMuted ? 'mic muted — unmute NERVA' : needsHttps ? s.voiceNeedsHttpsFull : (voice && voice.supported===false ? 'voice not supported in this browser' : noStt ? s.voiceSttNotReady + (voice.caps.stt_error ? `: ${voice.caps.stt_error}` : '') : (cfg && cfg.mode==='ptt' ? 'push-to-talk' : 'hands-free voice'))}>
            <svg className="n-composer__ico" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="6" y="1.8" width="4" height="7.6" rx="2" /><path d="M3.4 7.6a4.6 4.6 0 0 0 9.2 0M8 12.2v2.2" /></svg>
            {s.voice}
            {/* the separating space sits outside the <small>, so the button's name keeps it */}
            {micMuted ? <>{' '}<small className="n-composer__vstate">· {s.voiceMuted}</small></>
              : voice && voice.supported === false ? <>{' '}<small className="n-composer__vstate">· {needsHttps ? s.voiceNeedsHttps : s.voiceUnsupported}</small></>
              : noStt ? <>{' '}<small className="n-composer__vstate">· {s.voiceSttNotReady}</small></>
              : voice && voice.caps && voice.caps.stt === true && <>{' '}<small className="n-composer__stt">· {s.voiceLocalStt}</small></>}
          </button>
          <TalkMenu hook="options" menuLabel={s.options} ariaLabel={s.options} open={optionsOpen} onOpenChange={setOptionsOpen} buttonRef={optionsButton}
            buttonClassName="n-btn n-btn--bare n-composer__tool" label={<>{s.options}{chevron}{selectedTurn && !demo && reconnectChat === false && <small className="n-composer__reconnect-on">· {s.reconnectOff}</small>}</>}>
            {selectedTurn && !demo && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-haspopup="dialog" disabled={!plainChat || !!val.trim()}
                onClick={() => { closeOptions(); onSubmit('/open'); }}>
                {lang === 'ro' ? 'Deschide o conversație salvată' : 'Open a saved chat'}
              </button>
              <span className="n-tmenu__help">{lang === 'ro'
                ? 'Cu câmpul gol poți deschide alt chat. Comenzi în chat — /sessions pentru listă, /open pentru deschidere, /title pentru titlu și /branch pentru copiere.'
                : 'Clear the draft to open another chat. Type /sessions to list, /open to switch, /title to name or /branch to copy.'}</span>
            </div>}
            {chatWindow?.open && <button type="button" className="n-tmenu__item"
              onClick={() => { closeOptions(); chatWindow.open?.(); }}>
              {chatWindow.floats ? s.openFloating : s.openWindow}
            </button>}
            {chatWindow && <button type="button" className="n-tmenu__item" disabled={turnActive}
              onClick={() => { closeOptions(); chatWindow.refresh(); }}>
              {lang === 'ro' ? 'Actualizează mesajele salvate' : 'Refresh saved messages'}
            </button>}
            {selectedTurn && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-pressed={directReply} disabled={draft.enabled || val.trim().startsWith('/')} aria-describedby={directReplyHelpId}
                onClick={()=>setDirectReplyScope(directReply ? '' : `${agent}\u0000${sessionId}`)}>{t?.directReply || 'Direct reply'}</button>
              <span className="n-tmenu__help" id={directReplyHelpId}>{t?.directReplyHelp || 'Ask supported models to skip extended thinking for this message'}</span>
            </div>}
            {selectedTurn && !demo && <ComposerModel lang={lang} open={optionsOpen} value={turnModel} disabled={modelSending}
              onChange={model => setPickedModel(model && { model, scope: historyScope })}/>}
            {selectedTurn && !demo && (variant === 'chat' || variant === 'floating') && <button type="button" className="n-tmenu__item" aria-haspopup="dialog"
              onClick={() => { setOptionsOpen(false); setJobsOpen(true); }}>
              {lang === 'ro' ? 'Sarcini programate' : 'Scheduled jobs'}
            </button>}
            {selectedTurn && !demo && <button type="button" className="n-tmenu__item" aria-haspopup="dialog"
              onClick={event => { const opener = optionsButton.current || event.currentTarget; setOptionsOpen(false); setHistoryOpener({ node: opener, scope: historyScope }); }}>
              {lang === 'ro' ? 'Caută în conversații' : 'Search chat history'}
            </button>}
            {canCompare && <button type="button" className="n-tmenu__item" aria-haspopup="dialog" disabled={!val.trim()}
              onClick={event => { const opener = optionsButton.current || event.currentTarget; setOptionsOpen(false); setComparison({ question: val.trim(), opener, agent, sessionId }); }}>
              {lang === 'ro' ? 'Compară agenții' : 'Compare agents'}
            </button>}
            {selectedTurn && !demo && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-pressed={blenderMode}
                disabled={!blenderMode && (!canStartAttachment || boardInUse || !!vault.selected.length)}
                onClick={() => setBlenderMode(value => !value)}>{lang === 'ro' ? 'Creează model Blender editabil' : 'Make editable Blender model'}</button>
              <span className="n-tmenu__help">{lang === 'ro' ? 'Folosește descrierea ta pentru geometrie editabilă. Răspunsul trebuie să conțină cod OBJ; vei revizui modelul înainte de descărcare.'
                : 'Use your description for editable geometry. The reply needs OBJ code; you will review the model before download.'}</span>
            </div>}
            {selectedTurn && !demo && reconnectChat !== undefined && onReconnectChatChange && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-pressed={reconnectChat} aria-describedby={reconnectHelpId}
                onClick={() => onReconnectChatChange(!reconnectChat)}>{s.reconnectLabel}</button>
              <span className="n-tmenu__help" id={reconnectHelpId}>{s.reconnectHelp}</span>
            </div>}
            {selectedTurn && !demo && reconnectChat && onReconnectChatChange && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-pressed={chatWire} aria-describedby={wireHelpId}
                onClick={() => { saveChatWire(!chatWire); setChatWire(!chatWire); }}>{s.wireLabel}</button>
              <span className="n-tmenu__help" id={wireHelpId}>{s.wireHelp}</span>
            </div>}
            {selectedTurn && !demo && variant !== 'floating' && <button type="button" className="n-tmenu__item"
              onClick={() => { closeOptions(); openChatEditsForm(); }}>
              {lang === 'ro' ? 'Permite modificări de fișiere fără întrebare, pentru un timp' : 'Allow file edits without asking, for a while'}
            </button>}
            {selectedTurn && !demo && <button type="button" className="n-tmenu__item" aria-haspopup="dialog"
              onClick={() => { closeOptions(); setCopiesOpen(true); }}>{recoveryTitle(lang)}</button>}
            {selectedTurn && !demo && onSaveInterruptedTextChange && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-pressed={saveInterruptedText === true} aria-describedby={partialHelpId}
                onClick={() => onSaveInterruptedTextChange(!saveInterruptedText)}>{s.savePartialLabel}</button>
              <span className="n-tmenu__help" id={partialHelpId}>{s.savePartialHelp}</span>
            </div>}
            {selectedTurn && !demo && onHoldFollowupsChange && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-pressed={holdFollowups} aria-describedby={holdHelpId}
                disabled={holdFollowups && !!heldCount}
                onClick={() => onHoldFollowupsChange(!holdFollowups)}>{s.holdLabel}</button>
              <span className="n-tmenu__help" id={holdHelpId}>{s.holdHelp}</span>
            </div>}
            {canUseSkill && <div className="n-tmenu__item n-tmenu__item--embed" data-embed="skills">
              <ComposerSkills key={`${agent}:${sessionId}:${skillOwner}:${sentCount}`} agent={agent} draft={val} selected={selectedSkills} lang={lang}
                onInsert={(command, isSkill) => {
                  if (!putSkill(command, isSkill)) return;
                  setOptionsOpen(false); composerInput.current?.focus();
                }}/>
            </div>}
            {cfg && onCfg && <div className="n-tmenu__choice">
              <button type="button" className="n-tmenu__item" aria-expanded={cfgOpen} title="voice settings" onClick={()=>setCfgOpen(o=>!o)}>{s.voiceSettings}</button>
              {cfgOpen && <div className="n-composer__voiceset">
                <div style={{...LABEL, color:'var(--accent-light)',fontSize:'var(--n-fs-meta)',marginBottom:6}}>VOICE</div>
                {row('MODE', <Seg cur={cfg.mode} opts={[{v:'hands-free',l:'HANDS-FREE'},{v:'ptt',l:'PUSH-TO-TALK'}]} on={(v)=>onCfg({mode:v})} />)}
                {row('SPEAK', <Seg cur={cfg.tts} opts={[{v:'server',l:'SERVER'},{v:'browser',l:'LOCAL'},{v:'off',l:'OFF'}]} on={(v)=>onCfg({tts:v})} />)}
                {row('LANG', <Seg cur={cfg.lang} opts={[{v:'auto',l:'AUTO'},{v:'ro',l:'RO'},{v:'en',l:'EN'}]} on={(v)=>onCfg({lang:v})} />)}
                {row('BARGE-IN', <Seg cur={cfg.talkOver||'stop'} opts={[{v:'stop',l:'STOP'},{v:'quiet',l:'QUIET'},{v:'off',l:'OFF'}]} on={(v)=>onCfg({talkOver:v})} />)}
                {cfg.talkOver!=='off' && cfg.tts!=='off' && <div style={{marginTop:4,color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>{cfg.tts==='browser'
                  ? 'talk over the reply to interrupt it. The local voice cannot be told from yours, so speak up'
                  : 'talk over the reply to interrupt it; Nerva’s own voice in the microphone does not'}</div>}
                {cfg.talkOver==='quiet' && <div style={{marginTop:4,color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>the answer is still written to its end; what you said is sent after it</div>}
                {voice && voice.measured && voice.measured.firstSoundMs!==null && <div style={{marginTop:4,color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>{`last reply: heard ${(voice.measured.firstSoundMs/1000).toFixed(1)} s after its first words`}</div>}
                {voice && voice.measured && voice.measured.echo!==null && <div style={{marginTop:4,color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>{`its own voice in the microphone: ${Math.round(voice.measured.echo*100)} %`}{voice.measured.delayMs!==null && `, ${voice.measured.delayMs} ms later`}</div>}
                {row('TONES', <Seg cur={cfg.cues||(voice && voice.config && !voice.config.cues ? 'off' : 'on')} opts={[{v:'on',l:'ON'},{v:'off',l:'OFF'}]} on={(v)=>onCfg({cues:v})} />)}
                {voice && voice.config && !!voice.config.stop_phrases.length && <div style={{marginTop:4,color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>{`say only ${voice.config.stop_phrases.map(p=>`“${p}”`).join(', ')} to end the conversation`}</div>}
                {row('WAKE WORD', <Seg cur={cfg.wake||'off'} opts={[{v:'off',l:'OFF'},{v:'on',l:'ON'},{v:'browser',l:'BROWSER'}]} on={(v)=>onCfg({wake:v})} />)}
                {cfg.wake==='on' && <div style={{marginTop:4,color:'var(--ink-2)',fontSize:'var(--n-fs-meta)'}}>your hub listens for the wake word; the sound goes nowhere else</div>}
                {cfg.wake==='browser' && (voice && voice.wakeSupported===false
                  ? <div style={{marginTop:4,color:'var(--amber)',fontSize:'var(--n-fs-meta)'}}>browser SpeechRecognition not available in this browser</div>
                  : <div style={{marginTop:4,color:'var(--amber)',fontSize:'var(--n-fs-meta)'}}>the browser listens for the wake word: its maker may receive everything the microphone hears</div>)}
                {voice && voice.caps && voice.caps.stt===false && <div style={{marginTop:6,color:'var(--amber)',fontSize:'var(--n-fs-meta)'}}>{voice.caps.stt_error || 'local STT not installed — pip install faster-whisper'}</div>}
                <MicLeases />
              </div>}
            </div>}
            <button type="button" className="n-tmenu__item" disabled={previousImageDisabled}
              onClick={() => { closeOptions(); void draft.loadActiveImages(); }}>{s.usePreviousImage}</button>
          </TalkMenu>
          <span className="n-composer__keys" title={s.keysTitle}>
            <span><code>/</code> {s.keysCommands}</span><span><code>@</code> {s.keysFiles}</span>
          </span>
          {canHoldNow && (
            <button type="button" className="n-btn n-composer__steer" data-composer-hold="" disabled={steeringBusy} title={s.holdNowHelp}
              onClick={() => { void holdThis(); }}>{s.holdSend}</button>
          )}
          {canSteer && (
            <button type="button" className="n-btn n-composer__steer" data-composer-steer=""
              disabled={steeringBusy}
              title={lang === 'ro' ? 'Trimite îndrumare turei active fără a o opri' : 'Deliver mid-turn guidance to the running turn without stopping it'}
              onClick={() => { void steerActiveTurn(); }}>
              {lang === 'ro' ? 'Ghidează' : 'Steer'}
            </button>
          )}
          {canSteer && (
            <button type="button" className="n-btn n-composer__steer" data-composer-redirect=""
              disabled={steeringBusy}
              title={lang === 'ro' ? 'Oprește ce se scrie și continuă același răspuns cu mesajul tău. Ce s-a făcut deja rămâne.'
                : 'Stop what is being written and go on with your message, in the same answer. What was done already stays.'}
              onClick={() => { void steerActiveTurn(true); }}>
              {lang === 'ro' ? 'Schimbă direcția' : 'Redirect'}
            </button>
          )}
          <button type="button" className={'n-btn n-composer__send' + (ready ? ' n-btn--primary' : '')} data-composer-send=""
            aria-describedby={describedBy} disabled={sendDisabled} onClick={submit}>{sendLabel}</button>
        </div>
        {why && <p className="n-composer__why" id={whyId}>{why}</p>}
      </div>
    </div>
  );
}

/* Phase B retired the cockpit's cognition trace (CognitionStream, buildTrace, traceFromCognition):
   the stages, timings and routing it drew were not what the chat stream reports. PHASE_B_PLAN.md
   \u00a72.4; the working reply in home/talk/ shows what the stream says. */

export { Conversation, InputBar, Bubble };
