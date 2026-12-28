import { useCallback, useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPost, apiPut } from './api/client';
import { basePath } from './base-path';
import { LANGUAGES } from './data';
import { currentGateway } from './gateway';
import { firstLook, paintOf, readKeptThemes, readOwnTheme, type KeptTheme, type OwnTheme } from './theme/own-theme';
import { DEFAULT_SCHEME_PREFERENCE, DEFAULT_THEME, SCHEME_PREFERENCES, THEME_IDS } from './theme/registry';

const OPTIONS = {
  font: ['theme', 'system-sans', 'system-serif', 'system-mono', 'jetbrains-mono'],
  accent: ['cyan', 'amber', 'green', 'violet'],
  // Theme contract v1 (theme/CONTRACT.md §7): the seven Nerva themes and the two Classic looks,
  // from the one registry. `scheme` is dark/light/system; theme/apply.ts resolves `system`.
  look: THEME_IDS, scheme: SCHEME_PREFERENCES,
  density: ['normal', 'compact', 'comfy'], layout: ['standard', 'wide', 'centred'], motion: ['system', 'calm', 'lively'],
  scanline: ['on', 'off'], dotgrid: ['off', 'on'],
  // H221 — the HUD language is a display choice like the rest: one list, synced the same way.
  lang: LANGUAGES.map(l => l.code),
  // H134 — 'on' lays the owner's own theme over the look it starts from (theme/own-theme.ts).
  own_theme: ['off', 'on'],
  // H663 — 'off' shows no tip and refuses the tips of the agents (pointer.tsx, agents/core/pointer_tool.py).
  tips: ['on', 'off'],
} as const;
export type AppearanceKey = keyof typeof OPTIONS;
export type Appearance = Record<AppearanceKey, string>;
const DEFAULTS: Appearance = {font:'theme', accent:'cyan', look:DEFAULT_THEME, scheme:DEFAULT_SCHEME_PREFERENCE, density:'normal', layout:'standard', motion:'system', scanline:'on', dotgrid:'off', lang:'en', own_theme:'off', tips:'on'};
const KEYS = Object.keys(DEFAULTS) as AppearanceKey[];
/** What "Reset the look" (H617) puts back: every choice but the language and the tips, which are not a look. */
const {lang: _language, tips: _tips, ...DEFAULT_LOOK} = DEFAULTS;
export const LOOK_KEYS = Object.keys(DEFAULT_LOOK) as AppearanceKey[];
export const isDefault = (key: AppearanceKey, value: string | undefined): boolean => (value ?? DEFAULTS[key]) === DEFAULTS[key];
const isKey = (key: string): key is AppearanceKey => (KEYS as string[]).includes(key);
const ENDPOINT = '/api/preferences/appearance';
const THEME_ENDPOINT = '/api/preferences/appearance/theme';
const THEMES_ENDPOINT = '/api/preferences/appearance/themes';
// The key keeps its v1 name (contract §7); the stored object carries its own shape version.
const CACHE_VERSION = 2;
const cacheKeyFor = (base: string) => 'hud.appearance.v1:' + (base || '/');
type Patch = Partial<Appearance>;
/** `sequence` counts the hub's saves: the greater of two copies is the newer one. */
type Saved = {preferences: Appearance; theme: OwnTheme | null; sequence: number};
/** `pinned` names the choices an administrator made: they are on screen and no edit changes them. */
type Shown = Saved & {themes: KeptTheme[]; pinned: AppearanceKey[]};
type Reply = Shown & {revision:string; configured: boolean};
type State = Shown & {pending: Patch; status: 'loading' | 'local' | 'synced' | 'saving' | 'unsynced'; error: string};

function normalize(value: unknown): Patch {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const out: Patch = {};
  for (const key of KEYS) if (Object.prototype.hasOwnProperty.call(value, key)) {
    const candidate = (value as Appearance)[key];
    out[key] = (OPTIONS[key] as readonly string[]).includes(candidate) ? candidate : DEFAULTS[key];
  }
  return out;
}
function reply(value: unknown): Reply {
  const result = value as Reply;
  if (!result || typeof result.configured !== 'boolean' || !result.preferences || typeof result.preferences !== 'object') {
    throw new Error('Invalid appearance response');
  }
  return {revision:typeof result.revision === 'string' ? result.revision : '0', configured:result.configured, preferences:{...DEFAULTS, ...normalize(result.preferences)},
    theme:readOwnTheme(result.theme), themes:readKeptThemes(result.themes, readOwnTheme(result.theme)), sequence:count(result.sequence),
    pinned:Array.isArray(result.pinned) ? result.pinned.filter(isKey) : []};
}
const without = (patch: Patch, pinned: readonly AppearanceKey[]): Patch =>
  Object.fromEntries(Object.entries(patch).filter(([key]) => !(pinned as readonly string[]).includes(key)));
const count = (value: unknown): number => (Number.isSafeInteger(value) && (value as number) > 0 ? value as number : 0);
const adopted = (saved: Reply, pending: Patch): Shown => ({preferences:{...saved.preferences,...pending}, theme:saved.theme, themes:saved.themes, sequence:saved.sequence, pinned:saved.pinned});
/** The hub's own refusal about a theme, not a missing right or a fault. */
export const saidWhy = (status: number, body: unknown): boolean =>
  status >= 400 && status < 500 && status !== 401 && typeof (body as {error?: unknown} | undefined)?.error === 'string';
let lastEditTime = 0;
type Edit = {id:string; patch:Patch; time:number};
function newEdit(key:string, patch:Patch): Edit {
  return {id:key+':edit:'+(crypto.randomUUID?.() || Math.random().toString(36).slice(2)), time:(lastEditTime=Math.max(Date.now(),lastEditTime+0.001)), patch};
}
function journal(key:string): Edit[] {
  const edits:Edit[]=[];
  try {
    for(let i=0;i<localStorage.length;i++) {
      const id=localStorage.key(i)!;
      if(!id.startsWith(key+':edit:'))continue;
      try {const value=JSON.parse(localStorage.getItem(id)!);
        if(typeof value.time==='number')edits.push({id,time:value.time,patch:normalize(value.patch)});
      } catch { /* malformed entries cannot become writes */ }
    }
  } catch { /* browser storage can be unavailable */ }
  return edits.sort((a,b)=>a.time-b.time || a.id.localeCompare(b.id));
}
function patches(edits:Edit[]):Patch {return Object.assign({},...edits.map(edit=>edit.patch));}
// Legacy `hud.<key>` browser choices are a display fallback, never a boot-time upload.
function legacy(keys: AppearanceKey[]): Patch {
  return normalize(Object.fromEntries(keys.filter(k => localStorage.getItem('hud.'+k) !== null).map(k => [k, localStorage.getItem('hud.'+k)])));
}
// The one exception is the language (H221). Before it joined the document the only writer of
// `hud.lang` was the globe/palette/v1 toggle, whose default was 'en', so a translated code other
// than the default can only be an explicit owner choice. A configured server document answers
// with lang 'en' for such an owner and would otherwise silently revert it on hydration (and
// flip the still-served v1 shell, which reads hud.lang). Journal it once as an ordinary edit:
// the first flush uploads it and refresh() keeps it. Once the cache carries `lang` (or a lang
// edit is already queued) this is a no-op, and 'en' is never uploaded.
function adoptLegacyLang(key: string, cached: {version?: number; preferences?: object} | null, queued: Patch): Patch {
  if ((cached?.version === 1 || cached?.version === CACHE_VERSION)
    && Object.prototype.hasOwnProperty.call(cached.preferences || {}, 'lang')) return {};
  if (queued.lang !== undefined) return {};
  const lang = legacy(['lang']).lang;
  if (!lang || lang === DEFAULTS.lang) return {};
  const edit = newEdit(key, {lang});
  try { localStorage.setItem(edit.id, JSON.stringify(edit)); } catch { /* display fallback only; nothing to upload from */ }
  return {lang};
}
// Contract §7 migration. A version-1 cache and the pre-H135 `hud.look` key were both written from the
// look on screen at every boot, so their `obsidian` (the old default) records no owner choice: it is
// dropped and an unconfigured install moves to the new default. Any other cached value is a choice
// and is kept; pending journal edits are never touched here.
function withoutOldDefaultLook(choices: Patch): Patch {
  if (choices.look !== 'obsidian') return choices;
  const {look: _oldDefault, ...rest} = choices;
  return rest;
}
function cachedChoices(cached: {version?: unknown; preferences?: unknown} | null): Patch {
  if (cached && cached.version === CACHE_VERSION) return normalize(cached.preferences);
  if (cached && cached.version === 1) return withoutOldDefaultLook(normalize(cached.preferences));
  return withoutOldDefaultLook(legacy(KEYS.filter(k => !['motion', 'lang', 'scheme', 'layout', 'own_theme', 'tips'].includes(k))));
}
/**
 * What the owner chose, as far as this browser knows before it asks the hub (H134): the choices the
 * hub wrote into this page, or the browser's copy when that is newer (a page opened without the hub
 * is an older one) or the page carries none. On a gateway the page is this hub's and the look the
 * other's, so only the copy counts. The script `nerva-first-look` in index.html decides the same way.
 */
function known(cached: {version?: unknown; preferences?: unknown; sequence?: unknown; theme?: unknown} | null): Saved {
  const sent = currentGateway() ? null : firstLook();
  const kept: Saved = {preferences:{...DEFAULTS, ...cachedChoices(cached)}, theme:readOwnTheme(cached?.theme), sequence:count(cached?.sequence)};
  if (!sent?.configured || (cached?.version === CACHE_VERSION && kept.sequence > count(sent.sequence))) return kept;
  // The page is sent before sign-in, so it holds the theme only while that is on screen, and never its name.
  const theme = !sent.theme || sent.theme.id === kept.theme?.id ? kept.theme : sent.theme;
  return {preferences:{...DEFAULTS, ...normalize(sent.preferences)}, theme, sequence:count(sent.sequence)};
}
function readCache(key: string): State {
  let saved = known(null), pending: Patch = {};
  try {
    const cached = JSON.parse(localStorage.getItem(key) || 'null');
    saved = known(cached);
    pending = patches(journal(key));
    pending = {...pending, ...adoptLegacyLang(key, cached, pending)};
  } catch { /* unavailable/corrupt browser storage keeps safe defaults */ }
  pending = {...pending,...patches(journal(key))};
  return {...saved, themes:readKeptThemes(null, saved.theme), pinned:[], preferences:{...saved.preferences,...pending}, pending, status:'loading', error:''};
}
/**
 * The appearance the first paint shows: `known()` under the owner's pending edits. Synchronous and
 * write-free, so theme/apply.ts can put it on <html> before React renders; the hook below starts
 * from the same and then hydrates from the server as usual.
 */
export function readFirstAppearance(): {preferences: Appearance; theme: OwnTheme | null} {
  const key = cacheKeyFor(basePath());
  let saved: Saved;
  try { saved = known(JSON.parse(localStorage.getItem(key) || 'null')); }
  catch { saved = known(null); /* unavailable/corrupt browser storage keeps safe defaults */ }
  return {preferences:{...saved.preferences, ...patches(journal(key))}, theme:saved.theme};
}

export const readCachedAppearance = (): Appearance => readFirstAppearance().preferences;

/** One owner instance, with a prefix-scoped offline queue of explicit cosmetic edits. */
export function useAppearance() {
  const [cacheKey] = useState(() => cacheKeyFor(basePath()));
  const [state, setState] = useState(() => readCache(cacheKey));
  const current = useRef(state);
  const mounted = useRef(false);
  const busy = useRef(false);
  const memoryEdits = useRef<Edit[]>([]);
  const edits = useCallback(() => [...journal(cacheKey),...memoryEdits.current].sort((a,b)=>a.time-b.time || a.id.localeCompare(b.id)), [cacheKey]);
  const generation = useRef(0);
  const revision = useRef('0');
  const pinned = useRef<AppearanceKey[]>([]);
  /** What is still to be sent. An edit of a choice that an administrator made since is dropped, or the hub would refuse it for good. */
  const unsent = useCallback(() => without(patches(edits()), pinned.current), [edits]);
  const fetchId = useRef(0);
  const [reducedMotion, setReducedMotion] = useState(() => {
    try { return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches; } catch { return false; }
  });
  const publish = useCallback((next: State) => {
    current.current = next;
    if (mounted.current) setState(next);
    try { localStorage.setItem(cacheKey, JSON.stringify({version:CACHE_VERSION, sequence:next.sequence, unsent:!!Object.keys(next.pending).length,
      preferences:next.preferences, theme:next.theme, paint:paintOf(next.preferences, next.theme)})); } catch { /* memory state still works */ }
  }, [cacheKey]);

  const flush = useCallback(async () => {
    if (busy.current || !mounted.current || !edits().length) return;
    busy.current = true;
    const run = async () => {
      let conflicts=0;
      while (mounted.current) {
        const batch = edits();
        if(!batch.length) {
          if(!Object.keys(current.current.pending).length)break;
          const latest=reply(await apiGet(ENDPOINT));
          if(!mounted.current)return;
          revision.current=latest.revision; pinned.current=latest.pinned;
          const pending=unsent();
          publish({...current.current,...adopted(latest,pending),pending,status:Object.keys(pending).length?'saving':'synced',error:''});
          if(!Object.keys(pending).length)break;
          continue;
        }
        const sent = without(patches(batch), pinned.current);
        generation.current++;
        publish({...current.current, status:'saving', error:''});
        let saved:Reply;
        try {saved = reply(!Object.keys(sent).length ? await apiGet(ENDPOINT) : await apiPut(ENDPOINT, {...sent,_revision:revision.current}, {conflictIsExpected:true}));}
        catch(error) {
          if((error as {status?:number}).status !== 409 || ++conflicts>8)throw error;
          const latest=reply(await apiGet(ENDPOINT));
          if(!mounted.current)return;
          revision.current=latest.revision; pinned.current=latest.pinned;
          const pending=unsent();
          publish({...current.current,...adopted(latest,pending),pending,status:Object.keys(pending).length?'saving':'synced',error:''});
          continue;
        }
        revision.current=saved.revision; pinned.current=saved.pinned;
        generation.current++;
        // Acknowledgements remove only immutable entries included in this write.
        for(const edit of batch) {try {localStorage.removeItem(edit.id);} catch { /* memory queue below */ }}
        memoryEdits.current=memoryEdits.current.filter(edit=>!batch.some(sent=>sent.id===edit.id));
        if (!mounted.current) return;
        const pending = unsent();
        publish({...adopted(saved,pending), pending,
          status:Object.keys(pending).length ? 'saving' : 'synced', error:''});
      }
    };
    try {
      // Same-origin tabs share one writer; each writer reads the journal inside the lock.
      if(navigator.locks) await navigator.locks.request(cacheKey, run);
      else await run();
    } catch (error) {
      if (mounted.current) publish({...current.current, status:'unsynced', error:'Appearance saved on this browser only. Sync failed.'});
    } finally { busy.current = false; }
  }, [publish, edits, unsent, cacheKey]);

  const refresh = useCallback(async () => {
    const id = ++fetchId.current, version = generation.current;
    try {
      const saved = reply(await apiGet(ENDPOINT));
      if (!mounted.current || id !== fetchId.current || version !== generation.current || busy.current) return;
      revision.current=saved.revision; pinned.current=saved.pinned;
      const pending = unsent();
      publish({...current.current, pending, pinned:saved.pinned,
        ...(saved.configured ? adopted(saved,pending) : {}),
        status:Object.keys(pending).length ? 'unsynced' : saved.configured ? 'synced' : 'local',
        error:Object.keys(pending).length ? current.current.error : ''});
    } catch {
      if (mounted.current && id === fetchId.current && version === generation.current) {
        publish({...current.current, status:'unsynced', error:'Appearance is using this browser’s saved choices. Server unavailable.'});
      }
    }
  }, [publish, unsent]);

  useEffect(() => {
    mounted.current = true;
    void refresh(); void flush();
    const reconnect = () => {void refresh(); void flush();};
    window.addEventListener('online', reconnect);
    window.addEventListener('focus', reconnect);
    return () => {mounted.current = false; fetchId.current++; window.removeEventListener('online', reconnect); window.removeEventListener('focus', reconnect);};
  }, [refresh, flush]);
  useEffect(() => {
    if (!window.matchMedia) return;
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    const changed = () => setReducedMotion(media.matches);
    changed(); media.addEventListener?.('change', changed);
    return () => media.removeEventListener?.('change', changed);
  }, []);

  // Typed to the fixed fields for direct callers. The shared AppearanceProvider hands it on as
  // (key: string, value: string), so a key outside the fields is also ignored at run time.
  const change = useCallback((wanted: Patch) => {
    const next = without(wanted, pinned.current);
    if (!Object.keys(next).length) return;
    const edit=newEdit(cacheKey,next);
    try {localStorage.setItem(edit.id,JSON.stringify(edit));} catch {memoryEdits.current.push(edit);}
    generation.current++;
    publish({...current.current, preferences:{...current.current.preferences,...next},
      pending:unsent(), status:'saving', error:''});
    void flush();
  }, [publish, flush, cacheKey, unsent]);
  const setPreference = useCallback((key: AppearanceKey, value: string) => {
    if (!isKey(key)) return;
    const next: Patch = {[key]:normalize({[key]:value})[key]!};
    if (key === 'look' && current.current.preferences.own_theme === 'on') next.own_theme = 'off';   // another look instead of the owner's
    change(next);
  }, [change]);
  /** Every choice of look back to its default, as one edit: the values themselves, so that the hub and
   *  the other browsers take them for the owner's choice. The owner's and the installed themes are kept. */
  const resetLook = useCallback(() => change(DEFAULT_LOOK), [change]);
  // The owner's theme goes to the hub at once and is never queued: only the hub can say whether it
  // stays readable. It takes the same turn as the edits above, so neither answer hides the other.
  const theme = useCallback(async (send: () => Promise<unknown>) => {
    await flush();   // a look chosen earlier must not arrive after the theme and switch it off
    const run = async () => {
      const saved = reply(await send());
      if (!mounted.current) return saved;
      revision.current = saved.revision; pinned.current = saved.pinned;
      generation.current++;
      const pending = unsent();
      publish({...adopted(saved, pending), pending, status:Object.keys(pending).length ? 'unsynced' : 'synced', error:''});
      return saved;
    };
    const saved = navigator.locks ? await navigator.locks.request(cacheKey, run) as Reply : await run();
    void flush();
    return saved.preferences.own_theme === 'on';
  }, [publish, flush, cacheKey, unsent]);
  /** Resolves with whether the theme is now on screen; rejects with the hub's refusal in `body`. */
  const saveTheme = useCallback((document: unknown, replaces: string | null) =>
    theme(async () => {
      // A refusal is this page's to explain, value by value; it is not a fault of the hub.
      const answer = await apiPut<{problems?: unknown}>(THEME_ENDPOINT, {theme:document, replaces}, {conflictIsExpected:true, accept:(status, body) =>
        status === 422 && Array.isArray((body as {problems?: unknown} | undefined)?.problems)});
      if (Array.isArray(answer.problems)) throw Object.assign(new Error('Theme refused'), {status:422, body:answer});
      return answer;
    }), [theme]);
  const deleteTheme = useCallback((id: string) => theme(() => apiDelete(`${THEME_ENDPOINT}?id=${encodeURIComponent(id)}`)), [theme]);
  // The three changes to the themes that are kept (H212). A refusal ("it is gone", "no more fit") is the page's to explain.
  const kept = useCallback((send: () => Promise<unknown>) => theme(async () => {
    const answer = await send() as {error?: unknown};
    if (typeof answer?.error === 'string') throw Object.assign(new Error('Theme refused'), {body:answer});
    return answer;
  }), [theme]);
  const useTheme = useCallback((id: string) => kept(() => apiPut(`${THEMES_ENDPOINT}/use`, {id}, {accept:saidWhy})), [kept]);
  const installTheme = useCallback((id: string) => kept(() => apiPost(THEMES_ENDPOINT, {id}, {admin:true, accept:saidWhy})), [kept]);
  const removeTheme = useCallback((id: string) => theme(() => apiDelete(`${THEMES_ENDPOINT}?id=${encodeURIComponent(id)}`, {admin:true})), [theme]);
  const retry = useCallback(() => {void refresh(); void flush();}, [refresh,flush]);
  return {...state, setPreference, resetLook, retry, saveTheme, deleteTheme, useTheme, installTheme, removeTheme,
    motion:state.preferences.motion === 'system' ? reducedMotion ? 'calm' : 'lively' : state.preferences.motion};
}
