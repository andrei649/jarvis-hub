/* Settings → Personalisation → Your own theme (H134).

   A theme starts from one of Nerva's looks and changes its colours, its typefaces and its corners.
   Everything offered here comes from the hub (`catalogue`), which also judges the result when it is
   saved: this form only collects values and says which of them the hub refused. The draft is drawn in
   the same miniature as the theme cards; its colours are the one place of this page where a style is
   written on an element, because they are the owner's data and exist in no stylesheet. */
import React, { useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { apiGet } from '../api/client';
import { defineCatalog, type Lang } from '../frame/strings';
import type { AppearanceApi } from '../theme/appearance-context';
import { themeById, type Scheme } from '../theme/registry';

const SCHEMES: readonly Scheme[] = ['dark', 'light'];
const HEX = /^#[0-9a-f]{6}$/i;
/** A theme file is a few kilobytes; anything larger is another file. */
const FILE_LIMIT = 64 * 1024;

type Colours = Partial<Record<Scheme, Record<string, string>>>;
export interface ThemeDraft { name: string; base: string; colours: Colours; fonts: Record<string, string>; shape: string }
interface Problem { kind: string; field?: string; scheme?: Scheme; role?: string; on?: string; ratio?: number; needs?: number }
interface Catalogue {
  name_limit: number;
  roles: string[];
  bases: Record<string, Record<Scheme, Record<string, string>>>;
  fonts: { id: string; category: 'sans' | 'serif' | 'mono'; name: string; stack: string }[];
  font_uses: Record<string, string[]>;
  shapes: Record<string, Record<string, string>>;
}
interface Answer { theme: (ThemeDraft & { id: string }) | null; problems: Problem[]; catalogue: Catalogue }

/** The roles as the form groups them; every role the hub offers is in one group. */
const GROUPS: readonly [keyof Copy['groups'], readonly string[]][] = [
  ['grounds', ['bg', 'bg-2', 'bg-3', 'sheet', 'sheet-2', 'field-bg']],
  ['words', ['text', 'text-2', 'text-3']],
  ['lines', ['rule', 'rule-2', 'rule-field', 'rule-heavy']],
  ['marks', ['emph', 'emph-wash', 'primary', 'on-primary', 'focus', 'selection']],
];

interface Copy {
  title: string; hint: string; make: string; edit: string; mine: string;
  name: string; base: string; scheme: string; schemes: Record<Scheme, string>;
  groups: Record<'grounds' | 'words' | 'lines' | 'marks', string>;
  roles: Record<string, string>;
  fonts: Record<string, string>; ofLook: string; categories: Record<'sans' | 'serif' | 'mono', string>;
  shape: string; shapes: Record<string, string>;
  fixed: string; back: (role: string) => string;
  save: string; saving: string; cancel: string; remove: string; removeAsk: string; removeYes: string;
  toFile: string; fromFile: string; fileUnread: string; fileLeft: (names: string) => string;
  saved: string; savedHidden: string; loading: string; unread: string; again: string; failed: string; elsewhere: string;
  refused: string; notInUse: string; contrast: (role: string, on: string, ratio: string, needs: string) => string;
  alike: (role: string, on: string) => string; value: (field: string) => string;
}

const COPY = defineCatalog<Copy, Lang>({
  en: {
    title: 'Your own theme',
    hint: 'Start from a theme and change its colours, typefaces and corners. The hub keeps it, so every browser that opens this Nerva shows it.',
    make: 'Make a theme', edit: 'Edit your theme', mine: 'Your theme',
    name: 'Name', base: 'Start from', scheme: 'Colours for', schemes: { dark: 'Dark', light: 'Light' },
    groups: { grounds: 'Grounds', words: 'Words', lines: 'Lines', marks: 'Marks and buttons' },
    roles: {
      bg: 'Page', 'bg-2': 'Quiet ground', 'bg-3': 'Pressed ground', sheet: 'Sheet', 'sheet-2': 'Sheet on a sheet', 'field-bg': 'Field',
      text: 'Words', 'text-2': 'Secondary words', 'text-3': 'Labels',
      rule: 'Fine line', 'rule-2': 'Line', 'rule-field': 'Edge of a field', 'rule-heavy': 'Heavy line',
      emph: 'Current item', 'emph-wash': 'Ground of the current item', primary: 'Button', 'on-primary': 'Words on a button',
      focus: 'Keyboard focus', selection: 'Selected words',
      accent: 'the signature colour', 'accent-text': 'Signature words', 'accent-wash': 'signature ground', stop: 'the stop',
      ok: 'State: good', warn: 'State: warning', bad: 'State: bad', info: 'State: information', cloud: 'State: cloud',
      'ok-wash': 'ground of a good state', 'warn-wash': 'ground of a warning', 'bad-wash': 'ground of a bad state',
    },
    fonts: { ui: 'Controls and menus', text: 'Replies and reading', title: 'Titles' },
    ofLook: 'As in the theme', categories: { sans: 'Sans', serif: 'Serif', mono: 'Mono' },
    shape: 'Corners', shapes: { theme: 'As in the theme', square: 'Square', soft: 'Soft', round: 'Round' },
    fixed: 'The colours of a signature, of the stop and of the states stay those of the theme you start from, so a request for approval always looks like one.',
    back: (role) => `Back to the theme’s colour: ${role}`,
    save: 'Save and use', saving: 'Saving…', cancel: 'Close', remove: 'Delete this theme', removeAsk: 'Delete this theme for good?', removeYes: 'Delete it',
    toFile: 'Save to a file', fromFile: 'Open a file', fileUnread: 'This file holds no Nerva theme.',
    fileLeft: (names) => `Left out, because this Nerva does not know it: ${names}.`,
    saved: 'Saved. Your theme is in use.', savedHidden: 'Saved, but not shown: the administrator of this hub has fixed the look.',
    loading: 'Reading your theme…', unread: 'The hub did not answer, so your theme cannot be edited now.', again: 'Try again',
    failed: 'Not saved: the hub did not answer. Your changes are still here.',
    elsewhere: 'Not saved: your theme was changed in another window. Close this form and open it again to continue from that one.',
    refused: 'Not saved yet. Change these first:', notInUse: 'This theme is kept but not in use, since an update made some of it hard to read. Change these:',
    contrast: (role, on, ratio, needs) => `${role} on ${on}: contrast ${ratio}, at least ${needs} is needed.`,
    alike: (role, on) => `${role} looks too much like ${on}.`, value: (field) => `Not a value a theme can have: ${field}.`,
  },
  ro: {
    title: 'Tema ta',
    hint: 'Pornește de la o temă și schimbă-i culorile, fonturile și colțurile. Hubul o păstrează, așa că apare în orice browser care deschide acest Nerva.',
    make: 'Fă o temă', edit: 'Editează tema ta', mine: 'Tema ta',
    name: 'Nume', base: 'Pornește de la', scheme: 'Culori pentru', schemes: { dark: 'Întunecată', light: 'Luminoasă' },
    groups: { grounds: 'Fonduri', words: 'Cuvinte', lines: 'Linii', marks: 'Semne și butoane' },
    roles: {
      bg: 'Pagină', 'bg-2': 'Fond discret', 'bg-3': 'Fond apăsat', sheet: 'Foaie', 'sheet-2': 'Foaie pe o foaie', 'field-bg': 'Câmp',
      text: 'Cuvinte', 'text-2': 'Cuvinte secundare', 'text-3': 'Etichete',
      rule: 'Linie fină', 'rule-2': 'Linie', 'rule-field': 'Marginea unui câmp', 'rule-heavy': 'Linie groasă',
      emph: 'Elementul curent', 'emph-wash': 'Fondul elementului curent', primary: 'Buton', 'on-primary': 'Cuvinte pe un buton',
      focus: 'Focalizare de la tastatură', selection: 'Cuvinte selectate',
      accent: 'culoarea semnăturii', 'accent-text': 'Cuvintele semnăturii', 'accent-wash': 'fondul semnăturii', stop: 'oprirea',
      ok: 'Stare: bine', warn: 'Stare: atenție', bad: 'Stare: rău', info: 'Stare: informație', cloud: 'Stare: cloud',
      'ok-wash': 'fondul unei stări bune', 'warn-wash': 'fondul unui avertisment', 'bad-wash': 'fondul unei stări rele',
    },
    fonts: { ui: 'Butoane și meniuri', text: 'Răspunsuri și citit', title: 'Titluri' },
    ofLook: 'Ca în temă', categories: { sans: 'Sans', serif: 'Serif', mono: 'Mono' },
    shape: 'Colțuri', shapes: { theme: 'Ca în temă', square: 'Drepte', soft: 'Line', round: 'Rotunde' },
    fixed: 'Culorile semnăturii, ale opririi și ale stărilor rămân cele ale temei de la care pornești, ca o cerere de aprobare să arate mereu ca una.',
    back: (role) => `Înapoi la culoarea temei: ${role}`,
    save: 'Salvează și folosește', saving: 'Se salvează…', cancel: 'Închide', remove: 'Șterge această temă', removeAsk: 'Ștergi definitiv această temă?', removeYes: 'Șterge-o',
    toFile: 'Salvează într-un fișier', fromFile: 'Deschide un fișier', fileUnread: 'Fișierul nu conține o temă Nerva.',
    fileLeft: (names) => `Lăsate deoparte, fiindcă acest Nerva nu le cunoaște: ${names}.`,
    saved: 'Salvată. Tema ta este folosită.', savedHidden: 'Salvată, dar nu apare: administratorul acestui hub a fixat aspectul.',
    loading: 'Se citește tema ta…', unread: 'Hubul nu a răspuns, așa că tema ta nu poate fi editată acum.', again: 'Încearcă din nou',
    failed: 'Nesalvată: hubul nu a răspuns. Schimbările tale sunt încă aici.',
    elsewhere: 'Nesalvată: tema ta a fost schimbată în altă fereastră. Închide formularul și deschide-l din nou ca să continui de la aceea.',
    refused: 'Încă nesalvată. Schimbă întâi acestea:', notInUse: 'Tema este păstrată, dar nu este folosită, fiindcă o actualizare a făcut o parte greu de citit. Schimbă acestea:',
    contrast: (role, on, ratio, needs) => `${role} pe ${on}: contrast ${ratio}, este nevoie de cel puțin ${needs}.`,
    alike: (role, on) => `${role} seamănă prea mult cu ${on}.`, value: (field) => `O temă nu poate avea această valoare: ${field}.`,
  },
});

export const ownThemeWords = (lang: Lang): Pick<Copy, 'mine' | 'roles'> => COPY[lang];

/** The colour a role shows: the draft's own, or the look's, following a role that points at another. */
export function shownColour(catalogue: Pick<Catalogue, 'bases'>, draft: Pick<ThemeDraft, 'base' | 'colours'>, scheme: Scheme, role: string): string {
  const all = { ...catalogue.bases[draft.base]?.[scheme], ...draft.colours[scheme] };
  let value = all[role] ?? '';
  for (let step = 0; value.startsWith('=') && step < 6; step++) value = all[value.slice(1)] ?? '';
  return value;
}

/** The draft as custom properties of the preview, by the same names the hub's stylesheet sets. */
function drawn(catalogue: Catalogue, draft: ThemeDraft, scheme: Scheme): CSSProperties {
  const style: Record<string, string> = {};
  for (const [role, colour] of Object.entries(draft.colours[scheme] ?? {})) style[`--n-${role}`] = colour;
  for (const [use, id] of Object.entries(draft.fonts)) {
    const font = catalogue.fonts.find((one) => one.id === id);
    if (font) for (const face of catalogue.font_uses[use] ?? []) style[`--n-font-${face}`] = font.stack;
  }
  for (const [name, value] of Object.entries(catalogue.shapes[draft.shape] ?? {})) style[`--n-${name}`] = value;
  return style as CSSProperties;
}

const has = (table: object, key: string): boolean => Object.prototype.hasOwnProperty.call(table, key);
const record = (value: unknown): Record<string, unknown> =>
  (value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {});

/** A theme read from a file: what this Nerva knows of it, and the names of what it does not.
 *  Null when it is not a theme at all. The hub still judges the result when it is saved. */
export function readThemeFile(text: string, catalogue: Catalogue): { draft: ThemeDraft; left: string[] } | null {
  let file: Record<string, unknown>;
  try { file = record(JSON.parse(text)); } catch { return null; }
  if (typeof file.name !== 'string' || typeof file.base !== 'string' || !has(catalogue.bases, file.base)) return null;
  const left = Object.keys(file).filter((key) => !['name', 'base', 'colours', 'fonts', 'shape'].includes(key));
  const draft: ThemeDraft = { name: file.name.slice(0, catalogue.name_limit), base: file.base, colours: {}, fonts: {}, shape: 'theme' };
  for (const [scheme, roles] of Object.entries(record(file.colours))) {
    for (const [role, colour] of Object.entries(record(roles))) {
      if ((scheme === 'dark' || scheme === 'light') && catalogue.roles.includes(role) && typeof colour === 'string' && HEX.test(colour)) {
        (draft.colours[scheme] ??= {})[role] = colour.toLowerCase();
      } else left.push(`${scheme}.${role}`);
    }
  }
  for (const [use, font] of Object.entries(record(file.fonts))) {
    if (has(catalogue.font_uses, use) && catalogue.fonts.some((one) => one.id === font)) draft.fonts[use] = String(font);
    else left.push(`fonts.${use}`);
  }
  if (typeof file.shape === 'string' && (file.shape === 'theme' || has(catalogue.shapes, file.shape))) draft.shape = file.shape;
  else if (file.shape !== undefined) left.push('shape');
  return { draft, left: left.map((name) => name.slice(0, 40)).slice(0, 12) };
}

function saveFile(draft: ThemeDraft) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(draft, null, 2) + '\n'], { type: 'application/json' }));
  link.download = 'nerva-theme.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 0);
}

function Problems({ lead, problems, t }: { lead: string; problems: readonly Problem[]; t: Copy }) {
  const name = (role?: string) => (role && t.roles[role]) || role || '';
  const words = (p: Problem) => {
    if (p.kind === 'value') return t.value(p.field ?? '');
    const scheme = p.scheme ? `${t.schemes[p.scheme]} · ` : '';
    return scheme + (p.kind === 'alike' ? t.alike(name(p.role), name(p.on)) : t.contrast(name(p.role), name(p.on), (p.ratio ?? 0).toFixed(2), String(p.needs ?? '')));
  };
  return (
    <div role="alert" className="ap-hint ap-reason">
      <p>{lead}</p>
      <ul>{problems.slice(0, 12).map((p, at) => <li key={at}>{words(p)}</li>)}</ul>
      {problems.length > 12 ? <p>+{problems.length - 12}</p> : null}
    </div>
  );
}

function Pick({ label, value, onChange, children }: { label: string; value: string; onChange: (value: string) => void; children: ReactNode }) {
  return (
    <label className="ap-pick">{label}
      <select className="n-field" value={value} onChange={(event) => onChange(event.target.value)}>{children}</select>
    </label>
  );
}

type Said = { kind: 'saved' | 'savedHidden' | 'failed' | 'elsewhere' | 'fileUnread' } | { kind: 'left'; names: string } | { kind: 'refused' | 'notInUse'; problems: Problem[] };

function Editor({ api, lang, scheme: shown, preview, onClose }: {
  api: AppearanceApi; lang: Lang; scheme: Scheme; preview: () => ReactNode; onClose: () => void;
}) {
  const t = COPY[lang];
  const [answer, setAnswer] = useState<Answer | 'failed' | null>(null);
  const [draft, setDraft] = useState<ThemeDraft | null>(null);
  const [scheme, setScheme] = useState<Scheme>(shown);
  const [said, setSaid] = useState<Said | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const live = useRef(true);
  const file = useRef<HTMLInputElement>(null);
  const fallback = themeById(api.theme?.base ?? api.preferences.look);

  const load = async () => {
    setAnswer(null);
    try {
      const found = await apiGet<Answer>('/api/preferences/appearance/theme');
      if (!live.current) return;
      const { id: _id, ...kept } = found.theme ?? { id: '', name: t.mine, base: fallback.family === 'nerva' ? fallback.id : 'ledger', colours: {}, fonts: {}, shape: 'theme' };
      setDraft(kept);
      setSaid(found.problems.length ? { kind: 'notInUse', problems: found.problems } : null);
      setAnswer(found);
    } catch { if (live.current) setAnswer('failed'); }
  };
  useEffect(() => { live.current = true; void load(); return () => { live.current = false; }; }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  if (answer === 'failed') return <p className="ap-hint ap-reason" role="alert">{t.unread} <button type="button" className="ap-btn" onClick={() => void load()}>{t.again}</button></p>;
  if (!answer || !draft) return <p className="ap-hint" role="status">{t.loading}</p>;
  const { catalogue } = answer;
  const change = (next: Partial<ThemeDraft>) => { setDraft({ ...draft, ...next }); if (said && said.kind !== 'refused' && said.kind !== 'notInUse') setSaid(null); };
  const colour = (role: string, value: string | null) => {
    const own = { ...draft.colours[scheme] };
    if (value === null) delete own[role]; else own[role] = value;
    change({ colours: { ...draft.colours, [scheme]: own } });
  };
  /** Runs one change on the hub and says how it ended; the draft stays whatever the answer. */
  const send = async (work: () => Promise<Said | null>) => {
    setBusy(true);
    try {
      const end = await work();
      if (live.current) setSaid(end);
    } catch (error) {
      const { status, body } = error as { status?: number; body?: { problems?: Problem[] } };
      if (live.current) setSaid(status === 422 && body?.problems ? { kind: 'refused', problems: body.problems } : { kind: status === 409 ? 'elsewhere' : 'failed' });
    } finally { if (live.current) setBusy(false); }
  };
  const save = () => send(async () => {
    const onScreen = await api.saveTheme!(draft, answer.theme?.id ?? null);
    // Its new id, for the next save. The theme is kept by now, so a failure here is not "Not saved".
    const kept = await apiGet<Answer>('/api/preferences/appearance/theme').catch(() => 'failed' as const);
    if (live.current) setAnswer(kept);
    return { kind: onScreen ? 'saved' : 'savedHidden' };
  });
  const remove = () => send(async () => { await api.deleteTheme!(answer.theme!.id); onClose(); return null; });
  const open = async (chosen: File | undefined) => {
    if (!chosen) return;
    const read = chosen.size <= FILE_LIMIT ? readThemeFile(await chosen.text(), catalogue) : null;
    if (!live.current) return;
    if (!read) { setSaid({ kind: 'fileUnread' }); return; }
    setDraft(read.draft);
    setSaid(read.left.length ? { kind: 'left', names: read.left.join(', ') } : null);
  };

  return (
    <form className="ap-own" onSubmit={(event) => { event.preventDefault(); if (!busy) void save(); }}>
      <div className="ap-own-top">
        <span className="ap-frame ap-own-preview">
          <span className="n-theme-scope ap-mini" data-look={draft.base} data-scheme={scheme} style={drawn(catalogue, draft, scheme)} aria-hidden="true">{preview()}</span>
        </span>
        <div className="ap-own-fields">
          <label className="ap-pick">{t.name}
            <input className="n-field" value={draft.name} maxLength={catalogue.name_limit} required onChange={(event) => change({ name: event.target.value })} />
          </label>
          <Pick label={t.base} value={draft.base} onChange={(base) => change({ base })}>
            {Object.keys(catalogue.bases).map((id) => <option key={id} value={id}>{themeById(id).name[lang]}</option>)}
          </Pick>
          <Pick label={t.shape} value={draft.shape} onChange={(shape) => change({ shape })}>
            {['theme', ...Object.keys(catalogue.shapes)].map((id) => <option key={id} value={id}>{t.shapes[id] ?? id}</option>)}
          </Pick>
          {Object.keys(catalogue.font_uses).map((use) => (
            <Pick key={use} label={t.fonts[use] ?? use} value={draft.fonts[use] ?? ''}
              onChange={(font) => { const { [use]: _old, ...rest } = draft.fonts; change({ fonts: font ? { ...rest, [use]: font } : rest }); }}>
              <option value="">{t.ofLook}</option>
              {(['sans', 'serif', 'mono'] as const).map((category) => (
                <optgroup key={category} label={t.categories[category]}>
                  {catalogue.fonts.filter((font) => font.category === category).map((font) => <option key={font.id} value={font.id}>{font.name}</option>)}
                </optgroup>
              ))}
            </Pick>
          ))}
        </div>
      </div>
      <Pick label={t.scheme} value={scheme} onChange={(value) => setScheme(value === 'light' ? 'light' : 'dark')}>
        {SCHEMES.map((id) => <option key={id} value={id}>{t.schemes[id]}</option>)}
      </Pick>
      <div className="ap-own-groups">
        {GROUPS.map(([group, roles]) => (
          <fieldset key={group} className="ap-own-group">
            <legend>{t.groups[group]}</legend>
            {roles.filter((role) => catalogue.roles.includes(role)).map((role) => {
              const value = shownColour(catalogue, draft, scheme, role);
              const own = draft.colours[scheme]?.[role] !== undefined;
              return (
                <div key={role} className="ap-own-role">
                  <label><input type="color" value={value} onChange={(event) => colour(role, event.target.value)} /> {t.roles[role] ?? role}</label>
                  <code>{value}</code>
                  {own ? <button type="button" className="ap-btn" aria-label={t.back(t.roles[role] ?? role)} title={t.back(t.roles[role] ?? role)} onClick={() => colour(role, null)}>↺</button> : null}
                </div>
              );
            })}
          </fieldset>
        ))}
      </div>
      <p className="ap-hint">{t.fixed}</p>
      {said?.kind === 'refused' || said?.kind === 'notInUse' ? <Problems lead={t[said.kind]} problems={said.problems} t={t} /> : null}
      <p role="status" className="ap-hint ap-reason">
        {said?.kind === 'left' ? t.fileLeft(said.names) : said && 'problems' in said ? '' : said ? t[said.kind] : ''}
      </p>
      <div className="ap-own-acts">
        <button type="submit" className="n-btn n-btn--primary" disabled={busy}>{busy ? t.saving : t.save}</button>
        <button type="button" className="ap-btn" onClick={() => saveFile(draft)}>{t.toFile}</button>
        <button type="button" className="ap-btn" onClick={() => file.current?.click()}>{t.fromFile}</button>
        <input ref={file} type="file" accept="application/json,.json" hidden aria-label={t.fromFile}
          onChange={(event) => { void open(event.target.files?.[0]); event.target.value = ''; }} />
        {answer.theme && !asking ? <button type="button" className="ap-btn" disabled={busy} onClick={() => setAsking(true)}>{t.remove}</button> : null}
        {answer.theme && asking ? <><span>{t.removeAsk}</span><button type="button" className="n-btn n-btn--danger n-btn--sm" disabled={busy} onClick={() => void remove()}>{t.removeYes}</button></> : null}
        <button type="button" className="ap-btn" onClick={onClose}>{t.cancel}</button>
      </div>
    </form>
  );
}

/** The section of the page: closed, it is one button. */
export function OwnThemeSection(props: { api: AppearanceApi; lang: Lang; scheme: Scheme; preview: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const t = useMemo(() => COPY[props.lang], [props.lang]);
  if (!props.api.saveTheme || !props.api.deleteTheme) return null;
  const made = props.api.themes ? props.api.themes.some((theme) => theme.made) : !!props.api.theme;
  return (
    <section className="ap-section" aria-labelledby={id} data-own-theme-editor="">
      <div className="ap-section-head"><h3 id={id} className="ap-section-title">{t.title}</h3></div>
      <p className="ap-hint">{t.hint}</p>
      {open ? <Editor {...props} onClose={() => setOpen(false)} />
        : <div><button type="button" className="ap-btn" onClick={() => setOpen(true)}>{made ? t.edit : t.make}</button></div>}
    </section>
  );
}
