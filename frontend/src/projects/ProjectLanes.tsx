/* H196 — the owner's projects in the side column of the chat page, with the lanes in their repositories.

     · GET  /api/projects · /api/projects/{id} · /api/git/repos
     · POST /api/projects · /api/projects/{id}/folders · …/archive · …/lanes · …/lanes/{name}/attach · …/lanes/{name}/remove
     · PATCH /api/projects/{id} · POST /api/git/worktrees/leave              (routers/projects.py, git_review.py)

   A lane is a second folder of a repository, on a branch of its own, begun at a branch the owner picks. A chat
   that is attached to it reads and changes files there from its next message on. The list is read when the
   owner opens it, and again when this window shows another chat or gets the focus back. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet, apiPatch, apiPost } from '../api/client';
import { chatHref } from '../chat-address';
import { showDate } from '../clock';
import type { Lang } from '../frame/strings';
import { inTwo } from '../page-lang';
import { refusalReason } from '../panel-kit';
import '../chat-task-dialog.css';
import './project-lanes.css';

type T = (en: string, ro: string) => string;
interface Folder { path: string; label: string; primary: boolean; git: boolean }
interface Project { id: string; name: string; stored: boolean; folders: Folder[]; refused: string }
interface Chat { id: string; title: string; state: string }
interface Lane { name: string; path: string; branch: string; kind: 'lane' | 'board' | 'sub_agent'; gone: boolean; begun: string;
  changed: number | null; commits: number | null; chats: Chat[] }
interface Branch { name: string; remote: boolean; current: boolean; at: number | null }
interface Repo { path: string; name: string; refused: string; current: string; base: string; branches: Branch[]; lanes: Lane[] }
interface Detail { project: Project; repos: Repo[]; without: { path: string; why: string }[] }
/** What removing a lane with its git-ignored files would do; `code` stands for exactly this list. */
interface Plan { files: string[]; files_total: number; bytes: number; caches: string[]; caches_total: number; code: string }
type Asked = { kind: 'project'; name?: string; folder?: string } | { kind: 'rename'; project: Project } | { kind: 'folder'; project: Project } | { kind: 'lane'; project: Project; repo: Repo };

const OPEN_KEY = 'nerva.projects.open';
const wasOpen = () => { try { return localStorage.getItem(OPEN_KEY) === '1'; } catch { return false; } };
const keepOpen = (open: boolean) => { try { localStorage.setItem(OPEN_KEY, open ? '1' : '0'); } catch { /* the list opens closed next time */ } };
const why = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error, 'no answer from the hub');
const enc = encodeURIComponent;
/** The choice "another tag or commit"; no branch can have a space in its name. */
const OTHER = 'another one';
/** The chat this window shows now; what was said about a chat stays true when another one is opened. */
const Shown = React.createContext('');

export function ProjectLanes({ lang, session }: { lang: Lang; /** The chat this window shows, '' before there is one. */ session: string }) {
  const t = inTwo(lang === 'ro');
  const [open, setOpen] = useState(wasOpen);
  const [found, setFound] = useState<{ projects: Project[]; board: boolean } | null>(null);
  const [shown, setShown] = useState('');
  const [detail, setDetail] = useState<Detail | null>(null);
  const [asked, setAsked] = useState<Asked | null>(null);
  const [busy, setBusy] = useState(false);
  const [bad, setBad] = useState('');
  const [good, setGood] = useState<React.ReactNode>('');
  /** Why the list could not be read; gone as soon as it can. */
  const [lost, setLost] = useState('');
  const round = useRef(0);

  const load = useCallback(async (project = shown) => {
    const mine = ++round.current;
    try {
      const list = await apiGet<{ projects: Project[]; board: boolean }>('/api/projects', { admin: true });
      if (mine !== round.current) return;
      setFound(list);
      // One project alone is shown at once; there is nothing to choose.
      const which = list.projects.some((each) => each.id === project) ? project : list.projects.length === 1 ? list.projects[0].id : '';
      const next = which ? await apiGet<Detail>(`/api/projects/${enc(which)}`, { admin: true }) : null;
      if (mine !== round.current) return;
      setShown(which); setDetail(next); setLost('');
    } catch (error) { if (mine === round.current) setLost(why(error)); }
  }, [shown]);
  const loadNow = useRef(load);
  loadNow.current = load;
  useEffect(() => {
    if (!open) return undefined;
    void loadNow.current();
    const again = () => void loadNow.current();
    window.addEventListener('focus', again);
    return () => { window.removeEventListener('focus', again); round.current += 1; };
  }, [open, session]);

  const work = async (what: () => Promise<React.ReactNode>) => {
    if (busy) return;
    setBusy(true); setBad(''); setGood('');
    try { setGood(await what()); } catch (error) { setBad(why(error)); }
    await load();
    setBusy(false);
  };
  const toggle = () => { setOpen(!open); keepOpen(!open); };
  const show = (project: Project) => { setBad(''); setGood(''); setDetail(null); setShown(project.id === shown ? '' : project.id);
    if (project.id !== shown) void load(project.id); };

  return <section className="n-projects" aria-label={t('Projects', 'Proiecte')}>
    <button type="button" className="n-toc-more n-projects__head" aria-expanded={open} onClick={toggle}>{t('Projects', 'Proiecte')}</button>
    {open && <div className="n-projects__body">
      {bad && <p role="alert">{bad}</p>}
      {lost && <p role="alert">{lost}</p>}
      {good && <p role="status"><Shown.Provider value={session}>{good}</Shown.Provider></p>}
      {!found && !lost && <p role="status">{t('Reading…', 'Se citește…')}</p>}
      {found && !found.projects.length && <p>{t('No project yet. A project is a folder of yours, usually a git repository.', 'Niciun proiect încă. Un proiect este un dosar al tău, de obicei un depozit git.')}</p>}
      <ul>{found?.projects.map((project) => <li key={project.id} className="n-projects__project">
        <button type="button" className="n-toc-more" aria-expanded={shown === project.id} onClick={() => show(project)}>{project.name}</button>
        {shown === project.id && (project.refused ? <p role="note">{t('Not shown:', 'Nu se arată:')} {project.refused}</p> : <>
          <ProjectMenu project={project} board={!!found.board} busy={busy} t={t} onAsk={setAsked}
            onArchive={() => void work(async () => { await apiPost(`/api/projects/${enc(project.id)}/archive`, {}, { admin: true });
              return `${project.name}: ${t('off the list. Its folders stay, and `nerva project restore` brings it back.', 'scos din listă. Dosarele rămân, iar `nerva project restore` îl aduce înapoi.')}`; })} />
          {!detail && !lost && <p role="status">{t('Reading…', 'Se citește…')}</p>}
          {detail?.without.map((each) => <p key={each.path} role="note">{each.path}: {each.why}</p>)}
          {detail?.repos.map((repo) => <RepoLanes key={repo.path} repo={repo} named={detail.repos.length > 1} project={project} session={session} busy={busy} t={t}
            onNew={() => setAsked({ kind: 'lane', project, repo })} work={work} />)}
        </>)}
      </li>)}</ul>
      {found && (found.board
        ? <button type="button" className="n-link" disabled={busy} onClick={() => setAsked({ kind: 'project' })}>{t('New project…', 'Proiect nou…')}</button>
        : <p role="note">{t('Projects with a name are kept with the board, which is off. Turn on “Owner Kanban board tools” (llm.kanban) in Settings to make one.',
          'Proiectele cu nume se țin împreună cu panoul de sarcini, care este oprit. Pornește „Owner Kanban board tools” (llm.kanban) în Setări ca să faci unul.')}</p>)}
      {' '}<button type="button" className="n-link" disabled={busy} onClick={() => void work(async () => '')}>{t('Read again', 'Citește din nou')}</button>
    </div>}
    {asked && <Ask asked={asked} session={session} t={t} onClose={() => setAsked(null)}
      onDone={(said, project) => { setAsked(null); setBad(''); setGood(said); void load(project || shown); }} />}
  </section>;
}

function ProjectMenu({ project, board, busy, t, onAsk, onArchive }: {
  project: Project; board: boolean; busy: boolean; t: T; onAsk: (asked: Asked) => void; onArchive: () => void;
}) {
  const box = useRef<HTMLDetailsElement>(null);
  const then = (what: () => void) => () => { if (box.current) box.current.open = false; what(); };
  if (!project.stored && !board) return null;
  return <details ref={box} className="n-projects__menu">
    <summary aria-label={`${t('Menu of', 'Meniul proiectului')} ${project.name}`}>{t('Menu', 'Meniu')}</summary>
    {project.stored ? <>
      <button type="button" className="n-link" disabled={busy} onClick={then(() => onAsk({ kind: 'rename', project }))}>{t('Rename…', 'Redenumește…')}</button>
      <button type="button" className="n-link" disabled={busy} onClick={then(() => onAsk({ kind: 'folder', project }))}>{t('Add a folder…', 'Adaugă un dosar…')}</button>
      <button type="button" className="n-link" disabled={busy} onClick={then(onArchive)}>{t('Take off the list', 'Scoate din listă')}</button>
    </> : <button type="button" className="n-link" disabled={busy}
      onClick={then(() => onAsk({ kind: 'project', name: project.name, folder: project.folders[0].path }))}>{t('Make a project with a name of it…', 'Fă din el un proiect cu nume…')}</button>}
    <ul>{project.folders.map((folder) => <li key={folder.path} className="n-projects__path">{folder.path}</li>)}</ul>
  </details>;
}

function RepoLanes({ repo, named, project, session, busy, t, onNew, work }: {
  repo: Repo; named: boolean; project: Project; session: string; busy: boolean; t: T; onNew: () => void; work: (what: () => Promise<React.ReactNode>) => Promise<void>;
}) {
  const [sure, setSure] = useState('');
  const [plan, setPlan] = useState<{ lane: string; plan: Plan } | null>(null);
  const attach = (lane: Lane, chat: string | null) => work(async () => {
    const done = await apiPost<any>(`/api/projects/${enc(project.id)}/lanes/${enc(lane.name)}/attach`, { repo: repo.path, session_id: chat }, { admin: true });
    return <Attached lane={lane.name} chat={done.session_id} left={done.left} t={t} />;
  });
  const remove = (lane: Lane, confirm?: string) => { setSure(''); setPlan(null); void work(async () => {
    try {
      const gone = await apiPost<any>(`/api/projects/${enc(project.id)}/lanes/${enc(lane.name)}/remove`, { repo: repo.path, ...(confirm ? { confirm } : {}) }, { admin: true });
      return `${lane.name}: ${t('removed.', 'eliminat.')} ${gone.branch_deleted ? t('Its branch was merged and is gone too.', 'Ramura lui era integrată și a dispărut și ea.') : t('Its branch stays.', 'Ramura lui rămâne.')}${gone.archive ? ` ${t('Files that were not in git are in', 'Fișierele care nu erau în git sunt în')} ${gone.archive}` : ''}`;
    } catch (error: any) {
      if (typeof error?.body?.plan?.code === 'string') setPlan({ lane: lane.path, plan: error.body.plan });
      throw error;
    }
  }); };
  return <div className="n-projects__repo" role="group" aria-label={`${t('Lanes of', 'Culoarele din')} ${repo.name}`}>
    {named && <div className="n-toc-group">{repo.name}</div>}
    {repo.refused && <p role="note">{repo.refused}</p>}
    {!repo.refused && <button type="button" className="n-link" disabled={busy} onClick={onNew}
      aria-label={named ? `${t('New lane in', 'Culoar nou în')} ${repo.name}` : undefined}>{t('New lane…', 'Culoar nou…')}</button>}
    <ul>{repo.lanes.map((lane) => {
      const here = lane.chats.some((chat) => chat.id === session);
      return <li key={lane.path} className="n-projects__lane" aria-current={here ? 'true' : undefined}>
        <strong>{lane.name}</strong> <span className="n-projects__path">{lane.branch || t('no branch', 'nicio ramură')}</span>
        {lane.gone && <div>{t('Its folder is gone. The commits stay on the branch.', 'Dosarul lui nu mai există. Commiturile rămân pe ramură.')}</div>}
        {lane.kind === 'board' && <div>{t('of a card on the board', 'al unui card de pe panou')}</div>}
        {lane.kind === 'sub_agent' && <div>{t('made by a sub-agent', 'făcut de un sub-agent')}</div>}
        {lane.begun && <div>{t('begun at', 'început la')} {lane.begun}</div>}
        {!!lane.changed && <div>{lane.changed} {lane.changed === 1 ? t('file not committed', 'fișier fără commit') : t('files not committed', 'fișiere fără commit')}</div>}
        {!!lane.commits && <div>{lane.commits} {lane.commits === 1 ? t('commit since then', 'commit de atunci') : t('commits since then', 'commituri de atunci')}</div>}
        {lane.chats.map((chat) => <div key={chat.id}>
          {chat.id === session ? <span>{t('this chat works here', 'acest chat lucrează aici')}</span>
            : <a className="n-link" href={chatHref({ session: chat.id, instance: null })}>{chat.title || chat.id}</a>}{chat.state === 'archived' && ` (${t('archived', 'arhivat')})`}
          {' '}<button type="button" className="n-link" disabled={busy} aria-label={`${t('Take the chat out of', 'Scoate chatul din')} ${lane.name}`}
            onClick={() => void work(async () => { await apiPost('/api/git/worktrees/leave', { session_id: chat.id }, { admin: true });
              return `${lane.name}: ${t('the chat is out. The lane stays with everything in it.', 'chatul a ieșit. Culoarul rămâne cu tot ce are în el.')}`; })}>{t('Take out', 'Scoate')}</button></div>)}
        {lane.kind !== 'board' && <div className="n-projects__acts">
          {!lane.gone && !lane.chats.length && <>
            {session && <button type="button" className="n-link" disabled={busy} aria-label={`${t('Move this chat to', 'Mută acest chat în')} ${lane.name}`} onClick={() => void attach(lane, session)}>{t('Move this chat here', 'Mută acest chat aici')}</button>}
            <button type="button" className="n-link" disabled={busy} aria-label={`${t('New chat in', 'Chat nou în')} ${lane.name}`} onClick={() => void attach(lane, null)}>{t('New chat here', 'Chat nou aici')}</button></>}
          {sure === lane.path
            ? <button type="button" className="n-link" disabled={busy} onClick={() => remove(lane)}>{t(`Yes, remove ${lane.name}`, `Da, elimină ${lane.name}`)}</button>
            : <button type="button" className="n-link" disabled={busy} aria-label={`${t('Remove', 'Elimină')} ${lane.name}`} onClick={() => { setPlan(null); setSure(lane.path); }}>{t('Remove', 'Elimină')}</button>}
        </div>}
        {plan?.lane === lane.path && <PlanBox plan={plan.plan} name={lane.name} busy={busy} t={t} onDo={() => remove(lane, plan.plan.code)} onDrop={() => setPlan(null)} />}
      </li>;
    })}</ul>
  </div>;
}

function PlanBox({ plan, name, busy, t, onDo, onDrop }: { plan: Plan; name: string; busy: boolean; t: T; onDo: () => void; onDrop: () => void }) {
  const more = (shown: string[], total: number) => (total > shown.length ? <li>+ {total - shown.length}</li> : null);
  return <div role="group" aria-label={`${t('Files of', 'Fișierele din')} ${name} ${t('that git ignores', 'pe care git le ignoră')}`}>
    {plan.files_total > 0 && <><div>{t('Would go into an archive in Nerva’s data folder; keys in them stay readable there:', 'Ar merge într-o arhivă din dosarul de date al Nervei; cheile din ele rămân citibile acolo:')}</div>
      <ul className="n-projects__path">{plan.files.map((each) => <li key={each}>{each}</li>)}{more(plan.files, plan.files_total)}</ul></>}
    {plan.caches_total > 0 && <><div>{t('Deleted without a copy, because a program makes them again:', 'Șterse fără copie, fiindcă un program le face din nou:')}</div>
      <ul className="n-projects__path">{plan.caches.map((each) => <li key={each}>{each}</li>)}{more(plan.caches, plan.caches_total)}</ul></>}
    <div className="n-projects__acts">
      <button type="button" className="n-link" disabled={busy} onClick={onDo}>{t(`Do this and remove ${name}`, `Fă asta și elimină ${name}`)}</button>
      <button type="button" className="n-link" disabled={busy} onClick={onDrop}>{t('Leave it', 'Renunță')}</button></div>
  </div>;
}

function Attached({ lane, chat, left, t }: { lane: string; chat: string; left?: string; t: T }) {
  const session = React.useContext(Shown);
  return <>{chat === session ? t(`This chat works in ${lane} from its next message on.`, `Acest chat lucrează în ${lane} de la următorul mesaj.`)
    : <a className="n-link" href={chatHref({ session: chat, instance: null })}>{t(`Open the chat in ${lane}`, `Deschide chatul din ${lane}`)}</a>}
  {left && ` ${t('It left', 'A plecat din')} ${left}${t(', which is kept.', ', care rămâne.')}`}</>;
}

/** The one dialog of the list: a new project, its name, one more folder, or a new lane. */
function Ask({ asked, session, t, onClose, onDone }: {
  asked: Asked; session: string; t: T; onClose: () => void; onDone: (said: React.ReactNode, project?: string) => void;
}) {
  const box = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [bad, setBad] = useState('');
  const [name, setName] = useState(asked.kind === 'rename' ? asked.project.name : asked.kind === 'project' ? asked.name || '' : '');
  const [folder, setFolder] = useState(asked.kind === 'project' ? asked.folder || '' : '');
  const [repos, setRepos] = useState<string[]>([]);
  const repo = asked.kind === 'lane' ? asked.repo : null;
  const usual = repo ? (repo.branches.some((each) => each.name === repo.base) ? repo.base : repo.current) : '';
  const [base, setBase] = useState(usual);
  const [other, setOther] = useState('');
  const [fresh, setFresh] = useState(false);
  const [chat, setChat] = useState<'new' | 'this' | 'none'>('new');
  const wantsFolder = asked.kind === 'project' || asked.kind === 'folder';
  const remote = !!repo?.branches.some((each) => each.remote && each.name === base);

  useEffect(() => {
    const dialog = box.current!, opener = document.activeElement;
    dialog.showModal();
    return () => { dialog.close(); if (opener instanceof HTMLElement && opener.isConnected) opener.focus(); };
  }, []);
  useEffect(() => {
    if (!wantsFolder) return;
    apiGet<{ repos: { path: string }[] }>('/api/git/repos', { admin: true }).then((got) => setRepos(got.repos.map((each) => each.path)), () => { /* the path can be written */ });
  }, [wantsFolder]);

  const send = async (): Promise<[React.ReactNode, string?]> => {
    const said = (words: string): [React.ReactNode, string?] => [words, asked.kind === 'project' ? undefined : asked.project.id];
    if (asked.kind === 'project') {
      const made = await apiPost<{ id: string }>('/api/projects', { name: name.trim(), folder: folder.trim() }, { admin: true });
      return [`${name.trim()}: ${t('added.', 'adăugat.')}`, made.id];
    }
    if (asked.kind === 'rename') { await apiPatch(`/api/projects/${enc(asked.project.id)}`, { name: name.trim() }, { admin: true }); return said(t('Renamed.', 'Redenumit.')); }
    if (asked.kind === 'folder') { await apiPost(`/api/projects/${enc(asked.project.id)}/folders`, { path: folder.trim() }, { admin: true }); return said(t('The folder is part of the project now.', 'Dosarul face acum parte din proiect.')); }
    const from = base === OTHER ? other.trim() : base;
    const made = await apiPost<{ name: string; branch: string; begun: string; session_id: string | null; left: string; not_attached: string }>(`/api/projects/${enc(asked.project.id)}/lanes`, {
      repo: asked.repo.path, name: name.trim(), ...(from ? { base: from } : {}), ...(remote && fresh ? { fetch: true } : {}), chat, ...(chat === 'this' ? { session_id: session } : {}),
    }, { admin: true });
    return [<>{`${made.name}: ${t('made on the branch', 'făcut pe ramura')} ${made.branch}${made.begun ? `, ${t('begun at', 'început la')} ${made.begun}` : ''}. `}
      {made.session_id && <Attached lane={made.name} chat={made.session_id} left={made.left} t={t} />}
      {made.not_attached && <strong>{t('No chat is in it:', 'Niciun chat nu este în el:')} {made.not_attached}</strong>}</>, asked.project.id];
  };
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setBad('');
    try { const [said, project] = await send(); onDone(said, project); } catch (error) { setBad(why(error)); setBusy(false); }
  };
  const heading = asked.kind === 'project' ? t('New project', 'Proiect nou') : asked.kind === 'rename' ? t('Rename the project', 'Redenumește proiectul')
    : asked.kind === 'folder' ? `${t('Add a folder to', 'Adaugă un dosar la')} ${asked.project.name}` : `${t('New lane in', 'Culoar nou în')} ${asked.repo.name}`;
  const branch = (each: Branch) => <option key={each.name} value={each.name}>{each.name}{each.current ? ` (${t('checked out now', 'deschisă acum')})` : ''}{each.at ? ` · ${showDate(each.at * 1000)}` : ''}</option>;
  return <dialog ref={box} className="chat-task-dialog" aria-label={heading} onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
    <h2>{heading}</h2>
    <form onSubmit={(event) => void submit(event)}>
      {asked.kind !== 'folder' && <label>{t('Name', 'Nume')}
        <input autoFocus required value={name} maxLength={repo ? 64 : 120} pattern={repo ? '[A-Za-z0-9][A-Za-z0-9._\\-]*' : undefined} disabled={busy}
          title={repo ? t('Letters, digits, dots, dashes and underscores', 'Litere, cifre, puncte, liniuțe și underscore') : undefined} onChange={(event) => setName(event.target.value)} /></label>}
      {wantsFolder && <label>{t('Folder, on the computer Nerva runs on', 'Dosar, pe calculatorul pe care rulează Nerva')}
        <input autoFocus={asked.kind === 'folder'} required value={folder} maxLength={4096} list="n-project-folders" disabled={busy} onChange={(event) => setFolder(event.target.value)} />
        <datalist id="n-project-folders">{repos.map((each) => <option key={each} value={each} />)}</datalist></label>}
      {repo && <>
        <p>{t('A second folder of this repository, on a branch of its own. The files you have open now do not change.', 'Un al doilea dosar al acestui depozit, pe o ramură proprie. Fișierele pe care le ai deschise acum nu se schimbă.')}</p>
        <label>{t('Base branch', 'Ramura de bază')}
          <select value={base} disabled={busy} onChange={(event) => { setBase(event.target.value); setFresh(false); }}>
            {repo.branches.filter((each) => each.name === usual).map(branch)}
            <option value="">{t('where the project is now', 'unde este proiectul acum')}{repo.current ? ` (${repo.current})` : ''}</option>
            {repo.branches.filter((each) => each.name !== usual).map(branch)}
            <option value={OTHER}>{t('a tag or commit…', 'un tag sau un commit…')}</option>
          </select></label>
        {base === OTHER && <label>{t('Tag or commit', 'Tag sau commit')}<input required value={other} maxLength={240} disabled={busy} onChange={(event) => setOther(event.target.value)} /></label>}
        {remote && <label className="n-projects__tick"><input type="checkbox" checked={fresh} disabled={busy} onChange={(event) => setFresh(event.target.checked)} />
          <span>{t('Ask the remote for its newest commit first. Without it the lane begins at what this computer last heard.', 'Cere mai întâi de la remote cel mai nou commit. Altfel culoarul începe de la ce știe acest calculator.')}</span></label>}
        <label>{t('Who works in it', 'Cine lucrează în el')}
          <select value={chat} disabled={busy} onChange={(event) => setChat(event.target.value as typeof chat)}>
            <option value="new">{t('a new chat', 'un chat nou')}</option>
            {session && <option value="this">{t('this chat, with what was said', 'acest chat, cu tot ce s-a spus')}</option>}
            <option value="none">{t('nobody yet', 'nimeni deocamdată')}</option>
          </select></label>
      </>}
      {bad && <p role="alert">{bad}</p>}
      <footer><button type="button" disabled={busy} onClick={onClose}>{t('Cancel', 'Renunță')}</button>
        <button type="submit" disabled={busy}>{busy ? t('Working…', 'Se lucrează…') : repo ? t('Make the lane', 'Fă culoarul') : t('Save', 'Salvează')}</button></footer>
    </form>
  </dialog>;
}
