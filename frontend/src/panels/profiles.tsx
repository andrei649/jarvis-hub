/* H155 — switch between this computer's profiles and manage their jobs, skills and sessions.

   The hub this page was opened on answers for its own profile through its usual routes. Every
   other profile is asked through a fixed list of operations (agents/core/profile_relay.py);
   that profile's hub decides with its own owner key, approvals and audit. The key typed here
   lives in this component only: it is never stored, and it is gone when the page closes.
   Each profile gets its own component instance, so a late answer about the profile chosen
   before never appears under another name. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetchOnce } from '../api/client';
import { readDemoMode } from '../demo-mode';
import { hasDesktopBridge } from '../desktop';
import { decisionsHref } from '../docket/links';
import { defineStrings, fmt, langOf, pick, type Lang } from '../frame/strings';
import { validProfiles, type Profile, type Profiles } from '../frame/ProfilePicker';
import { Card, Row, Tag, inpS, note } from '../panel-kit';
import { useAppearanceContext } from '../theme/appearance-context';
import { showStamp } from '../clock';

export const PROFILES_PATH = '/api/admin/local-profiles';

export const PROFILES_STRINGS = defineStrings({
  en: {
    title: 'PROFILES', demo: 'Profiles are unavailable in demo mode.', loading: 'Loading…',
    choose: 'Profile to manage', managing: 'You are managing: {name}', here: 'this tab’s profile',
    signedIn: 'This tab is signed in to {name}. Changes below are made in {name} only.',
    elsewhere: 'This tab stays signed in to {active}. Changes below are made in {name} only.',
    stopped: 'not running or not answering', truncated: 'Only some profiles are listed.',
    denied: 'Profiles need the owner of this hub, on this computer. Sign in as owner or check the admin token.',
    failed: 'The profile list could not be loaded. Refresh to try again.',
    notRunning: '{name} is not running, or did not answer in time, so its jobs, skills and sessions cannot be read. Refresh to ask again.',
    start: 'If it is stopped, start it from the Nerva checkout, then refresh:', startDefault: 'If it is stopped, start the default hub as you usually do, then refresh.',
    refresh: 'Refresh', open: 'Open {name} in its own tab', keyAsk: '{name} asks for its own owner key.',
    keyWrong: '{name} did not accept this owner key.', key: 'Owner key of {name}', use: 'Use this key', forget: 'Forget the key',
    keyNote: 'The key goes to {name} only. It is kept until you leave this page and is not stored.',
    jobs: 'Jobs', skills: 'Skills', sessions: 'Sessions', none: 'None.',
    pause: 'Pause', resume: 'Resume', run: 'Run now', remove: 'Delete', on: 'on', paused: 'paused', done: 'done',
    off: 'off', essential: 'always on', offOn: 'off on {channels}', switchOn: 'Switch on', switchOff: 'Switch off',
    archive: 'Archive', unarchive: 'Unarchive', rename: 'Rename', save: 'Save', cancel: 'Cancel', newTitle: 'New title of {title}',
    archived: 'Show archived sessions', more: 'Show more sessions', untitled: 'Untitled',
    schedulerDown: 'The scheduler of {name} is not running: no job will start by itself.',
    askDelete: 'Delete the job “{title}” of {name}? This cannot be undone.',
    changed: '{name}: {title} · {action} done.', queued: '{name}: {title} is queued to run.',
    pending: '{name}: switching {title} on waits for your approval in {name}.', approve: 'Open the approval',
    refused: '{name}: {title} · {action} refused: {why}', unknown: '{name}: {title} · {action} was not confirmed. It may have happened: check the refreshed list.',
    noApproval: 'switching a skill on needs your approval, and {name} runs without the Action Kernel that asks for it. Start {name} with JARVIS_ACTION_KERNEL=1',
    unread: '{area} of {name} could not be read: {why}',
    copy: '{label}: the desktop app does not open other profiles. Copy the address into a browser on this computer:',
  },
  ro: {
    title: 'PROFILURI', demo: 'Profilurile nu sunt disponibile în modul demonstrativ.', loading: 'Se încarcă…',
    choose: 'Profilul de gestionat', managing: 'Gestionezi: {name}', here: 'profilul acestei file',
    signedIn: 'Această filă este autentificată în {name}. Modificările de mai jos se fac doar în {name}.',
    elsewhere: 'Această filă rămâne autentificată în {active}. Modificările de mai jos se fac doar în {name}.',
    stopped: 'oprit sau nu răspunde', truncated: 'Sunt afișate doar unele profiluri.',
    denied: 'Profilurile cer proprietarul acestui hub, pe acest calculator. Autentifică-te ca proprietar sau verifică tokenul de administrator.',
    failed: 'Lista profilurilor nu a putut fi încărcată. Actualizează pentru a încerca din nou.',
    notRunning: '{name} este oprit sau nu a răspuns la timp, deci sarcinile, abilitățile și sesiunile lui nu pot fi citite. Actualizează pentru a întreba din nou.',
    start: 'Dacă este oprit, pornește-l din directorul Nerva, apoi actualizează:', startDefault: 'Dacă este oprit, pornește hubul implicit ca de obicei, apoi actualizează.',
    refresh: 'Actualizează', open: 'Deschide {name} în fila lui', keyAsk: '{name} cere propria cheie de proprietar.',
    keyWrong: '{name} nu a acceptat această cheie de proprietar.', key: 'Cheia de proprietar pentru {name}', use: 'Folosește cheia', forget: 'Uită cheia',
    keyNote: 'Cheia ajunge doar la {name}. Se păstrează până părăsești pagina și nu este salvată.',
    jobs: 'Sarcini', skills: 'Abilități', sessions: 'Sesiuni', none: 'Nimic.',
    pause: 'Pune pe pauză', resume: 'Reia', run: 'Rulează acum', remove: 'Șterge', on: 'activă', paused: 'în pauză', done: 'încheiată',
    off: 'oprită', essential: 'mereu activă', offOn: 'oprită pe {channels}', switchOn: 'Activează', switchOff: 'Dezactivează',
    archive: 'Arhivează', unarchive: 'Dezarhivează', rename: 'Redenumește', save: 'Salvează', cancel: 'Renunță', newTitle: 'Titlu nou pentru {title}',
    archived: 'Arată sesiunile arhivate', more: 'Arată mai multe sesiuni', untitled: 'Fără titlu',
    schedulerDown: 'Planificatorul din {name} nu rulează: nicio sarcină nu va porni singură.',
    askDelete: 'Ștergi sarcina „{title}” din {name}? Nu poate fi anulat.',
    changed: '{name}: {title} · {action}: făcut.', queued: '{name}: {title} așteaptă să ruleze.',
    pending: '{name}: activarea pentru {title} așteaptă aprobarea ta în {name}.', approve: 'Deschide aprobarea',
    refused: '{name}: {title} · {action}, refuzat: {why}', unknown: '{name}: {title} · {action} nu a fost confirmat. E posibil să se fi făcut: verifică lista actualizată.',
    noApproval: 'activarea unei abilități cere aprobarea ta, iar {name} rulează fără Action Kernel, care o cere. Pornește {name} cu JARVIS_ACTION_KERNEL=1',
    unread: '{area} din {name}: citirea a eșuat: {why}',
    copy: '{label}: aplicația desktop nu deschide alte profiluri. Copiază adresa într-un browser de pe acest calculator:',
  },
});

type Area = 'jobs' | 'skills' | 'sessions';
type Fields = { id?: string; request?: string; skill?: string; enabled?: boolean; title?: string };
type Body = Record<string, any>;
/** `status` is the managed profile's own; `code` is set when this hub got no answer from it. */
type Answer = { status: number; body: Body; code?: string };
type Ask = (area: Area, action?: string, fields?: Fields, query?: string) => Promise<Answer>;
type Notice = { text: string; href?: string; bad?: boolean };

const record = (value: unknown): value is Body => !!value && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const rows = (value: unknown): Body[] => (Array.isArray(value) ? value.filter(record) : []);

/* The same operations on this hub's own routes. The other profiles' list is the relay's. */
const OWN_READ: Record<Area, string> = { jobs: '/api/jobs', skills: '/skills', sessions: '/sessions/page' };
function ownChange(area: Area, action: string, f: Fields): { method: 'POST' | 'PATCH' | 'DELETE'; path: string; body?: unknown } {
  const id = encodeURIComponent(f.id || '');
  if (area === 'skills') return { method: 'POST', path: '/api/skills/switch', body: { skill: f.skill, enabled: f.enabled } };
  if (area === 'jobs') return action === 'delete' ? { method: 'DELETE', path: `/api/jobs/${id}` } : { method: 'POST', path: `/api/jobs/${id}/${action}` };
  return action === 'rename' ? { method: 'PATCH', path: `/sessions/${id}/title`, body: { title: f.title } }
    : { method: 'POST', path: `/sessions/${id}/${action}` };
}

async function read(response: Response): Promise<Body> {
  try { const body: unknown = await response.json(); return record(body) ? body : {}; } catch { return {}; }
}

/** Ask one profile: this hub's own routes for its own profile, the relay for another. */
export function asker(name: string, own: boolean, key: () => string): Ask {
  return async (area, action, fields = {}, query = '') => {
    const lost: Answer = { status: 0, body: {}, code: action ? 'outcome_unknown' : 'profile_unavailable' };
    if (own) {
      const call = action ? ownChange(area, action, fields) : null;
      try {
        const response = await apiFetchOnce(call ? call.path : OWN_READ[area] + query, { admin: true, method: call?.method, body: call?.body,
          headers: fields.request ? { 'Idempotency-Key': fields.request } : undefined });
        return { status: response.status, body: await read(response) };
      } catch { return lost; }
    }
    const secret = key();
    const path = action ? `/api/admin/local-profiles/${encodeURIComponent(name)}/${area}/${action}`
      : `/api/admin/local-profiles/${encodeURIComponent(name)}/${area}`;
    try {
      const response = await apiFetchOnce(action ? path : path + query, {
        admin: true, headers: secret ? { 'X-Profile-Token': secret } : undefined,
        ...(action ? { method: 'POST' as const, body: fields } : {}) });
      const body = await read(response);
      if (!response.ok) return { status: 0, body, code: text(body.error) || (response.status === 401 || response.status === 403 ? 'denied' : 'profile_unavailable') };
      return body.profile === name && Number.isInteger(body.status) && record(body.body)
        ? { status: body.status, body: body.body } : lost;
    } catch { return lost; }
  };
}

const fine = (answer: Answer) => !answer.code && answer.status >= 200 && answer.status < 300;
const why = (answer: Answer) => {
  const body = answer.body;
  const own = [body.message, body.detail, body.error, body.reason].find((v) => typeof v === 'string' && v.trim());
  return own || answer.code || String(answer.status);
};

export function ProfilesPanel() {
  const appearance = useAppearanceContext();
  const lang = langOf(appearance?.preferences?.lang || (typeof document !== 'undefined' ? document.documentElement.lang : ''));
  const s = pick(PROFILES_STRINGS, lang);
  const demo = typeof window !== 'undefined' && readDemoMode(window.location.search);
  const [list, setList] = useState<Profiles | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'denied' | 'failed'>('loading');
  const [chosen, setChosen] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [round, setRound] = useState(0);
  const keys = useRef(new Map<string, string>());
  const latest = useRef(0);

  const refresh = useCallback(async () => {
    const mine = ++latest.current;
    let next: Profiles | null = null, failed: 'denied' | 'failed' = 'failed';
    try {
      const response = await apiFetchOnce(PROFILES_PATH, { admin: true });
      const body: unknown = response.ok ? await response.json() : null;
      if (validProfiles(body)) next = body;
      else if (response.status === 401 || response.status === 403) failed = 'denied';
    } catch { /* shown as failed */ }
    if (mine !== latest.current) return;
    setList(next); setState(next ? 'ready' : failed); setRound((n) => n + 1);
  }, []);
  useEffect(() => { if (!demo) void refresh(); }, [demo, refresh]);

  if (demo) return <Card title={s.title}><p>{s.demo}</p></Card>;
  const active = list?.active || '';
  const profile = list?.profiles.find((p) => p.name === (chosen ?? active));
  return <Card title={s.title} live={list ? 'live' : undefined} onReload={() => void refresh()}>
    {state === 'loading' && <p role="status">{s.loading}</p>}
    {(state === 'denied' || state === 'failed') && <p role="alert">{state === 'denied' ? s.denied : s.failed}</p>}
    {list && <>
      <label style={{ display: 'flex', gap: 'var(--n-s-2)', alignItems: 'center', flexWrap: 'wrap' }}>{s.choose}
        <select style={inpS} value={profile?.name ?? ''} onChange={(ev) => { setNotice(null); setChosen(ev.target.value); }}>
          {!profile && <option value="">{chosen ?? active}</option>}
          {list.profiles.map((p) => <option key={p.name} value={p.name}>
            {p.name}{p.name === active ? ` · ${s.here}` : p.origin === null ? ` · ${s.stopped}` : ''}</option>)}
        </select>
      </label>
      {list.truncated && <p>{s.truncated}</p>}
      {profile && <div role="status" aria-live="polite" style={{ margin: 'var(--n-s-3) 0', padding: 'var(--n-s-3)', border: '1px solid var(--n-rule-field)' }}>
        <strong>{fmt(s.managing, { name: profile.name })}</strong>
        <div style={note}>{fmt(profile.name === active ? s.signedIn : s.elsewhere, { name: profile.name, active })}</div>
      </div>}
      {notice && <p role={notice.bad ? 'alert' : 'status'}>{notice.text}{notice.href && <>{' '}
        <Leave s={s} href={notice.href} label={s.approve} /></>}</p>}
      {profile && (profile.name === active || profile.origin
        ? <Managed key={profile.name} lang={lang} profile={profile} own={profile.name === active} round={round} keys={keys.current} say={setNotice} />
        : <div><p>{fmt(s.notRunning, { name: profile.name })}</p>
          {profile.name === 'default' ? <p>{s.startDefault}</p>
            : <p>{s.start}<br /><code>python scripts/nerva.py profile start {profile.name} --port 8123</code></p>}
        </div>)}
    </>}
  </Card>;
}

/** A link to a page of this or another profile's hub. The desktop app refuses new windows and every
 *  address but this hub's (desktop/src-tauri/src/policy.rs), so there another profile's is text. */
function Leave({ s, href, label }: { s: { copy: string }; href: string; label: string }) {
  if (!hasDesktopBridge()) return <a href={href} target="_blank" rel="noopener noreferrer">{label}</a>;
  return href.startsWith('/') ? <a href={href}>{label}</a>
    : <span>{fmt(s.copy, { label })} <code>{href}</code></span>;
}

function Managed({ lang, profile, own, round, keys, say }: { lang: Lang; profile: Profile; own: boolean; round: number;
  keys: Map<string, string>; say: (notice: Notice | null) => void }) {
  const s = pick(PROFILES_STRINGS, lang);
  const { name, origin } = profile;
  const [turn, setTurn] = useState(0);
  const [locked, setLocked] = useState<'' | 'key' | 'owner'>('');
  const [draft, setDraft] = useState('');
  const [archived, setArchived] = useState(false);
  const [busy, setBusy] = useState(false);
  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
  const ask = React.useMemo(() => asker(name, own, () => keys.get(name) || ''), [name, own, keys]);
  const lock = useCallback((by: 'key' | 'owner') => setLocked(by), []);
  const stamp = `${round}:${turn}`;
  useEffect(() => { setLocked(''); }, [round]);     // the list was read again: so is this profile
  const jobs = useArea(ask, 'jobs', '', stamp, own, lock);
  const skills = useArea(ask, 'skills', '', stamp, own, lock);
  const sessions = useArea(ask, 'sessions', `?archived=${archived}`, stamp, own, lock);
  const reload = () => { setLocked(''); setTurn((n) => n + 1); };
  const setKey = (value: string) => { if (value) keys.set(name, value); else keys.delete(name); setDraft(''); reload(); };

  const act = async (area: Area, action: string, label: string, title: string, fields: Fields) => {
    setBusy(true); say(null);
    const answer = await ask(area, action, fields);
    const words = { name, title, action: label };
    if (answer.code === 'outcome_unknown') say({ text: fmt(s.unknown, words), bad: true });
    else if (!fine(answer)) say({ bad: true, text: fmt(s.refused, { ...words,
      why: answer.body.reason === 'approval_unavailable' ? fmt(s.noApproval, { name }) : why(answer) }) });
    else if (area === 'skills' && answer.body.status === 'pending') {
      const task = String(answer.body.task_id);
      say({ text: fmt(s.pending, words), href: own ? decisionsHref(task) : `${origin}/v2/console/decision-inbox?card=${encodeURIComponent(task)}` });
    } else say({ text: fmt(action === 'run' ? s.queued : s.changed, words) });
    setBusy(false); setRenaming(null); reload();
  };
  const button = (label: string, title: string, run: () => void) => <button type="button" className="tool-btn" disabled={busy}
    aria-label={`${label}: ${title}`} onClick={run}>{label}</button>;
  const failure = (area: Area, answer: Answer | null) => answer && !fine(answer)
    && <p role="alert">{fmt(s.unread, { area: s[area], name, why: why(answer) })}</p>;

  const jobRows = rows(jobs.answer?.body.jobs);
  const skillMap = record(skills.answer?.body.skills) ? skills.answer!.body.skills as Body : {};
  const skillRows = Object.keys(skillMap).filter((n) => record(skillMap[n])).sort((a, b) => a.localeCompare(b));
  return <div>
    <Row>
      <button type="button" className="tool-btn" onClick={reload}>{s.refresh}</button>
      {!own && origin && <Leave s={s} href={`${origin}/v2/chat`} label={fmt(s.open, { name })} />}
      {!own && !locked && keys.has(name) && <button type="button" className="tool-btn" onClick={() => setKey('')}>{s.forget}</button>}
    </Row>
    {locked === 'owner' && <p role="alert">{s.denied}</p>}
    {locked === 'key' && <form onSubmit={(ev) => { ev.preventDefault(); if (draft.trim()) setKey(draft.trim()); }}>
      <p role="alert">{fmt(keys.has(name) ? s.keyWrong : s.keyAsk, { name })}</p>
      <input type="password" autoComplete="off" spellCheck={false} style={inpS} maxLength={512} value={draft}
        aria-label={fmt(s.key, { name })} onChange={(ev) => setDraft(ev.target.value)} />{' '}
      <button type="submit" className="tool-btn" disabled={!draft.trim()}>{s.use}</button>
      <p style={note}>{fmt(s.keyNote, { name })}</p>
    </form>}
    {!locked && <>
      <section aria-label={s.jobs}><h3>{s.jobs}</h3>
        {jobs.loading && !jobs.answer && <p role="status">{s.loading}</p>}{failure('jobs', jobs.answer)}
        {jobs.answer?.body.scheduler?.alive === false && <p>{fmt(s.schedulerDown, { name })}</p>}
        {jobs.answer && fine(jobs.answer) && jobRows.length === 0 && <p>{s.none}</p>}
        {jobRows.map((job) => {
          const id = text(job.id), title = text(job.name) || id;
          const over = job.attempts >= (job.one_shot === true ? 1 : Number(job.options?.repeat) || Infinity);
          const live = job.enabled === true && !job.paused_reason;     // a pause keeps the job enabled
          return <Row key={id}><strong>{title}</strong><span style={note}>{text(job.schedule_text)}</span>
            <Tag c={live && !over ? 'var(--green)' : 'var(--amber)'}>{over ? s.done : live ? s.on : s.paused}</Tag>
            {text(job.paused_reason) && <span style={note}>{job.paused_reason}</span>}
            {!over && button(live ? s.pause : s.resume, title, () => void act('jobs', live ? 'pause' : 'resume', live ? s.pause : s.resume, title, { id }))}
            {button(s.run, title, () => void act('jobs', 'run', s.run, title, { id, request: crypto.randomUUID() }))}
            {button(s.remove, title, () => { if (window.confirm(fmt(s.askDelete, { title, name }))) void act('jobs', 'delete', s.remove, title, { id }); })}
          </Row>;
        })}
      </section>
      <section aria-label={s.skills}><h3>{s.skills}</h3>
        {skills.loading && !skills.answer && <p role="status">{s.loading}</p>}{failure('skills', skills.answer)}
        {skills.answer && fine(skills.answer) && skillRows.length === 0 && <p>{s.none}</p>}
        {skillRows.map((key) => {
          const skill = skillMap[key], off = skill.disabled === true;
          const channels = Array.isArray(skill.disabled_channels) ? skill.disabled_channels.join(', ') : '';
          const label = off ? s.switchOn : s.switchOff;
          return <Row key={key}><strong>{key}</strong><Tag c={off ? 'var(--amber)' : 'var(--green)'}>{skill.essential ? s.essential : off ? s.off : s.on}</Tag>
            {!off && channels && <span style={note}>{fmt(s.offOn, { channels })}</span>}
            <span style={{ ...note, flex: 1 }}>{text(skill.description)}</span>
            {!skill.essential && button(label, key, () => void act('skills', 'switch', label, key, { skill: text(skill.name) || key, enabled: off }))}
          </Row>;
        })}
      </section>
      <section aria-label={s.sessions}><h3>{s.sessions}</h3>
        <label><input type="checkbox" checked={archived} onChange={(ev) => setArchived(ev.target.checked)} /> {s.archived}</label>
        {sessions.loading && !sessions.answer && <p role="status">{s.loading}</p>}{failure('sessions', sessions.answer)}
        {sessions.answer && fine(sessions.answer) && sessions.rows.length === 0 && <p>{s.none}</p>}
        {sessions.rows.map((row) => {
          const id = text(row.id), title = text(row.title) || `${s.untitled} · ${id}`;
          const label = archived ? s.unarchive : s.archive;
          return <Row key={id}>{renaming?.id === id
            ? <form style={{ display: 'flex', gap: 'var(--n-s-2)' }} onSubmit={(ev) => { ev.preventDefault();
                if (renaming.title.trim()) void act('sessions', 'rename', s.rename, title, { id, title: renaming.title.trim() }); }}>
                <input style={inpS} maxLength={100} value={renaming.title} aria-label={fmt(s.newTitle, { title })}
                  onChange={(ev) => setRenaming({ id, title: ev.target.value })} />
                <button type="submit" className="tool-btn" disabled={busy || !renaming.title.trim()}>{s.save}</button>
                <button type="button" className="tool-btn" onClick={() => setRenaming(null)}>{s.cancel}</button>
              </form>
            : <><strong>{title}</strong><span style={note}>{showStamp(text(row.started_at))}</span>
              {button(s.rename, title, () => setRenaming({ id, title: text(row.title) }))}
              {button(label, title, () => void act('sessions', archived ? 'unarchive' : 'archive', label, title, { id }))}</>}
          </Row>;
        })}
        {sessions.next && <button type="button" className="tool-btn" disabled={sessions.loading} onClick={sessions.more}>{s.more}</button>}
      </section>
    </>}
  </div>;
}

/** One list of the managed profile, read again when `stamp` or `query` changes. An answer to an
 *  earlier read is dropped. `lock` is called when that profile, or this
 *  hub (`owner`), asks for its owner. */
function useArea(ask: Ask, area: Area, query: string, stamp: string, own: boolean, lock: (by: 'key' | 'owner') => void) {
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [list, setList] = useState<Body[]>([]);
  const [next, setNext] = useState('');
  const [loading, setLoading] = useState(true);
  const latest = useRef(0);
  const load = useCallback(async (cursor: string) => {
    const mine = ++latest.current;
    setLoading(true);
    const got = await ask(area, undefined, {}, cursor ? `${query}&cursor=${encodeURIComponent(cursor)}` : query);
    if (mine !== latest.current) return;
    setLoading(false);
    if (got.status === 401 || got.status === 403 || got.code === 'denied') lock(own || got.code ? 'owner' : 'key');
    setAnswer(got);
    const page = fine(got) ? rows(got.body.sessions) : [];
    setList((old) => (cursor ? [...old, ...page.filter((row) => !old.some((had) => had.id === row.id))] : page));
    setNext(fine(got) ? text(got.body.next_cursor) : '');
  }, [ask, area, query, own, lock]);
  useEffect(() => { setAnswer(null); setList([]); setNext(''); }, [query]);
  useEffect(() => { void load(''); return () => { latest.current++; }; }, [load, stamp]);
  return { answer, rows: list, next, loading, more: () => void load(next) };
}
