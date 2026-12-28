/* H194 — what a reply did, in order (agents/core/turn_events.py): its tool calls, the model's
   thinking and the approvals it asked for. `turn_event` frames bring the rows while the reply is
   written, each with a number; a row sent again is the same row, moved on. A saved conversation
   brings the same rows with the reply. Nothing here is trusted as markup: it is drawn as text. */
import { defineStrings, pick } from '../../frame/strings';

export type ToolState = 'requested' | 'running' | 'done' | 'failed' | 'waiting' | 'stopped';
interface Row { readonly seq: number; readonly subAgent?: boolean }
export interface ToolEvent extends Row { readonly kind: 'tool'; readonly tool: string; readonly state: ToolState; readonly reason?: string }
export interface ThoughtEvent extends Row { readonly kind: 'thought'; readonly text: string; readonly cut?: boolean }
export interface ApprovalEvent extends Row {
  readonly kind: 'approval'; readonly taskId: number; readonly title?: string; readonly action?: string;
  readonly reversible?: boolean; readonly status?: string;
}
export type TurnEvent = ToolEvent | ThoughtEvent | ApprovalEvent;

const TOOL_STATES: readonly string[] = ['requested', 'running', 'done', 'failed', 'waiting', 'stopped'];
const MAX_ROWS = 200;
const words = (value: unknown, max: number) => typeof value === 'string' && value ? value.slice(0, max) : undefined;

/** One row as the hub sends it, or null when it is not one. */
export function turnEvent(raw: any): TurnEvent | null {
  if (!raw || typeof raw !== 'object' || !Number.isSafeInteger(raw.seq) || raw.seq < 1) return null;
  const row = { seq: raw.seq as number, ...(raw.sub_agent === true ? { subAgent: true } : {}) };
  if (raw.kind === 'tool') {
    const tool = words(raw.tool, 128);
    if (!tool || !TOOL_STATES.includes(raw.state)) return null;
    const reason = words(raw.reason, 128);
    return { ...row, kind: 'tool', tool, state: raw.state, ...(reason ? { reason } : {}) };
  }
  if (raw.kind === 'thought' && typeof raw.text === 'string') {
    return { ...row, kind: 'thought', text: raw.text, ...(raw.cut === true ? { cut: true } : {}) };
  }
  if (raw.kind === 'approval' && Number.isSafeInteger(raw.task_id) && raw.task_id > 0) {
    const title = words(raw.title, 300), action = words(raw.action, 128), status = words(raw.status, 64);
    return { ...row, kind: 'approval', taskId: raw.task_id, ...(title ? { title } : {}), ...(action ? { action } : {}),
      ...(typeof raw.reversible === 'boolean' ? { reversible: raw.reversible } : {}), ...(status ? { status } : {}) };
  }
  return null;
}

/** The rows of a saved reply, in order. */
export function savedTurnEvents(raw: unknown): TurnEvent[] {
  if (!Array.isArray(raw)) return [];
  return raw.slice(0, MAX_ROWS).map(turnEvent).filter((row): row is TurnEvent => row !== null).sort((a, b) => a.seq - b.seq);
}

/** *rows* with one more frame taken in: a new row in its place, or a known one as it stands now. */
export function mergeTurnEvent(rows: readonly TurnEvent[] | undefined, raw: unknown): readonly TurnEvent[] {
  const list = rows ?? [], row = turnEvent(raw);
  if (!row) return list;
  const at = list.findIndex(known => known.seq === row.seq);
  if (at >= 0) return list.map((known, index) => index === at ? row : known);
  return list.length >= MAX_ROWS ? list : [...list, row].sort((a, b) => a.seq - b.seq);
}

/** Whether asking again could do something a second time. */
export const acted = (rows: readonly TurnEvent[] | undefined): boolean => !!rows?.some(row => row.kind !== 'thought');

export const TURN_EVENT_STRINGS = defineStrings({
  en: {
    live: 'What this reply is doing, in order',
    done: 'What this reply did, in order',
    unanswered: 'What was done for this message, in order',
    thoughts: { one: '{n} thought', few: '{n} thoughts', other: '{n} thoughts' },
    tools: { one: '{n} tool call', few: '{n} tool calls', other: '{n} tool calls' },
    approvals: { one: '{n} approval', few: '{n} approvals', other: '{n} approvals' },
    leftOut: { one: '{n} later step is not listed.', few: '{n} later steps are not listed.', other: '{n} later steps are not listed.' },
    thought: 'Thought', thoughtNote: "The model's own words. They are not checked and are not part of the answer.",
    cut: 'The rest was too long to keep.',
    waiting: 'waits for your decision', bySubAgent: 'by a sub-agent',
    request: 'Request {id}', reversible: 'can be undone', irreversible: 'cannot be undone',
    checking: 'Checking…', again: 'Check again', checkFailed: 'Its state could not be read.',
    unknown: 'Its state is not known on this hub any more.',
    stProposed: 'Proposed; not sent for a decision yet',
    stBlocked: 'Waits for your decision',
    stDeferred: 'Put off; it can still be decided',
    stApproved: 'Approved; it has not run yet',
    stRunning: 'Approved; it is running now',
    stDone: 'Approved and done',
    stFailed: 'Approved, but it failed',
    stRejected: 'Rejected; it did not run',
    stCancelled: 'Cancelled by you; no picture was kept',
    stQuarantined: 'Set aside after failing; it will not run again',
    stExpired: 'Expired; it did not run',
    edit: 'Edit and send again', regenerate: 'Answer again',
    editLabel: 'New words for this message', send: 'Send', askAgain: 'Answer again', cancel: 'Cancel', sending: 'Going back…',
    keeps: 'Nerva copies the conversation up to this message and goes on in the copy. This conversation stays saved as it is.',
    acted: 'This turn used tools. What they did stays done, and they may do it a second time. A request still waiting for your decision keeps waiting.',
    over: 'This message is {n} characters over the limit.', command: 'Type a command in the message box below.',
    busy: 'Another reply is being written. Wait for it to end, or stop it first.',
    elsewhere: 'This chat is open in another window. Do it there, or continue here first.',
    movedOn: 'You opened another conversation meanwhile. Nothing was sent.',
    failed: 'This could not be done. Nothing was sent, and the conversation is as it was.',
    wentBack: 'You went back to an earlier message. The first version is saved: type /open {id} to see it.',
  },
  ro: {
    live: 'Ce face acest răspuns, în ordine',
    done: 'Ce a făcut acest răspuns, în ordine',
    unanswered: 'Ce s-a făcut pentru acest mesaj, în ordine',
    thoughts: { one: '{n} gând', few: '{n} gânduri', other: '{n} de gânduri' },
    tools: { one: '{n} apel de instrument', few: '{n} apeluri de instrumente', other: '{n} de apeluri de instrumente' },
    approvals: { one: '{n} aprobare', few: '{n} aprobări', other: '{n} de aprobări' },
    leftOut: { one: '{n} pas ulterior nu apare aici.', few: '{n} pași ulteriori nu apar aici.', other: '{n} de pași ulteriori nu apar aici.' },
    thought: 'Gând', thoughtNote: 'Cuvintele modelului. Nu sunt verificate și nu fac parte din răspuns.',
    cut: 'Restul era prea lung ca să fie păstrat.',
    waiting: 'așteaptă decizia ta', bySubAgent: 'de un sub-agent',
    request: 'Cererea {id}', reversible: 'se poate anula', irreversible: 'nu se poate anula',
    checking: 'Se verifică…', again: 'Verifică din nou', checkFailed: 'Starea ei nu a putut fi citită.',
    unknown: 'Starea ei nu mai este cunoscută pe acest hub.',
    stProposed: 'Propusă; încă netrimisă spre decizie',
    stBlocked: 'Așteaptă decizia ta',
    stDeferred: 'Amânată; încă se poate decide',
    stApproved: 'Aprobată; încă nu a rulat',
    stRunning: 'Aprobată; rulează acum',
    stDone: 'Aprobată și făcută',
    stFailed: 'Aprobată, dar a eșuat',
    stRejected: 'Respinsă; nu a rulat',
    stCancelled: 'Anulată de tine; nu s-a păstrat nicio imagine',
    stQuarantined: 'Pusă deoparte după eșecuri; nu mai rulează',
    stExpired: 'Expirată; nu a rulat',
    edit: 'Editează și trimite din nou', regenerate: 'Răspunde din nou',
    editLabel: 'Textul nou pentru acest mesaj', send: 'Trimite', askAgain: 'Răspunde din nou', cancel: 'Renunță', sending: 'Se revine…',
    keeps: 'Nerva copiază conversația până la acest mesaj și continuă în copie. Conversația de față rămâne salvată așa cum este.',
    acted: 'Acest răspuns a folosit instrumente. Ce au făcut rămâne făcut și se poate face a doua oară. O cerere care așteaptă decizia ta așteaptă în continuare.',
    over: 'Mesajul depășește limita cu {n} caractere.', command: 'Scrie comanda în caseta de mesaj de mai jos.',
    busy: 'Se scrie alt răspuns. Așteaptă să se termine sau oprește-l întâi.',
    elsewhere: 'Conversația e deschisă în altă fereastră. Fă asta acolo sau continuă întâi aici.',
    movedOn: 'Ai deschis altă conversație între timp. Nu s-a trimis nimic.',
    failed: 'Nu s-a putut. Nu s-a trimis nimic, iar conversația este cum era.',
    wentBack: 'Ai revenit la un mesaj anterior. Prima versiune este salvată: scrie /open {id} ca să o vezi.',
  },
});
/** What became of a request, by the hub's own word for its state. */
export const STATUS_WORDS: Readonly<Record<string, keyof typeof TURN_EVENT_STRINGS.en>> = {
  proposed: 'stProposed', blocked: 'stBlocked', deferred: 'stDeferred', approved: 'stApproved', running: 'stRunning', done: 'stDone',
  failed: 'stFailed', rejected: 'stRejected', cancelled: 'stCancelled', quarantined: 'stQuarantined', expired: 'stExpired',
};
/** Nothing more happens to a request in one of these. */
export const SETTLED: ReadonlySet<string> = new Set(['done', 'failed', 'rejected', 'cancelled', 'quarantined', 'expired', 'unknown']);
export const turnEventWords = (lang: unknown) => pick(TURN_EVENT_STRINGS, lang);
