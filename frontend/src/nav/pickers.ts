/* H232: the sheet as a picker. With one of these filters on it lists one kind of thing, and Enter
   chooses it for the conversation being written: a chat is opened, a model or a skill becomes the
   beginning of the message box ("/model ollama:qwen", "/tidy-desk"), which the owner then sends.

   The models are the ones the hub offers for a conversation (GET /api/chat/models), the skills the
   ones the chosen agent takes as a command (GET /api/commands). Both are read when the filter goes
   on, in one attempt that neither prompts nor signs in. */
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { onOwnerSession } from '../api/owner-session';
import { historyOwnerKey } from '../chat-history-search';
import { defineStrings, fmt, pick, type Lang } from '../frame/strings';
import { priceWords, type ModelAbout } from '../model-facts';
import type { Command } from './commands';
import { read, refusal, useEntitySearch, type EntityContext, type EntitySearch } from './entities';

export const PICKER_STRINGS = defineStrings({
  en: {
    models: 'Models:', skills: 'Skills:', sessions: 'Conversations:',
    noneModels: 'No model matches “{query}”.', noneSkills: 'No skill matches “{query}”.', noneSessions: 'No conversation matches “{query}”.',
    noModels: 'The hub has no model to choose.', noSkills: 'This agent has no skill to choose.', noSessions: 'There is no saved conversation.',
    looking: 'Reading the list…', signin: 'Sign in as the owner to choose from this list.', failed: 'The hub did not answer. Close this and try again.',
    demo: 'The demo sample is on: there is nothing of yours to choose.', here: 'runs on this hub’s local server', leaves: 'the message leaves this machine',
    several: 'several models together', stays: 'all on this hub’s local servers', cut: 'Some skills could not be listed.',
  },
  ro: {
    models: 'Modele:', skills: 'Abilități:', sessions: 'Conversații:',
    noneModels: 'Niciun model nu se potrivește cu „{query}”.', noneSkills: 'Nicio abilitate nu se potrivește cu „{query}”.', noneSessions: 'Nicio conversație nu se potrivește cu „{query}”.',
    noModels: 'Hub-ul nu are niciun model de ales.', noSkills: 'Acest agent nu are nicio abilitate de ales.', noSessions: 'Nu există nicio conversație salvată.',
    looking: 'Se citește lista…', signin: 'Autentifică-te ca proprietar ca să alegi din această listă.', failed: 'Hub-ul nu a răspuns. Închide și încearcă din nou.',
    demo: 'Exemplul demo este activ: nu ai ce alege de aici.', here: 'rulează pe serverul local al hub-ului', leaves: 'mesajul pleacă de pe acest calculator',
    several: 'mai multe modele împreună', stays: 'toate pe serverele locale ale hub-ului', cut: 'Unele abilități nu au putut fi listate.',
  },
});

export type Picker = 'sessions' | 'models' | 'skills';
export type SheetFilter = 'panels' | Picker;
export const isPicker = (filter: SheetFilter | null): filter is Picker => filter !== null && filter !== 'panels';

export interface PickContext {
  /** Whom the owner writes to: a skill can belong to one agent. */
  agent: string;
  onModel: (model: { provider: string; model: string }) => void;
  /** A skill's slash command. */
  onSkill: (command: string) => void;
}

interface Row { id: string; label: string; aliases: string[]; hint: Record<Lang, string>; run: () => void }
interface Read { rows: Row[]; notes: Record<Lang, string>[] }

const record = (v: unknown): v is Record<string, any> => !!v && typeof v === 'object' && !Array.isArray(v);
const list = (v: unknown): Record<string, any>[] => (Array.isArray(v) ? v.filter(record) : []);
const inBoth = (word: (lang: Lang) => string): Record<Lang, string> => ({ en: word('en'), ro: word('ro') });
const LOCAL: Record<string, string> = { 'lm-studio': 'LM Studio', ollama: 'Ollama' };
/** agents/core/session_runtime.py _MODEL_RE: another name could not be typed after /model. */
const MODEL = /^[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}$/;
const SKILL = /^\/[a-z][a-z0-9_-]{0,63}$/;

function modelRows(body: unknown, onModel: PickContext['onModel']): Read | null {
  if (!record(body) || !Array.isArray(body.local) || !Array.isArray(body.cloud)) return null;
  const rows: Row[] = [], notes: Read['notes'] = [];
  const add = (provider: unknown, model: unknown, name: string, about: (lang: Lang) => string) => {
    if (typeof provider !== 'string' || typeof model !== 'string' || !MODEL.test(model)) return;
    rows.push({ id: `model:${provider}:${model}`, label: model, aliases: [name, `${provider}:${model}`],
      hint: inBoth((lang) => `${name} · ${about(lang)}`), run: () => onModel({ provider, model }) });
  };
  for (const row of list(body.local)) add(row.provider, row.model, LOCAL[row.provider] ?? String(row.provider), (lang) => pick(PICKER_STRINGS, lang).here);
  for (const cloud of list(body.cloud)) {
    if (cloud.problem) { notes.push(inBoth(() => `${cloud.name}: ${cloud.problem}.`)); continue; }
    for (const row of list(cloud.models)) add(cloud.provider, row.model, String(cloud.name), (lang) => `${pick(PICKER_STRINGS, lang).leaves} · ${priceWords(row.about as ModelAbout, lang)}`);
  }
  for (const row of list(body.committees)) {
    if (row.problem) { notes.push(inBoth(() => `${row.model}: ${row.problem}.`)); continue; }
    add(row.provider, row.model, 'moa', (lang) => { const s = pick(PICKER_STRINGS, lang); return `${s.several} · ${row.local === true ? s.stays : s.leaves}`; });
  }
  return { rows, notes };
}

function skillRows(body: unknown, onSkill: PickContext['onSkill']): Read | null {
  if (!record(body) || body.ok !== true || !Array.isArray(body.shortcuts)) return null;
  const rows = list(body.shortcuts).filter((row) => row.kind === 'skill' && typeof row.command === 'string' && SKILL.test(row.command))
    .map((row): Row => ({ id: `use:${row.command}`, label: row.command.slice(1), aliases: [row.command], hint: inBoth(() => row.command), run: () => onSkill(row.command) }));
  const cut = body.truncated === true || body.shortcuts_unavailable === true;
  return { rows, notes: cut ? [inBoth((lang) => pick(PICKER_STRINGS, lang).cut)] : [] };
}

export interface PickerList extends EntitySearch {
  /** What an empty list says, for what was typed. */
  readonly none: string;
}

/** The rows of the picker that is on; `null` while the sheet is no picker. */
export function usePicker(filter: SheetFilter | null, context: PickContext | undefined, entities: EntityContext | undefined, query: string, lang: Lang): PickerList | null {
  const picker = isPicker(filter) ? filter : null;
  const own = picker === 'models' || picker === 'skills' ? picker : null;
  const sessions = useEntitySearch(picker === 'sessions' ? entities : undefined, query, lang, 'sessions');
  const owner = useSyncExternalStore(onOwnerSession, historyOwnerKey);
  const agent = context?.agent ?? '', demo = !!entities?.demo;
  const [got, setGot] = useState<{ key: string; list: Read | 'signin' | 'failed' } | null>(null);
  const key = own && !demo ? JSON.stringify([own, own === 'skills' ? agent : '', owner]) : '';
  const latest = useRef(context);
  latest.current = context;
  const offered = !!context;
  useEffect(() => {
    if (!key || !offered) return;
    const stop = new AbortController();
    const asked: Promise<Read> = own === 'models' ? read('/api/chat/models', (body) => modelRows(body, (model) => latest.current?.onModel(model)), stop.signal, { admin: true })
      : read(`/api/commands?agent=${encodeURIComponent(agent)}`, (body) => skillRows(body, (command) => latest.current?.onSkill(command)), stop.signal, { admin: true });
    asked.then((list) => { if (!stop.signal.aborted) setGot({ key, list }); }, (e) => { if (!stop.signal.aborted) setGot({ key, list: refusal(e) }); });
    return () => stop.abort();
  // `key` names everything else that is asked for.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, offered]);

  if (!picker) return null;
  const s = pick(PICKER_STRINGS, lang);
  const said = query.trim();
  const words = { sessions: [s.noneSessions, s.noSessions], models: [s.noneModels, s.noModels], skills: [s.noneSkills, s.noSkills] }[picker];
  const none = said ? fmt(words[0], { query: said }) : words[1];
  if (picker === 'sessions') {
    return { ...sessions, commands: sessions.commands.filter((c) => c.kind === 'session'),
      none: sessions.looking ? s.looking : sessions.partial && !sessions.commands.length ? sessions.notes[0] ?? none : none };
  }
  const nothing = { commands: [], looking: false, partial: true, notes: [] };
  if (demo) return { ...nothing, none: s.demo };
  if (got?.key !== key) return { ...nothing, looking: true, none: s.looking };
  if (got.list === 'signin' || got.list === 'failed') return { ...nothing, none: s[got.list] };
  const kind = picker === 'models' ? 'model' : 'skill';
  return {
    commands: got.list.rows.map((row): Command => ({ id: row.id, kind, group: picker, label: { en: row.label, ro: row.label },
      aliases: row.aliases, ids: [], hint: { en: row.hint.en, ro: row.hint.ro }, run: row.run })),
    looking: false, partial: got.list.notes.length > 0, notes: got.list.notes.map((note) => note[lang]), none,
  };
}
