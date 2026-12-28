/* What the hub's own browser showed after its last approved steps (GET /api/browser/preview), and asking for more.
   Looking reaches no browser. Every change is a card of the browser_run tool, decided where all cards are. */
import { apiPost } from '../api/client';
import { refreshDecisions } from '../api/decisions';
import { pageDialog, type PageDialog } from '../browser-page-questions';

export const PREVIEW_PATH = '/api/browser/preview';

export interface PageElement { ref: string; role: string; name: string }
/** A page whose browser is open. Without it only the last picture is left. */
export interface OpenPage {
  generation: number; refs: PageElement[]; active: boolean; paused: boolean; dialog: PageDialog | null;
  expiresIn: number; hosts: string[];
}
export interface PageView {
  id: string; kind: 'session' | 'run'; agent: string; title: string; address: string; addressCut: boolean;
  picture: boolean; number: number; takenAt: number; seenGeneration: number; textChars: number; ended: string;
  open: OpenPage | null;
}
export interface PreviewAnswer { available: boolean; reason: string; sites: string[]; hubRun: string; pages: PageView[] }

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const words = (v: unknown, limit: number) => (typeof v === 'string' ? v.slice(0, limit) : '');
const count = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : 0);
const strings = (v: unknown, limit: number) => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string').slice(0, limit) : []);
export const PAGE_ID = /^(?:[0-9a-f]{32}|run-[0-9]{1,18})$/;

/** Only http(s), and never drawn as a link: the pane shows an address, it does not follow it. */
function webAddress(v: unknown): string {
  const text = words(v, 2_000);
  try { return /^https?:$/.test(new URL(text).protocol) ? text : ''; } catch { return ''; }
}

function openPage(raw: Record<string, unknown>): OpenPage | null {
  if (!Number.isSafeInteger(raw.generation) || !Array.isArray(raw.refs)) return null;
  return {
    generation: Number(raw.generation), active: raw.active === true, paused: raw.paused === true,
    dialog: pageDialog(raw.dialog), expiresIn: count(raw.expires_in), hosts: strings(raw.hosts, 20),
    refs: raw.refs.filter((row): row is Record<string, unknown> => isRecord(row) && typeof row.ref === 'string'
      && /^@e[1-9][0-9]{0,5}$/.test(row.ref)).slice(0, 100)
      .map((row) => ({ ref: String(row.ref), role: words(row.role, 64), name: words(row.name, 128) })),
  };
}

export function parsePreview(raw: unknown): PreviewAnswer {
  if (!isRecord(raw) || !Array.isArray(raw.pages)) throw new Error('malformed');
  return {
    available: raw.available === true, reason: words(raw.reason, 64), sites: strings(raw.sites, 64), hubRun: words(raw.hub_run, 64),
    pages: raw.pages.filter((row): row is Record<string, unknown> => isRecord(row) && typeof row.id === 'string' && PAGE_ID.test(row.id))
      .map((row) => ({
        id: String(row.id), kind: row.kind === 'run' ? 'run' : 'session', agent: words(row.agent, 64), title: words(row.title, 200),
        address: webAddress(row.address), addressCut: row.address_cut === true, picture: row.picture === true,
        number: count(row.number), takenAt: count(row.taken_at) * 1000, seenGeneration: count(row.seen_generation),
        textChars: count(row.text_chars), ended: words(row.ended, 64), open: row.ended ? null : openPage(row),
      })),
  };
}

/** ToolRPC answers a queued browser approval with 422 approval_required and the task id:
    the task was created, so it is the expected answer, not a failed action (#1321 review). */
export const approvalQueued = (status: number, body: unknown): boolean =>
  status === 422 && isRecord(body) && body.reason === 'approval_required'
  && Number.isSafeInteger(body.task_id) && Number(body.task_id) > 0;

/** A card that was raised, or why there is none. */
export type Asked = { task: number } | { reason: string; detail: string };

/** The hub's refusal as an answer: the pane says it in its own words, not in the list of failed actions. */
const told = (_status: number, body: unknown) => isRecord(body) && typeof body.reason === 'string';

function asked(raw: unknown): Asked {
  const task = isRecord(raw) ? Number(raw.task_id) : NaN;
  if (Number.isSafeInteger(task) && task > 0) {
    void refreshDecisions();            // the docket shows the card now, not at its next poll
    return { task };
  }
  return { reason: (isRecord(raw) && words(raw.reason, 240)) || 'request_failed', detail: isRecord(raw) ? words(raw.detail, 600) : '' };
}

const unanswered = (error: unknown): Asked => ({
  reason: error instanceof Error && error.message ? error.message.slice(0, 240) : 'request_failed', detail: '' });

/** After each asked step the page is read again, so that the next one can name what is on it then. */
const READ_AGAIN = { action: 'snapshot' };

export const askToOpen = (url: string): Promise<Asked> =>
  apiPost('/api/toolrpc/call', { tool: 'browser_run', args: { mode: 'start', steps: [{ action: 'navigate', url }, READ_AGAIN] } },
    { admin: true, accept: told }).then(asked, unanswered);

export const askOnPage = (page: PageView, steps: Record<string, unknown>[]): Promise<Asked> =>
  apiPost(`/api/browser/sessions/${page.id}/steps`,
    { steps: [...steps, ...(steps[steps.length - 1]?.action === 'snapshot' ? [] : [READ_AGAIN])],
      expected_generation: page.open?.generation ?? 0 }, { admin: true, accept: told }).then(asked, unanswered);

/** The address as the hub takes it, or why this hub would refuse it. */
export function addressToOpen(typed: string, sites: readonly string[]): { url: string; host: string } | 'unreadable' | 'not-listed' {
  const text = typed.trim();
  let url: URL;
  try { url = new URL(/^[a-z][a-z0-9+.-]*:/i.test(text) && !/^[^/:]+:\d+(?:\/|$)/.test(text) ? text : `https://${text}`); } catch { return 'unreadable'; }
  if (!/^https?:$/.test(url.protocol) || !url.hostname || url.username || url.password) return 'unreadable';
  url.hash = '';
  const host = url.hostname.toLowerCase().replace(/\.$/, '');
  return sites.some((site) => host === site || host.endsWith(`.${site}`)) ? { url: url.href, host } : 'not-listed';
}
