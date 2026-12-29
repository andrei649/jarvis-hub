/* The conversation register's contract (PHASE_B_PLAN.md §5.3, §9.2.5).

   TalkRegister (home/talk/TalkRegister.tsx) is today's Conversation and InputBar (cockpit.tsx),
   re-laid, plus the recipient picker, this tab's turns and a variant. App owns `TalkInput` —
   exactly today's props of those two components plus `onSelectAgent` — and hands it to Home and
   ChatPage as `talk`; the page adds `variant` (its own: Home is 'home', ChatPage passes its
   variant on) and `turns` (App's, given to the page once), so nothing has to be kept in step.

   The three stamps: runTurn (app.tsx) writes them on the reply bubble it reserves for a turn,
   as epoch milliseconds. A stamp is absent until its moment happens, and later frames never
   move it. The working reply reads them: Sent ✓ (asked) → Started (start) → Writing (first token),
   and "asked 10:48 · 3 min so far" from `_askedAt`. A stopped reply keeps its stamps and never
   gets `_complete`: the working reply is drawn only for a bubble whose `_turnId` is in `turns`. */
import type React from 'react';
import type { ChatAgent } from '../../chat-routing-policy';
import type { WorkshopCardRef } from '../../workshop-card-ref';
import type { BoardResultRef } from '../../composer-board-result';
import type { PowerState } from '../../power-chip';
import type { TabTurn } from '../../signals/types';
import type { ToolCard } from '../../turn-tools';
import type { TurnOutcome } from '../../turn-outcome';
import type { SavedToolOutcome } from './tool-outcomes';
import type { WorkshopRef } from '../../workshop-projects';

/** The stamps on a reply bubble (epoch ms, set once). */
export interface ReplyStamps {
  /** The reply bubble was reserved: the owner's message is about to be sent ("asked 10:48"). */
  readonly _askedAt?: number;
  /** The first `start` frame arrived: the stream opened and named the agent asked; it may still be queued. */
  readonly _startedAt?: number;
  /** The first `token` frame arrived: the reply began to be written. */
  readonly _firstTokenAt?: number;
}
export const REPLY_STAMPS = ['_askedAt', '_startedAt', '_firstTokenAt'] as const;

/** A transcript message as App keeps it. Fields exist only when set; read them defensively. */
export interface TalkMessage extends ReplyStamps {
  /** 'user' (the owner), 'agent' (a reply or a system notice: who === 'system'), 'vision'. */
  readonly role: 'user' | 'agent' | 'vision' | string;
  readonly text?: string;
  readonly who?: string;
  readonly role_label?: string;
  /** HH:MM, as App formats it. */
  readonly ts?: string;
  /** The turn a reserved reply bubble belongs to (runTurn's id). */
  readonly _turnId?: number;
  /** The `end` frame arrived. */
  readonly _complete?: boolean;
  readonly _stopPending?: boolean;
  readonly _turnNotice?: string;
  /** What the hub does while there is nothing of the answer yet; the first words replace it. */
  readonly _status?: string;
  /** H678: the reply to this message was cut off: the words that are kept, `''` when none are, and
      `live` while it was still being written when the chat was read. */
  readonly interruptedReply?: { readonly text: string; readonly truncated: boolean; readonly live?: boolean };
  readonly toolOutcomes?: readonly SavedToolOutcome[];
  readonly _unattributed?: boolean;
  /** Tool cards, one per call (turn-tools.tsx mergeToolEvent). */
  readonly tools?: readonly ToolCard[];
  /** The approval cards this turn queued (turn-tools.tsx approvalIds). */
  readonly approvals?: readonly number[];
  /** H194: what this reply did, in order; on a message whose reply was not kept, what was done for it. */
  readonly events?: readonly import('./turn-events').TurnEvent[];
  readonly eventsLeftOut?: number;
  /** H194: the hub's mark of the question and its reply; a message without one cannot be gone back to. */
  readonly exchange?: string;
  /** H580: the files this reply handed over, and why one it named was not (a reopened chat). */
  readonly files?: readonly import('./ReplyFiles').ReplyFile[];
  readonly fileNotes?: readonly string[];
  readonly toolActivity?: unknown;
  readonly replyUsage?: import('../../model-call-provenance').ReplyUsage;
  /** Measured provider/model pairs (model-call-provenance). */
  readonly prov?: { readonly models: readonly { readonly provider: string; readonly model: string }[] };
  readonly workshopCard?: WorkshopCardRef;
  readonly attachmentNames?: readonly string[];
  readonly imageNames?: readonly string[];
  readonly vaultNames?: readonly string[];
  readonly boardSources?: readonly unknown[];
  readonly notice?: string;
  readonly [field: string]: unknown;
}

/** App's in-flight marker: set while a turn is routing or streaming. */
export interface Thinking { readonly label: string; readonly route: readonly string[] | null }

/** App's submit(): true when the message was accepted for sending. */
export type SubmitFn = (text: string, vision?: unknown, excerpts?: readonly unknown[], directReply?: boolean, options?: unknown) => boolean | Promise<boolean>;

/** Ordinary text waiting in this tab for an explicit send. */
export interface HeldFollowup { readonly id: number; readonly text: string; readonly agent: string; readonly session: string | null; readonly samePrincipal: () => boolean; readonly instance: string | null; readonly originTurn: number; readonly guidance?: { queue?: string; position?: number; workshop?: boolean };
  /** H060: the hub keeps it under this id, and sends it once. */
  readonly hub?: string;
  /** H395: written while a Stop waited for the hub's answer. */
  readonly forStop?: boolean }

/** Today's Conversation props (cockpit.tsx), unchanged. */
export interface ConversationProps {
  readonly messages: readonly TalkMessage[];
  readonly thinking: Thinking | null;
  readonly onStop: (turnId?: number) => void;
  /** Opens the provenance modal with a reply's model pairs. */
  readonly onProv: (prov: TalkMessage['prov']) => void;
  readonly onArtifactSaved?: () => void;
  readonly exportAllowed?: boolean;
  readonly messageActionsAllowed?: boolean;
  /** H194: goes back to the message *exchange* names, in a copy of what came before it, and sends
   *  *text* there, or the stored message when null. Resolves with what went wrong, or null. */
  readonly onRevise?: (exchange: string, text: string | null) => Promise<string | null>;
  /** `${agent}:${sessionId}`: dialogs opened on a message belong to this scope. */
  readonly messageScope?: string;
  readonly lang: string;
  /** V2.I18N[lang]. */
  readonly t: Readonly<Record<string, any>>;
}

export interface ComposerDraft {
  read(): string;
  /** Nothing typed, attached or under review: a reload loses nothing. */
  idle(): boolean;
  /** Takes a text out again: the whole of it, or the part `add` put below. Edited text stays. */
  clear(text: string): void;
  add(text: string): void;
  /** Puts a skill in front of what is typed, as Options → Skills does; false when it cannot go there now. */
  skill(command: string): boolean;
}

/** Today's InputBar props (cockpit.tsx), unchanged. */
export interface InputBarProps {
  readonly chatWindow?: { open?: () => void; /** It opens in the desktop app's floating window. */ floats?: boolean; refresh: () => void; notice?: string;
    /** Another window writes in this conversation: this one reads until it takes it back. */
    peer?: { poppedOut: boolean; take: () => void; focus: () => void };
    /** A reply another page is reading, which this window can continue instead. */
    elsewhere?: () => void };
  /** The unsent text, for the window a conversation moves to. */
  readonly composerDraft?: React.RefObject<ComposerDraft | null>;
  readonly onReconnectNow?: () => void;
  readonly holdFollowups?: boolean;
  readonly heldFollowups?: readonly HeldFollowup[];
  readonly heldBusy?: boolean;
  readonly holdAfterStop?: boolean;
  /** H395: the hub has not answered a Stop pressed here, so a new message waits in this tab. */
  readonly stopUnanswered?: boolean;
  readonly heldProblem?: 'unsupported' | 'stale' | 'busy' | null;
  readonly onHoldFollowupsChange?: (enabled: boolean) => void;
  readonly onReleaseHeld?: (id: number) => Promise<boolean>;
  readonly onDiscardHeld?: (id: number) => void;
  /** H193: keeps this one message unsent, whatever the hold setting says. */
  readonly onHoldNow?: (text: string) => boolean | Promise<boolean>;
  /** H193: new words for a message that waits in this tab; false when it no longer holds *was*. */
  readonly onEditHeld?: (id: number, was: string, text: string) => boolean;
  /** H060: what the hub keeps unsent in this conversation, for every window alike. */
  readonly hubHeld?: import('./held-on-hub').HubHeld;
  readonly onSendHubHeld?: (id: string) => Promise<boolean>;
  readonly reconnectChat?: boolean;
  readonly reconnectingChat?: boolean;
  /** Seconds the hub keeps the waiting replies without a page; null while it is not known
   *  whether it got the question. */
  readonly reconnectKept?: number | null;
  readonly onReconnectChatChange?: (enabled: boolean) => void;
  readonly draftInstance?: string | null;
  readonly saveInterruptedText?: boolean;
  readonly onSaveInterruptedTextChange?: (enabled: boolean) => void;
  readonly missingChat?: {
    readonly drafts: readonly string[];
    readonly early: boolean;
    readonly replaced?: boolean;
    readonly open?: () => void;
    readonly failed: boolean;
    readonly dismiss: () => void;
    readonly canRestore: () => boolean;
  };
  readonly onSubmit: SubmitFn;
  readonly mic?: boolean;
  readonly setMic?: () => void;
  readonly voice?: unknown;
  readonly cfg?: Readonly<Record<string, string>>;
  readonly onCfg?: (patch: Readonly<Record<string, string>>) => void;
  readonly micMuted?: boolean;
  readonly motion?: string;
  readonly t: Readonly<Record<string, any>>;
  readonly lang: string;
  readonly demo?: boolean;
  readonly agent?: string;
  readonly agents?: readonly ChatAgent[];
  readonly recipientStatus?: 'ready' | 'checking' | 'choose';
  readonly sessionId?: string;
  readonly selectedTurn?: boolean;
  readonly outcome?: TurnOutcome | null;
  readonly power?: PowerState;
  readonly projectForChat?: WorkshopRef | null;
  readonly onProjectReviewed?: () => void;
  readonly workshopCard?: WorkshopCardRef | null;
  readonly onDismissWorkshopCard?: () => void;
  readonly boardResultForChat?: BoardResultRef | null;
  readonly onBoardResultReviewed?: () => void;
  readonly inspectBlend?: React.RefObject<((file: File) => boolean) | null>;
  readonly turnActive?: boolean;
  readonly canContinue?: () => boolean;
  /** H395: deliver mid-turn guidance to the active turn without stopping it (`POST /chat/steer`). H236: with *now* the
      model stops writing and the same answer goes on with these words at once. */
  readonly onSteer?: (text: string, stillInComposer: () => boolean, now?: boolean) => Promise<boolean>;
}

/** home: Home's conversation register · chat: /v2/chat at full width · floating: the 420 × 620
 *  desktop window (one docket line, the running head as marks, no signing). */
export type TalkVariant = 'home' | 'chat' | 'floating';

/** What App owns for the conversation and passes to Home and ChatPage as `talk`. */
export interface TalkInput extends ConversationProps, InputBarProps {
  readonly historyRecovery?: React.ReactNode;
  /** App's selectChatAgent: changes who the owner writes to (it stops an in-flight reply, so the
   *  picker asks first while one is being written) and never opens the Dossier. */
  readonly onSelectAgent: (id: string) => void;
  /** Optional: the turn `outcome` belongs to (runTurn's id; null when it belongs to no reply
   *  drawn here). `outcome` is drawn only on that turn's reply, once written. Absent, the
   *  transcript takes the newest turn it has seen, which is right unless the register mounted
   *  after that turn's bubble was removed (a board or chat source the hub did not use). */
  readonly outcomeTurnId?: number | null;
  /** The newest turn, when it ended without an answer: the transcript offers what to do about it.
   *  `resend` is false for a question that had more than its text (a file, an image, a source).
   *  `acted`: a tool ran or a step waits for approval, so it has to be checked first (no `resend`). */
  readonly unanswered?: { turn: number; acted: boolean; resend: boolean } | null;
  /** Sends that question once more, to the same agent in the same conversation. */
  readonly onAskAgain?: () => void;
  /** Optional: the change of recipient the owner asked for while a reply was being written, waiting
   *  for the owner's answer in the composer's To (PHASE_B_PLAN.md §12 item 11). App keeps it, so the
   *  question outlives the composer: leaving Home and coming back shows the same question. It is
   *  made from a pick in the To, or from "Write to <Agent>" in the search sheet or the Dossier
   *  (App's writeTo; with no reply being written that switches at once, there being nothing to
   *  stop). Send is held while it is open. Nothing switches by itself: when the reply ends the
   *  question stays, reworded without "stops the reply", and the finished reply keeps its outcome
   *  and Turn details. It goes when the owner answers, when the recipient moves some other way, when
   *  a roster the hub served no longer offers the agent asked for, and at the demo boundary. A poll
   *  the hub did not serve drops nothing: the question stays, Send with it, and only its switch
   *  waits, saying why, until a served roster offers the agent (RecipientPicker switchStanding).
   *  `null`: no question open. Absent (a composer drawn without App, as tests do): the To keeps its
   *  own question. */
  readonly recipientSwitch?: RecipientSwitch | null;
  /** The To asks (the id it would switch to) or the question is answered or dropped (null). */
  readonly onRecipientSwitch?: (id: string | null) => void;
  /** Optional: why App holds no recipient (`recipientStatus` 'choose'), so the composer says so at
   *  once instead of "Checking the selected agent…" or a bare "Choose an agent". */
  readonly recipientRefusal?: RecipientRefusal | null;
  /** Optional: the selected agent App keeps but cannot confirm because a poll has completed without
   *  the hub serving the roster (`recipientStatus` 'checking'; null or absent: still being checked,
   *  "Checking the selected agent…"). The composer says so in the hub's terms, the head names the
   *  agent "not confirmed", and the To offers Jarvis, App's default, which needs no roster. The choice
   *  is kept and confirmed once a served roster offers the agent; nothing switches by itself. */
  readonly recipientHold?: RecipientHold | null;
  /** Optional: a change of recipient App dropped because a roster the hub served no longer offers
   *  the agent asked for. The composer says so on one line until the next send, a change of
   *  recipient, or `onRecipientSwitchDropped` (Dismiss). Absent (a composer drawn without App): the
   *  composer says it of the To's own question. */
  readonly recipientSwitchDropped?: RecipientSwitchDropped | null;
  readonly onRecipientSwitchDropped?: () => void;
}

/** A change of recipient waiting for the owner's answer (App's state): to `id`, asked at `at`
 *  (epoch ms) while `from` was the recipient, on `demo`'s side of the demo boundary. `name` is the
 *  last display name the hub's roster gave `id` (RecipientRefusal's rule), so the question names the
 *  agent as the owner knew it while the roster is not served, not by a /status or seed row. */
export interface RecipientSwitch {
  readonly id: string;
  readonly from: string;
  readonly demo: boolean;
  readonly at: number;
  readonly name?: string;
  /** Asked because unsent text written to `id` came from another window into a message box that
   *  already held something for `from`. */
  readonly moved?: boolean;
}

/** The selected agent App keeps but cannot confirm (TalkInput.recipientHold): `agent`, named `name`,
 *  the last display name the hub's roster gave it (RecipientRefusal's rule). */
export interface RecipientHold {
  readonly agent: string;
  readonly name?: string;
}

/** A change of recipient App dropped (TalkInput.recipientSwitchDropped): to `id` (named `name`, as in
 *  RecipientSwitch), asked while `from` was the recipient, on `demo`'s side of the demo boundary. */
export interface RecipientSwitchDropped {
  readonly id: string;
  readonly name?: string;
  readonly from: string;
  readonly demo: boolean;
}

/** Why App dropped the recipient it had or had saved (app.tsx clearRecipient):
 *    unavailable   the agent is not one this sign-in may write to now (it left the roster, or was
 *                  disabled or retired); `agent` names it
 *    signin        the credential changed since it was chosen; the earlier choice is not named,
 *                  since it was made under another sign-in
 *    conversation  another conversation was selected: a choice belongs to its conversation
 *    unverified    the saved choice could not be checked (no digest on this connection, or the
 *                  tab was reloaded before the check was stored)
 *    window        unsent text came from another window that did not say whom it was written to, or
 *                  (with `agent`) was written to `agent` and stands below words that have no agent
 *  Whatever the reason, nothing is sent until the owner chooses again: the message never goes to a
 *  substitute. `name` is the last display name the hub's roster gave `agent` (an agent that left the
 *  roster is named as the owner knew it, not by its id), when one is known. */
export interface RecipientRefusal {
  readonly reason: 'unavailable' | 'signin' | 'conversation' | 'unverified' | 'window';
  readonly agent?: string;
  readonly name?: string;
}

export interface TalkRegisterProps extends TalkInput {
  /** Set by the page that renders the register, never by App. */
  readonly variant: TalkVariant;
  /** This tab's in-flight turns (signals/types.ts TabTurn), from the page's own `turns` prop. The
   *  working reply is drawn only for a reply whose `_turnId` is here (a stopped one is not), and
   *  its one control reads "Stop the replies" when more than one is here. */
  readonly turns: readonly TabTurn[];
  /** Optional (stage 2, E5): a mid-turn question from this tab waits for the owner's answer
   *  (App's `question` state is set). The working reply of the turn that asked then reads
   *  "Waiting for your answer": pass that turn's id (App's questionTurn); `true` names no turn,
   *  so it is drawn only while exactly one turn is in flight. Absent reads as no question. */
  readonly awaitingAnswer?: boolean | number;
}

/* What TalkRegister adds to today's two components (all optional; ConversationProps and
   InputBarProps above are unchanged):
     Conversation  variant, turns, agents, outcome, outcomeTurnId, power, awaitingAnswer
     InputBar      onSelectAgent, approvalMode, variant, openHistory, recipientSwitch,
                   onRecipientSwitch, recipientRefusal, recipientHold, recipientSwitchDropped,
                   onRecipientSwitchDropped
   `variant` reads 'home' when left out: since the stage 5 cleanup deleted ChatMode, every
   Conversation draws the Ledger turns (data-turn hooks) and every InputBar its head (To, Mode),
   leaving the turn's outcome lines to that turn's "Turn details"; the composer is a multi-line
   field and the bar Attach · Voice · Options · the `/` and `@` hints · Send. */

/** The transcript's test hooks (§1.3): data-turn on each turn, data-turn-body on its words;
 *  the composer keeps data-composer (and data-anchor="composer") and adds data-composer-bar and
 *  data-composer-send. */
export const TURN_HOOKS = ['owner', 'reply', 'system', 'vision'] as const;
export type TurnHook = typeof TURN_HOOKS[number];
