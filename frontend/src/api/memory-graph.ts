/* H206 / H445 — client for the memory graph explorer.

   Reads: GET /api/learning/graph (the whole map in one bounded payload: entities and
   relations, the facts it keeps, the skills, oldest first), GET /api/kg/facts/as-of (the
   scrubber), GET /api/kg/entities/{name} (the editor's current properties) and
   GET /api/dashboard/today/entries/{id} (a learned entry's whole text).
   Writes go ONLY through the existing mediated routes: POST /api/kg/entities,
   DELETE /api/kg/entities/{name} (user_guard + contract + kernel `kg.write`, the
   operator capability is minted server-side so no token is ever sent from here), the
   admin-guarded PATCH/DELETE /api/dashboard/today/entries/{id} (the same `kg.write`) and
   the admin-guarded POST /api/skills/switch. Refusals are never swallowed: the
   server's own words ride on `MemoryGraphError.detail`, and a 403 body tells a
   kernel/contract denial ('denied') from a credentials problem ('auth'). */
import { apiDelete, apiFetchOnce, apiPatch, apiPost } from './client';
import { SWITCH_PATH } from '../panels/skill-switches';

/* 'unknown' = the request may have been executed but its reply never arrived (or the server broke
   while handling it): the caller must reload instead of claiming nothing changed. */
/* 'unaddressable' = the dot segments '.' and '..': a URL cannot carry them as a path segment, so they can be neither read nor deleted by name.
   'held' = memory write approval is on: the change waits in Long-Term Memory, `detail` is its proposal id (H488).
   'padded' = a name with leading or trailing whitespace: the server stores the exact name it is sent, so an edit is refused rather than risk writing a different entity. */
export type MemoryGraphErrorCode = 'auth' | 'admin' | 'denied' | 'invalid' | 'notfound' | 'unavailable' | 'unknown' | 'unaddressable' | 'padded' | 'held';
export class MemoryGraphError extends Error {
  constructor(public code: MemoryGraphErrorCode = 'unavailable', public detail = '') { super(code); }
}
const fail = (code: MemoryGraphErrorCode = 'unavailable', detail = ''): never => { throw new MemoryGraphError(code, detail); };

/* `seq`: the node's place in the hub's order (oldest first), which breaks ties between nodes of one instant. */
export type MapEntity = { name: string; type: string; firstSeen: number | null; seq?: number };
export type MapRelation = { source: string; relation: string; target: string };
/* `skipped` counts entries the client would not draw (control characters, over-long names): one odd
   name must not take the whole map down, so it is left out and the panel says how many. */
/* One fact it keeps: `id` is exactly what the entry routes take; `cut`: `text` is its beginning only. */
export type MapNote = { id: string; store: 'memory' | 'user' | 'facts'; label: string; text: string; cut: boolean; ts: number | null; seq?: number };
/* An installed skill. One it learned also has the entry `id`, the time it was last active (`ts`) and learned or changed (`learnedTs`). */
export type MapSkill = SkillInfo & { learned?: boolean; id?: string; text?: string; ts?: number | null; learnedTs?: number | null; pinned?: boolean; pending?: boolean; seq?: number };
/* `missing` names the stores the hub could not read; their nodes are absent, which is not the same as empty. */
export type MissingStore = 'graph' | 'rings' | 'facts' | 'skills';
export type MemoryMapData = { entities: MapEntity[]; relations: MapRelation[]; notes: MapNote[]; skills: MapSkill[]; missing: MissingStore[]; drift: string;
  clipped: boolean; relationsClipped: boolean; notesClipped: boolean; skillsClipped: boolean; skipped: number };
export type Fact = { id: number; subject: string; predicate: string; object: string; validFrom: number; validTo: number | null; ingestedAt: number };
export type TimelineBounds = { count: number; firstIngested: number | null; lastIngested: number | null; firstValid: number | null; lastChange: number | null };
export type FactsPage = { axis: TimelineAxis; facts: Fact[]; bounds: TimelineBounds; clipped: boolean; skipped: number };
export type TimelineAxis = 'known' | 'valid';
export type SkillInfo = { name: string; category: string; essential: boolean; disabled: boolean };
export type EntityDetail = { name: string; type: string; properties: Record<string, unknown> };
export type SkillSwitchResult = { changed: string[]; essential: string[]; pending: boolean; taskId: string };

export const MAP_LIMIT = 500;
export const FACT_LIMIT = 500;
/* Mirrors the server's AUD-12 label gate (validation.is_safe_kg_label) and property key gate. */
export const SAFE_TYPE = /^[A-Za-z][A-Za-z0-9_]{0,63}$/;
export const SAFE_PROPERTY_KEY = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

const CONTROL = /[\u0000-\u001f\u007f]/;
/* Something the map code would keep: a name made only of C1, line-separator or bidi control characters is cleaned to nothing by the encoder and then refused by the decoder. */
const VISIBLE = /[^\u0000-\u0020\u007f-\u009f\u2028\u2029\u202a-\u202e\u2066-\u2069]/;
const text = (value: unknown, max = 256): value is string =>
  typeof value === 'string' && value.trim().length > 0 && value.length <= max && !CONTROL.test(value) && VISIBLE.test(value);
const num = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
/* The largest |epoch seconds| a JavaScript Date can show. A stored time beyond it would throw in the panel's formatter. */
export const MAX_TIME = 8.64e12;
const sane = (value: unknown): value is number => num(value) && Math.abs(value) <= MAX_TIME;
/* A bound that is a number but out of range is dropped (null), anything else that is not a number fails the read. */
const numOrNull = (value: unknown): number | null => (value === null || value === undefined ? null : num(value) ? (sane(value) ? value : null) : fail());
/* The routes /api/kg/entities/{name:path} carry any name, '/' and '\\' included (the client sends it percent-encoded);
   only the dot segments cannot travel in a URL path (MEM-098). */
export const isAddressable = (name: string): boolean => name !== '.' && name !== '..';
/* Edit writes by the exact name: one with surrounding whitespace is refused (the server would otherwise store a different, trimmed entity). Delete and read are by path and unaffected. */
export const isEditable = (name: string): boolean => isAddressable(name) && name === name.trim();

/* ── errors ─────────────────────────────────────────────────────────────── */
const bodyError = (body: any): string => (body && typeof body === 'object' && typeof body.error === 'string' ? body.error.slice(0, 300) : '');
function fromHttp(status: number, body: unknown, admin = false): MemoryGraphError {
  const message = bodyError(body);
  if (status === 401) return new MemoryGraphError(admin ? 'admin' : 'auth');
  if (status === 403) {
    if (/^((kernel|contract) denied|Only the owner )/i.test(message)) return new MemoryGraphError('denied', message);
    return new MemoryGraphError(admin ? 'admin' : 'auth', message);
  }
  if (status === 404) return new MemoryGraphError('notfound', message);
  if (status === 400 || status === 409 || status === 422) {
    const reason = message || (body && typeof (body as any).reason === 'string' ? (body as any).reason : '');
    return new MemoryGraphError('invalid', reason);
  }
  return new MemoryGraphError('unavailable', message);
}

/* ── bounded GET ────────────────────────────────────────────────────────── */
async function readBody(response: Response, controller: AbortController, limit: number): Promise<unknown> {
  if (!response.body) return undefined;
  const length = response.headers.get('content-length');
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > limit)) fail();
  const reader = response.body.getReader();
  const stop = () => { void reader.cancel().catch(() => {}); };
  controller.signal.addEventListener('abort', stop, { once: true });
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    for (;;) {
      controller.signal.throwIfAborted();
      const { value, done } = await reader.read();
      controller.signal.throwIfAborted();
      if (done) break;
      if (value.byteLength > limit - size) fail();
      chunks.push(value); size += value.byteLength;
    }
  } catch (error) { await reader.cancel().catch(() => {}); throw error; }
  finally { controller.signal.removeEventListener('abort', stop); reader.releaseLock(); }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
}

async function read(path: string, signal?: AbortSignal, limit = 2 * 1024 * 1024): Promise<any> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  if (signal?.aborted) controller.abort();
  const timer = setTimeout(abort, 10_000);
  try {
    controller.signal.throwIfAborted();
    const response = await apiFetchOnce(path, { signal: controller.signal });
    const json = response.headers.get('content-type')?.split(';')[0].trim() === 'application/json';
    if (!response.ok) {
      let body: unknown;
      if (json) { try { body = await readBody(response, controller, 64 * 1024); } catch { body = undefined; } }
      throw fromHttp(response.status, body);
    }
    if (!json || !response.body) fail();
    return await readBody(response, controller, limit);
  } catch (error) {
    if (signal?.aborted) signal.throwIfAborted();
    if (error instanceof MemoryGraphError) throw error;
    return fail();
  } finally { controller.abort(); clearTimeout(timer); signal?.removeEventListener('abort', abort); }
}

const NOTE_STORES = ['memory', 'user', 'facts'];
const STORES: MissingStore[] = ['graph', 'rings', 'facts', 'skills'];
/* What it learned is text from anywhere: one line, without control or bidi characters. */
const printable = (value: unknown): string => (typeof value === 'string' ? value.replace(/[\s\u0000-\u001f\u007f-\u009f\u2028\u2029\u202a-\u202e\u2066-\u2069]+/g, ' ').trim() : '');

/* ── reads ──────────────────────────────────────────────────────────────── */
export async function loadMemoryMap(signal?: AbortSignal): Promise<MemoryMapData> {
  const value = await read('/api/learning/graph?limit=' + MAP_LIMIT, signal, 4 * 1024 * 1024);
  if (value?.error || !Array.isArray(value?.nodes) || !Array.isArray(value?.edges)
    || value.nodes.length > 3000 || value.edges.length > 4000) fail();
  let skipped = 0;
  const kept = new Map<string, MapEntity>();
  const notes = new Map<string, MapNote>();
  const skills = new Map<string, MapSkill>();
  value.nodes.forEach((item: any, seq: number) => {
    if (!item || typeof item.id !== 'string' || !(item.epoch === null || item.epoch === undefined || sane(item.epoch))) { skipped++; return; }
    const ts: number | null = item.epoch ?? null;
    if (item.kind === 'entity') {
      if (!text(item.label) || item.id !== 'entity:' + item.label) { skipped++; return; }
      kept.set(item.label, { name: item.label, type: text(item.type, 80) ? item.type : 'unknown', firstSeen: ts, seq });
    } else if (item.kind === 'memory') {
      if (!NOTE_STORES.includes(item.type) || !text(item.id) || typeof item.text !== 'string') { skipped++; return; }
      notes.set(item.id, { id: item.id, store: item.type, label: printable(item.label).slice(0, 120), text: printable(item.text), cut: item.text_cut === true, ts, seq });
    } else if (item.kind === 'skill') {
      if (!text(item.label, 128)) { skipped++; return; }
      const skill: MapSkill = { name: item.label, category: item.type !== 'skill' && text(item.type, 64) ? item.type : '', essential: item.essential === true, disabled: item.disabled === true, seq };
      if (item.learned === true) {
        Object.assign(skill, { learned: true, id: item.id, text: typeof item.text === 'string' ? printable(item.text) : '', ts,
          learnedTs: sane(item.learned_epoch) ? item.learned_epoch : ts, pinned: item.pinned === true, pending: item.pending_review === true });
      }
      skills.set(item.label, skill);
    } else skipped++;
  });
  const entities = [...kept.values()];
  const relations: MapRelation[] = [];
  const named = (end: unknown) => (typeof end === 'string' && end.startsWith('entity:') ? end.slice(7) : null);
  for (const item of value.edges) {
    const source = named(item?.source), target = named(item?.target);
    if (source === null || target === null) { skipped++; continue; }
    if (!kept.has(source) || !kept.has(target)) continue;      // an endpoint left out above (already counted)
    if (!text(item.relation, 128)) { skipped++; continue; }
    relations.push({ source, relation: item.relation, target });
  }
  const cut = value.clipped || {};
  return { entities, relations, notes: [...notes.values()], skills: [...skills.values()],
    missing: STORES.filter(name => Array.isArray(value.missing) && value.missing.includes(name)), drift: typeof value.drift === 'string' ? printable(value.drift).slice(0, 300) : '',
    clipped: cut.entity === true, relationsClipped: cut.relation === true, notesClipped: cut.memory === true, skillsClipped: cut.skill === true, skipped };
}

export async function loadFacts(axis: TimelineAxis, at: number | null, signal?: AbortSignal): Promise<FactsPage> {
  if (axis !== 'known' && axis !== 'valid') return fail();
  if (at !== null && !num(at)) return fail();
  const value = await read(`/api/kg/facts/as-of?axis=${axis}${at === null ? '' : '&at=' + at}&limit=${FACT_LIMIT}`, signal);
  if (value?.error || value?.axis !== axis || !Array.isArray(value?.facts) || value.facts.length > 1000
    || !value.bounds || typeof value.bounds !== 'object') fail();
  const facts: Fact[] = [];
  let skipped = 0;
  for (const f of value.facts) {
    if (!f || !num(f.id) || !text(f.subject, 512) || !text(f.predicate, 256) || !text(f.object, 512)
      || !sane(f.valid_from) || !sane(f.ingested_at) || !(f.valid_to === null || f.valid_to === undefined || sane(f.valid_to))) { skipped++; continue; }
    facts.push({ id: f.id, subject: f.subject, predicate: f.predicate, object: f.object,
      validFrom: f.valid_from, validTo: f.valid_to ?? null, ingestedAt: f.ingested_at });
  }
  const b = value.bounds;
  return {
    axis, facts, clipped: value.clipped === true, skipped,
    bounds: { count: num(b.count) ? b.count : 0, firstIngested: numOrNull(b.first_ingested), lastIngested: numOrNull(b.last_ingested),
      firstValid: numOrNull(b.first_valid), lastChange: numOrNull(b.last_change) },
  };
}

/* One learned entry, whole: a fact, or a learned skill's SKILL.md. `text` null: the hub would not serve it, `withheld` says why. */
export async function loadEntry(id: string, signal?: AbortSignal): Promise<{ text: string | null; withheld: string }> {
  if (!text(id)) return fail();
  const value = await read('/api/dashboard/today/entries/' + encodeURIComponent(id), signal);
  const entry = value?.entry;
  if (value?.error || !entry || entry.entry_id !== id) return fail();
  const whole = entry.store === 'skill' ? entry.content : entry.value;
  return { text: typeof whole === 'string' ? whole : null, withheld: typeof entry.content_withheld === 'string' ? entry.content_withheld.slice(0, 400) : '' };
}

export async function loadEntity(name: string, signal?: AbortSignal): Promise<EntityDetail> {
  if (!text(name)) return fail();
  if (!isAddressable(name)) return fail('unaddressable');
  const value = await read('/api/kg/entities/' + encodeURIComponent(name), signal);
  const e = value?.entity;
  if (value?.error || !e || e.name !== name || !text(e.type, 80)) fail();
  const props = e.properties && typeof e.properties === 'object' && !Array.isArray(e.properties) ? e.properties : {};
  return { name, type: e.type, properties: { ...props } };
}

/* ── writes (mediated routes only) ─────────────────────────────────────── */
async function mutate<T>(run: () => Promise<T>, admin = false): Promise<T> {
  try { return await run(); } catch (error: any) {
    if (error instanceof MemoryGraphError) throw error;
    if (typeof error?.status === 'number') {
      const known = fromHttp(error.status, error.body, admin);
      /* A 5xx other than "graph not available" means the server broke while handling the write. */
      if (known.code === 'unavailable' && error.status !== 503) throw new MemoryGraphError('unknown', known.detail);
      throw known;
    }
    /* No HTTP status: the request left, the reply did not (or was unreadable) — it may have been applied. */
    throw new MemoryGraphError('unknown');
  }
}

/* A 202 means nothing changed yet: the owner decides first. It must never read as saved or deleted. */
const notHeld = (body: any): any => (body?.pending === true
  ? fail('held', typeof body.proposal_id === 'string' ? body.proposal_id.slice(0, 80) : '') : body);

/* `durable` false: the change is on the map now, but it could not be written down and the next restart undoes it. */
export async function saveEntity(name: string, type: string, properties: Record<string, unknown>): Promise<EntityDetail & { durable?: boolean }> {
  if (!text(name)) return fail('invalid', 'name required');
  if (!isAddressable(name)) return fail('unaddressable');
  if (name !== name.trim()) return fail('padded');
  if (!SAFE_TYPE.test(type.trim())) return fail('invalid', 'invalid entity type');
  const body = notHeld(await mutate(() => apiPost<any>('/api/kg/entities', { name, type: type.trim(), properties })));
  /* A 200 with ok:false means the graph could not store the write (e.g. a Neo4j node-shape
     lookup failed): the owner's edit was NOT kept, so it is never reported as saved. */
  if (body?.ok !== true) return fail('unavailable', 'the graph did not store the change');
  const e = body?.entity;
  return { name, type: text(e?.type, 80) ? e.type : type.trim(), properties: e?.properties && typeof e.properties === 'object' ? e.properties : properties,
    ...(body?.durable === false ? { durable: false } : {}) };
}

/* `graphDeleted` false: the live graph never held it (the default graph forgets at restart) and only timeline facts were closed.
   `factsKept`: what the owner said or confirmed about it, which stays because somebody else asked (H447). */
export async function removeEntity(name: string): Promise<{ factsRetracted: number; graphDeleted: boolean; factsKept?: number; durable?: boolean }> {
  if (!text(name)) return fail('invalid', 'name required');
  if (!isAddressable(name)) return fail('unaddressable');
  /* H447: only the owner ends what the owner said, so their token goes along when one is stored. */
  const body = notHeld(await mutate(() => apiDelete<any>('/api/kg/entities/' + encodeURIComponent(name), { admin: true })));
  return { factsRetracted: num(body?.facts_retracted) ? body.facts_retracted : 0, graphDeleted: body?.graph_deleted !== false,
    ...(num(body?.facts_kept) && body.facts_kept > 0 ? { factsKept: body.facts_kept } : {}),
    ...(body?.durable === false ? { durable: false } : {}) };
}

/* Writes the new text of one learned entry. False: the hub already held exactly that. */
export async function updateEntry(id: string, value: string): Promise<boolean> {
  if (!text(id)) return fail('invalid', 'entry id required');
  const body = await mutate(() => apiPatch<any>('/api/dashboard/today/entries/' + encodeURIComponent(id), { value }, { admin: true }), true);
  if (body?.ok !== true) return fail('unknown');
  return body.changed !== false;
}

/* Forgets one learned entry, or archives (discards, when it awaits review) a learned skill. `references`: what still names that skill. */
export async function removeEntry(id: string): Promise<{ archivedTo: string; references: unknown[] }> {
  if (!text(id)) return fail('invalid', 'entry id required');
  const body = await mutate(() => apiDelete<any>('/api/dashboard/today/entries/' + encodeURIComponent(id), { admin: true }), true);
  if (body?.ok !== true) return fail('unknown');
  return { archivedTo: typeof body.archived_to === 'string' ? body.archived_to : '',
    references: Array.isArray(body.references) ? body.references.filter((r: any) => Array.isArray(r?.left) && r.left.length > 0) : [] };
}

const names = (value: unknown): string[] => (Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string').slice(0, 50) : []);
export async function switchSkill(skill: string, enabled: boolean): Promise<SkillSwitchResult> {
  if (!text(skill, 128)) return fail('invalid', 'skill required');
  const body = await mutate(() => apiPost<any>(SWITCH_PATH, { skill, enabled }, { admin: true }), true);
  return { changed: names(body?.changed), essential: names(body?.essential), pending: body?.status === 'pending',
    taskId: typeof body?.task_id === 'string' ? body.task_id : '' };
}
