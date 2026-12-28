import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Markdown } from '../../markdown';
import { fetchWorkshopContext, projectLink, WorkshopProjects } from '../../workshop-projects';
import { showDateTime } from '../../clock';
import * as api from './api';
import { ago, shortId } from './board';
import { Diagnostics } from './diagnostics';
import { columnLabel, useKanban } from './i18n';
import {
  type DecomposeAnswer,
  type DiagnosticPress,
  type DiagnosticTab,
  type HomeChannelsResponse,
  type KanbanAssignee,
  type KanbanAttachment,
  type KanbanEvent,
  type KanbanModelOptionsResponse,
  type KanbanProfile,
  type KanbanRunDetail,
  type KanbanTask,
  type KanbanTaskDetail,
  type ReviewAnswer,
  type ReviewStep,
  type RunProcessInspection,
  type TaskEstimate,
} from './types';
import { errText, isLockedTarget } from './KanbanView';
import { SwarmSection } from './swarm';

type Tab = DiagnosticTab;
function runState(value: string): string {
  return ({ nerva_worker_interrupted: 'Interrupted', nerva_worker_failed: 'Failed', gave_up: 'Stopped after repeated failures', completed: 'Completed' } as Record<string, string>)[value] || value.replace(/_/g, ' ');
}
function eventText(event: KanbanEvent): string {
  let data: Record<string, unknown> = {};
  if (typeof event.payload === 'string') { try { data = JSON.parse(event.payload); } catch { return `${event.kind.replace(/_/g, ' ')} · ${event.payload}`; } }
  else if (event.payload && typeof event.payload === 'object') data = event.payload as Record<string, unknown>;
  const str = (name: string) => typeof data[name] === 'string' ? data[name] as string : '';
  switch (event.kind) {
    case 'created': return `Created${str('status') ? ` in ${str('status')}` : ''}`;
    case 'status': return `Moved to ${str('status') || '?'}` + (str('reason') ? ` · ${str('reason')}` : '');
    case 'assigned': return str('assignee') ? `Assigned to ${str('assignee')}` : 'Unassigned';
    case 'commented': return `Commented by ${str('author') || 'someone'}`;
    case 'claimed': return 'Worker claimed task';
    case 'spawned': return `Worker started${data.pid ? ` · pid ${data.pid}` : ''}`;
    case 'completed': return 'Completed';
    case 'blocked': return `Blocked${str('reason') ? ` · ${str('reason')}` : ''}`;
    case 'unblocked':
      return str('mode') === 'owner_joined'
        ? `Owner joined${str('joined_by') ? ` (${str('joined_by')})` : ''}${str('status') ? ` → ${str('status')}` : ''}`
        : `Unblocked${str('status') ? ` → ${str('status')}` : ''}`;
    case 'review_requested': return `Handed in for review${str('implementer') ? ` by ${str('implementer')}` : ''}${str('reviewer') ? ` to ${str('reviewer')}` : ''}${str('summary') ? ` · ${str('summary')}` : ''}`;
    case 'changes_requested': return `Changes requested${str('by') || str('reviewer') ? ` by ${str('by') || str('reviewer')}` : ''}${str('reason') ? ` · ${str('reason')}` : ''}`;
    case 'review_reopened': return `Review reopened${str('by') ? ` by ${str('by')}` : ''}${str('reason') ? ` · ${str('reason')}` : ''}`;
    case 'review_forced': return `Taken from ${str('worker') || 'its worker'} (run #${data.run_id ?? '?'}) for review by ${str('by') || 'the owner'}${str('reason') ? ` · ${str('reason')}` : ''}`;
    case 'reclaimed': return `Reclaimed${str('reason') ? ` · ${str('reason')}` : ''}`;
    case 'nerva_hub_recovery': return (str('how') === 'owner_stopped' ? 'You ended the run' : 'Released from a lost worker')
      + (str('reason') ? ` · ${str('reason')}` : '');
    case 'specified': return 'Specified';
    case 'promoted': return 'Promoted';
    case 'scheduled': return `Scheduled${typeof data.wake_at === 'number' ? ` until ${showDateTime(data.wake_at * 1000)}` : ''}${str('reason') ? ` · ${str('reason')}` : ''}`;
    case 'deadline_woken': return `Its date came${str('status') ? ` → ${str('status')}` : ''}`;
    case 'start_held': return `Its date came, but it is not started. ${str('detail')}`;
    case 'archived': return 'Archived';
    case 'goal_judged': return (data.passed === true ? 'The judge agreed' : data.judged === false ? 'Nobody could judge it' : 'The judge asked for more')
      + (str('reason') ? ` · ${str('reason')}` : '');
    case 'goal_accepted': return 'Accepted without the judge';
    case 'reprioritized': return `Priority changed to ${data.priority ?? '?'}`;
    default: return [event.kind.replace(/_/g, ' '), ...Object.entries(data).filter(([, v]) => v != null && typeof v !== 'object').map(([key, v]) => `${key}=${String(v)}`)].join(' · ');
  }
}
function blockedReason(event: KanbanEvent): string | null {
  let payload = event.payload;
  if (typeof payload === 'string') {
    try { payload = JSON.parse(payload); } catch { return event.kind === 'blocked' ? '' : null; }
  }
  if (!payload || typeof payload !== 'object') return event.kind === 'blocked' ? '' : null;
  const data = payload as Record<string, unknown>;
  if (event.kind !== 'blocked' && !(event.kind === 'status' && data.status === 'blocked')) return null;
  return typeof data.reason === 'string' ? data.reason.trim() : '';
}
function Section({ title, children }: { title: string; children: React.ReactNode }) { return <section className="kb-section"><h4>{title}</h4>{children}</section>; }
function AttachmentList({ slug, attachments, onUpload, pending, onError }: {
  slug: string; taskId: string; attachments: KanbanAttachment[]; onUpload: (file: File) => void; pending: boolean; onError: (v: string) => void;
}) {
  const k = useKanban();
  const fileRef = useRef<HTMLInputElement>(null);
  const download = async (attachment: KanbanAttachment) => {
    try {
      const id = Number(attachment.id);
      const blob = await api.downloadAttachment(slug, id);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = attachment.filename; document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (e) { onError(errText(e)); }
  };
  return <Section title={k.ui.attachmentsHeading}><ul className="kb-attachments">{attachments.map(a => <li key={a.id}><button type="button" aria-label={`Download ${a.filename}`} onClick={() => void download(a)}>{a.filename}</button>{typeof a.size === 'number' && <small> · {a.size} B</small>}</li>)}</ul>
    <label>{k.uploadAttachment}<input ref={fileRef} aria-label={k.uploadAttachment} type="file" disabled={pending} onChange={e => { const file = e.target.files?.[0]; if (file) onUpload(file); if (fileRef.current) fileRef.current.value = ''; }} /></label>
  </Section>;
}
/** A card's way through review, for its owner. The decision is about the hand-in that is on the page. */
function ReviewSection({ detail, reviewers, busy, onStep }: {
  detail: KanbanTaskDetail; reviewers: string[]; busy: boolean; onStep: (step: ReviewStep) => Promise<boolean>;
}) {
  const k = useKanban();
  const [text, setText] = useState(''); const [reviewer, setReviewer] = useState('');
  const { task } = detail;
  useEffect(() => { setText(''); setReviewer(''); }, [task.id, task.status]);
  const events = Array.isArray(detail.events) ? detail.events : [];
  const handedIn = events.filter(e => e.kind === 'review_requested').sort((a, b) => b.id - a.id)[0];
  let said: Record<string, unknown> = {};
  if (typeof handedIn?.payload === 'string') { try { said = JSON.parse(handedIn.payload); } catch { /* an event that cannot be read says nothing */ } }
  else if (handedIn?.payload && typeof handedIn.payload === 'object') said = handedIn.payload as Record<string, unknown>;
  const runs = Array.isArray(detail.runs) ? detail.runs : [];
  const run = handedIn?.run_id == null ? undefined : runs.find(r => Number(r.id) === handedIn.run_id);
  const summary = run?.summary || (typeof said.summary === 'string' ? said.summary : '');
  const step = (action: ReviewStep['action'], more: Partial<ReviewStep> = {}) => void onStep({
    action, ...(handedIn && action !== 'request_review' ? { reviewed_event: handedIn.id } : {}), ...more,
  }).then(ok => { if (ok) setText(''); });
  const before = typeof said.reviewer === 'string' ? said.reviewer : '';     // who gets it when nobody is chosen here
  const chooseReviewer = <label>{k.ui.reviewReviewer}<select value={reviewer} disabled={busy} onChange={e => setReviewer(e.target.value)}>
    <option value="">{before || k.ui.reviewNobody}</option>{reviewers.filter(name => name !== before).map(name => <option key={name} value={name}>{name}</option>)}
  </select></label>;
  const written = text.trim();
  if (task.status === 'review') return <Section title={k.ui.reviewSection}>
    {handedIn && <div>{k.ui.reviewHandedIn(typeof said.implementer === 'string' ? said.implementer : task.assignee || k.ui.nobody, typeof said.reviewer === 'string' ? said.reviewer : '')}</div>}
    {summary && summary !== task.latest_summary && <Markdown text={summary} className="md kb-markdown" />}
    <label>{k.ui.reviewWhatChanges}<textarea value={text} maxLength={8000} onChange={e => setText(e.target.value)} /></label>
    <div className="kb-inline-actions">
      <button type="button" disabled={busy || !written} onClick={() => step('request_changes', { reason: written })}>{k.ui.reviewRequestChanges}</button>
      <button type="button" disabled={busy || !!written} onClick={() => step('reopen')}>{k.ui.reviewReopen}</button>
      {!task.goal_mode && <button type="button" disabled={busy || !!written} onClick={() => step('accept')}>{k.ui.reviewAccept}</button>}
    </div>
    <p className="kb-muted">{k.ui.reviewNote}</p>
  </Section>;
  if (task.status === 'ready' && !task.goal_mode) return <Section title={k.ui.reviewSection}>
    <label>{k.ui.reviewWhatWasDone}<textarea value={text} maxLength={16000} onChange={e => setText(e.target.value)} /></label>
    {chooseReviewer}
    <button type="button" disabled={busy} onClick={() => step('request_review', { ...(written ? { summary: written } : {}), ...(reviewer ? { reviewer } : {}) })}>{k.ui.reviewSend}</button>
  </Section>;
  const runId = task.current_run_id;
  if (task.status !== 'running' || typeof runId !== 'number') return null;
  const claimed = events.find(e => e.kind === 'claimed' && e.run_id === runId);
  const source = claimed?.payload && typeof claimed.payload === 'object' ? (claimed.payload as Record<string, unknown>).source_status : '';
  if (source === 'review') return <Section title={k.ui.reviewSection}><p>{k.ui.reviewReviewerAtWork}</p></Section>;
  return <Section title={k.ui.reviewSection}>
    <label>{k.ui.reviewStopWhy}<input value={text} maxLength={500} onChange={e => setText(e.target.value)} /></label>
    {chooseReviewer}
    <button type="button" disabled={busy || !written} onClick={() => step('request_review', { force: true, expected_run_id: runId, reason: written, ...(reviewer ? { reviewer } : {}) })}>{k.ui.reviewStop}</button>
  </Section>;
}
type DrawerProps = {
  slug: string; id: string; columns: string[]; profiles: KanbanProfile[]; knownAssignees?: KanbanAssignee[];
  allTasks?: KanbanTask[]; modelOptions?: KanbanModelOptionsResponse | null; modelOptionsError?: string;
  onRefreshModelOptions?: () => Promise<void> | void;
  onOpen: (id: string) => void; onClose: () => void; onChanged: () => Promise<unknown> | void;
  onDiscussResult?: (ref: { board: string; taskId: string }) => void;
  /** The part of the card to show first. */
  initialTab?: DiagnosticTab;
};
export function TaskDrawer(props: DrawerProps) {
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const draftKey = JSON.stringify([props.slug, props.id]);
  function updateDraft(change: (previous: string) => string) {
    setDrafts(current => ({ ...current, [draftKey]: change(current[draftKey] || '') }));
  }
  return <TaskDetails key={draftKey} {...props} comment={drafts[draftKey] || ''} updateDraft={updateDraft}/>;
}
function TaskDetails({
  slug, id, columns, profiles, knownAssignees = [], allTasks = [], modelOptions = null, modelOptionsError = '',
  onRefreshModelOptions, onOpen, onClose, onChanged, onDiscussResult, initialTab, comment, updateDraft,
}: DrawerProps & { comment:string; updateDraft: (change: (previous: string) => string) => void }) {
  const k = useKanban();
  const discussLabel = k.ui.discussInChat;
  const [detail, setDetail] = useState<KanbanTaskDetail | null>(null);
  const [error, setError] = useState(''); const [notice, setNotice] = useState(''); const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState<Tab>(initialTab || 'comments'); const [busy, setBusy] = useState(false);
  const [reviewedEventId, setReviewedEventId] = useState<number | null>(null);
  const [staleResume, setStaleResume] = useState(false);
  const [editBody, setEditBody] = useState(false); const [bodyDraft, setBodyDraft] = useState('');
  const [actions, setActions] = useState(false);
  const [reassignTarget, setReassignTarget] = useState('');
  const [workerReason, setWorkerReason] = useState('');
  const [wakeAt, setWakeAt] = useState('');
  const [handOff, setHandOff] = useState('');
  useEffect(() => setWakeAt(''), [id]);
  const [taskEstimate, setTaskEstimate] = useState<TaskEstimate | null>(null);
  const [linkDir, setLinkDir] = useState<'parent' | 'child'>('parent');
  const [linkTarget, setLinkTarget] = useState('');
  const [selectedRun, setSelectedRun] = useState<KanbanRunDetail | null>(null);
  const [inspectedRun, setInspectedRun] = useState<RunProcessInspection | null>(null);
  const [taskLog, setTaskLog] = useState<{ exists: boolean; content: string } | null>(null);
  const [homeChannels, setHomeChannels] = useState<HomeChannelsResponse | null>(null);
  const [channelsNote, setChannelsNote] = useState('');
  const [channelPlatform, setChannelPlatform] = useState('telegram');
  const serial = useRef(0);
  const initialTabSet = useRef(Boolean(initialTab));
  const [focusTab, setFocusTab] = useState(Boolean(initialTab));
  const commentBox = useRef<HTMLTextAreaElement>(null);
  const tabs = useRef<HTMLDivElement>(null);
  const load = async () => {
    const request = ++serial.current; setLoading(true);
    try {
      const next = await api.fetchTask(slug, id);
      if (request === serial.current) {
        setDetail(next);
        if (!initialTabSet.current) { setTab(next.runs.length ? 'runs' : 'comments'); initialTabSet.current = true; }
        setBodyDraft(next.task.body || '');
        setReassignTarget(next.task.assignee || '');
        setError('');
      }
      return request === serial.current;
    }
    catch (e) { if (request === serial.current) setError(errText(e)); return false; }
    finally { if (request === serial.current) setLoading(false); }
  };
  const loadChannels = async (liveCheck?: () => boolean) => {
    if (!('fetchHomeChannels' in api)) return;
    try {
      const next = await api.fetchHomeChannels(slug, id);
      if (!liveCheck || liveCheck()) { setHomeChannels(next); setChannelsNote(''); }
    } catch (e) {
      if (!liveCheck || liveCheck()) setChannelsNote(errText(e));
    }
  };
  useEffect(() => {
    setSelectedRun(null); setInspectedRun(null); setTaskLog(null); setTaskEstimate(null); setNotice('');
    void load();
    let live = true;
    void loadChannels(() => live);
    const poll = setInterval(() => { void load(); }, 30_000);
    return () => { live = false; serial.current++; clearInterval(poll); };
  }, [slug, id]);
  const task = detail?.task;
  const assigneeOptions = useMemo(() => {
    const seen = new Set<string>();
    for (const p of profiles) if (p.name) seen.add(p.name);
    for (const a of knownAssignees) if (a.name) seen.add(a.name);
    if (task?.assignee) seen.add(task.assignee);
    return [...seen].sort();
  }, [profiles, knownAssignees, task?.assignee]);
  const channelOptions = useMemo(() => {
    const seen = new Set<string>(['telegram']);
    for (const ch of homeChannels?.channels || []) if (ch.platform) seen.add(ch.platform);
    return [...seen];
  }, [homeChannels]);
  const mutate = async (fn: () => Promise<unknown>, after?: (result: unknown) => void) => {
    setBusy(true); setError(''); setNotice('');
    try { const result = await fn(); await Promise.all([load(), Promise.resolve(onChanged())]); after?.(result); }
    catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const patch = async (fields: Record<string, unknown>): Promise<boolean> => {
    if (!detail) return false;
    const previous = detail;
    setDetail({ ...detail, task: { ...detail.task, ...fields } });
    setBusy(true); setError(''); setNotice('');
    try { await api.patchTask(slug, id, fields); await Promise.all([load(), Promise.resolve(onChanged())]); return true; }
    catch (e) { setDetail(previous); setError(errText(e)); return false; }
    finally { setBusy(false); }
  };
  const postComment = (e: FormEvent) => {
    e.preventDefault();
    if (!comment.trim() || busy || task?.id !== id) return;
    void mutate(() => api.addComment(slug, id, comment.trim()), () => updateDraft(current => current === comment ? '' : current));
  };
  const events = Array.isArray(detail?.events) ? detail.events : [];
  const eventIds = events.map(event => event.id);
  const latestEventId = eventIds.length > 0 && eventIds.every(value => Number.isSafeInteger(value) && value > 0)
    ? Math.max(...eventIds) : null;
  const waitReason = task?.status === 'blocked'
    ? [...events].sort((a, b) => b.id - a.id)
      .map(blockedReason).find(value => value !== null) || '' : '';
  const resumeContextReady = !!slug.trim() && task?.id === id && task.status === 'blocked'
    && latestEventId !== null && !!waitReason && !loading;
  const resumeBytes = new TextEncoder().encode(comment.trim()).length;
  const eventChanged = reviewedEventId !== null && reviewedEventId !== latestEventId;
  const canReplyAndResume = resumeContextReady && !busy && !staleResume && !eventChanged
    && reviewedEventId === latestEventId && resumeBytes > 0 && resumeBytes <= 2000;
  const replyAndResume = async () => {
    if (!canReplyAndResume || reviewedEventId === null) return;
    const submitted = comment;
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await api.addComment(slug, id, submitted.trim(), reviewedEventId);
      if (!result?.ok || typeof result.status !== 'string' || !result.status) {
        setError('Reply outcome is unclear. Refresh the task and review its current phase.');
        return;
      }
      updateDraft(current => current === submitted ? '' : current);
      setReviewedEventId(null);
      setNotice(`Reply recorded. Task is now ${result.status}.`);
      try { await Promise.all([load(), Promise.resolve(onChanged())]); }
      catch { setError('Reply was recorded, but the task could not be refreshed. Refresh and review it.'); }
    } catch (e) {
      if ((e as {status?: number})?.status === 409) setStaleResume(true);
      setError((e as {status?: number})?.status === 409
        ? 'Task changed or this reply was already handled. Refresh and review the current task before trying again.'
        : errText(e));
    } finally { setBusy(false); }
  };
  const upload = (file: File) => void mutate(() => api.uploadAttachment(slug, id, file));
  /** With `fromRun`, the worker of that run is stopped first; the card then waits for the owner. */
  const submitReassign = (profileValue: string, fromRun?: number) => {
    void mutate(() => api.reassignTask(slug, id, {
      profile: profileValue || null,
      ...(fromRun === undefined ? {} : { reclaim_first: true, expected_run_id: fromRun }),
      ...(workerReason.trim() ? { reason: workerReason.trim() } : {}),
    }), result => {
      const ended = (result as {reclaimed_run_id?: number} | null)?.reclaimed_run_id;
      setNotice((profileValue ? `Reassigned to ${profileValue}.` : 'Task unassigned.')
        + (ended === undefined ? '' : ` Run #${ended} was ended; unblock the task to let it go on.`));
    });
  };
  const runTaskEstimate = async () => {
    setBusy(true); setError(''); setNotice('');
    try {
      const res = await api.estimateTask(slug, id);
      if (!res.ok) setError(res.reason || k.couldNotEstimate);
      else setTaskEstimate(res);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const loadRunDetail = async (runId: number | string) => {
    setBusy(true); setError('');
    try {
      const res = await api.fetchRun(slug, runId);
      setSelectedRun(res.run);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const loadRunInspection = async (runId: number | string) => {
    setBusy(true); setError('');
    try {
      const res = await api.inspectRun(slug, runId);
      setInspectedRun(res);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const stopRun = (runId: number | string) => {
    void mutate(() => api.terminateRun(slug, runId, workerReason.trim() || undefined), result => {
      const status = (result as {status?: string} | null)?.status;
      setNotice(status === 'board_effect_preserved' ? `Run #${runId} had already saved its result; that is kept.`
        : `Run #${runId} ended. The task waits for you: unblock it to let it go on.`);
      setInspectedRun(null);
    });
  };
  const reviewStep = async (step: ReviewStep): Promise<boolean> => {
    let moved = false;
    await mutate(() => api.reviewTask(slug, id, step), result => {
      moved = true;
      const answer = result as ReviewAnswer;
      setNotice(answer.ended_run_id !== undefined ? k.ui.reviewForced(answer.ended_run_id)
        : step.action === 'accept' ? [k.ui.reviewAccepted, answer.workspace_kept ? k.ui.reviewFolderKept(answer.workspace_kept) : ''].filter(Boolean).join(' ')
        : step.action === 'request_review' ? k.ui.reviewWaiting : k.ui.reviewSentBack(answer.task.assignee || k.ui.nobody));
    });
    return moved;
  };
  const loadTaskLog = async () => {
    setBusy(true); setError('');
    try {
      const res = await api.fetchLog(slug, id);
      setTaskLog(res);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const recoverableRunId = detail?.task.recoverable_run_id;
  const activeRun = typeof recoverableRunId === 'number' && Number.isSafeInteger(recoverableRunId)
    && detail?.task.id === id && detail.task.status === 'running' && detail.task.current_run_id === recoverableRunId
    ? detail.runs.find(run => Number(run.id) === recoverableRunId && run.status === 'running' && run.ended_at == null)
    : undefined;
  const recover = () => {
    if (!activeRun || typeof recoverableRunId !== 'number') return;
    void mutate(() => api.reclaimTask(slug, id, recoverableRunId, workerReason.trim() || undefined),
      result => {
        const status = (result as {status?: string} | null)?.status;
        setNotice(status === 'recovered' ? 'Interrupted run recovered; task held for review.'
          : status === 'board_effect_preserved' ? 'Worker result was already saved; history refreshed.'
          : 'Worker history refreshed.');
      });
  };
  /** One button of a warning. The card is read again also after a refusal: that is what the refusal is about. */
  const pressDiagnostic = async (press: DiagnosticPress): Promise<boolean> => {
    setBusy(true); setError(''); setNotice('');
    let said = '', refused = '';
    try { said = (await api.pressDiagnosticAction(slug, id, { ...press, ...(workerReason.trim() ? { reason: workerReason.trim() } : {}) })).said; }
    catch (e) { refused = errText(e); }
    await Promise.all([load(), Promise.resolve(onChanged())]).catch(() => undefined);
    if (refused) setError(refused); else setNotice(said);
    setBusy(false);
    return !refused;
  };
  const openTab = (next: Tab) => { setTab(next); setFocusTab(true); };
  useEffect(() => {
    if (!focusTab || !detail) return;
    (tab === 'comments' ? commentBox.current : tabs.current?.querySelector<HTMLElement>('[aria-selected="true"]'))?.focus();
    setFocusTab(false);
  }, [focusTab, tab, detail]);
  const submitLink = (e: FormEvent) => {
    e.preventDefault();
    const other = linkTarget.trim();
    if (!other) return;
    const parentId = linkDir === 'parent' ? other : id;
    const childId = linkDir === 'parent' ? id : other;
    void mutate(() => api.addLink(slug, parentId, childId), () => setLinkTarget(''));
  };
  const onSubscribeChannel = async () => {
    setBusy(true); setError(''); setNotice('');
    try {
      await api.subscribeTaskChannel(slug, id, channelPlatform);
      await loadChannels();
      setNotice(`Subscribed ${channelPlatform} notifications.`);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const onUnsubscribeChannel = async () => {
    setBusy(true); setError(''); setNotice('');
    try {
      await api.unsubscribeTaskChannel(slug, id, channelPlatform);
      await loadChannels();
      setNotice(`Unsubscribed ${channelPlatform} notifications.`);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  /** A goal card: to its judge, or done on the owner's word. A refusal is a verdict to read, so the card is read again. */
  const handIn = async (accept: boolean) => {
    await mutate(() => api.patchTask(slug, id, {
      status: 'done', ...(handOff.trim() ? { summary: handOff.trim() } : {}), ...(accept ? { accept_unjudged: true } : {}),
    }), () => setHandOff(''));
    const request = ++serial.current;
    try {
      const next = await api.fetchTask(slug, id);
      if (request === serial.current) setDetail(next);
    } catch { /* the message of the hand-in stays; the next poll reads the card */ }
  };
  const channelOff = homeChannels?.channels?.find(ch => ch.platform === channelPlatform && ch.configured === false);
  const lateUpdate = homeChannels?.updates?.find(update => ['waiting', 'unknown', 'held', 'failed'].includes(update.state || ''));
  const updateText = { waiting: k.ui.updateWaiting, unknown: k.ui.updateUnknown, held: k.ui.updateHeld, failed: k.ui.updateFailed };
  const refreshModels = async () => {
    if (!('fetchModelOptions' in api)) return;
    setBusy(true); setError('');
    try {
      await api.fetchModelOptions();
      await onRefreshModelOptions?.();
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };
  const links = new Map((detail?.link_tasks || []).map(t => [t.id, t.title]));
  return <div className="kb-overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}><div className="kb-dialog kb-drawer" role="dialog" aria-modal="true" aria-label={k.ui.taskDetails}>
    <header><div><span className="kb-eyebrow">{task ? columnLabel(k, task.status) : shortId(id)} · {shortId(id)}</span><h3>{task?.title || id}</h3></div><button type="button" aria-label={k.ui.closeTask} onClick={onClose}><span aria-hidden="true">×</span></button></header>
    {error && <div className="kb-alert" role="alert">{error}</div>}
    {notice && <div className="kb-notice" role="status">{notice}</div>}
    {loading && !detail && <div className="kb-loading">{k.ui.loadingTask}</div>}
    {detail && task && <div className="kb-drawer-body">
      <main className="kb-drawer-main">
        {task.status === 'ready' && !task.assignee && <div className="kb-alert">{k.ui.readyUnassignedBanner}</div>}
        {task.status === 'blocked' && task.block_kind === 'needs_input' && <div className="kb-notice" role="status">{k.ui.decisionNeededBanner}</div>}
        {!!task.diagnostics?.length && <Section title={k.diagnosticsN(task.diagnostics.length)}>
          <Diagnostics items={task.diagnostics} busy={busy} onPress={pressDiagnostic} onOpen={openTab} onSay={setNotice} /></Section>}
        {task.workflow_template_id?.startsWith('swarm:') && <SwarmSection slug={slug} rootId={task.workflow_template_id.slice(6)} stamp={detail} onOpen={onOpen} />}
        <Section title={k.description}>{editBody ? <form onSubmit={e => { e.preventDefault(); void patch({body: bodyDraft}).then(ok => { if (ok) setEditBody(false); }); }}><textarea aria-label={k.editDescription} value={bodyDraft} onChange={e => setBodyDraft(e.target.value)} /><footer><button type="button" onClick={() => setEditBody(false)}>{k.cancel}</button><button type="submit" disabled={busy}>{k.ui.saveDescription}</button></footer></form> : <><div className="kb-markdown">{task.body ? <Markdown text={task.body} className="md" /> : <span className="kb-muted">{k.ui.noDescriptionShort}</span>}</div><button type="button" onClick={() => setEditBody(true)}>{k.editDescription}</button></>}</Section>
        {task.result && <Section title={k.result}><Markdown text={task.result} className="md kb-markdown" /></Section>}
        {task.latest_summary && <Section title={k.latestSummary}><Markdown text={task.latest_summary} className="md kb-markdown" /></Section>}
        {onDiscussResult && task.status === 'done' && (task.result?.trim() || task.latest_summary?.trim()) &&
          <button type="button" onClick={() => onDiscussResult({ board: slug, taskId: id })}>{discussLabel}</button>}
        {!!detail.child_results?.length && <Section title={k.ui.childResults}><div className="kb-feed">
          {detail.child_results.map(child => {
            const output = child.result?.trim() ? child.result : child.latest_summary;
            return <article key={child.id} aria-label={child.title}>
              <div className="kb-inline-actions">
                <button type="button" onClick={() => onOpen(child.id)}>{child.title}</button>
                <span className="kb-muted">{columnLabel(k, child.status)}{child.assignee && ` · Assigned to ${child.assignee}`}</span>
              </div>
              {output && <><small>{output === child.result ? k.result : 'Latest run summary'}</small>
                <Markdown text={output} className="md kb-markdown" /></>}
              {onDiscussResult && child.status === 'done' && output?.trim() &&
                <button type="button" onClick={() => onDiscussResult({ board: slug, taskId: child.id })}>{discussLabel}</button>}
            </article>;
          })}
        </div></Section>}
        <Section title={k.ui.activitySection}><div className="kb-tabs" role="tablist" ref={tabs}>{(['runs','activity','comments'] as const).map(x => <button type="button" role="tab" aria-selected={tab === x} key={x} onClick={() => setTab(x)}>{x === 'runs' ? k.ui.workerHistoryTab : x === 'activity' ? k.ui.activityTab : k.ui.commentsTab}</button>)}</div>
          {tab === 'comments' && <><div className="kb-feed">{detail.comments.map(c => <article key={c.id}><strong>{c.author}</strong> <time>{ago(c.created_at)}</time><Markdown text={c.body} className="md kb-markdown" /></article>)}</div>
            <form onSubmit={postComment}>
              <label>{k.comment}<textarea ref={commentBox} value={comment} onChange={e => {
                const value = e.target.value;
                if (!value.trim()) setReviewedEventId(null);
                else if (!comment.trim() && resumeContextReady) setReviewedEventId(latestEventId);
                updateDraft(() => value);
              }} /></label>
              {task.status === 'blocked' && <div className="kb-warning" role="note">
                <strong>{k.ui.whyTaskWaits}</strong> {waitReason || 'The current blocking reason is unavailable. Refresh and review the task.'}
                <div><button type="button" disabled={busy || loading} onClick={() => void load().then(ok => {
                  if (ok) { setStaleResume(false); setReviewedEventId(null); }
                })}>{k.ui.refreshTask}</button>
                  <button type="button" disabled={!resumeContextReady || busy || staleResume || eventChanged}
                    onClick={() => setReviewedEventId(latestEventId)}>{k.ui.reviewCurrentWait}</button></div>
              </div>}
              {task?.id === id && <WorkshopProjects heading="Link a saved 3D project" actionLabel="Add to comment"
                onChoose={async (ref, signal) => {
                  const { summary } = await fetchWorkshopContext(ref.path, signal);
                  if (!signal.aborted) updateDraft(current => [current.trimEnd(), '[Open saved 3D project](' + projectLink(ref.path) + ')\n' + summary].filter(Boolean).join('\n\n'));
                }}/>}
              <footer><button type="submit" disabled={busy || !comment.trim() || task?.id !== id}>{k.ui.postComment}</button>
                {task.status === 'blocked' && <button type="button" disabled={!canReplyAndResume} onClick={() => void replyAndResume()}>
                  {k.ui.replyAndResume}</button>}
              </footer>
              {task.status === 'blocked' && resumeBytes > 2000 && <small role="alert">Reply and resume accepts at most 2,000 UTF-8 bytes.</small>}
              {task.status === 'blocked' && (eventChanged || staleResume || (!!comment.trim() && reviewedEventId === null)) &&
                <small role="alert">Refresh and review the current wait before using Reply and resume. Your draft is kept.</small>}
            </form></>}
          {tab === 'activity' && <div className="kb-feed">{events.map(e => <article key={e.id}>{eventText(e)} <time>{ago(e.created_at)}</time></article>)}</div>}
          {tab === 'runs' && <div className="kb-feed">
            {detail.runs.length ? detail.runs.map((r, i) => <article key={r.id}>
              <strong>Attempt {i + 1}{i === detail.runs.length - 1 ? ' · Latest' : ''} · {r.profile || 'Worker'}</strong>
              <div>Status: {runState(r.status)}{r.outcome && r.outcome !== r.status ? ` · Outcome: ${runState(r.outcome)}` : ''}</div>
              <div className="kb-run-detail">Started {ago(r.started_at)}{r.ended_at == null ? ' · In progress' : ` · Ended ${ago(r.ended_at)}`}</div>
              {r.summary && <p>{r.summary}</p>}
              {r.error && <p className="kb-warning">{r.error}</p>}
              {r.outcome === 'nerva_worker_interrupted' && typeof r.metadata === 'object' && r.metadata && typeof r.metadata.retry_status === 'string' && <p>Interrupted; next state: {runState(r.metadata.retry_status)}.</p>}
              <div className="kb-inline-actions">
                <button type="button" disabled={busy} onClick={() => void loadRunDetail(r.id)}>Run details</button>
                <button type="button" disabled={busy} onClick={() => void loadRunInspection(r.id)}>Inspect run</button>
                {activeRun && String(activeRun.id) === String(r.id) && (
                  <button type="button" disabled={busy} onClick={() => stopRun(r.id)}>Terminate run</button>
                )}
              </div>
              {selectedRun && String(selectedRun.id) === String(r.id) && <div role="group" className="kb-run-detail" aria-label={`Run ${r.id} details`}>
                <span>Run #{selectedRun.id}</span>
                {selectedRun.worker_pid != null && <span> · pid {selectedRun.worker_pid}</span>}
                {selectedRun.started_at != null && <span> · started {ago(selectedRun.started_at)}</span>}
                {selectedRun.last_heartbeat_at != null && <span> · heartbeat {ago(selectedRun.last_heartbeat_at)}</span>}
              </div>}
              {inspectedRun && String(inspectedRun.run_id) === String(r.id) && <div role="group" className="kb-run-detail" aria-label={`Run ${r.id} inspection`}>
                <span>{inspectedRun.alive ? 'Alive' : 'Stopped'}</span>
                {inspectedRun.state && <span> · {inspectedRun.state}</span>}
                {inspectedRun.detail && <span> · {inspectedRun.detail}</span>}
              </div>}
            </article>) : <span className="kb-muted">{k.ui.noRunsRecorded}</span>}
          </div>}
        </Section>
      </main>
      <aside className="kb-drawer-aside">
        <Section title={k.ui.statusLabel}><label>{k.ui.statusLabel}<select aria-label={k.ui.statusLabel} value={task.status} disabled={busy} onChange={e => { if (isLockedTarget(e.target.value)) { setError(k.ui.lockedLaneError); return; } void patch({status:e.target.value}); }}>{columns.map(c => <option key={c} value={c} disabled={isLockedTarget(c) && c !== task.status}>{columnLabel(k,c)}</option>)}</select></label></Section>
        {['todo', 'ready', 'blocked', 'scheduled'].includes(task.status) && <Section title={k.ui.wakeDate}>
          {task.status === 'scheduled' && <div>{task.wake_at ? k.ui.wakesOn(showDateTime(task.wake_at * 1000)) : k.ui.parkedUntilYou}</div>}
          <form className="kb-link-form" onSubmit={e => { e.preventDefault(); void mutate(() => api.patchTask(slug, id, { status: 'scheduled', wake_at: wakeAt }), () => setWakeAt('')); }}>
            <input aria-label={k.ui.wakeDate} type="datetime-local" value={wakeAt} onChange={e => setWakeAt(e.target.value)} />
            <button type="submit" disabled={busy || !wakeAt}>{task.status === 'scheduled' ? k.ui.changeDate : k.ui.parkUntil}</button>
            {task.status === 'scheduled' && <button type="button" disabled={busy} onClick={() => void patch({ status: 'ready' })}>{k.ui.wakeNow}</button>}
          </form>
          <p className="kb-muted">{k.ui.wakeDateNote}</p>
        </Section>}
        <ReviewSection detail={detail} reviewers={assigneeOptions} busy={busy} onStep={reviewStep} />
        {task.goal_mode && <Section title={k.ui.goalSection}>
          <div>{!task.goal_verdict ? k.ui.goalNoVerdict : task.goal_verdict.passed ? k.ui.goalAgreed : task.goal_verdict.judged ? k.ui.goalRefused : k.ui.goalUnjudged}</div>
          {task.goal_verdict?.reason && <p>{task.goal_verdict.reason}</p>}
          {['ready', 'blocked', 'review', 'triage'].includes(task.status) && <>
            <label>{k.ui.goalWhatWasDone}<textarea value={handOff} onChange={e => setHandOff(e.target.value)} /></label>
            <div className="kb-inline-actions">
              {task.status !== 'triage' && <button type="button" disabled={busy || (!handOff.trim() && task.status !== 'review')} onClick={() => void handIn(false)}>{k.ui.goalHandIn}</button>}
              <button type="button" disabled={busy || (!handOff.trim() && task.status !== 'review' && !task.goal_verdict)} onClick={() => void handIn(true)}>{k.ui.goalAccept}</button>
            </div>
          </>}
        </Section>}
        <Section title={k.assignee}>
          <select aria-label={k.ui.assignProfile} value={task.assignee || ''} disabled={busy} onChange={e => { setReassignTarget(e.target.value); submitReassign(e.target.value); }}>
            <option value="">{k.ui.unassignedCap}</option>
            {assigneeOptions.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
        </Section>
        <Section title={k.priority}><label>{k.priority}<input aria-label={k.ui.taskPriority} type="number" defaultValue={task.priority || 0} onBlur={e => { const n = Number(e.target.value); if (n !== task.priority) void patch({priority:n}); }} /></label></Section>
        {task.tenant && <Section title={k.metaTenant}>{task.tenant}</Section>}
        {task.workspace_path && <Section title={k.workspace}><span className="kb-chip">{task.workspace_kind || 'dir'}</span><p className="kb-path">{task.workspace_path}</p><button type="button" onClick={() => void navigator.clipboard?.writeText(task.workspace_path || '')}>{k.ui.copyPath}</button></Section>}
        <Section title={k.model}>
          <div>{task.model_override || k.ui.inheritProfile}</div>
          {task.provider_override && <div>Provider: {task.provider_override}</div>}
          {task.reasoning_effort && <div>Effort: {task.reasoning_effort}</div>}
          {modelOptionsError && <div className="kb-muted">{modelOptionsError}</div>}
          {modelOptions?.models?.length ? <select aria-label="Task model override" value={task.model_override || ''} disabled={busy} onChange={e => void patch(e.target.value ? { model_override: e.target.value } : { clear_model_override: true })}>
            <option value="">{k.ui.inheritProfile}</option>
            {modelOptions.models.map(m => <option key={m.id} value={m.id}>{m.label || m.id}</option>)}
          </select> : null}
          <div className="kb-inline-actions">
            <button type="button" disabled={busy} onClick={() => void refreshModels()}>{k.ui.loadModelOptions}</button>
            {task.model_override && <button type="button" disabled={busy} onClick={() => void patch({ clear_model_override: true })}>{k.modelClear}</button>}
          </div>
        </Section>
        <Section title={k.dependencies}>
          {(['parents','children'] as const).map(side => detail.links[side].length ? <div key={side}>
            <strong>{side === 'parents' ? k.blockedBy : k.blocks}</strong>
            <div className="kb-inline-actions">{detail.links[side].map(link => <span key={link} className="kb-chip">
              <button type="button" onClick={() => onOpen(link)}>{links.get(link) || shortId(link)}</button>
              <button type="button" aria-label={`Unlink ${link}`} disabled={busy} onClick={() => void mutate(() => api.removeLink(slug, side === 'parents' ? link : id, side === 'parents' ? id : link))}><span aria-hidden="true">×</span></button>
            </span>)}</div>
          </div> : null)}
          <form className="kb-link-form" onSubmit={submitLink}>
            <select aria-label="Dependency direction" value={linkDir} onChange={e => setLinkDir(e.target.value as 'parent' | 'child')}>
              <option value="parent">{k.blockedBy}</option>
              <option value="child">{k.blocks}</option>
            </select>
            <input aria-label="Linked task ID" list={`kb-links-${id}`} value={linkTarget} onChange={e => setLinkTarget(e.target.value)} placeholder="Task ID" />
            <datalist id={`kb-links-${id}`}>{allTasks.filter(t => t.id !== id).map(t => <option key={t.id} value={t.id}>{t.title}</option>)}</datalist>
            <button type="submit" disabled={busy || !linkTarget.trim()}>{k.ui.addLink}</button>
          </form>
        </Section>
        <Section title={k.ui.notifications}>
          {channelsNote && <div className="kb-muted">{channelsNote}</div>}
          {channelOff && <div className="kb-muted">{k.ui.updatesOff}{channelOff.reason ? `: ${channelOff.reason}` : ''}</div>}
          {lateUpdate && <div className="kb-muted">{updateText[lateUpdate.state as keyof typeof updateText]}{(lateUpdate.state === 'held' || lateUpdate.state === 'failed') && lateUpdate.reason ? `: ${lateUpdate.reason}` : ''}</div>}
          {!!homeChannels?.subscribed?.length && <div className="kb-muted">Subscribed: {homeChannels.subscribed.join(', ')}</div>}
          <label>{k.ui.channelLabel}
            <select aria-label="Notification channel" value={channelPlatform} onChange={e => setChannelPlatform(e.target.value)}>
              {channelOptions.map(ch => <option key={ch} value={ch}>{ch}</option>)}
            </select>
          </label>
          <div className="kb-inline-actions">
            <button type="button" disabled={busy} onClick={() => void onSubscribeChannel()}>{k.ui.subscribeChannel}</button>
            <button type="button" disabled={busy} onClick={() => void onUnsubscribeChannel()}>{k.ui.unsubscribeChannel}</button>
          </div>
        </Section>
        <Section title={k.ui.taskMetadata}><div>{k.metaCreatedBy}: {task.created_by || 'unknown'}</div><div>{k.metaCreated}: {ago(task.created_at)}</div>{task.worker_pid && <div>{k.metaWorkerPid}: {task.worker_pid}</div>}</Section>
        <Section title={k.ui.workerControls}>
          <input aria-label="Worker action reason" maxLength={500} value={workerReason} onChange={e => setWorkerReason(e.target.value)} placeholder={k.ui.reasonOptional} />
          <div className="kb-inline-actions">
            {activeRun && <button type="button" disabled={busy} onClick={recover}>{k.ui.recoverInterruptedRun}</button>}
            <button type="button" disabled={busy} onClick={() => submitReassign(reassignTarget)}>{reassignTarget === (task.assignee || '') ? k.ui.reassign : reassignTarget ? `Retry assigning to ${reassignTarget}` : 'Retry unassigning'}</button>
            {activeRun && reassignTarget !== (task.assignee || '') && <button type="button" disabled={busy}
              onClick={() => submitReassign(reassignTarget, Number(activeRun.id))}>{k.ui.stopAndReassign}</button>}
            <button type="button" disabled={busy} onClick={() => void runTaskEstimate()}>{k.estimate}</button>
            <button type="button" disabled={busy} onClick={() => void mutate(() => api.specifyTask(slug, id))}>{k.ui.specify}</button>
            <button type="button" disabled={busy} onClick={() => void mutate(() => api.decomposeTask(slug, id), result => {
              const made = result as DecomposeAnswer;
              setNotice(made.children?.length ? k.ui.splitInto(made.children.length, made.held) : k.ui.writtenOut(made.held));
            })}>{k.ui.decompose}</button>
            <button type="button" disabled={busy} onClick={() => void loadTaskLog()}>{k.ui.taskLog}</button>
          </div>
          {taskEstimate && <div role="status" className="kb-muted">{taskEstimate.complexity ? `${taskEstimate.complexity} · ` : ''}{typeof taskEstimate.est_tokens === 'number' ? `${taskEstimate.est_tokens} ${k.tokUnit}` : k.roughEstimate}{taskEstimate.rationale ? ` — ${taskEstimate.rationale}` : ''}</div>}
          {taskLog && (
            <pre aria-label={k.ui.taskLog} className="kb-muted" style={{ whiteSpace: 'pre-wrap', maxHeight: 180, overflow: 'auto', marginTop: 6 }}>
              {taskLog.exists && taskLog.content ? taskLog.content : k.ui.noDurableLog}
            </pre>
          )}
        </Section>
        {Array.isArray(detail.attachments) && <AttachmentList slug={slug} taskId={id} attachments={detail.attachments} onUpload={upload} pending={busy} onError={setError} />}
        <Section title={k.ui.actionsHeading}><button type="button" onClick={() => setActions(v => !v)}>{k.taskActions}</button>{actions && <div><button type="button" onClick={() => void patch({status:'archived'})}>{k.archive}</button><button type="button" onClick={() => { if (window.confirm(k.ui.confirmDeleteTask)) void mutate(() => api.deleteTask(slug,id), onClose); }}>{k.delete}</button></div>}</Section>
      </aside>
    </div>}
  </div></div>;
}
