/* H447 — the facts Nerva holds true now, and the owner's verdicts on them.
   Reads use the current user's credentials; the held changes and every write are the
   owner's (admin). A row whose shape is not understood is left out and counted. */
import { apiGet, apiPost } from './client';

export type KnownFact = {
  id: number; subject: string; predicate: string; object: string;
  trust: number | null; source: string; confirmed: boolean; seen: number;
};
export type HeldFact = KnownFact & { reason: string; contradicts: KnownFact[]; several: boolean; declined: boolean;
  /** When it would begin, in epoch seconds, if that is well before it was said. */ since: number | null };
/** `full`: the kinds of source whose new changes the hub drops until the owner answers some. */
export type HeldList = { items: HeldFact[]; full: string[] };
export type MergeReview = {
  into: string; moved: number; closed: KnownFact[]; held: HeldFact[]; restored: KnownFact[]; review: string;
};
export type FactList = { facts: KnownFact[]; clipped: boolean; skipped: number };
export type FactReview = {
  fact: KnownFact; restores: KnownFact | null; also: number; review: string; onMap: boolean | null; stays: string;
};

const LIMIT = 500;
const DAY = 86400;
/** Below this trust a fact is kept but not recalled (agents/core/memory/fact_rules.py RECALL_FLOOR). */
export const RECALL_FLOOR = 0.3;
const REVIEW = /^[0-9a-f]{64}$/;
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0 && value.length <= 512;

function fact(raw: any): KnownFact | null {
  if (!raw || !Number.isSafeInteger(raw.id) || !text(raw.subject) || !text(raw.predicate) || !text(raw.object)) return null;
  return {
    id: raw.id, subject: raw.subject, predicate: raw.predicate, object: raw.object,
    trust: typeof raw.trust === 'number' && raw.trust >= 0 && raw.trust <= 1 ? raw.trust : null,
    source: typeof raw.source === 'string' ? raw.source : '',
    confirmed: typeof raw.confirmed_at === 'number',
    seen: Number.isSafeInteger(raw.seen) && raw.seen > 0 ? raw.seen : 1,
  };
}
const facts = (rows: unknown[]): KnownFact[] => rows.map(fact).filter((row): row is KnownFact => row !== null);

export async function loadKnownFacts(): Promise<FactList> {
  const value: any = await apiGet(`/api/kg/facts/as-of?axis=valid&limit=${LIMIT}`);
  if (!Array.isArray(value?.facts)) throw new Error('malformed');
  const rows = facts(value.facts);
  return { facts: rows, clipped: value.clipped === true, skipped: value.facts.length - rows.length };
}

const held = (rows: unknown): HeldFact[] => (Array.isArray(rows) ? rows : []).flatMap((raw: any) => {
  const row = fact(raw);
  return row ? [{ ...row, reason: typeof raw.reason === 'string' ? raw.reason : '',
    contradicts: Array.isArray(raw.contradicts) ? facts(raw.contradicts) : [],
    several: raw.multi === true, declined: raw.status === 'declined',
    since: typeof raw.starts === 'number' && typeof raw.proposed_at === 'number' && raw.proposed_at - raw.starts > DAY ? raw.starts : null }] : [];
});

export async function loadHeldFacts(): Promise<HeldList> {
  const value: any = await apiGet('/api/kg/facts/proposals', { admin: true });
  if (!Array.isArray(value?.proposals)) throw new Error('malformed');
  return { items: held(value.proposals),
    full: Array.isArray(value.full) ? value.full.filter((kind: unknown): kind is string => typeof kind === 'string') : [] };
}

export async function reviewFact(id: number): Promise<FactReview> {
  const value: any = await apiGet(`/api/kg/facts/${id}/affected`, { admin: true });
  const row = fact(value?.fact);
  if (value?.ok !== true || !row || row.id !== id || !REVIEW.test(value.review)) throw new Error('malformed');
  return { fact: row, restores: fact(value.restores),
    also: Array.isArray(value.also) ? value.also.length : 0, review: value.review,
    onMap: typeof value.relation_on_map === 'boolean' ? value.relation_on_map : null,
    stays: typeof value.stays === 'string' ? value.stays : '' };
}

/** A fact in the owner's words. A relation of several words is kept with underscores, as those
    read in chats are, so that "lives in" replaces what "lives_in" said before. */
export const addFact = (subject: string, relation: string, object: string) =>
  apiPost<{ fact?: unknown; closed?: unknown[]; pending?: boolean }>('/api/kg/facts',
    { subject, predicate: relation.toLowerCase().replace(/\s+/g, '_'), object }, { admin: true });
export const rateFact = (id: number, helpful: boolean) =>
  apiPost<{ fact: unknown; recalled: boolean }>(`/api/kg/facts/${id}/feedback`, { helpful }, { admin: true });
export const retractFact = (id: number, review: string, replacement?: string) =>
  apiPost<{ map_updated: boolean }>(`/api/kg/facts/${id}/retract`,
    replacement ? { review, replacement } : { review }, { admin: true });
export const decideHeldFact = (id: number, approve: boolean) =>
  apiPost<{ map_updated: boolean }>(`/api/kg/facts/proposals/${id}/decide`, { approve }, { admin: true });
/** What a merge would do. Nothing changes; `review` binds the merge to this answer. */
export async function reviewMerge(name: string, into: string): Promise<MergeReview> {
  const value: any = await apiPost('/api/kg/entities/merge', { name, into, preview: true }, { admin: true });
  if (value?.preview !== true || !text(value.into) || !Number.isSafeInteger(value.facts_moved) || !REVIEW.test(value.review)
    || ![value.closed, value.held, value.restored].every(Array.isArray)) throw new Error('malformed');
  return { into: value.into, moved: value.facts_moved, closed: facts(value.closed), held: held(value.held),
    restored: facts(value.restored), review: value.review };
}
export const mergeNames = (name: string, into: string, review: string) =>
  apiPost<{ into: string; facts_moved: number; map_updated: boolean }>('/api/kg/entities/merge', { name, into, review }, { admin: true });
