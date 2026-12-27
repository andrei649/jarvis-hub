import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPatch, apiPost } from '../api/client';
import { Card, inpS, mono, note as noteS, refusalReason, taS } from '../panel-kit';
import { useAppearanceContext } from '../theme/appearance-context';
import { defineCatalog } from '../frame/strings';

interface DiffLine {
  kind: 'context' | 'add' | 'del';
  old_line: number | null;
  new_line: number | null;
  text: string;
}

interface DiffHunk {
  header: string;
  old_start: number;
  new_start: number;
  lines: DiffLine[];
}

type ChangeStatus = 'added' | 'modified' | 'removed' | 'unchanged';

interface ChangedFunction {
  qualname: string;
  kind: 'function' | 'async_function' | 'method' | 'class';
  status: ChangeStatus;
  old_line: number | null;
  new_line: number | null;
}

interface FunctionRef {
  file: string;
  qualname: string;
}

/** One changed function that calls another changed one, with what it passes at each call. */
interface CallLink {
  from: FunctionRef;
  to: FunctionRef;
  status: ChangeStatus;
  calls: { line: number; passes: string[]; result_used: boolean }[];
}

interface DiffFile {
  path: string;
  old_path: string;
  status: 'added' | 'modified' | 'deleted' | 'renamed';
  additions: number;
  deletions: number;
  hunks: DiffHunk[];
  /** null: not a Python file. */
  functions?: ChangedFunction[] | null;
  outside_changed?: boolean;
  unread?: { reason: string; side: 'old' | 'new' | null; line: number | null } | null;
}

interface DiffResponse {
  ok: boolean;
  repo_path: string;
  branch: string;
  base_ref: string;
  staged: boolean;
  head_sha: string;
  files: DiffFile[];
  data_flow?: CallLink[];
  stats: { files_changed: number; additions: number; deletions: number };
}

interface ReviewComment {
  comment_id: string;
  file_path: string;
  side: 'LEFT' | 'RIGHT';
  line_number: number;
  body: string;
  severity: 'nit' | 'suggestion' | 'warning' | 'blocker';
  resolved: boolean;
}

interface PrDraft {
  title: string;
  head_branch: string;
  base_branch: string;
  repo_slug: string | null;
  markdown: string;
  unresolved_count: number;
  resolved_count: number;
  writeback: { ok?: boolean; queued?: boolean; requires_approval?: boolean; kind?: string };
}

interface ReviewSession {
  review_id: string;
  title: string;
  repo_path: string;
  branch: string;
  base_ref: string;
  staged: boolean;
  head_sha: string;
  stats: { files_changed: number; additions: number; deletions: number };
  comments: ReviewComment[];
  last_pr_draft: PrDraft | null;
}

const STRINGS = defineCatalog({
  en: {
    cardTitle: 'CODE REVIEW · local git diff & governed PR draft',
    repoPathLabel: 'Repository path (FileScope)',
    repoPathPlaceholder: 'Default approved workspace root…',
    baseRefLabel: 'Base ref',
    stagedToggle: 'Staged only',
    loadDiffBtn: 'Load diff',
    startSessionBtn: 'Start review session',
    sessionTitleLabel: 'Review title',
    sessionsHeading: 'Saved review sessions',
    noDiffFiles: 'Working tree matches base ref (0 changed files).',
    functionsHeading: 'Changed functions and classes',
    noFunctions: 'No function or class reads differently (one that only moved is not listed).',
    outsideChanged: 'Lines outside functions and classes changed too.',
    unreadBecause: 'The changed functions of this file are not listed:',
    unread: {
      syntax_error: 'it is not valid Python',
      too_large: 'the changed Python files are too large to read in full',
    } as Record<string, string>,
    unreadOther: 'it could not be read',
    sides: { old: 'old version', new: 'new version' },
    kinds: { function: 'function', async_function: 'async function', method: 'method', class: 'class' },
    statuses: { added: 'added', modified: 'modified', removed: 'removed', unchanged: 'unchanged' },
    flowHeading: 'Calls between changed functions',
    flowNote:
      'Read from the text of the Python files. A call whose target the text does not settle, such as a method of a value that was passed in, is not shown.',
    noFlow: 'No call from one changed function to another was found.',
    calls: 'calls',
    passes: 'passes',
    passesNothing: 'passes nothing',
    resultUnused: 'result not used',
    addCommentBtn: 'Add comment',
    commentBodyLabel: 'Inline comment',
    severityLabel: 'Severity',
    saveCommentBtn: 'Save inline comment',
    cancelBtn: 'Cancel',
    resolveBtn: 'Resolve',
    reopenBtn: 'Reopen',
    prSectionHeading: 'Governed PR draft handoff',
    repoSlugLabel: 'GitHub repo (optional owner/name)',
    baseBranchLabel: 'Target base branch',
    enqueueToggle: 'Queue WriteBack approval task',
    preparePrBtn: 'Prepare PR draft',
    draftReady: 'PR draft compiled locally (external submission gated by WriteBack approval).',
  },
  ro: {
    cardTitle: 'REVIZUIRE COD · diferențe Git locale și ciornă PR guvernată',
    repoPathLabel: 'Cale depozit (FileScope)',
    repoPathPlaceholder: 'Rădăcina aprobată implicită…',
    baseRefLabel: 'Referință bază',
    stagedToggle: 'Doar staged',
    loadDiffBtn: 'Încarcă diff',
    startSessionBtn: 'Pornește sesiune de revizuire',
    sessionTitleLabel: 'Titlul revizuirii',
    sessionsHeading: 'Sesiuni de revizuire salvate',
    noDiffFiles: 'Arborele de lucru coincide cu referința de bază (0 fișiere modificate).',
    functionsHeading: 'Funcții și clase modificate',
    noFunctions: 'Nicio funcție sau clasă nu are alt text (una doar mutată nu apare).',
    outsideChanged: 'S-au schimbat și linii din afara funcțiilor și claselor.',
    unreadBecause: 'Funcțiile modificate din acest fișier nu sunt listate:',
    unread: {
      syntax_error: 'nu este Python valid',
      too_large: 'fișierele Python modificate sunt prea mari pentru a fi citite integral',
    } as Record<string, string>,
    unreadOther: 'nu a putut fi citit',
    sides: { old: 'versiunea veche', new: 'versiunea nouă' },
    kinds: { function: 'funcție', async_function: 'funcție async', method: 'metodă', class: 'clasă' },
    statuses: { added: 'adăugat', modified: 'modificat', removed: 'eliminat', unchanged: 'neschimbat' },
    flowHeading: 'Apeluri între funcțiile modificate',
    flowNote:
      'Citite din textul fișierelor Python. Un apel a cărui țintă nu reiese din text, cum ar fi o metodă a unei valori primite ca parametru, nu apare.',
    noFlow: 'Nu s-a găsit niciun apel de la o funcție modificată la alta.',
    calls: 'apelează',
    passes: 'transmite',
    passesNothing: 'nu transmite nimic',
    resultUnused: 'rezultatul nu este folosit',
    addCommentBtn: 'Adaugă comentariu',
    commentBodyLabel: 'Comentariu inline',
    severityLabel: 'Severitate',
    saveCommentBtn: 'Salvează comentariul inline',
    cancelBtn: 'Anulează',
    resolveBtn: 'Rezolvă',
    reopenBtn: 'Redeschide',
    prSectionHeading: 'Pregătire ciornă PR guvernată',
    repoSlugLabel: 'Depozit GitHub (opțional owner/nume)',
    baseBranchLabel: 'Ramură țintă de bază',
    enqueueToggle: 'Trimite în coada de aprobare WriteBack',
    preparePrBtn: 'Pregătește ciornă PR',
    draftReady: 'Ciorna PR a fost compilată local (trimiterea externă necesită aprobare WriteBack).',
  },
});

const STATUS_COLOR: Record<ChangeStatus, string> = {
  added: 'var(--green)',
  modified: 'var(--accent-light)',
  removed: 'var(--red)',
  unchanged: 'var(--ink-2)',
};
const metaS: React.CSSProperties = { fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' };
const listS: React.CSSProperties = { ...metaS, margin: '2px 0 8px', paddingLeft: 18 };

function ChangedFunctions({ file, s }: { file: DiffFile; s: typeof STRINGS.en }) {
  if (!file.functions || !file.hunks.length) return null;
  if (file.unread) {
    const { reason, side, line } = file.unread;
    const where = [side && s.sides[side], line && `L${line}`].filter(Boolean).join(', ');
    return (
      <p style={{ ...noteS, ...metaS, color: 'var(--ink-2)', margin: '0 0 6px' }}>
        {s.unreadBecause} {s.unread[reason] || s.unreadOther}
        {where && ` (${where})`}.
      </p>
    );
  }
  return (
    <div style={{ marginBottom: 6 }}>
      {file.functions.length > 0 ? (
        <>
          <div style={metaS}>{s.functionsHeading}</div>
          <ul aria-label={`${s.functionsHeading} ${file.path}`} style={listS}>
            {file.functions.map((item, index) => (
              <li key={`${item.qualname}-${index}`}>
                <code style={mono}>{item.qualname}</code> · {s.kinds[item.kind]} ·{' '}
                <span style={{ color: STATUS_COLOR[item.status] }}>{s.statuses[item.status]}</span> · L
                {item.new_line ?? item.old_line}
                {item.new_line === null && ` (${s.sides.old})`}
              </li>
            ))}
          </ul>
        </>
      ) : (
        <div style={{ ...metaS, color: 'var(--ink-2)' }}>{s.noFunctions}</div>
      )}
      {file.outside_changed && <div style={{ ...metaS, color: 'var(--ink-2)' }}>{s.outsideChanged}</div>}
    </div>
  );
}

function CallsBetweenChanged({ diff, s }: { diff: DiffResponse; s: typeof STRINGS.en }) {
  if (!diff.data_flow || !diff.files.some((file) => file.functions?.length)) return null;
  return (
    <div
      role="region"
      aria-label={s.flowHeading}
      style={{ border: '1px solid var(--panel-line)', borderRadius: 6, padding: 8, marginBottom: 10 }}
    >
      <div style={{ ...metaS, fontWeight: 600 }}>{s.flowHeading}</div>
      {diff.data_flow.length === 0 ? (
        <div style={metaS}>{s.noFlow}</div>
      ) : (
        <ul style={listS}>
          {diff.data_flow.map((link) => (
            <li key={JSON.stringify([link.from, link.to])}>
              <code style={mono}>{link.from.qualname}</code> <span role="img" aria-label={s.calls}>→</span>{' '}
              <code style={mono}>{link.to.qualname}</code> ·{' '}
              <span style={{ color: STATUS_COLOR[link.status] }}>{s.statuses[link.status]}</span>
              {link.to.file !== link.from.file && ` · ${link.from.file} → ${link.to.file}`}
              {link.calls.map((call, index) => (
                <div key={index} style={{ color: 'var(--ink-2)' }}>
                  L{call.line}
                  {link.status === 'removed' && ` (${s.sides.old})`}:{' '}
                  {call.passes.length ? (
                    <>
                      {s.passes} <code style={mono}>{call.passes.join(', ')}</code>
                    </>
                  ) : (
                    s.passesNothing
                  )}
                  {!call.result_used && ` · ${s.resultUnused}`}
                </div>
              ))}
            </li>
          ))}
        </ul>
      )}
      <div style={{ ...metaS, color: 'var(--ink-2)' }}>{s.flowNote}</div>
    </div>
  );
}

/** D05 — the checkout (and the review saved for it) a link names: `#checkout=…&review=…`. */
function linkedCheckout() {
  const hash = new URLSearchParams(window.location.hash.slice(1));
  return { checkout: hash.get('checkout') || '', review: hash.get('review') || '' };
}

export function CodeReviewPanel() {
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  return <CodeReviewBody key={hash} />;
}

function CodeReviewBody() {
  const [linked] = useState(linkedCheckout);
  const linkOpen = useRef(Boolean(linked.review)); // the linked review is still to be opened
  const appearance = useAppearanceContext();
  const isRo =
    (appearance?.preferences?.lang ||
      (typeof document !== 'undefined' ? document.documentElement.lang : 'en')) === 'ro';
  const s = isRo ? STRINGS.ro : STRINGS.en;

  const [repoPath, setRepoPath] = useState(linked.checkout);
  const [baseRef, setBaseRef] = useState('HEAD');
  const [staged, setStaged] = useState(false);
  const [sessionTitle, setSessionTitle] = useState('Local code review');
  const [diff, setDiff] = useState<DiffResponse | null>(null);
  const [sessions, setSessions] = useState<ReviewSession[]>([]);
  const [activeReviewId, setActiveReviewId] = useState(linked.review);
  const [commentAnchor, setCommentAnchor] = useState<{
    filePath: string;
    side: 'LEFT' | 'RIGHT';
    lineNumber: number;
  } | null>(null);
  const [commentBody, setCommentBody] = useState('');
  const [severity, setSeverity] = useState<'nit' | 'suggestion' | 'warning' | 'blocker'>('suggestion');
  const [repoSlug, setRepoSlug] = useState('');
  const [baseBranch, setBaseBranch] = useState('main');
  const [enqueueWriteback, setEnqueueWriteback] = useState(false);
  const [prDraft, setPrDraft] = useState<PrDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [statusMsg, setStatusMsg] = useState('');

  // A review belongs to the checkout it was opened on: beside another one's lines it is not shown.
  const picked = sessions.find((item) => item.review_id === activeReviewId) || (linked.checkout ? null : sessions[0]) || null;
  const activeSession = picked && (!diff || diff.repo_path === picked.repo_path) ? picked : null;

  const loadSessions = async () => {
    try {
      const res = await apiGet<{ ok: boolean; sessions: ReviewSession[] }>('/api/code-review/sessions', {
        admin: true,
      });
      const list = res.sessions || [];
      setSessions(list);
      if (linkOpen.current) {
        linkOpen.current = false;
        const named = list.find((item) => item.review_id === linked.review);
        await (named ? openReview(named) : loadDiff());
      } else if (!activeReviewId && !linked.checkout && list.length > 0) {
        setActiveReviewId(list[0].review_id);
        if (list[0].last_pr_draft) setPrDraft(list[0].last_pr_draft);
      }
    } catch {
      /* initial load degrades gracefully when no sessions exist */
      if (linkOpen.current) {
        linkOpen.current = false;
        await loadDiff();
      }
    }
  };

  const loadDiff = async (of = { repoPath, baseRef, staged }) => {
    setBusy(true);
    setErrorMsg('');
    try {
      const qs = new URLSearchParams();
      if (of.repoPath.trim()) qs.set('repo_path', of.repoPath.trim());
      qs.set('base_ref', of.baseRef.trim() || 'HEAD');
      if (of.staged) qs.set('staged', 'true');
      const res = await apiGet<DiffResponse>(`/api/code-review/diff?${qs.toString()}`, { admin: true });
      setDiff(res);
    } catch (err: any) {
      setDiff(null); // never another checkout's lines under this one's name
      setErrorMsg(refusalReason(err) || String(err?.message || 'diff failed'));
    } finally {
      setBusy(false);
    }
  };

  /** Show a saved review on the checkout, base and staging it was opened with. */
  const openReview = async (review: ReviewSession) => {
    setActiveReviewId(review.review_id);
    setPrDraft(review.last_pr_draft);
    setCommentAnchor(null);
    setRepoPath(review.repo_path);
    setBaseRef(review.base_ref);
    setStaged(review.staged);
    await loadDiff({ repoPath: review.repo_path, baseRef: review.base_ref, staged: review.staged });
  };

  useEffect(() => {
    void loadSessions();
    if (!linkOpen.current) void loadDiff();
  }, []);

  const startSession = async () => {
    if (busy || !sessionTitle.trim()) return;
    setBusy(true);
    setErrorMsg('');
    try {
      const res = await apiPost<{ ok: boolean; session: ReviewSession }>(
        '/api/code-review/sessions',
        {
          title: sessionTitle.trim(),
          repo_path: repoPath.trim(),
          base_ref: baseRef.trim() || 'HEAD',
          staged,
        },
        { admin: true },
      );
      setActiveReviewId(res.session.review_id);
      setPrDraft(res.session.last_pr_draft);
      await loadSessions();
      await loadDiff();
    } catch (err: any) {
      setErrorMsg(refusalReason(err) || String(err?.message || 'session failed'));
    } finally {
      setBusy(false);
    }
  };

  const submitComment = async () => {
    if (busy || !activeSession || !commentAnchor || !commentBody.trim()) return;
    setBusy(true);
    setErrorMsg('');
    try {
      const res = await apiPost<{ ok: boolean; session: ReviewSession }>(
        `/api/code-review/sessions/${encodeURIComponent(activeSession.review_id)}/comments`,
        {
          file_path: commentAnchor.filePath,
          side: commentAnchor.side,
          line_number: commentAnchor.lineNumber,
          body: commentBody.trim(),
          severity,
        },
        { admin: true },
      );
      setSessions((prev) =>
        prev.map((item) => (item.review_id === res.session.review_id ? res.session : item)),
      );
      setCommentBody('');
      setCommentAnchor(null);
    } catch (err: any) {
      setErrorMsg(refusalReason(err) || String(err?.message || 'comment failed'));
    } finally {
      setBusy(false);
    }
  };

  const toggleResolve = async (comment: ReviewComment) => {
    if (busy || !activeSession) return;
    setBusy(true);
    setErrorMsg('');
    try {
      const res = await apiPatch<{ ok: boolean; session: ReviewSession }>(
        `/api/code-review/sessions/${encodeURIComponent(activeSession.review_id)}/comments/${encodeURIComponent(comment.comment_id)}`,
        { resolved: !comment.resolved },
        { admin: true },
      );
      setSessions((prev) =>
        prev.map((item) => (item.review_id === res.session.review_id ? res.session : item)),
      );
    } catch (err: any) {
      setErrorMsg(refusalReason(err) || String(err?.message || 'update failed'));
    } finally {
      setBusy(false);
    }
  };

  const preparePrDraft = async () => {
    if (busy || !activeSession) return;
    setBusy(true);
    setErrorMsg('');
    setStatusMsg('');
    try {
      const res = await apiPost<{ ok: boolean; draft: PrDraft }>(
        `/api/code-review/sessions/${encodeURIComponent(activeSession.review_id)}/pr-draft`,
        {
          title: activeSession.title,
          repo_slug: repoSlug.trim(),
          base_branch: baseBranch.trim() || 'main',
          enqueue_writeback: enqueueWriteback,
        },
        { admin: true },
      );
      setPrDraft(res.draft);
      setStatusMsg(s.draftReady);
      await loadSessions();
    } catch (err: any) {
      setErrorMsg(refusalReason(err) || String(err?.message || 'pr draft failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title={s.cardTitle}
      sub={diff ? `${diff.stats.files_changed} files · +${diff.stats.additions} / -${diff.stats.deletions}` : null}
      onReload={() => {
        void loadDiff();
        void loadSessions();
      }}
    >
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'end', marginBottom: 10 }}>
        <label style={{ display: 'grid', gap: 4, flex: '1 1 220px', fontSize: 'var(--n-fs-meta)' }}>
          {s.repoPathLabel}
          <input
            value={repoPath}
            onChange={(ev) => setRepoPath(ev.target.value)}
            placeholder={s.repoPathPlaceholder}
            style={inpS}
          />
        </label>
        <label style={{ display: 'grid', gap: 4, width: 140, fontSize: 'var(--n-fs-meta)' }}>
          {s.baseRefLabel}
          <input value={baseRef} onChange={(ev) => setBaseRef(ev.target.value)} style={inpS} />
        </label>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 'var(--n-fs-meta)', paddingBottom: 4 }}>
          <input type="checkbox" checked={staged} onChange={(ev) => setStaged(ev.target.checked)} />
          {s.stagedToggle}
        </label>
        <button type="button" className="tool-btn" disabled={busy} onClick={() => void loadDiff()}>
          {s.loadDiffBtn}
        </button>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'end', marginBottom: 12 }}>
        <label style={{ display: 'grid', gap: 4, flex: '1 1 220px', fontSize: 'var(--n-fs-meta)' }}>
          {s.sessionTitleLabel}
          <input value={sessionTitle} onChange={(ev) => setSessionTitle(ev.target.value)} style={inpS} />
        </label>
        <button type="button" className="tool-btn" disabled={busy || !sessionTitle.trim()} onClick={() => void startSession()}>
          {s.startSessionBtn}
        </button>
      </div>

      {errorMsg && (
        <p role="alert" style={{ ...noteS, color: 'var(--red)', marginBottom: 8 }}>
          {errorMsg}
        </p>
      )}
      {statusMsg && (
        <p role="status" style={{ ...noteS, color: 'var(--green)', marginBottom: 8 }}>
          {statusMsg}
        </p>
      )}

      {sessions.length > 0 && (
        <div role="region" aria-label={s.sessionsHeading} style={{ marginBottom: 12 }}>
          <div style={{ fontSize: 'var(--n-fs-meta)', fontWeight: 600, marginBottom: 4 }}>{s.sessionsHeading}</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {sessions.map((sess) => (
              <button
                key={sess.review_id}
                type="button"
                className="tool-btn"
                title={`${sess.branch} · ${sess.repo_path}`}
                aria-pressed={activeSession?.review_id === sess.review_id}
                onClick={() => void openReview(sess)}
              >
                {sess.title} ({sess.comments.length})
              </button>
            ))}
          </div>
        </div>
      )}

      {diff && (
        <p data-testid="reviewed-checkout" style={{ ...mono, fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere', margin: '0 0 8px' }}>
          {diff.branch} · {diff.repo_path} · {diff.head_sha.slice(0, 12)}
        </p>
      )}

      {diff && diff.files.length === 0 && (
        <p style={{ ...noteS, color: 'var(--ink-2)' }}>{s.noDiffFiles}</p>
      )}

      {diff && <CallsBetweenChanged diff={diff} s={s} />}

      {diff &&
        diff.files.map((file) => (
          <div
            key={file.path}
            style={{
              border: '1px solid var(--panel-line)',
              borderRadius: 6,
              padding: 8,
              marginBottom: 10,
            }}
          >
            <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
              <strong>{file.path}</strong> · {file.status} · +{file.additions} / -{file.deletions}
            </div>
            <ChangedFunctions file={file} s={s} />
            {file.hunks.map((hunk, hIdx) => (
              <div key={`${file.path}-h-${hIdx}`} style={{ marginBottom: 6 }}>
                <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>
                  {hunk.header}
                </div>
                {hunk.lines.map((line, lIdx) => {
                  const lineNo = line.new_line ?? line.old_line ?? 1;
                  const side: 'LEFT' | 'RIGHT' = line.kind === 'del' ? 'LEFT' : 'RIGHT';
                  const lineColor =
                    line.kind === 'add'
                      ? 'var(--green)'
                      : line.kind === 'del'
                        ? 'var(--red)'
                        : 'var(--ink-2)';
                  const prefix = line.kind === 'add' ? '+' : line.kind === 'del' ? '-' : ' ';
                  const lineComments = (activeSession?.comments || []).filter(
                    (c) => c.file_path === file.path && c.side === side && c.line_number === lineNo,
                  );

                  return (
                    <div key={`${file.path}-${hIdx}-${lIdx}`} style={{ padding: '2px 0' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', minWidth: 52, color: 'var(--ink-2)' }}>
                          {line.old_line ?? ''} : {line.new_line ?? ''}
                        </span>
                        <code style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: lineColor, flex: 1, whiteSpace: 'pre-wrap' }}>
                          {prefix}
                          {line.text}
                        </code>
                        {activeSession && (
                          <button
                            type="button"
                            className="tool-btn"
                            aria-label={`${s.addCommentBtn} ${file.path} ${side} L${lineNo}`}
                            onClick={() =>
                              setCommentAnchor({ filePath: file.path, side, lineNumber: lineNo })
                            }
                          >
                            {s.addCommentBtn}
                          </button>
                        )}
                      </div>
                      {lineComments.map((cmt) => (
                        <div
                          key={cmt.comment_id}
                          style={{
                            marginLeft: 60,
                            marginTop: 4,
                            padding: '4px 8px',
                            borderLeft: '2px solid var(--accent-light)',
                            fontSize: 'var(--n-fs-meta)',
                            display: 'flex',
                            alignItems: 'center',
                            gap: 8,
                          }}
                        >
                          <span>
                            <strong>[{cmt.severity}]</strong> {cmt.body}
                          </span>
                          <button
                            type="button"
                            className="tool-btn"
                            aria-label={`${cmt.resolved ? s.reopenBtn : s.resolveBtn} ${cmt.comment_id}`}
                            onClick={() => void toggleResolve(cmt)}
                          >
                            {cmt.resolved ? s.reopenBtn : s.resolveBtn}
                          </button>
                        </div>
                      ))}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        ))}

      {activeSession && commentAnchor && (
        <div
          role="region"
          aria-label={s.commentBodyLabel}
          style={{ border: '1px dashed var(--panel-line)', borderRadius: 6, padding: 8, marginBottom: 12 }}
        >
          <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
            {commentAnchor.filePath} · {commentAnchor.side} L{commentAnchor.lineNumber}
          </div>
          <label style={{ display: 'grid', gap: 4, fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
            {s.severityLabel}
            <select
              value={severity}
              onChange={(ev) => setSeverity(ev.target.value as typeof severity)}
              style={inpS}
            >
              <option value="nit">nit</option>
              <option value="suggestion">suggestion</option>
              <option value="warning">warning</option>
              <option value="blocker">blocker</option>
            </select>
          </label>
          <label style={{ display: 'grid', gap: 4, fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
            {s.commentBodyLabel}
            <textarea
              value={commentBody}
              onChange={(ev) => setCommentBody(ev.target.value)}
              rows={3}
              style={taS}
            />
          </label>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              type="button"
              className="tool-btn"
              disabled={busy || !commentBody.trim()}
              onClick={() => void submitComment()}
            >
              {s.saveCommentBtn}
            </button>
            <button type="button" className="tool-btn" onClick={() => setCommentAnchor(null)}>
              {s.cancelBtn}
            </button>
          </div>
        </div>
      )}

      {activeSession && (
        <div
          role="region"
          aria-label={s.prSectionHeading}
          style={{ borderTop: '1px solid var(--panel-line)', paddingTop: 10, display: 'grid', gap: 8 }}
        >
          <div style={{ fontWeight: 600, fontSize: 'var(--n-fs-meta)' }}>{s.prSectionHeading}</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'end' }}>
            <label style={{ display: 'grid', gap: 4, flex: '1 1 200px', fontSize: 'var(--n-fs-meta)' }}>
              {s.repoSlugLabel}
              <input
                value={repoSlug}
                onChange={(ev) => setRepoSlug(ev.target.value)}
                placeholder="owner/repo"
                style={inpS}
              />
            </label>
            <label style={{ display: 'grid', gap: 4, width: 140, fontSize: 'var(--n-fs-meta)' }}>
              {s.baseBranchLabel}
              <input value={baseBranch} onChange={(ev) => setBaseBranch(ev.target.value)} style={inpS} />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 'var(--n-fs-meta)', paddingBottom: 4 }}>
              <input
                type="checkbox"
                checked={enqueueWriteback}
                onChange={(ev) => setEnqueueWriteback(ev.target.checked)}
              />
              {s.enqueueToggle}
            </label>
            <button type="button" className="tool-btn" disabled={busy} onClick={() => void preparePrDraft()}>
              {s.preparePrBtn}
            </button>
          </div>
          {prDraft && (
            <pre
              style={{
                ...mono,
                fontSize: 'var(--n-fs-meta)',
                whiteSpace: 'pre-wrap',
                padding: 8,
                border: '1px solid var(--panel-line)',
                borderRadius: 4,
                maxHeight: 240,
                overflow: 'auto',
              }}
            >
              {prDraft.markdown}
            </pre>
          )}
        </div>
      )}
    </Card>
  );
}
