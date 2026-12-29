import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BoardCanvas, NewTaskDialog } from './board';
import { BoardSwitcher } from './board-switcher';
import { Diagnostics } from './diagnostics';
import { TaskDrawer } from './drawer';
import { SwarmDialog } from './swarm';
import { useKanban } from './i18n';
import * as api from './api';
import type {
  ActiveWorkersResponse,
  BoardDiagnosticsResponse,
  BoardMeta,
  BoardsResponse,
  DiagnosticPress,
  DiagnosticTab,
  KanbanAssignee,
  KanbanBoard,
  KanbanConfig,
  KanbanModelOptionsResponse,
  KanbanProfile,
  KanbanProject,
  KanbanStats,
  OrchestrationSettings,
} from './types';
import './kanban.css';

const selectedKey = 'nerva.kanban.board';
const POLL_MS = 60_000;
const RECONNECT_MS = 3_000;
export const LOCKED_COLUMNS = ['running', 'scheduled', 'review'];
export const isLockedTarget = (name: string) => LOCKED_COLUMNS.includes(name);
export function errText(error: unknown): string {
  if (error instanceof Error) {
    const body = (error as Error & {body?: {detail?: unknown}}).body;
    const detail = body?.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) return detail.map(item => typeof item?.msg === 'string' ? item.msg : JSON.stringify(item)).join('; ');
    if (detail && typeof detail === 'object') return JSON.stringify(detail);
    return error.message;
  }
  return String(error);
}
function initialSlug(): string { try { return localStorage.getItem(selectedKey) || ''; } catch { return ''; } }
function saveSlug(slug: string): void { try { localStorage.setItem(selectedKey, slug); } catch { /* storage may be disabled */ } }
function moveCard(board: KanbanBoard, id: string, status: string): KanbanBoard {
  // Bolt Optimization: Find moved task using nested loop across columns to avoid allocating intermediate task arrays with flatMap
  let moved: any;
  for (let i = 0; i < board.columns.length; i++) {
    const hit = board.columns[i].tasks.find(t => t.id === id);
    if (hit) { moved = hit; break; }
  }
  if (!moved) return board;
  moved = { ...moved, status };
  return { ...board, columns: board.columns.map(c => ({ ...c, tasks: c.name === status ? [moved!, ...c.tasks.filter(t => t.id !== id)] : c.tasks.filter(t => t.id !== id) })) };
}

export function KanbanView({ onDiscussResult }: { onDiscussResult?: (ref: { board: string; taskId: string }) => void } = {}) {
  const k = useKanban();
  const [slug, setSlugState] = useState(initialSlug);
  const [boards, setBoards] = useState<BoardsResponse | null>(null);
  const [board, setBoard] = useState<KanbanBoard | null>(null);
  const [profiles, setProfiles] = useState<KanbanProfile[]>([]);
  const [profilesEditable, setProfilesEditable] = useState(true);
  const [profilesError, setProfilesError] = useState('');
  const [knownAssignees, setKnownAssignees] = useState<KanbanAssignee[]>([]);
  const [stats, setStats] = useState<KanbanStats | null>(null);
  const [activeWorkers, setActiveWorkers] = useState<ActiveWorkersResponse | null>(null);
  const [workersState, setWorkersState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [boardDiagnostics, setBoardDiagnostics] = useState<BoardDiagnosticsResponse | null>(null);
  const [diagSeverity, setDiagSeverity] = useState('');
  const [showOps, setShowOps] = useState(false);
  const [projects, setProjects] = useState<KanbanProject[]>([]);
  const [orchestration, setOrchestration] = useState<OrchestrationSettings | null>(null);
  const [config, setConfig] = useState<KanbanConfig | null>(null);
  const [configError, setConfigError] = useState('');
  const [modelOptions, setModelOptions] = useState<KanbanModelOptionsResponse | null>(null);
  const [modelOptionsError, setModelOptionsError] = useState('');
  const [auxiliaryError, setAuxiliaryError] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [archived, setArchived] = useState(false);
  const [openId, setOpenIdState] = useState<string | null>(null);
  const [openTab, setOpenTab] = useState<DiagnosticTab | undefined>(undefined);
  const setOpenId: typeof setOpenIdState = next => { setOpenTab(undefined); setOpenIdState(next); };
  const [pressing, setPressing] = useState(false);
  const [addStatus, setAddStatus] = useState<string | null>(null); const [addSwarm, setAddSwarm] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const generation = useRef(0);
  const boardRequest = useRef(0);
  const workersRequest = useRef(0);
  const profilesRequest = useRef(0);
  const boardRef = useRef<KanbanBoard | null>(null);
  const cursorRef = useRef(0);
  const socketRef = useRef<{close: () => void} | null>(null);
  const reconnectRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const slugRef = useRef(slug);
  const severityRef = useRef(diagSeverity);
  slugRef.current = slug;
  boardRef.current = board;
  severityRef.current = diagSeverity;
  const setSlug = (next: string) => {
    slugRef.current = next; saveSlug(next); setSlugState(next);
    boardRequest.current++; workersRequest.current++;
    setBoard(null); setKnownAssignees([]); setStats(null); setActiveWorkers(null); setWorkersState('loading'); setBoardDiagnostics(null);
    setSelected(new Set()); setOpenId(null); setAddStatus(null); setError(''); setNotice('');
  };
  const sameScope = (forSlug: string, forGeneration: number) =>
    slugRef.current === forSlug && generation.current === forGeneration;

  const reloadBoards = useCallback(async () => {
    const result = await api.fetchBoards();
    setBoards(result);
    return result;
  }, []);
  const reloadProfiles = useCallback(async () => {
    const request = ++profilesRequest.current;
    try {
      const r = await api.fetchProfiles();
      if (request !== profilesRequest.current) return;
      setProfiles(r.profiles || []);
      setProfilesEditable(r.editable !== false);
      setProfilesError('');
    } catch (e) {
      if (request !== profilesRequest.current) return;
      setProfiles([]);
      setProfilesEditable(false);
      setProfilesError(errText(e));
    }
  }, []);
  const reloadModelOptions = useCallback(async () => {
    if (!('fetchModelOptions' in api)) return;
    try {
      const r = await api.fetchModelOptions();
      setModelOptions(r);
      setModelOptionsError('');
    } catch (e) {
      setModelOptionsError(errText(e));
    }
  }, []);
  useEffect(() => {
    let live = true;
    reloadBoards().then(result => {
      if (!live) return;
      if (!slug || !result.boards.some(b => b.slug === slug)) setSlug(result.current || result.boards[0]?.slug || 'default');
    }).catch(e => live && setError(errText(e)));
    api.fetchProjects().then(r => { if (live) setProjects(r.projects || []); }).catch(e => { if (live) setAuxiliaryError(errText(e)); });
    void reloadProfiles();
    api.fetchOrchestration().then(r => { if (live) setOrchestration(r); }).catch(e => { if (live) setAuxiliaryError(errText(e)); });
    if ('fetchConfig' in api) {
      api.fetchConfig().then(r => { if (live) { setConfig(r); setConfigError(''); } }).catch(e => { if (live) setConfigError(errText(e)); });
    }
    if ('fetchModelOptions' in api) {
      api.fetchModelOptions().then(r => { if (live) { setModelOptions(r); setModelOptionsError(''); } }).catch(e => { if (live) setModelOptionsError(errText(e)); });
    }
    return () => { live = false; profilesRequest.current++; };
  // Initial metadata; board refreshes below.
  }, []);

  const loadBoardTelemetry = useCallback((forSlug: string, requestGeneration: number, severity = severityRef.current) => {
    if ('fetchAssignees' in api) {
      void api.fetchAssignees(forSlug).then(r => {
        if (sameScope(forSlug, requestGeneration)) setKnownAssignees(r.assignees || []);
      }).catch(() => {});
    }
    if ('fetchStats' in api) {
      void api.fetchStats(forSlug).then(r => {
        if (sameScope(forSlug, requestGeneration)) setStats(r);
      }).catch(() => {});
    }
    const workerRequest = ++workersRequest.current;
    if (!boardRef.current) setWorkersState('loading');
    if ('fetchActiveWorkers' in api) {
      void api.fetchActiveWorkers(forSlug).then(r => {
        if (!sameScope(forSlug, requestGeneration) || workerRequest !== workersRequest.current) return;
        if (!Array.isArray(r.workers)) throw new Error('Invalid workers response');
        setActiveWorkers(r); setWorkersState('ready');
      }).catch(() => {
        if (sameScope(forSlug, requestGeneration) && workerRequest === workersRequest.current) {
          setActiveWorkers(null); setWorkersState('error');
        }
      });
    } else setWorkersState('error');
    if ('fetchDiagnostics' in api) {
      void api.fetchDiagnostics(forSlug, severity || undefined).then(r => {
        if (sameScope(forSlug, requestGeneration)) setBoardDiagnostics(r);
      }).catch(() => {});
    }
  }, []);

  const loadBoard = useCallback(async (forSlug = slugRef.current, includeArchived = archived) => {
    const requestGeneration = generation.current;
    const request = ++boardRequest.current;
    ++workersRequest.current;
    if (!boardRef.current) setWorkersState('loading');
    try {
      const result = await api.fetchBoard(forSlug, includeArchived);
      if (requestGeneration !== generation.current || forSlug !== slugRef.current || request !== boardRequest.current) return null;
      setBoard(result);
      const running = new Map(result.columns.flatMap(column => column.tasks)
        .filter(task => task.status === 'running').map(task => [task.id, task.current_run_id]));
      setActiveWorkers(previous => previous ? { ...previous, workers: previous.workers.filter(worker =>
        running.has(worker.task_id) && (running.get(worker.task_id) == null || running.get(worker.task_id) === worker.run_id)) } : null);
      cursorRef.current = Math.max(cursorRef.current, result.latest_event_id || 0);
      setError('');
      loadBoardTelemetry(forSlug, requestGeneration);
      return result;
    } catch (e) {
      if (requestGeneration === generation.current && forSlug === slugRef.current && request === boardRequest.current) {
        setError(errText(e)); setActiveWorkers(null); setWorkersState('error');
      }
      return null;
    }
  }, [archived, loadBoardTelemetry]);

  useEffect(() => {
    if (!slug) return;
    const currentGeneration = ++generation.current;
    const request = ++boardRequest.current;
    ++workersRequest.current;
    setActiveWorkers(null); setWorkersState('loading');
    cursorRef.current = 0;
    if (reconnectRef.current) clearTimeout(reconnectRef.current);
    socketRef.current?.close(); socketRef.current = null;
    let cancelled = false;
    const openSocket = (cursor: number) => {
      if (cancelled || generation.current !== currentGeneration) return;
      socketRef.current = api.createKanbanSocket(slug, cursor, frame => {
        if (cancelled || generation.current !== currentGeneration || slugRef.current !== slug) return;
        if (typeof frame.cursor === 'number') cursorRef.current = Math.max(cursorRef.current, frame.cursor);
        if (frame.events?.length) void loadBoard(slug, archived);
      }, () => {
        if (cancelled || generation.current !== currentGeneration) return;
        reconnectRef.current = setTimeout(() => openSocket(cursorRef.current), RECONNECT_MS);
      });
    };
    void api.fetchBoard(slug, archived).then(result => {
      if (cancelled || generation.current !== currentGeneration || slugRef.current !== slug) return;
      if (request === boardRequest.current) {
        setBoard(result); setError('');
        cursorRef.current = result.latest_event_id || 0;
        loadBoardTelemetry(slug, currentGeneration);
      }
      openSocket(cursorRef.current);
    }).catch(e => { if (!cancelled && generation.current === currentGeneration && request === boardRequest.current) {
      setError(errText(e)); setActiveWorkers(null); setWorkersState('error');
    } });
    const poll = setInterval(() => { void loadBoard(slug, archived); }, POLL_MS);
    return () => { cancelled = true; generation.current++; clearInterval(poll); if (reconnectRef.current) clearTimeout(reconnectRef.current); socketRef.current?.close(); socketRef.current = null; };
  }, [slug, archived, loadBoard, loadBoardTelemetry]);

  const activeSlug = slug || boards?.current || 'default';
  const activeMeta: BoardMeta | undefined = boards?.boards.find(b => b.slug === activeSlug);
  const columns = useMemo(() => board?.columns.map(c => c.name) || ['triage', 'todo', 'ready', 'running', 'blocked', 'review', 'done'], [board]);
  const allTasks = useMemo(() => board?.columns.flatMap(c => c.tasks) || [], [board]);
  const refresh = async () => { await Promise.all([reloadBoards().catch(e => setError(errText(e))), loadBoard(activeSlug)]); };
  const onSeverityChange = async (nextSeverity: string) => {
    setDiagSeverity(nextSeverity);
    severityRef.current = nextSeverity;
    if ('fetchDiagnostics' in api) {
      const requestGeneration = generation.current;
      try {
        const res = await api.fetchDiagnostics(activeSlug, nextSeverity || undefined);
        if (sameScope(activeSlug, requestGeneration)) setBoardDiagnostics(res);
      } catch (e) {
        if (sameScope(activeSlug, requestGeneration)) setError(errText(e));
      }
    }
  };
  const onMove = async (id: string, status: string) => {
    if (!boardRef.current || isLockedTarget(status)) { setError(k.ui.lockedLaneError); return; }
    const operationGeneration = generation.current;
    const previous = boardRef.current; setBoard(moveCard(previous, id, status));
    try { await api.patchTask(activeSlug, id, {status}); if (sameScope(activeSlug, operationGeneration)) await loadBoard(activeSlug); }
    catch (e) { if (sameScope(activeSlug, operationGeneration)) { setBoard(previous); setError(errText(e)); } }
  };
  const onDelete = async (id: string) => {
    if (!window.confirm(k.ui.confirmDeleteTask)) return;
    const operationGeneration = generation.current;
    try { await api.deleteTask(activeSlug, id); if (sameScope(activeSlug, operationGeneration)) { setOpenId(current => current === id ? null : current); await loadBoard(activeSlug); } }
    catch (e) { if (sameScope(activeSlug, operationGeneration)) setError(errText(e)); }
  };
  const onBulk = async (patch: Record<string, unknown>) => {
    const ids = [...selected];
    const operationGeneration = generation.current;
    try {
      const result = await api.bulkTasks(activeSlug, ids, patch);
      if (!sameScope(activeSlug, operationGeneration)) return;
      const failed = result.results.filter(r => !r.ok);
      await loadBoard(activeSlug);
      if (!sameScope(activeSlug, operationGeneration)) return;
      if (failed.length) { setSelected(new Set(failed.map(r => r.id))); setError(`${failed.length} of ${ids.length} tasks refused: ${failed.map(r => r.error).filter(Boolean).join('; ')}`); }
      else { setSelected(new Set()); setError(''); }
    } catch (e) { if (sameScope(activeSlug, operationGeneration)) setError(errText(e)); }
  };
  const onBulkDelete = async () => {
    const ids = [...selected];
    if (!ids.length || !window.confirm(k.ui.confirmDeleteSelected(ids.length))) return;
    const operationGeneration = generation.current;
    const outcomes = await Promise.allSettled(ids.map(id => api.deleteTask(activeSlug, id)));
    if (!sameScope(activeSlug, operationGeneration)) return;
    const failed = ids.flatMap((id, i) => outcomes[i].status === 'rejected' ? [{ id, error: errText((outcomes[i] as PromiseRejectedResult).reason) }] : []);
    await loadBoard(activeSlug);
    if (!sameScope(activeSlug, operationGeneration)) return;
    setSelected(new Set(failed.map(item => item.id)));
    setError(failed.length ? `${failed.length} of ${ids.length} tasks refused: ${failed.map(item => item.error).join('; ')}` : '');
  };
  const onDispatch = async () => {
    const operationGeneration = generation.current;
    try {
      const result = await api.dispatch(activeSlug);
      if (!sameScope(activeSlug, operationGeneration)) return;
      const left = (result.skipped ?? []).map(item => ` Card ${item.task_id} was not started: ${item.detail}`).join('');
      if (result.reason === 'board_paused') {
        setNotice(''); setError(k.ui.boardPaused);
      } else if (!result.ok || result.status === 'refused') {
        setNotice(''); setError(`Dispatch refused: ${result.reason || 'the server did not accept the request'}`);
      } else if (result.status === 'busy') {
        setError(''); setNotice(k.ui.dispatchBusy);
      } else if (result.status === 'queued' && Array.isArray(result.queued) && result.queued.length === 0) {
        setError(''); setNotice(k.ui.dispatchNoItems + left);
      } else if (result.status === 'queued' && Array.isArray(result.queued) && result.queued.length > 0) {
        const requests = result.queued.map(item => `card ${item.task_id} · queue ${item.queue_id} (${item.status})`).join(', ');
        setError(''); setNotice(`${result.queued.length} signed queue item${result.queued.length === 1 ? '' : 's'} returned · ${requests}. Approved or running items may have advanced earlier.${left}`);
      } else {
        setNotice(''); setError(`Unexpected dispatch response: ${result.status || 'missing status'}`);
      }
    }
    catch (e) { if (sameScope(activeSlug, operationGeneration)) setError(errText(e)); }
  };
  /** A button of a warning in the board's list: the same press as on the card. */
  const onDiagnostic = async (taskId: string, press: DiagnosticPress): Promise<boolean> => {
    const operationGeneration = generation.current;
    setPressing(true); setError(''); setNotice('');
    let said = '', refused = '';
    try { said = (await api.pressDiagnosticAction(activeSlug, taskId, press)).said; }
    catch (e) { refused = errText(e); }
    if (sameScope(activeSlug, operationGeneration)) await loadBoard(activeSlug);
    if (sameScope(activeSlug, operationGeneration)) { if (refused) setError(refused); else setNotice(said); }
    setPressing(false);
    return !refused;
  };
  const onOrchestration = async (change: Parameters<typeof api.saveOrchestration>[0]) => {
    try { setOrchestration(await api.saveOrchestration(change)); setError(''); }
    catch (e) { setError(errText(e)); }
  };
  /** What the model was asked today moves while the page is open. */
  const onReadOrchestration = () => { api.fetchOrchestration().then(setOrchestration, () => undefined); };
  const boardOff = error.includes('(llm.kanban)');
  const viewGeneration = generation.current;
  return <section className="nerva-kanban" aria-label={k.title}>
    <div className="kb-header">
      <div><span className="kb-eyebrow">NERVA · KANBAN</span><h2>{k.title}</h2></div>
      <BoardSwitcher boards={boards?.boards || []} current={activeSlug} projects={projects} paused={board?.dispatch_paused} onSwitch={setSlug} onRefresh={refresh} onError={setError} onNotice={setNotice} />
      <button type="button" onClick={() => setShowOps(v => !v)}>{k.ui.statsAndDiagnostics}{boardDiagnostics?.count ? ` · ⚠ ${boardDiagnostics.count}` : ''}</button>
      <button type="button" onClick={() => setAddSwarm(true)}>{k.ui.newSwarm}</button>
      <button type="button" onClick={() => setAddStatus('triage')}>{k.newTask}</button>
    </div>
    {error && <div className="kb-alert" role="alert">{error}<button type="button" aria-label={k.ui.dismissError} onClick={() => setError('')}><span aria-hidden="true">×</span></button></div>}
    {notice && <div className="kb-notice" role="status">{notice}</div>}
    {boardOff && <div className="kb-notice" role="note">{k.ui.boardOff}</div>}
    {config?.dispatch_enabled === false && !boardOff && <div className="kb-notice" role="note">{k.ui.dispatchOff}</div>}
    {board?.dispatch_paused && <div className="kb-notice" role="note">{k.ui.boardPaused}</div>}
    <section className="kb-active-workers" aria-label={k.ui.activeWorkers} aria-live="polite">
      <h3>{k.ui.activeWorkers}{workersState === 'ready' && activeWorkers?.workers.length ? ` (${activeWorkers.workers.length})` : ''}</h3>
      {workersState === 'loading' ? <span className="kb-muted">{k.ui.loadingActiveWorkers}</span>
        : workersState === 'error' ? <span className="kb-muted">{k.ui.activeWorkersUnavailable}</span>
        : activeWorkers?.workers.length ? <ul>{activeWorkers.workers.map(w => <li key={w.run_id}>
          <strong>{w.profile || w.task_assignee || 'worker'}</strong><button type="button" onClick={() => setOpenId(w.task_id)}>{w.task_title || w.task_id}</button>
        </li>)}</ul> : <span className="kb-muted">{k.ui.noActiveWorkers}</span>}
    </section>
    {showOps && <div role="region" className="kb-ops-panel" aria-label={k.ui.statsAndDiagnosticsRegion}>
      <div className="kb-ops-col">
        <h4>{k.ui.boardStats}</h4>
        {stats ? <>
          <div className="kb-inline-actions">{Object.entries(stats.by_status).map(([st, count]) => <span key={st} className="kb-chip">{st}: {count}</span>)}</div>
          <p className="kb-muted">{k.ui.oldestReadyWait(stats.oldest_ready_age_seconds != null ? `${stats.oldest_ready_age_seconds}s` : k.ui.none)}</p>
        </> : <span className="kb-muted">{k.ui.noStatsLoaded}</span>}
      </div>
      <div className="kb-ops-col">
        <div className="kb-inline-actions">
          <h4>{k.ui.diagnosticsCount(boardDiagnostics?.count ?? 0)}</h4>
          <select aria-label={k.ui.diagnosticSeverity} value={diagSeverity} onChange={e => void onSeverityChange(e.target.value)}>
            <option value="">{k.ui.allSeverities}</option>
            <option value="warning">{k.ui.severityWarningPlus}</option>
            <option value="error">{k.ui.severityErrorPlus}</option>
            <option value="critical">{k.ui.severityCritical}</option>
          </select>
        </div>
        {boardDiagnostics?.diagnostics.length ? <ul className="kb-ops-list">{boardDiagnostics.diagnostics.map(row => <li key={row.task_id}>
          <button type="button" onClick={() => setOpenId(row.task_id)}>{row.task_title || row.task_id}</button>
          <Diagnostics items={row.diagnostics} busy={pressing} showSeverity onPress={press => onDiagnostic(row.task_id, press)}
            onOpen={tab => { setOpenId(row.task_id); setOpenTab(tab); }} onSay={setNotice} />
        </li>)}</ul> : <span className="kb-muted">{k.ui.noActiveDiagnostics}</span>}
      </div>
    </div>}
    <BoardCanvas board={board} meta={activeMeta} profiles={profiles} profilesEditable={profilesEditable} profilesError={profilesError} knownAssignees={knownAssignees} orchestration={orchestration} config={config} configError={configError} auxiliaryError={auxiliaryError} selected={selected} onSelect={setSelected} onOpen={setOpenId} onAdd={setAddStatus} onMove={onMove} onDelete={onDelete} onBulk={onBulk} onBulkDelete={onBulkDelete} onDispatch={onDispatch} archived={archived} onArchived={setArchived} onRefreshProfiles={reloadProfiles} onOrchestration={onOrchestration} onReadOrchestration={onReadOrchestration} />
    {addStatus && <NewTaskDialog target={addStatus} board={activeMeta} slug={activeSlug} profiles={profiles} knownAssignees={knownAssignees} existingAssignees={board?.assignees} orchestration={orchestration} modelOptions={modelOptions} modelOptionsError={modelOptionsError} parents={allTasks} onClose={() => { if (sameScope(activeSlug, viewGeneration)) setAddStatus(null); }} onCreated={async () => { if (sameScope(activeSlug, viewGeneration)) { setAddStatus(null); await loadBoard(activeSlug); } }} />}
    {addSwarm && <SwarmDialog slug={activeSlug} profiles={profiles} onClose={() => setAddSwarm(false)} onCreated={rootId => { if (sameScope(activeSlug, viewGeneration)) { setAddSwarm(false); setOpenId(rootId); void loadBoard(activeSlug); } }} />}
    {openId && <TaskDrawer slug={activeSlug} id={openId} columns={columns} profiles={profiles} knownAssignees={knownAssignees} allTasks={allTasks} modelOptions={modelOptions} modelOptionsError={modelOptionsError} onRefreshModelOptions={reloadModelOptions} onOpen={id => { if (sameScope(activeSlug, viewGeneration)) setOpenId(id); }} onClose={() => { if (sameScope(activeSlug, viewGeneration)) setOpenId(current => current === openId ? null : current); }} onChanged={() => sameScope(activeSlug, viewGeneration) ? loadBoard(activeSlug) : undefined} onDiscussResult={onDiscussResult} initialTab={openTab} />}
  </section>;
}
export default KanbanView;
