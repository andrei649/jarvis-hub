/* H186 — what the owner does with a reviewed diff: stage, unstage, discard, commit, push, open a pull
   request, each with its undo; and the worktrees of the project.

     · GET  /api/git/status · /api/git/worktrees · /api/git/pull-comments
     · POST /api/git/actions/preview · /api/git/actions · /api/git/actions/{id}/rollback · /api/git/commit-message
     · POST /api/git/worktrees/leave · /api/git/worktrees/remove · /sessions/worktree        (routers/git_review.py, sessions.py)

   A click asks the hub first what it would do. Staging runs at once, on the very files the diff was read
   from; everything else shows its whole plan here and then waits as a card on the Decisions page. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { appUrl } from '../base-path';
import { chatHref } from '../chat-address';
import { showDateTime } from '../clock';
import { inTwo, useRomanian } from '../page-lang';
import { Tag, inpS, mono, note, refusalReason, taS } from '../panel-kit';

export interface Seen { files: Record<string, string>; index: string }
interface Receipt {
  id: string; action: string; state: string; at: number; summary: string; undo: string; can_undo: boolean; undo_asks: boolean;
  files?: string[]; files_total?: number; commit?: string; url?: string; reason?: string; task_id?: number; undoes?: string;
}
interface GitStatus {
  repo_path: string; branch: string; head: string; files: { path: string; status: string }[]; in_progress: string; protected: boolean;
  remotes: { name: string; address: string; github: string }[]; base: string; refused: { error: string; detail?: string } | null; receipts: Receipt[];
}
interface Plan { action: string; summary: string; digest: string; undo: string; notes: string[]; files: { path: string; status: string }[];
  message?: string; author?: string; address?: string; before?: string; commits?: string[]; commits_total?: number; removes?: string[]; slug?: string; base?: string; title?: string; body?: string }
interface Tree { name: string; path: string; branch?: string; primary: boolean; verdict: string; reason: string; tracked_changes?: number; untracked?: number;
  unpushed?: number; begun?: string; sessions?: { id: string; state: string }[] }
interface Remark { kind: string; by: string; at: string; text: string; cut: boolean; state: string; path: string; line: number | null }

const code = { ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '4px 0', padding: 8, background: 'var(--n-field-bg)', maxHeight: 260, overflow: 'auto' } as const;
const box = { border: '1px solid var(--panel-line)', borderRadius: 6, padding: 8, margin: '8px 0', ...note } as const;
const line = { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' } as const;
export const gitWhy = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error, 'no answer from the hub');

/** The two letters of git in words: what is staged, what is not. */
export function stageWords(status: string, t: (en: string, ro: string) => string): string {
  if (status === '??') return t('new, not staged', 'nou, nestaged');
  const staged = status[0] !== ' ', open = status[1] !== ' ';
  return staged && open ? t('staged, and changed again since', 'staged și modificat din nou') : staged ? t('staged', 'staged') : t('not staged', 'nestaged');
}

function PlanBox({ plan, busy, onDo, onDrop }: { plan: Plan; busy: boolean; onDo: () => void; onDrop: () => void }) {
  const t = inTwo(useRomanian());
  const top = useRef<HTMLElement>(null);
  useEffect(() => { top.current?.focus(); }, [plan]);
  return <section ref={top} tabIndex={-1} aria-label={t('What would be done', 'Ce s-ar face')} style={{ ...box, borderColor: 'var(--accent-light)' }}>
    <strong>{plan.summary}</strong>
    {plan.message && <pre style={code}>{plan.message}</pre>}
    {plan.title && <><div><strong>{plan.title}</strong></div>{plan.body && <pre style={code}>{plan.body}</pre>}</>}
    {plan.author && <div>{t('Written by', 'Scris de')} {plan.author}</div>}
    {plan.slug && <div>{t('Repository', 'Depozit')} <span style={mono}>{plan.slug}</span></div>}
    {plan.address && <div style={{ overflowWrap: 'anywhere' }}>{t('Sent to', 'Trimis la')} <span style={mono}>{plan.address}</span></div>}
    {plan.commits && plan.commits.length > 0 && <pre style={code}>{plan.commits.join('\n')}{(plan.commits_total || 0) > plan.commits.length ? `\n+ ${plan.commits_total! - plan.commits.length}` : ''}</pre>}
    {plan.files.length > 0 && <ul style={{ margin: '4px 0', paddingLeft: 18, maxHeight: 200, overflow: 'auto' }}>{plan.files.map((file) => <li key={file.path} style={{ ...mono, overflowWrap: 'anywhere' }}>
      {file.path}{plan.removes?.includes(file.path) ? ` · ${t('is deleted', 'se șterge')}` : ''}</li>)}</ul>}
    {plan.notes.map((each) => <div key={each} role="note">{each}</div>)}
    <div><strong>{t('Undo:', 'Anulare:')}</strong> {plan.undo}</div>
    <div style={{ ...line, marginTop: 6 }}>
      <button type="button" className="tool-btn" disabled={busy} onClick={onDo}>{t('Ask for approval', 'Cere aprobarea')}</button>
      <button type="button" className="tool-btn" disabled={busy} onClick={onDrop}>{t('Leave it', 'Renunță')}</button>
    </div>
  </section>;
}

function Remarks({ repoPath }: { repoPath: string }) {
  const t = inTwo(useRomanian());
  const [found, setFound] = useState<{ pull: number; url: string; comments: Remark[]; more: boolean } | null>(null);
  const [said, setSaid] = useState('');
  const [busy, setBusy] = useState(false);
  const read = async () => {
    setBusy(true); setSaid('');
    try { setFound(await apiGet(`/api/git/pull-comments?${new URLSearchParams({ repo_path: repoPath })}`, { admin: true })); }
    catch (error) { setFound(null); setSaid(gitWhy(error)); }
    finally { setBusy(false); }
  };
  return <div style={{ marginTop: 6 }}>
    <button type="button" className="tool-btn" disabled={busy} onClick={() => void read()}>{t('Read the comments of the pull request', 'Citește comentariile din pull request')}</button>
    {said && <div role="alert" style={{ color: 'var(--red)' }}>{said}</div>}
    {found && <section aria-label={t('Comments of the pull request', 'Comentariile din pull request')}>
      <a className="console-link" href={found.url} target="_blank" rel="noreferrer">{found.url}</a>
      {found.comments.length === 0 && <div role="status">{t('Nobody wrote anything yet.', 'Nimeni nu a scris încă nimic.')}</div>}
      <ul style={{ margin: '4px 0', paddingLeft: 18 }}>{found.comments.map((each, at) => <li key={at} style={{ overflowWrap: 'anywhere' }}>
        <strong>{each.by}</strong>{each.state && ` · ${each.state}`}{each.path && <span style={mono}> · {each.path}{each.line ? `:${each.line}` : ''}</span>}
        <div style={{ whiteSpace: 'pre-wrap' }}>{each.text}{each.cut && ` … ${t('(longer on GitHub)', '(mai lung pe GitHub)')}`}</div></li>)}</ul>
      {found.more && <div role="note">{t('There may be more on GitHub.', 'Pot fi mai multe pe GitHub.')}</div>}
    </section>}
  </div>;
}

/** The bar above the diff. *chosen*: the files ticked in it; *seen*: what the diff was read from; *onStatus* gets
    the two letters git has for each changed file. */
export function ShipBar({ repoPath, chosen, seen, loaded, onChanged, onStatus }: {
  repoPath: string; chosen: string[]; seen?: Seen; loaded: unknown; onChanged: () => void; onStatus?: (files: Record<string, string>) => void;
}) {
  const t = inTwo(useRomanian());
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [plan, setPlan] = useState<{ plan: Plan; body: object } | null>(null);
  const [message, setMessage] = useState('');
  const [branch, setBranch] = useState('');
  const [pull, setPull] = useState({ title: '', body: '', base: '', draft: true });
  const [busy, setBusy] = useState(false);
  const [bad, setBad] = useState('');
  const [good, setGood] = useState('');
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const read = async () => {
    try {
      const found = await apiGet<GitStatus>(`/api/git/status?${new URLSearchParams({ repo_path: repoPath })}`, { admin: true });
      if (!alive.current || !Array.isArray(found.receipts)) return;
      setStatus(found);
      onStatus?.(Object.fromEntries(found.files.map((file) => [file.path, file.status])));
    } catch (error) { if (alive.current) { setStatus(null); setBad(gitWhy(error)); } }
  };
  useEffect(() => { setPlan(null); void read(); }, [repoPath, loaded]);

  const work = async (what: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setBad(''); setGood('');
    try { await what(); } catch (error) { setBad(gitWhy(error)); } finally { if (alive.current) setBusy(false); }
  };
  const asked = (done: { task_id?: number; receipt: Receipt }) => {
    setPlan(null);
    setGood(done.task_id ? t('It waits for your decision.', 'Așteaptă decizia ta.') : done.receipt.summary);
    if (done.task_id) void read(); else onChanged();
  };
  const send = async (body: object, found: Plan) => asked(await apiPost('/api/git/actions', { ...body, digest: found.digest }, { admin: true }));
  const start = (action: string, args: object, now = false) => work(async () => {
    const body = { repo_path: repoPath, action, ...args };
    const found = await apiPost<Plan>('/api/git/actions/preview', body, { admin: true });
    if (now) await send(body, found); else setPlan({ plan: found, body });
  });
  const picked = () => ({ paths: chosen, ...(seen ? { seen: Object.fromEntries(chosen.map((path) => [path, seen.files[path] || ''])) } : {}) });
  const suggest = () => work(async () => {
    const found = await apiPost<{ message: string; cut: boolean }>('/api/git/commit-message', { repo_path: repoPath }, { admin: true });
    setMessage(found.message);
    setGood(found.cut ? t('The model saw only the beginning of this long diff.', 'Modelul a văzut doar începutul acestui diff lung.') : '');
  });
  const takeBack = (row: Receipt) => work(async () => asked(await apiPost(`/api/git/actions/${encodeURIComponent(row.id)}/rollback`, {}, { admin: true })));

  if (!status) return bad ? <p role="alert" style={{ ...note, color: 'var(--red)' }}>{bad}</p> : null;
  const staged = status.files.filter((file) => !' ?'.includes(file.status[0])).length;
  const off = busy || !!status.refused;
  const github = status.remotes.some((each) => each.github);
  const states: Record<string, string> = { requested: t('waits for your decision', 'așteaptă decizia ta'), running: t('under way', 'în curs'), done: t('done', 'făcut'),
    undone: t('taken back', 'anulat'), failed: t('not done', 'nu s-a făcut'), declined: t('declined', 'refuzat'), interrupted: t('stopped in the middle', 'oprit la mijloc') };
  return <section aria-label={t('Commit and share', 'Commit și trimitere')} style={box}>
    <div style={line}>
      <strong>{status.branch || t('no branch', 'nicio ramură')}</strong>
      <span>{status.files.length} {t('changed', 'modificate')} · {staged} {t('staged', 'staged')}</span>
      {status.in_progress && <Tag c="var(--amber)">{status.in_progress} {t('not finished', 'neterminat')}</Tag>}
    </div>
    {status.refused && <p role="note" style={{ color: 'var(--amber)' }}>{t('You can read here, and change nothing: ', 'Aici poți citi, dar nu poți schimba nimic: ')}{status.refused.detail || status.refused.error}</p>}
    <div style={{ ...line, marginTop: 6 }}>
      <span>{chosen.length} {t('ticked:', 'bifate:')}</span>
      <button type="button" className="tool-btn" disabled={off || !chosen.length} onClick={() => void start('stage', picked(), true)}>{t('Stage', 'Stage')}</button>
      <button type="button" className="tool-btn" disabled={off || !chosen.length} onClick={() => void start('unstage', picked(), true)}>{t('Unstage', 'Unstage')}</button>
      <button type="button" className="tool-btn" disabled={off || !chosen.length} onClick={() => void start('discard', picked())}>{t('Discard changes…', 'Renunță la modificări…')}</button>
    </div>
    <label style={{ display: 'grid', gap: 4, marginTop: 8 }}>{t('Commit message', 'Mesajul commitului')}
      <textarea rows={3} style={taS} value={message} maxLength={8000} onChange={(event) => setMessage(event.target.value)} />
    </label>
    <div style={{ ...line, marginTop: 4 }}>
      <button type="button" className="tool-btn" disabled={busy || !staged} onClick={() => void suggest()} title={t('By the model on this computer. The diff goes nowhere else.', 'De modelul de pe acest calculator. Diff-ul nu pleacă nicăieri.')}>{t('Suggest a message', 'Sugerează un mesaj')}</button>
      <button type="button" className="tool-btn" disabled={off || !staged || !message.trim()} onClick={() => void start('commit', { message, ...(seen ? { seen_index: seen.index } : {}) })}>{t('Commit…', 'Commit…')}</button>
      {status.remotes.length > 0 && <>
        <button type="button" className="tool-btn" disabled={off || !staged || !message.trim()} onClick={() => void start('commit', { message, push: true, ...(seen ? { seen_index: seen.index } : {}) })}>{t('Commit and push…', 'Commit și push…')}</button>
        <button type="button" className="tool-btn" disabled={off} onClick={() => void start('push', {})}>{t('Push…', 'Push…')}</button></>}
    </div>
    <div style={{ ...line, marginTop: 6 }}>
      <label style={line}>{t('New branch from here', 'Ramură nouă de aici')}
        <input style={{ ...inpS, width: 180 }} value={branch} maxLength={240} onChange={(event) => setBranch(event.target.value)} /></label>
      <button type="button" className="tool-btn" disabled={off || !branch.trim()} onClick={() => void start('branch', { name: branch.trim() }, true)}>{t('Go on there', 'Continuă acolo')}</button>
      {status.protected && <span>{t('Nerva does not push to this branch; go on in a new one.', 'Nerva nu trimite pe această ramură; continuă într-una nouă.')}</span>}
    </div>
    {github && <details style={{ marginTop: 6 }}><summary>{t('Pull request', 'Pull request')}</summary>
      <label style={{ display: 'grid', gap: 4 }}>{t('Title', 'Titlu')}<input style={inpS} value={pull.title} maxLength={200} onChange={(event) => setPull({ ...pull, title: event.target.value })} /></label>
      <label style={{ display: 'grid', gap: 4 }}>{t('Text', 'Text')}<textarea rows={4} style={taS} value={pull.body} maxLength={20000} onChange={(event) => setPull({ ...pull, body: event.target.value })} /></label>
      <div style={{ ...line, marginTop: 4 }}>
        <label style={line}>{t('into', 'în')}<input style={{ ...inpS, width: 140 }} aria-label={t('Base branch of the pull request', 'Ramura de bază a pull requestului')} value={pull.base} placeholder={status.base || 'main'} onChange={(event) => setPull({ ...pull, base: event.target.value })} /></label>
        <label style={line}><input type="checkbox" checked={pull.draft} onChange={(event) => setPull({ ...pull, draft: event.target.checked })} />{t('as a draft', 'ca ciornă')}</label>
        <button type="button" className="tool-btn" disabled={off || !pull.title.trim()}
          onClick={() => void start('pull_request', { title: pull.title, body: pull.body, draft: pull.draft, ...(pull.base.trim() ? { base: pull.base.trim() } : {}) })}>{t('Open a pull request…', 'Deschide un pull request…')}</button>
      </div>
      <Remarks repoPath={repoPath} />
    </details>}
    {plan && <PlanBox plan={plan.plan} busy={busy} onDrop={() => setPlan(null)} onDo={() => void work(() => send(plan.body, plan.plan))} />}
    {bad && <p role="alert" style={{ color: 'var(--red)' }}>{bad}</p>}
    {good && <p role="status" style={{ color: 'var(--green)' }}>{good}</p>}
    {status.receipts.some((row) => row.state === 'requested') && <a className="console-link" href={appUrl('/v2/console/decision-inbox')}>{t('Open the decisions →', 'Deschide deciziile →')}</a>}
    {status.receipts.length > 0 && <details style={{ marginTop: 6 }} open={status.receipts.length < 6}><summary>{t('What was done here', 'Ce s-a făcut aici')} ({status.receipts.length})</summary>
      <ul aria-label={t('What was done here', 'Ce s-a făcut aici')} style={{ listStyle: 'none', margin: 0, padding: 0 }}>{status.receipts.map((row) => <li key={row.id} style={{ padding: '4px 0', borderTop: '1px solid var(--panel-line)', overflowWrap: 'anywhere' }}>
        <div style={line}><span>{row.summary}</span><Tag c={row.state === 'done' ? 'var(--green)' : row.state === 'failed' ? 'var(--red)' : undefined}>{states[row.state] || row.state}</Tag>
          <span>{showDateTime(row.at * 1000)}</span>
          {row.commit && <span style={mono}>{row.commit.slice(0, 12)}</span>}
          {row.url && <a className="console-link" href={row.url} target="_blank" rel="noreferrer">{row.url}</a>}
          {row.can_undo && <button type="button" className="tool-btn" disabled={off} aria-label={`${t('Undo', 'Anulează')} ${row.summary}`} onClick={() => void takeBack(row)}>{row.undo_asks ? t('Undo…', 'Anulează…') : t('Undo', 'Anulează')}</button>}</div>
        {row.reason && row.state !== 'done' && <div>{row.reason}</div>}
        {row.can_undo && <div>{t('Undo:', 'Anulare:')} {row.undo}</div>}
      </li>)}</ul></details>}
  </section>;
}

/** The project's worktrees: begin one in a new chat, review one, go back to its chat, remove one. */
export function WorktreeList({ onReview }: { onReview: (path: string) => void }) {
  const t = inTwo(useRomanian());
  const [found, setFound] = useState<{ project: string; trees: Tree[] } | null>(null);
  const [name, setName] = useState('');
  const [base, setBase] = useState('');
  const [branches, setBranches] = useState<string[]>([]);
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState(false);
  const [bad, setBad] = useState('');
  const [good, setGood] = useState<React.ReactNode>('');
  const [sure, setSure] = useState('');
  const load = async () => {
    const got = await apiGet<{ project: string; trees: Tree[] }>('/api/git/worktrees', { admin: true });
    setFound(got);
    const listed = await apiGet<{ branches: { name: string }[] }>(`/api/git/branches?${new URLSearchParams({ repo_path: got.project })}`, { admin: true }).catch(() => ({ branches: [] }));
    setBranches(listed.branches.map((each) => each.name));
  };
  const work = async (what: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setBad(''); setGood(''); setSure('');
    try { await what(); } catch (error) { setBad(gitWhy(error)); } finally { setBusy(false); }
  };
  const enter = (tree: string, args: object = {}) => work(async () => {
    const made = await apiPost<{ session_id: string; said: string }>('/sessions/worktree', { name: tree, ...args }, { admin: true });
    setGood(<>{made.said} <a className="console-link" href={chatHref({ session: made.session_id, instance: null })}>{t('Open that chat →', 'Deschide acel chat →')}</a></>);
    await load();
  });
  return <details style={box} onToggle={(event) => { if ((event.target as HTMLDetailsElement).open && !found) void work(load); }}>
    <summary>{t('Worktrees: a copy of the project for each chat', 'Worktree-uri: câte o copie a proiectului pentru fiecare chat')}</summary>
    {bad && <p role="alert" style={{ color: 'var(--red)' }}>{bad}</p>}
    {good && <p role="status">{good}</p>}
    {found && <>
      <div style={{ ...mono, overflowWrap: 'anywhere' }}>{found.project}</div>
      <ul aria-label={t('Worktrees', 'Worktree-uri')} style={{ listStyle: 'none', margin: 0, padding: 0 }}>{found.trees.map((tree) => {
        const holders = (tree.sessions || []).filter((each) => each.state !== 'deleted');
        const board = (tree.branch || '').startsWith('wt/');
        return <li key={tree.path} style={{ padding: '4px 0', borderTop: '1px solid var(--panel-line)', overflowWrap: 'anywhere' }}>
          <div style={line}><strong>{tree.primary ? t('the project itself', 'proiectul însuși') : tree.name}</strong><span style={mono}>{tree.branch || t('no branch', 'nicio ramură')}</span>
            {!!((tree.tracked_changes || 0) + (tree.untracked || 0)) && <span>{(tree.tracked_changes || 0) + (tree.untracked || 0)} {t('not committed', 'fără commit')}</span>}
            {(tree.unpushed || 0) > 0 && <span>{tree.unpushed} {t('commits nowhere else', 'commituri nicăieri altundeva')}</span>}
            <button type="button" className="tool-btn" aria-label={`${t('Review', 'Verifică')} ${tree.name}`} onClick={() => onReview(tree.path)}>{t('Review', 'Verifică')}</button>
            {!tree.primary && !board && holders.length === 0 && <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Go on in a chat', 'Continuă într-un chat')} ${tree.name}`} onClick={() => void enter(tree.name)}>{t('Go on in a chat', 'Continuă într-un chat')}</button>}
            {holders.map((each) => <React.Fragment key={each.id}>
              <a className="console-link" href={chatHref({ session: each.id, instance: null })}>{t('its chat →', 'chatul lui →')}</a>
              <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Move its chat out of', 'Scoate chatul din')} ${tree.name}`}
                onClick={() => void work(async () => { await apiPost('/api/git/worktrees/leave', { session_id: each.id }, { admin: true }); await load(); })}>{t('Move the chat out', 'Scoate chatul')}</button></React.Fragment>)}
            {!tree.primary && !board && (sure === tree.name
              ? <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Yes, remove', 'Da, elimină')} ${tree.name}`} onClick={() => void work(async () => {
                const gone = await apiPost<{ archive: string; branch: string; branch_deleted: boolean }>('/api/git/worktrees/remove', { name: tree.name }, { admin: true });
                setGood(`${tree.name}: ${t('removed.', 'eliminat.')} ${gone.branch_deleted ? t('Its branch was merged and is gone too.', 'Ramura lui era integrată și a dispărut și ea.') : t('Its branch stays.', 'Ramura lui rămâne.')}${gone.archive ? ` ${t('Files git did not know are in', 'Fișierele necunoscute de git sunt în')} ${gone.archive}` : ''}`);
                await load();
              })}>{t('Yes, remove this folder', 'Da, elimină acest dosar')}</button>
              : <button type="button" className="tool-btn" disabled={busy} aria-label={`${t('Remove', 'Elimină')} ${tree.name}`} onClick={() => setSure(tree.name)}>{t('Remove', 'Elimină')}</button>)}
          </div>
          {tree.begun && <div>{t('Begun at', 'Început la')} {tree.begun}</div>}
        </li>;
      })}</ul>
      <form style={{ ...line, marginTop: 6 }} onSubmit={(event) => { event.preventDefault(); if (name.trim()) void enter(name.trim(), { ...(base.trim() ? { base: base.trim() } : {}), ...(fresh ? { fetch: true } : {}) }); }}>
        <label style={line}>{t('New worktree', 'Worktree nou')}<input style={{ ...inpS, width: 140 }} value={name} maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9._\-]*" onChange={(event) => setName(event.target.value)} /></label>
        <label style={line}>{t('begun at', 'început la')}<input style={{ ...inpS, width: 160 }} list="git-base-branches" value={base} maxLength={240} placeholder="HEAD" onChange={(event) => setBase(event.target.value)} /></label>
        <datalist id="git-base-branches">{branches.map((each) => <option key={each} value={each} />)}</datalist>
        <label style={line}><input type="checkbox" checked={fresh} onChange={(event) => setFresh(event.target.checked)} />{t('ask the remote for the newest', 'cere cea mai nouă versiune de la remote')}</label>
        <button type="submit" className="tool-btn" disabled={busy || !name.trim()}>{t('Make it, with a chat in it', 'Creează-l, cu un chat în el')}</button>
      </form>
    </>}
  </details>;
}
