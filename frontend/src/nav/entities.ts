/* H189: what the Ctrl K sheet finds besides pages: the owner's saved sessions, their projects
   (the Workshop boards a chat can belong to) and the installed skills.

   They become Commands, so one ranking (search.ts) orders them together with the pages. A row only
   opens its thing: a chat at its own address (H129), a board in Workshop, a skill on the Skills page.
   Titles are the owner's words. They are kept in memory while the sheet is open and never stored; a
   recent is an id.

   When the sheet opens it reads the 100 newest sessions, the boards and the skills. What is typed is
   also asked of the hub (POST /sessions/resolve with `suggest`), which looks through every saved
   session, archived ones too, and knows a pasted session id. Every read is one attempt that neither
   prompts nor signs in: the sheet says which of the three it could not search. */
import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { apiFetchOnce } from '../api/client';
import { isNetworkedOrigin, loadOwnerSession, onOwnerSession, ownerSession } from '../api/owner-session';
import { historyOwnerKey } from '../chat-history-search';
import { showStamp } from '../clock';
import { defineStrings, fmt, pick, type Lang } from '../frame/strings';
import type { Command } from './commands';
import { matchScore } from './search';

export const ENTITY_STRINGS = defineStrings({
  en: {
    sessions: 'sessions', projects: 'projects', skills: 'skills', and: ' and ',
    untitled: 'Untitled session', archived: 'Archived', workshop: 'Workshop', off: 'Switched off',
    looking: 'Still looking in your {what}.',
    signin: 'Not searched: {what}. Sign in as the owner to search them.',
    failed: 'Not searched: {what}. The hub did not answer.',
    latest: 'Only your 20 newest sessions are searched. Sign in as the owner to search all of them.',
    older: 'Only your 100 newest sessions are searched. The hub did not answer for the rest.',
    more: 'More sessions match than are listed. Add a word to narrow the search.',
    demo: 'The demo sample is on: your sessions, projects and skills are not searched.',
  },
  ro: {
    sessions: 'sesiuni', projects: 'proiecte', skills: 'abilități', and: ' și ',
    untitled: 'Sesiune fără titlu', archived: 'Arhivată', workshop: 'Atelier', off: 'Oprită',
    looking: 'Încă se caută în: {what}.',
    signin: 'Necăutate: {what}. Autentifică-te ca proprietar ca să cauți în ele.',
    failed: 'Necăutate: {what}. Hub-ul nu a răspuns.',
    latest: 'Se caută doar în cele mai noi 20 de sesiuni. Autentifică-te ca proprietar ca să cauți în toate.',
    older: 'Se caută doar în cele mai noi 100 de sesiuni. Hub-ul nu a răspuns pentru restul.',
    more: 'Se potrivesc mai multe sesiuni decât apar aici. Adaugă un cuvânt ca să restrângi căutarea.',
    demo: 'Exemplul demo este activ: nu se caută în sesiunile, proiectele și abilitățile tale.',
  },
});

/** What a row opens. */
export type EntityTarget =
  | { readonly kind: 'session'; readonly id: string; readonly instance: string | null }
  | { readonly kind: 'project'; readonly id: string }
  | { readonly kind: 'skill'; readonly name: string };

export interface EntityContext {
  open: (target: EntityTarget) => void;
  /** The demo sample is on: nothing of the owner's is read. */
  demo: boolean;
}

export const isEntity = (c: Command): boolean => c.kind === 'session' || c.kind === 'project' || c.kind === 'skill' || c.kind === 'model';

export type Source = 'sessions' | 'projects' | 'skills';
const SOURCES: readonly Source[] = ['sessions', 'projects', 'skills'];
/** `latest`: this sign-in may read the short list of newest sessions, not the whole history. */
type State = 'loading' | 'ready' | 'latest' | 'signin' | 'failed';

interface SessionRow { id: string; instance: string | null; title: string; names: string[]; archived: boolean; at: string; project: string }
interface ProjectRow { id: string; title: string; goal: string }
interface SkillRow { name: string; description: string; category: string; off: boolean; commands: string[] }
interface Asked { text: string; state: 'ready' | 'signin' | 'failed'; rows: SessionRow[]; total: number }

const ID = /^[A-Za-z0-9_-]{1,128}$/;
const ASK_AFTER_MS = 200;
const ASK_MAX = 128;   // agents/core/session_selectors.py suggest()
const READ_LIMIT_MS = 20_000;

const text = (v: unknown, max = 200): string => (typeof v === 'string' ? v.replace(/\s+/g, ' ').trim().slice(0, max) : '');
const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const list = (v: unknown): Record<string, unknown>[] | null => (Array.isArray(v) ? v.filter(record) : null);

/** Bad rows are left out; an answer of another shape is no answer (null). */
function sessionRows(body: unknown): SessionRow[] | null {
  const rows = list(record(body) ? body.sessions : null);
  return rows && rows.flatMap((r) => {
    const id = r.session_id ?? r.id, instance = r.session_instance ?? r.instance_id;
    if (typeof id !== 'string' || !ID.test(id)) return [];
    return [{
      id, instance: typeof instance === 'string' && instance ? instance : null, title: text(r.title),
      names: Array.isArray(r.names) ? r.names.map((n) => text(n)).filter(Boolean) : [],
      archived: r.archived === true || typeof r.archived_at === 'string',
      at: text(r.last_activity ?? r.ended_at ?? r.started_at), project: typeof r.project_id === 'string' ? r.project_id : '',
    }];
  });
}
function projectRows(body: unknown): ProjectRow[] | null {
  const rows = list(record(body) ? body.boards : null);
  return rows && rows.flatMap((r) => (typeof r.id === 'string' && r.id && text(r.title)
    ? [{ id: r.id, title: text(r.title), goal: text(r.goal, 160) }] : []));
}
function skillRows(body: unknown): SkillRow[] | null {
  if (!record(body) || !record(body.skills)) return null;
  return Object.entries(body.skills).flatMap(([name, s]) => (name && record(s) ? [{
    name, description: text(s.description, 160), category: text(s.category, 60), off: s.disabled === true,
    commands: Array.isArray(s.commands) ? s.commands.map((c) => text(record(c) ? c.command ?? c.name : c, 60)).filter(Boolean) : [],
  }] : []));
}

class Refused extends Error { constructor(readonly status: number) { super(`refused ${status}`); } }

export async function read<T>(path: string, parse: (body: unknown) => T | null, signal: AbortSignal,
  more: { admin?: boolean; body?: unknown } = {}): Promise<T> {
  if (more.body !== undefined && isNetworkedOrigin() && !ownerSession()) await loadOwnerSession();   // a POST needs its CSRF token
  const res = await apiFetchOnce(path, { signal: AbortSignal.any([signal, AbortSignal.timeout(READ_LIMIT_MS)]), admin: more.admin, ...(more.body !== undefined && { method: 'POST' as const, body: more.body }) });
  if (!res.ok) throw new Refused(res.status);
  const rows = parse(await res.json());
  if (rows === null) throw new Refused(0);
  return rows;
}
export const refusal = (e: unknown): 'signin' | 'failed' => (e instanceof Refused && (e.status === 401 || e.status === 403) ? 'signin' : 'failed');

function sessionCommand(row: SessionRow, projects: ReadonlyMap<string, string>, open: EntityContext['open']): Command {
  const hint = (lang: Lang) => {
    const s = pick(ENTITY_STRINGS, lang);
    return [row.archived ? s.archived : '', projects.get(row.project) ?? '', row.at && showStamp(row.at, lang), row.title ? '' : row.id].filter(Boolean).join(' · ');
  };
  return {
    id: `session:${row.id}`, kind: 'session', group: 'sessions',
    label: { en: row.title || pick(ENTITY_STRINGS, 'en').untitled, ro: row.title || pick(ENTITY_STRINGS, 'ro').untitled },
    aliases: row.names, ids: [row.id], hint: { en: hint('en'), ro: hint('ro') }, searchHint: projects.get(row.project) ?? '',
    run: () => open({ kind: 'session', id: row.id, instance: row.instance }),
  };
}
function projectCommand(row: ProjectRow, open: EntityContext['open']): Command {
  const hint = (lang: Lang) => [pick(ENTITY_STRINGS, lang).workshop, row.goal].filter(Boolean).join(' · ');
  return {
    id: `project:${row.id}`, kind: 'project', group: 'projects', label: { en: row.title, ro: row.title },
    aliases: [], ids: [row.id], hint: { en: hint('en'), ro: hint('ro') }, searchHint: row.goal, run: () => open({ kind: 'project', id: row.id }),
  };
}
function skillCommand(row: SkillRow, open: EntityContext['open']): Command {
  const hint = (lang: Lang) => [row.off ? pick(ENTITY_STRINGS, lang).off : '', row.category, row.description].filter(Boolean).join(' · ');
  return {
    id: `skill:${row.name}`, kind: 'skill', group: 'skills', label: { en: row.name, ro: row.name },
    aliases: row.commands, ids: [], hint: { en: hint('en'), ro: hint('ro') }, searchHint: `${row.category} ${row.description}`,
    run: () => open({ kind: 'skill', name: row.name }),
  };
}

export interface EntitySearch {
  readonly commands: readonly Command[];
  /** Something of what was typed is still being looked for. */
  readonly looking: boolean;
  /** Something could not be searched, so an empty list does not mean that there is nothing. */
  readonly partial: boolean;
  /** What to tell the owner about it, in whole sentences. */
  readonly notes: readonly string[];
}

const NOTHING: EntitySearch = { commands: [], looking: false, partial: false, notes: [] };

/** The owner's sessions, projects and skills for the open sheet, or `only` one of them. `context`
 *  absent: none are searched. */
export function useEntitySearch(context: EntityContext | undefined, query: string, lang: Lang, only?: Source): EntitySearch {
  const on = !!context && !context.demo;
  const open = context?.open;
  // Another sign-in may read other things. One that is settled while the sheet is open starts the reads again.
  const signedIn = useSyncExternalStore(onOwnerSession, historyOwnerKey);
  const owner = on ? signedIn : '';
  const [states, setStates] = useState<Record<Source, State>>({ sessions: 'loading', projects: 'loading', skills: 'loading' });
  const [sessions, setSessions] = useState<SessionRow[]>([]);
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  const [skills, setSkills] = useState<SkillRow[]>([]);
  const [asked, setAsked] = useState<Asked | null>(null);

  useEffect(() => {
    if (!on) return;
    const stop = new AbortController();
    const live = () => !stop.signal.aborted && historyOwnerKey() === owner;
    const told = (source: Source, state: State) => { if (live()) setStates((was) => ({ ...was, [source]: state })); };
    setStates({ sessions: 'loading', projects: 'loading', skills: 'loading' });
    setSessions([]); setProjects([]); setSkills([]); setAsked(null);
    if (!only || only === 'sessions') void (async () => {
      try {
        const rows = await read('/sessions/page?limit=100', sessionRows, stop.signal, { admin: true });
        if (live()) setSessions(rows);
        told('sessions', 'ready');
      } catch (e) {
        if (refusal(e) !== 'signin') { told('sessions', 'failed'); return; }
        // Not the owner: the list this sign-in may read, and nothing more.
        try {
          const rows = await read('/sessions', sessionRows, stop.signal);
          if (live()) setSessions(rows);
          told('sessions', 'latest');
        } catch (again) { told('sessions', refusal(again)); }
      }
    })();
    if (!only || only === 'projects') read('/api/workshop/boards', projectRows, stop.signal)
      .then((rows) => { if (live()) setProjects(rows); told('projects', 'ready'); }, (e) => told('projects', refusal(e)));
    if (!only || only === 'skills') read('/skills', skillRows, stop.signal)
      .then((rows) => { if (live()) setSkills(rows); told('skills', 'ready'); }, (e) => told('skills', refusal(e)));
    return () => stop.abort();
  }, [on, owner, only]);

  // Every saved session, asked of the hub once the typing pauses. A guest's list is all there is for them.
  const typed = query.trim();
  const guest = states.sessions === 'latest' || states.sessions === 'signin';
  const wanted = on && !guest && (!only || only === 'sessions') && typed.length <= ASK_MAX ? typed : '';
  useEffect(() => {
    if (!wanted) return;
    const stop = new AbortController();
    const live = () => !stop.signal.aborted && historyOwnerKey() === owner;
    const timer = setTimeout(() => {
      read('/sessions/resolve', (body) => {
        const rows = sessionRows(body), total = record(body) ? body.total : null;
        return rows && Number.isSafeInteger(total) ? { rows, total: total as number } : null;
      }, stop.signal, { admin: true, body: { selector: wanted, suggest: true } })
        .then((got) => { if (live()) setAsked({ text: wanted, state: 'ready', ...got }); },
          (e) => { if (live()) setAsked({ text: wanted, state: refusal(e), rows: [], total: 0 }); });
    }, ASK_AFTER_MS);
    return () => { clearTimeout(timer); stop.abort(); };
  }, [wanted, owner]);

  const commands = useMemo(() => {
    if (!on || !open) return [];
    const titles = new Map(projects.map((p) => [p.id, p.title]));
    const byId = new Map<string, SessionRow>(sessions.map((row) => [row.id, row]));
    // What the hub found last, also while the next word is typed: the ranking leaves out what no longer
    // matches. These rows know the earlier names; the list knows the project.
    if (asked) for (const row of asked.rows) byId.set(row.id, { ...row, project: byId.get(row.id)?.project ?? row.project });
    const once = new Map<string, Command>();
    for (const c of [...[...byId.values()].map((row) => sessionCommand(row, titles, open)),
      ...projects.map((row) => projectCommand(row, open)), ...skills.map((row) => skillCommand(row, open))]) if (!once.has(c.id)) once.set(c.id, c);
    return [...once.values()];
  }, [on, open, sessions, projects, skills, asked]);

  if (!context) return NOTHING;
  const s = pick(ENTITY_STRINGS, lang);
  if (context.demo) return { ...NOTHING, partial: true, notes: [s.demo] };
  const answer = wanted && asked?.text === wanted ? asked : null;
  const waiting = (source: Source) => states[source] === 'loading' || (source === 'sessions' && !!wanted && !answer);
  const named = (test: (source: Source) => boolean) => {
    const names = SOURCES.filter((source) => (!only || only === source) && test(source)).map((source) => s[source]);
    return names.length > 1 ? names.slice(0, -1).join(', ') + s.and + names[names.length - 1] : names[0] ?? '';
  };
  const looking = named(waiting), signin = named((x) => states[x] === 'signin'), failed = named((x) => states[x] === 'failed' && !(x === 'sessions' && answer?.state === 'ready'));
  const older = states.sessions === 'ready' && !!answer && answer.state !== 'ready';
  const told = new Set(answer?.rows.map((row) => row.id));
  const left = !!answer && answer.total > answer.rows.length
    + sessions.filter((row) => !told.has(row.id) && matchScore(typed, { label: row.title, ids: [row.id] }) > 0).length;
  return {
    commands, looking: !!looking, partial: !!signin || !!failed || older || states.sessions === 'latest',
    notes: [
      looking && fmt(s.looking, { what: looking }), signin && fmt(s.signin, { what: signin }), failed && fmt(s.failed, { what: failed }),
      states.sessions === 'latest' && s.latest, older && s.older, left && s.more,
    ].filter((note): note is string => !!note),
  };
}
