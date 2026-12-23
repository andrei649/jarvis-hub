/** Replies this page did not start: a turn still being written after a reload, or in the window
 *  the conversation was moved from. The hub lists only the turns of the caller's own credential. */
import { apiFetchOnce, getAdminToken } from './api/client';
import { isSavedQuestion } from './vision-turn';

export interface LiveReply {
  readonly turnId: string;
  readonly question: string;
  readonly agent: string;
  readonly instance: string;
  /** When the turn began, in epoch ms; null while it waits for an earlier one. */
  readonly beganAt: number | null;
  /** When the hub was asked, in epoch ms. */
  readonly askedAt: number;
  readonly done: boolean;
  /** Another page is reading it now. */
  readonly attached: boolean;
  /** Whether the question and its reply are saved in the conversation. */
  readonly saves: boolean;
  /** Seconds the hub keeps it with no page reading. */
  readonly kept: number;
  /** The credential it was sent with: only the same one can continue it. */
  readonly admin: boolean;
}

function liveReply(row: any, admin: boolean): LiveReply | null {
  if (!row || typeof row.turn_id !== 'string' || !/^[a-f0-9]{32}$/.test(row.turn_id) || typeof row.question !== 'string'
    || typeof row.session_instance !== 'string' || !row.session_instance) return null;
  return { turnId: row.turn_id, question: row.question, agent: typeof row.agent === 'string' && row.agent ? row.agent : 'jarvis',
    instance: row.session_instance, beganAt: typeof row.began_at === 'number' ? Math.floor(row.began_at * 1000) : null,
    askedAt: typeof row.asked_at === 'number' ? Math.floor(row.asked_at * 1000) : Infinity,
    saves: row.saves !== false, done: row.done === true, attached: row.attached === true,
    kept: typeof row.kept_seconds === 'number' ? row.kept_seconds : 0, admin };
}

/** Never throws: an older hub, a refusal or a lost connection simply lists nothing. */
export async function liveReplies(session: string): Promise<LiveReply[]> {
  const read = async (admin: boolean): Promise<LiveReply[]> => {
    try {
      const response = await apiFetchOnce(`/chat/stream/live?session_id=${encodeURIComponent(session)}`, { admin });
      if (!response.ok) return [];
      const data = await response.json();
      return (Array.isArray(data?.turns) ? data.turns : []).flatMap((row: any) => liveReply(row, admin) ?? []);
    } catch { return []; }
  };
  // An ordinary question carries the user credential, a reviewed source the owner's.
  const found = [...await read(false), ...(getAdminToken() ? await read(true) : [])];
  return found.filter((reply, index) => found.findIndex(other => other.turnId === reply.turnId) === index);
}

/** Splits the saved rows from the replies to continue, so neither is drawn twice. A finished
 *  reply that was saved needs no attaching; one that was not saved still does. */
export function withLiveReplies(turns: readonly any[], live: readonly LiveReply[]) {
  let rows = [...turns];
  const replies: Array<{ reply: LiveReply; row?: any }> = [];
  const at = (row: any) => Date.parse(row?.timestamp || '');
  for (const reply of live) {
    // A command keeps its own rows or none; only a question's rows are matched to its reply.
    if (!reply.saves || reply.question.trimStart().startsWith('/')) { replies.push({ reply }); continue; }
    // One listed as waiting can begin before the saved rows are read.
    const first = rows.findIndex(row => row?.role === 'user' && (reply.beganAt === null
      ? at(row) >= reply.askedAt && isSavedQuestion(row.content, reply.question) : at(row) >= reply.beganAt));
    if (first < 0) { replies.push({ reply }); continue; }
    const next = rows.findIndex((row, index) => index > first && row?.role === 'user');
    const end = next < 0 ? rows.length : next;
    if (reply.done && rows.slice(first + 1, end).some(row => row?.role === 'assistant')) continue;
    replies.push({ reply, row: rows[first] });
    rows = [...rows.slice(0, first), ...rows.slice(end)];
  }
  return { rows, replies };
}
