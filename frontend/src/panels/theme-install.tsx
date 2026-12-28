/* Settings → Personalisation → Themes from elsewhere (H212).

   A colour theme made for VS Code, from a file or from its Marketplace. The hub reads it as data and
   fits it (agents/core/theme_import.py): this page shows what came out, where it is from and what was
   changed, and nothing is kept until Install is pressed. The hub installs what it showed here, by its
   id, so what is installed is what was seen. The words searched for and the name of the extension go to
   Microsoft, and only when the button is pressed; the page says so beside it. */
import React, { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { apiGet, apiPost, apiPut } from '../api/client';
import { saidWhy } from '../appearance';
import { defineCatalog, type Lang } from '../frame/strings';
import type { AppearanceApi } from '../theme/appearance-context';
import { INSTALL_ASKED, readOwnTheme, takeInstallAsked, type OwnTheme } from '../theme/own-theme';
import type { Scheme } from '../theme/registry';
import { ownThemeWords } from './owner-theme';

const THEMES = '/api/preferences/appearance/themes';
/** The hub's own limit for a package; a larger file is refused before it is sent. */
const FILE_LIMIT = 10 * 1024 * 1024;

export interface Origin { source: string; extension: string; version: string; licence: string }
export interface Kept extends OwnTheme { usable: boolean; from: Origin | null }
export interface KeptThemes { list: readonly Kept[]; limit: number; reload: () => void }
interface Shown { id: string; name: string; scheme: Scheme; base: string; css: string; changed: { role: string; from: string; to: string }[]; unused: number; unread: string[] }
interface Found extends Origin { terms: string; terms_cut: boolean; themes: Shown[]; left: { name: string; why: string }[]; more: number }
interface Hit { extension: string; name: string; about: string }

interface Copy {
  title: string; hint: string; file: string; ask: string; find: string; goes: string; searching: string; reading: string;
  hits: (count: number) => string; none: string; look: (name: string) => string; lookWord: string;
  which: string; schemes: Record<Scheme, string>; from: (of: Origin) => string; licence: (name: string) => string; noLicence: string; terms: string; cut: string;
  changed: (count: number) => string; same: string; unused: (count: number) => string; left: (names: string) => string; more: (count: number) => string;
  install: string; installing: string; installed: string; use: string; inUse: string; close: string; nothing: string;
  kept: string; remove: string; removeName: (name: string) => string; removeAsk: (name: string) => string; removeYes: string; keep: string; removed: (name: string) => string; hard: string;
  why: Record<string, string>; failed: string; full: (limit: number) => string; hidden: string;
}

const COPY = defineCatalog<Copy, Lang>({
  en: {
    title: 'Themes from elsewhere',
    hint: 'Use a colour theme made for VS Code. Nerva takes the colours of its grounds, words and lines. A signature, the stop and the states keep the colours of Ledger, so a request for approval always looks like one. A colour that would make something hard to read is adjusted, and named beside the preview.',
    file: 'Open a theme file', ask: 'Name, link or words to search for', find: 'Find', goes: 'What you type is sent to the VS Code Marketplace, a service of Microsoft. Its terms and the licence of each theme apply. A theme that you downloaded yourself opens as a file (.json or .vsix), and then nothing is sent.',
    searching: 'Asking the VS Code Marketplace…', reading: 'Reading the theme…',
    hits: (count) => `${count} found`, none: 'Nothing found for these words.', look: (name) => `Look at ${name}`, lookWord: 'Look at it',
    which: 'Theme', schemes: { dark: 'Dark', light: 'Light' },
    from: (of) => (of.source === 'marketplace' ? 'From the VS Code Marketplace' : 'From a file') + (of.extension ? `: ${of.extension} ${of.version}` : ''),
    licence: (name) => `Licence: ${name}`, noLicence: 'It names no licence.', terms: 'Read the licence', cut: 'The licence is longer than this. Read the rest at its source.',
    changed: (count) => (count === 1 ? 'One of its colours was adjusted for Nerva' : `${count} of its colours were adjusted for Nerva`),
    same: 'None of its colours had to be adjusted.',
    unused: (count) => (count === 1 ? 'One other colour of the theme is not used.' : `${count} other colours of the theme are not used.`),
    left: (names) => `Not readable for Nerva: ${names}.`, more: (count) => `${count} more in this package are not listed.`,
    install: 'Install', installing: 'Installing…', installed: 'Installed. The page stays as it is until you use it.', use: 'Use it', inUse: 'In use', close: 'Close', nothing: 'No theme in this package can be used.',
    kept: 'Installed themes', remove: 'Remove', removeName: (name) => `Remove ${name}`, removeAsk: (name) => `Remove ${name} from this Nerva?`, removeYes: 'Remove it', keep: 'Keep it',
    removed: (name) => `${name} was removed.`, hard: 'Not usable since an update: some of it would be hard to read.',
    why: {
      not_a_theme: 'This file holds no VS Code colour theme.', no_background: 'This theme names no colour for the page, so nothing can be made of it. It may only change another theme.',
      no_themes: 'This extension holds no colour theme.', too_large: 'This file is too large for a theme.', unsafe_archive: 'This package is damaged or unsafe, so it was not opened.',
      unreadable: 'Nothing would be readable with these colours.', bad_reference: 'This is not the name of an extension. It looks like publisher.name.',
      not_found: 'The Marketplace has no such extension or version.', no_answer: 'The VS Code Marketplace did not answer as expected. You can download the .vsix yourself and open it here.',
      egress_denied: 'This Nerva may not go to the VS Code Marketplace now. You can open a theme file instead.', other_extension: 'The Marketplace sent another extension than the one asked for, so it was not used.',
      'show it again': 'The hub was restarted since. Open the theme again.', 'no such theme': 'This theme was removed in another window.',
    },
    failed: 'The hub did not do it. Nothing was changed.', full: (limit) => `${limit} themes are installed, and no more fit. Remove one first.`,
    hidden: 'Not shown: the administrator of this hub has fixed the look.',
  },
  ro: {
    title: 'Teme din altă parte',
    hint: 'Folosește o temă de culori făcută pentru VS Code. Nerva ia culorile fondurilor, ale cuvintelor și ale liniilor. Semnătura, oprirea și stările păstrează culorile din Ledger, ca o cerere de aprobare să arate mereu ca una. O culoare care ar face ceva greu de citit este adaptată și numită lângă previzualizare.',
    file: 'Deschide un fișier cu temă', ask: 'Nume, link sau cuvinte de căutat', find: 'Caută', goes: 'Ce scrii este trimis la VS Code Marketplace, un serviciu Microsoft. Se aplică termenii lui și licența fiecărei teme. O temă pe care ai descărcat-o tu se deschide ca fișier (.json sau .vsix), și atunci nu se trimite nimic.',
    searching: 'Se întreabă VS Code Marketplace…', reading: 'Se citește tema…',
    hits: (count) => `${count} găsite`, none: 'Nimic găsit pentru aceste cuvinte.', look: (name) => `Vezi ${name}`, lookWord: 'Vezi tema',
    which: 'Tema', schemes: { dark: 'Întunecată', light: 'Luminoasă' },
    from: (of) => (of.source === 'marketplace' ? 'Din VS Code Marketplace' : 'Dintr-un fișier') + (of.extension ? `: ${of.extension} ${of.version}` : ''),
    licence: (name) => `Licență: ${name}`, noLicence: 'Nu numește nicio licență.', terms: 'Citește licența', cut: 'Licența e mai lungă de atât. Citește restul la sursa ei.',
    changed: (count) => (count === 1 ? 'O culoare a ei a fost adaptată pentru Nerva' : `Culori adaptate pentru Nerva: ${count}`),
    same: 'Nicio culoare nu a trebuit adaptată.',
    unused: (count) => (count === 1 ? 'O altă culoare a temei nu este folosită.' : `Alte culori ale temei, nefolosite: ${count}.`),
    left: (names) => `Nu pot fi citite de Nerva: ${names}.`, more: (count) => `Alte ${count} din acest pachet nu sunt în listă.`,
    install: 'Instalează', installing: 'Se instalează…', installed: 'Instalată. Pagina rămâne cum este până o folosești.', use: 'Folosește-o', inUse: 'Activă', close: 'Închide', nothing: 'Nicio temă din acest pachet nu poate fi folosită.',
    kept: 'Teme instalate', remove: 'Elimină', removeName: (name) => `Elimină ${name}`, removeAsk: (name) => `Elimini ${name} din acest Nerva?`, removeYes: 'Elimin-o', keep: 'Păstreaz-o',
    removed: (name) => `${name} a fost eliminată.`, hard: 'Nu mai poate fi folosită după o actualizare: o parte ar fi greu de citit.',
    why: {
      not_a_theme: 'Fișierul nu conține o temă de culori VS Code.', no_background: 'Tema nu spune ce culoare are pagina, așa că nu se poate face nimic din ea. Poate că doar schimbă altă temă.',
      no_themes: 'Extensia nu conține nicio temă de culori.', too_large: 'Fișierul este prea mare pentru o temă.', unsafe_archive: 'Pachetul este stricat sau nesigur, așa că nu a fost deschis.',
      unreadable: 'Cu aceste culori nu s-ar putea citi nimic.', bad_reference: 'Acesta nu este numele unei extensii. Arată ca editor.nume.',
      not_found: 'Marketplace nu are această extensie sau versiune.', no_answer: 'VS Code Marketplace nu a răspuns cum trebuie. Poți descărca singur fișierul .vsix și îl poți deschide aici.',
      egress_denied: 'Acest Nerva nu are voie acum la VS Code Marketplace. Poți deschide în schimb un fișier cu temă.', other_extension: 'Marketplace a trimis altă extensie decât cea cerută, așa că nu a fost folosită.',
      'show it again': 'Hubul a fost repornit între timp. Deschide tema din nou.', 'no such theme': 'Tema a fost eliminată din altă fereastră.',
    },
    failed: 'Hubul nu a făcut-o. Nu s-a schimbat nimic.', full: (limit) => `Sunt instalate ${limit} teme și nu mai încap altele. Elimină una întâi.`,
    hidden: 'Nu apare: administratorul acestui hub a fixat aspectul.',
  },
});

/** Where a theme is from, as its card says it. */
export const themeOrigin = (lang: Lang, from: Origin): string => COPY[lang].from(from);

const EMPTY: readonly Kept[] = [];

/** The kept themes with what draws them, read again whenever the hub names others. */
export function useKeptThemes(api: AppearanceApi): KeptThemes {
  const [read, setRead] = useState<{ list: readonly Kept[]; limit: number }>({ list: EMPTY, limit: 0 });
  const [turn, setTurn] = useState(0);
  const names = (api.themes ?? []).map((theme) => theme.id).join();
  const installed = !!api.useTheme && (api.themes ?? []).some((theme) => !theme.made);
  useEffect(() => {
    if (!installed) { setRead({ list: EMPTY, limit: 0 }); return undefined; }
    let live = true;
    apiGet<{ themes?: unknown; limit?: unknown }>(THEMES).then((answer) => {
      if (!live || !Array.isArray(answer.themes)) return;
      const list = answer.themes.flatMap((one: Kept): Kept[] => {
        const theme = readOwnTheme(one);
        return theme ? [{ ...theme, usable: one.usable !== false, from: one.from ?? null }] : [];
      });
      setRead({ list, limit: Number(answer.limit) || 0 });
    }).catch(() => { /* the cards of this page stay as they were; the hub's silence is said by its status line */ });
    return () => { live = false; };
  }, [names, installed, turn]);
  return { ...read, reload: useCallback(() => setTurn((at) => at + 1), []) };
}

/** `publisher.name`, with a version or as a link, is one extension; anything else is words to search for. */
const isName = (text: string) => /^(ext install )?[a-z0-9][a-z0-9-]*\.[a-z0-9][\w.-]*(@\S+)?$/i.test(text) || /^https?:\/\//i.test(text);

function Result({ found, api, t, lang, preview, act, busy, onClose }: {
  found: Found; api: AppearanceApi; t: Copy; lang: Lang; preview: () => ReactNode; act: (work: () => Promise<string>) => void; busy: boolean; onClose: () => void;
}) {
  const [chosen, setChosen] = useState(found.themes[0]?.id ?? '');
  const id = useId();
  const theme = found.themes.find((one) => one.id === chosen);
  const roles = ownThemeWords(lang).roles;
  const kept = !!theme && !!api.themes?.some((one) => one.id === theme.id);
  const inUse = kept && api.preferences.own_theme === 'on' && api.theme?.id === theme.id;
  return (
    <div className="ap-own" data-theme-found="">
      {theme ? (
        <div className="ap-own-top">
          <span className="ap-frame ap-own-preview">
            <style>{theme.css}</style>
            <span className="n-theme-scope ap-mini" data-look={theme.base} data-own-theme={theme.id} data-scheme={theme.scheme} aria-hidden="true">{preview()}</span>
          </span>
          <div className="ap-found">
            <label className="ap-pick" htmlFor={id}>{t.which}
              <select id={id} className="n-field" value={chosen} onChange={(event) => setChosen(event.target.value)}>
                {found.themes.map((one) => <option key={one.id} value={one.id}>{`${one.name} · ${t.schemes[one.scheme]}`}</option>)}
              </select>
            </label>
            <p className="ap-hint">{t.from(found)}. {found.licence ? `${t.licence(found.licence)}.` : t.noLicence}</p>
            {found.terms ? <details className="ap-hint"><summary>{t.terms}</summary><pre className="ap-terms" tabIndex={0}>{found.terms}</pre>{found.terms_cut ? <p>{t.cut}</p> : null}</details> : null}
            {theme.changed.length ? (
              <details className="ap-hint"><summary>{t.changed(theme.changed.length)}</summary>
                <ul>{theme.changed.map((one) => <li key={one.role}>{roles[one.role] ?? one.role}: <code>{one.from}</code> → <code>{one.to}</code></li>)}</ul>
              </details>
            ) : <p className="ap-hint">{t.same}</p>}
            {theme.unused ? <p className="ap-hint">{t.unused(theme.unused)}</p> : null}
          </div>
        </div>
      ) : <p className="ap-hint ap-reason" role="alert">{t.nothing}</p>}
      {found.left.length ? <p className="ap-hint">{t.left(found.left.slice(0, 12).map((one) => one.name).join(', ') + (found.left.length > 12 ? ` +${found.left.length - 12}` : ''))}</p> : null}
      {found.more ? <p className="ap-hint">{t.more(found.more)}</p> : null}
      <div className="ap-own-acts">
        {!theme ? null : !kept ? (
          <button type="button" className="n-btn n-btn--primary" disabled={busy} onClick={() => act(async () => { await api.installTheme!(theme.id); return t.installed; })}>{busy ? t.installing : t.install}</button>
        ) : inUse ? <span className="ap-hint">{t.inUse}</span> : (
          <button type="button" className="n-btn n-btn--primary" disabled={busy} onClick={() => act(async () => (await api.useTheme!(theme.id) ? '' : t.hidden))}>{t.use}</button>
        )}
        <button type="button" className="ap-btn" onClick={onClose}>{t.close}</button>
      </div>
    </div>
  );
}

/** The section of the page: a file, the Marketplace, what was found, and the themes that are kept. */
export function InstallThemeSection({ api, lang, kept, preview }: { api: AppearanceApi; lang: Lang; kept: KeptThemes; preview: () => ReactNode }) {
  const t = COPY[lang];
  const [text, setText] = useState('');
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [found, setFound] = useState<Found | null>(null);
  const [said, setSaid] = useState<{ text: string; wrong: boolean } | null>(null);
  const [busy, setBusy] = useState<'' | 'searching' | 'reading' | 'changing'>('');
  const [asking, setAsking] = useState('');
  const file = useRef<HTMLInputElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const live = useRef(true);
  const id = useId();
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  useEffect(() => {
    const arrive = () => {
      if (!takeInstallAsked()) return;
      field.current?.scrollIntoView?.({ block: 'center' });
      field.current?.focus({ preventScroll: true });
    };
    arrive();
    window.addEventListener(INSTALL_ASKED, arrive);
    return () => window.removeEventListener(INSTALL_ASKED, arrive);
  }, []);

  /** One request at a time; it says how it ended in one place. A refusal has its own words. */
  const run = async (what: typeof busy, work: () => Promise<string>) => {
    if (busy) return;
    setBusy(what); setSaid(null);
    try {
      const end = await work();
      if (live.current) setSaid(end ? { text: end, wrong: false } : null);
    } catch (error) {
      const why = (error as { body?: { error?: unknown; limit?: unknown } }).body;
      const code = typeof why?.error === 'string' ? why.error : '';
      if (code === 'no such theme') kept.reload();
      if (live.current) setSaid({ text: code === 'full' ? t.full(Number(why?.limit) || kept.limit) : Object.prototype.hasOwnProperty.call(t.why, code) ? t.why[code] : t.failed, wrong: true });
    } finally { if (live.current) setBusy(''); }
  };
  const answer = async <T,>(send: Promise<unknown>): Promise<T> => {
    const body = await send;
    if (typeof (body as { error?: unknown }).error === 'string') throw Object.assign(new Error('Theme refused'), { body });
    return body as T;
  };
  const expected = (status: number, body: unknown) => saidWhy(status, body) || (status === 502 && (body as { error?: unknown } | undefined)?.error === 'no_answer');
  const show = (what: Found) => { if (live.current) { setFound(what); setHits(null); } return ''; };
  const fetchOne = (extension: string) => run('searching', async () =>
    show(await answer<Found>(apiPost(`${THEMES}/fetch`, { extension }, { admin: true, accept: expected, timeoutMs: 90_000 }))));
  const find = () => {
    const asked = text.trim();
    if (!asked) return;
    if (isName(asked)) { void fetchOne(asked); return; }
    void run('searching', async () => {
      const { found: list } = await answer<{ found: Hit[] }>(apiPost(`${THEMES}/search`, { text: asked }, { admin: true, accept: expected, timeoutMs: 60_000 }));
      if (live.current) { setHits(list); setFound(null); }
      return list.length ? t.hits(list.length) : t.none;
    });
  };
  const open = (chosen: File | undefined) => {
    if (!chosen) return;
    void run('reading', async () => {
      if (chosen.size > FILE_LIMIT) throw Object.assign(new Error('too large'), { body: { error: 'too_large' } });
      return show(await answer<Found>(apiPut(`${THEMES}/file`, chosen, { admin: true, accept: expected, timeoutMs: 60_000 })));
    });
  };
  const change = (work: () => Promise<string>) => { void run('changing', work); };

  if (!api.installTheme || !api.useTheme || !api.removeTheme) return null;
  const installed = kept.list.filter((theme) => theme.from);
  return (
    <section className="ap-section" aria-labelledby={id} data-theme-install="">
      <div className="ap-section-head"><h3 id={id} className="ap-section-title">{t.title}</h3></div>
      <p className="ap-hint">{t.hint}</p>
      <form className="ap-own-acts" onSubmit={(event) => { event.preventDefault(); find(); }}>
        <input ref={field} className="n-field ap-ask" type="text" aria-label={t.ask} placeholder={t.ask} title={t.ask} value={text} maxLength={300}
          autoComplete="off" spellCheck={false} onChange={(event) => setText(event.target.value)} />
        <button type="submit" className="ap-btn" disabled={!!busy || !text.trim()}>{t.find}</button>
        <button type="button" className="ap-btn" disabled={!!busy} onClick={() => file.current?.click()}>{t.file}</button>
        <input ref={file} type="file" accept=".json,.jsonc,.vsix,application/json" hidden aria-label={t.file}
          onChange={(event) => { open(event.target.files?.[0]); event.target.value = ''; }} />
      </form>
      <p className="ap-hint">{t.goes}</p>
      <p role="status" className={said?.wrong ? 'ap-hint ap-reason' : 'ap-hint'}>
        {busy === 'searching' || busy === 'reading' ? t[busy] : said?.text ?? ''}
      </p>
      {hits?.length ? (
        <ul className="ap-kept" role="list">
          {hits.map((hit) => (
            <li key={hit.extension}>
              <span className="ap-kept-words"><strong>{hit.name}</strong> <code>{hit.extension}</code><span className="ap-hint">{hit.about}</span></span>
              <button type="button" className="ap-btn" disabled={!!busy} aria-label={t.look(hit.name)} onClick={() => void fetchOne(hit.extension)}>{t.lookWord}</button>
            </li>
          ))}
        </ul>
      ) : null}
      {found ? <Result key={found.themes.map((one) => one.id).join()} found={found} api={api} t={t} lang={lang} preview={preview} act={change} busy={busy === 'changing'} onClose={() => { setFound(null); setSaid(null); }} /> : null}
      {installed.length ? (
        <>
          <h4 className="ap-section-title">{t.kept}</h4>
          <ul className="ap-kept" role="list">
            {installed.map((theme) => (
              <li key={theme.id}>
                <span className="ap-kept-words"><strong>{theme.name}</strong>
                  <span className="ap-hint">{t.from(theme.from!)}. {theme.from!.licence ? `${t.licence(theme.from!.licence)}.` : ''} {theme.usable ? '' : t.hard}</span></span>
                {asking === theme.id ? (
                  <span className="ap-own-acts"><span>{t.removeAsk(theme.name)}</span>
                    <button type="button" className="n-btn n-btn--danger n-btn--sm" disabled={!!busy} onClick={() => change(async () => { await api.removeTheme!(theme.id); if (live.current) setAsking(''); return t.removed(theme.name); })}>{t.removeYes}</button>
                    <button type="button" className="ap-btn" onClick={() => setAsking('')}>{t.keep}</button></span>
                ) : <button type="button" className="ap-btn" disabled={!!busy} aria-label={t.removeName(theme.name)} onClick={() => setAsking(theme.id)}>{t.remove}</button>}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}
