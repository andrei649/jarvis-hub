import { useEffect, useMemo, useState, type DragEvent, type FormEvent } from 'react';
import { showDateTime } from '../../clock';
import * as api from './api';
import { columnHelp, columnLabel, useKanban } from './i18n';
import {
  columnMeta,
  type BoardMeta,
  type KanbanAssignee,
  type KanbanBoard,
  type KanbanConfig,
  type KanbanModelOptionsResponse,
  type KanbanProfile,
  type KanbanTask,
  type OrchestrationSettings,
  type TaskEstimate,
} from './types';
import { errText, isLockedTarget } from './KanbanView';

export const shortId = (id: string) => id.replace(/^t_/, '').slice(0, 6);
export const ago = (seconds?: number | null): string => {
  if (!seconds) return '';
  const elapsed = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
  if (elapsed < 60) return `${elapsed}s ago`;
  if (elapsed < 3600) return `${Math.floor(elapsed / 60)}m ago`;
  if (elapsed < 86400) return `${Math.floor(elapsed / 3600)}h ago`;
  return `${Math.floor(elapsed / 86400)}d ago`;
};
export function arcState(task: KanbanTask, fallbackAssignee = ''): 'running' | 'stale' | 'queued' | null {
  if (task.status === 'running') {
    return task.last_heartbeat_at && Date.now() / 1000 - task.last_heartbeat_at > 120 ? 'stale' : 'running';
  }
  if (task.status === 'triage' || task.status === 'review' || (task.status === 'ready' && (task.assignee || fallbackAssignee))) return 'queued';
  return null;
}
function RunClock({ task }: { task: KanbanTask }) {
  const k = useKanban();
  const [, tick] = useState(0);
  useEffect(() => { const timer = setInterval(() => tick(v => v + 1), 1000); return () => clearInterval(timer); }, []);
  const start = task.current_run_started_at ?? task.started_at;
  if (!start) return null;
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - start));
  const elapsed = seconds < 60 ? `${seconds}s` : seconds < 3600 ? `${Math.floor(seconds / 60)}m ${seconds % 60}s` : `${Math.floor(seconds / 3600)}h ${Math.floor(seconds % 3600 / 60)}m`;
  return <span className="kb-running-clock">{k.working} · {elapsed}</span>;
}
function Card({ task, selected, onOpen, onSelect, onDelete, onMove, columns, fallbackAssignee }: {
  task: KanbanTask; selected: boolean; onOpen: (id: string) => void; onSelect: (id: string) => void;
  onDelete: (id: string) => void; onMove: (id: string, status: string) => void; columns: string[]; fallbackAssignee: string;
}) {
  const k = useKanban();
  const [menu, setMenu] = useState(false);
  const [dragging, setDragging] = useState(false);
  const arc = arcState(task, fallbackAssignee);
  const attached = task.assignee || (task.status === 'ready' ? fallbackAssignee : '');
  const result = task.result?.trim();
  const latestSummary = task.latest_summary?.trim();
  const summary = task.status === 'done' ? result || latestSummary : task.latest_summary || task.body;
  const snippet = task.status === 'done' && summary && summary.length > 200 ? `${summary.slice(0, 200)}…` : summary;
  return <article className={`kb-card${selected ? ' kb-card--selected' : ''}${dragging ? ' kb-card--dragging' : ''}`} style={{ borderLeftColor: columnMeta(task.status).tone }} draggable
    onDragStart={e => { e.dataTransfer.setData('text/plain', task.id); e.dataTransfer.effectAllowed = 'move'; setDragging(true); }} onDragEnd={() => setDragging(false)}
    onClick={e => (e.metaKey || e.ctrlKey) ? onSelect(task.id) : onOpen(task.id)}
    onContextMenu={e => { e.preventDefault(); setMenu(v => !v); }} tabIndex={0}
    onKeyDown={e => { if (e.key === 'Enter') onOpen(task.id); if (e.key === ' ') { e.preventDefault(); onSelect(task.id); } }}>
    {arc === 'running' || arc === 'stale' ? <span role="status" className={`kb-arc kb-arc--${arc}`} aria-label={arc === 'stale' ? k.noHeartbeat : k.arcRunning} /> : null}
    <div className="kb-card-title">{task.title || task.id}</div>
    {task.status === 'done' && <div className="kb-card-source">{result ? k.result : latestSummary ? k.latestSummary : k.noRecordedResult}</div>}
    {snippet && <div className="kb-card-summary">{snippet}</div>}
    {task.status === 'scheduled' && task.wake_at && <div className="kb-card-source">{k.ui.wakesOn(showDateTime(task.wake_at * 1000))}</div>}
    <div className="kb-card-meta">
      {task.assignee && <span className="kb-avatar" title={task.assignee}>{task.assignee.slice(0, 1).toUpperCase()}</span>}
      {task.status === 'done' && task.assignee && <span role="note" aria-label={`${k.assignee}: ${task.assignee}`}>{task.assignee}</span>}
      {arc === 'queued' && attached && <span title={k.attachedTip(attached)}>{task.assignee ? attached : `→ ${attached}`}</span>}
      {arc === 'running' && <RunClock task={task} />}
      {task.status === 'ready' && !attached && <span className="kb-warning">{k.wontRun}</span>}
      {typeof task.priority === 'number' && task.priority > 0 && <span title={k.priority}>↑{task.priority}</span>}
      {!!task.progress?.total && <span>{task.progress.done}/{task.progress.total}</span>}
      {!!task.comment_count && <span>◌ {task.comment_count}</span>}
      {!!task.warnings?.count && <span className="kb-warning">⚠ {task.warnings.count}</span>}
      <span className="kb-card-age">{ago(task.created_at)}</span><span className="kb-id">{shortId(task.id)}</span>
    </div>
    {menu && <div className="kb-card-menu" onClick={e => e.stopPropagation()}>
      <button type="button" onClick={() => { setMenu(false); onOpen(task.id); }}>{k.open}</button>
      <button type="button" onClick={() => { setMenu(false); onSelect(task.id); }}>{selected ? k.deselect : k.select('⌘/Ctrl')}</button>
      {columns.filter(c => c !== task.status && !isLockedTarget(c)).map(c => <button key={c} type="button" onClick={() => { setMenu(false); onMove(task.id, c); }}>{k.moveTo(columnLabel(k, c))}</button>)}
      <button type="button" onClick={() => { setMenu(false); onDelete(task.id); }}>{k.delete}</button>
    </div>}
  </article>;
}
function Column({ name, tasks, columns, selected, collapsed, onToggle, onAdd, onOpen, onSelect, onMove, onDelete, fallbackAssignee }: {
  name: string; tasks: KanbanTask[]; columns: string[]; selected: Set<string>; collapsed: boolean; onToggle: () => void;
  onAdd: (status: string) => void; onOpen: (id: string) => void; onSelect: (id: string) => void; onMove: (id: string, status: string) => void; onDelete: (id: string) => void; fallbackAssignee: string;
}) {
  const k = useKanban(); const [over, setOver] = useState(false);
  const label = columnLabel(k, name); const tone = columnMeta(name).tone; const locked = isLockedTarget(name);
  const dragHandlers = { onDragOver: (e: DragEvent<HTMLElement>) => { if (locked) { e.dataTransfer.dropEffect = 'none'; return; } e.preventDefault(); e.dataTransfer.dropEffect = 'move'; setOver(true); },
    onDragLeave: () => setOver(false), onDrop: (e: DragEvent<HTMLElement>) => { e.preventDefault(); setOver(false); if (!locked) { const id = e.dataTransfer.getData('text/plain'); if (id) onMove(id, name); } } };
  if (collapsed) return <div className={`kb-lane kb-lane--collapsed${over ? ' kb-lane--over' : ''}`} data-testid={`lane-${name}`} {...dragHandlers}>
    <button type="button" aria-label={k.expand(label)} onClick={onToggle}><span style={{ background: tone }} className="kb-dot" />{label} <small>{tasks.length}</small></button>
  </div>;
  return <section className={`kb-lane${over ? ' kb-lane--over' : ''}`} data-testid={`lane-${name}`} {...dragHandlers}>
    <div className="kb-lane-header"><span className="kb-dot" style={{ background: tone }} /><button type="button" title={columnHelp(k, name)} onClick={onToggle} aria-label={k.collapse(label)}>{label} <small>{tasks.length}</small></button>
      {!locked && <button type="button" aria-label={k.newTaskIn(label)} onClick={() => onAdd(name)}><span aria-hidden="true">＋</span></button>}</div>
    <div className="kb-lane-cards">{tasks.length ? tasks.map(task => <Card key={task.id} task={task} selected={selected.has(task.id)} onOpen={onOpen} onSelect={onSelect} onDelete={onDelete} onMove={onMove} columns={columns} fallbackAssignee={fallbackAssignee} />) : <span className="kb-empty">{k.empty}</span>}</div>
  </section>;
}
export function BoardCanvas({
  board, meta, profiles, profilesEditable = true, profilesError = '', knownAssignees = [], orchestration, config = null, configError = '', auxiliaryError,
  selected, onSelect, onOpen, onAdd, onMove, onDelete, onBulk, onBulkDelete, onDispatch, archived, onArchived, onRefreshProfiles, onOrchestration, onReadOrchestration,
}: {
  board: KanbanBoard | null; meta?: BoardMeta; profiles: KanbanProfile[]; profilesEditable?: boolean; profilesError?: string; knownAssignees?: KanbanAssignee[];
  orchestration: OrchestrationSettings | null; config?: KanbanConfig | null; configError?: string; auxiliaryError: string;
  selected: Set<string>; onSelect: (ids: Set<string>) => void; onOpen: (id: string) => void; onAdd: (status: string) => void;
  onMove: (id: string, status: string) => void; onDelete: (id: string) => void; onBulk: (patch: Record<string, unknown>) => void;
  onBulkDelete: () => void; onDispatch: () => void; archived: boolean; onArchived: (v: boolean) => void;
  onRefreshProfiles?: () => Promise<void> | void;
  onOrchestration?: (change: api.OrchestrationChange) => Promise<void> | void;
  onReadOrchestration?: () => void;
}) {
  const k = useKanban();
  const [search, setSearch] = useState(''); const [assignee, setAssignee] = useState(''); const [tenant, setTenant] = useState('');
  const [groupRunning, setGroupRunning] = useState(false); const [showFilters, setShowFilters] = useState(false); const [showOrchestration, setShowOrchestration] = useState(false);
  const [profileDrafts, setProfileDrafts] = useState<Record<string, string>>({});
  const [customProfile, setCustomProfile] = useState('default');
  const [profileBusy, setProfileBusy] = useState<string | null>(null);
  const [profileError, setProfileError] = useState('');
  const [profileNotice, setProfileNotice] = useState('');
  const [introDismissed, setIntroDismissed] = useState(() => { try { return localStorage.getItem('nerva.kanban.intro') === 'dismissed'; } catch { return false; } });
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>(() => { try { return JSON.parse(localStorage.getItem('nerva.kanban.collapsed') || '{}'); } catch { return {}; } });
  const names = board?.columns.map(c => c.name) || [];
  const assigneeChoices = useMemo(() => {
    const seen = new Set<string>();
    for (const p of profiles) if (p.name) seen.add(p.name);
    for (const a of knownAssignees) if (a.name) seen.add(a.name);
    for (const a of board?.assignees || []) if (a) seen.add(a);
    return [...seen].sort();
  }, [profiles, knownAssignees, board]);
  const editableProfiles = useMemo(() => {
    if (profiles.length) return profiles.map(p => ({ name: p.name, description: p.description || '' }));
    if (knownAssignees.length) return knownAssignees.map(a => ({ name: a.name, description: '' }));
    return customProfile.trim() ? [{ name: customProfile.trim(), description: '' }] : [];
  }, [profiles, knownAssignees, customProfile]);
  const saveProfile = async (profileName: string) => {
    setProfileBusy(profileName); setProfileError(''); setProfileNotice('');
    try {
      const description = profileDrafts[profileName] ?? editableProfiles.find(p => p.name === profileName)?.description ?? '';
      await api.updateProfileDescription(profileName, description.trim() || null);
      await onRefreshProfiles?.();
      setProfileNotice(`Saved description for ${profileName}.`);
    } catch (e) { setProfileError(errText(e)); }
    finally { setProfileBusy(null); }
  };
  const autoDescribe = async (profileName: string) => {
    setProfileBusy(profileName); setProfileError(''); setProfileNotice('');
    try {
      const res = await api.describeProfileAuto(profileName, true);
      if (typeof res?.description === 'string') setProfileDrafts(prev => ({ ...prev, [profileName]: res.description! }));
      await onRefreshProfiles?.();
      setProfileNotice(`Updated auto-description for ${profileName}.`);
    } catch (e) { setProfileError(errText(e)); }
    finally { setProfileBusy(null); }
  };
  const filtered = useMemo(() => board?.columns.map(c => ({ ...c, tasks: c.tasks.filter(t => {
    const q = search.trim().toLowerCase();
    return (!q || [t.title, t.body, t.id].some(v => v?.toLowerCase().includes(q))) && (!assignee || t.assignee === assignee) && (!tenant || t.tenant === tenant);
  }) })) || [], [board, search, assignee, tenant]);
  const select = (id: string) => { const next = new Set(selected); if (!next.delete(id)) next.add(id); onSelect(next); };
  useEffect(() => {
    if (!board) return;
    // Bolt Optimization: Single-pass Set population avoids intermediate array allocations from flatMap() and map()
    const alive = new Set<string>();
    for (let i = 0; i < board.columns.length; i++) {
      const colTasks = board.columns[i].tasks;
      for (let j = 0; j < colTasks.length; j++) alive.add(colTasks[j].id);
    }
    if ([...selected].some(id => !alive.has(id))) onSelect(new Set([...selected].filter(id => alive.has(id))));
  }, [board]);
  useEffect(() => { const key = (e: KeyboardEvent) => { if (e.key === 'Escape' && selected.size) onSelect(new Set()); }; window.addEventListener('keydown', key); return () => window.removeEventListener('keydown', key); }, [selected]);
  const toggleCollapse = (name: string) => { const next = { ...collapsed, [name]: !(collapsed[name] ?? (filtered.find(c => c.name === name)?.tasks.length === 0)) }; setCollapsed(next); try { localStorage.setItem('nerva.kanban.collapsed', JSON.stringify(next)); } catch { /* storage disabled */ } };
  // Bolt Optimization: Single-pass task counts memoized on board to avoid multiple array scans on every render
  const { totalTasks, runningTasksCount, readyTasksCount } = useMemo(() => {
    let total = 0, running = 0, ready = 0;
    if (board?.columns) {
      for (let i = 0; i < board.columns.length; i++) {
        const col = board.columns[i];
        const count = col.tasks.length;
        total += count;
        if (col.name === 'running') running = count;
        else if (col.name === 'ready') ready = count;
      }
    }
    return { totalTasks: total, runningTasksCount: running, readyTasksCount: ready };
  }, [board]);
  return <>
    <div className="kb-toolbar"><span title={k.countTip(runningTasksCount, readyTasksCount)}>{k.ui.tasksCount(totalTasks)}</span>
      <input aria-label={k.ui.searchTasks} placeholder={k.filterCards} value={search} onChange={e => setSearch(e.target.value)} />
      <button type="button" onClick={() => setShowFilters(v => !v)}>{k.filters}</button>
      <button type="button" onClick={() => { if (!showOrchestration) onReadOrchestration?.(); setShowOrchestration(v => !v); }}>{k.ui.orchestration}</button>
      <button type="button" onClick={onDispatch}>{k.ui.requestDispatch}</button>
    </div>
    {showFilters && <div className="kb-filters">
      <label>{k.assignee} <select value={assignee} onChange={e => setAssignee(e.target.value)}><option value="">{k.allProfiles}</option>{assigneeChoices.map(a => <option key={a}>{a}</option>)}</select></label>
      <label>{k.metaTenant} <select value={tenant} onChange={e => setTenant(e.target.value)}><option value="">{k.allTenants}</option>{board?.tenants.map(t => <option key={t}>{t}</option>)}</select></label>
      <label><input type="checkbox" checked={archived} onChange={e => onArchived(e.target.checked)} />{k.showArchived}</label>
      <label><input type="checkbox" checked={groupRunning} onChange={e => setGroupRunning(e.target.checked)} />{k.groupRunning}</label>
    </div>}
    {showOrchestration && <div role="region" className="kb-orchestration" aria-label={k.orchestrationSettings}>
      <h3>{k.orchestrationSettings}</h3>
      <p className="kb-muted">{auxiliaryError || k.ui.orchestrationNote}</p>
      {config ? <p className="kb-muted">Runtime config loaded ({Object.keys(config).length} keys).</p> : configError ? <p className="kb-muted">Runtime config: {configError}</p> : null}
      {([['orchestrator_profile', k.orchestratorProfile], ['default_assignee', k.defaultAssignee]] as const).map(([field, label]) => {
        const chosen = orchestration?.[field] || '';
        return <label key={field}>{label}<select disabled={!orchestration || !onOrchestration} value={chosen} onChange={e => void onOrchestration?.({ [field]: e.target.value || null })}>
          <option value="">{orchestration ? k.ui.nobody : k.ui.unavailable}</option>
          {chosen && !profiles.some(p => p.name === chosen) && <option value={chosen}>{chosen}{orchestration?.[`resolved_${field}`] ? '' : ` · ${k.ui.unavailable}`}</option>}
          {profiles.map(p => <option key={p.name} value={p.name}>{p.name}</option>)}
        </select></label>;
      })}
      <label><input type="checkbox" aria-label={k.ui.autoDecomposeShort} checked={Boolean(orchestration?.auto_decompose)} disabled={!orchestration || !onOrchestration}
        onChange={e => void onOrchestration?.({ auto_decompose: e.target.checked })} />{k.ui.autoDecomposeShort}</label>
      <p className="kb-muted">{k.ui.autoDecomposeNote(orchestration?.planning?.per_pass ?? 1)}</p>
      <label><input type="checkbox" checked={orchestration?.auto_promote_children === false} disabled={!orchestration || !onOrchestration}
        onChange={e => void onOrchestration?.({ auto_promote_children: !e.target.checked })} />{k.ui.readFirst}</label>
      <p className="kb-muted">{k.ui.readFirstNote}</p>
      {orchestration?.planning && <p className="kb-muted">{k.ui.planningUsed(orchestration.planning.used, orchestration.planning.daily)}</p>}
      <h4>{profilesEditable ? k.profileDescriptions : k.ui.registeredProfiles}</h4>
      {!profilesEditable && <p className="kb-muted">{k.ui.registeredProfilesReadonly}</p>}
      {!profilesEditable && profiles.map(p => <div className="kb-profile-row" key={p.name}><strong>{p.name}</strong>{p.description && <span className="kb-muted">{p.description}</span>}</div>)}
      {profilesEditable && !profiles.length && !knownAssignees.length && <label>Target profile<input aria-label="Target profile" value={customProfile} onChange={e => setCustomProfile(e.target.value)} /></label>}
      {profilesEditable && editableProfiles.map(p => <div className="kb-profile-row" key={p.name}>
        <label>{p.name}<input aria-label={`Profile description ${p.name}`} value={profileDrafts[p.name] ?? p.description} onChange={e => setProfileDrafts(prev => ({ ...prev, [p.name]: e.target.value }))} placeholder={k.profileGoodAt} /></label>
        <div className="kb-inline-actions">
          <button type="button" aria-label={`Save profile ${p.name}`} disabled={profileBusy === p.name} onClick={() => void saveProfile(p.name)}>{k.save}</button>
          <button type="button" aria-label={`Auto-describe ${p.name}`} disabled={profileBusy === p.name} onClick={() => void autoDescribe(p.name)}>{k.auto}</button>
        </div>
      </div>)}
      {profileError && <div role="alert" className="kb-alert kb-span-full">{profileError}</div>}
      {profileNotice && <div role="status" className="kb-notice kb-span-full">{profileNotice}</div>}
    </div>}
    {profilesError && <div className="kb-muted" role="status">Agent profiles unavailable: {profilesError}. Existing task assignees remain selectable.</div>}
    {auxiliaryError && !showOrchestration && <div className="kb-muted" role="status">Additional Kanban options unavailable: {auxiliaryError}</div>}
    {board && !introDismissed && <div className="kb-intro"><p>{k.introBody}</p><button type="button" onClick={() => { setIntroDismissed(true); try { localStorage.setItem('nerva.kanban.intro', 'dismissed'); } catch { /* storage disabled */ } }}>{k.introGotIt}</button></div>}
    {!board ? <div className="kb-loading" role="status">{k.ui.loadingBoard}</div> : <div role="region" className="kb-lanes" aria-label={k.ui.kanbanBoardRegion}>
      {filtered.map(c => groupRunning && c.name === 'running' && c.tasks.length ? <div className="kb-running-groups" key={c.name}>{[...new Set(c.tasks.map(t => t.assignee || k.unassigned))].sort().map(name => <div key={name}><h4 className="kb-profile-heading">{name}</h4><Column name={c.name} tasks={c.tasks.filter(t => (t.assignee || k.unassigned) === name)} columns={names} selected={selected} collapsed={false} onToggle={() => setGroupRunning(false)} onAdd={onAdd} onOpen={onOpen} onSelect={select} onMove={onMove} onDelete={onDelete} fallbackAssignee="" /></div>)}</div> :
        <Column key={c.name} name={c.name} tasks={c.tasks} columns={names} selected={selected} collapsed={collapsed[c.name] ?? (board.columns.some(col => col.tasks.length > 0) && c.tasks.length === 0)} onToggle={() => toggleCollapse(c.name)} onAdd={onAdd} onOpen={onOpen} onSelect={select} onMove={onMove} onDelete={onDelete} fallbackAssignee="" />)}
    </div>}
    {selected.size > 0 && <div className="kb-selection" role="toolbar" aria-label={k.ui.selectedTasksToolbar}><strong>{k.nSelected(selected.size)}</strong>
      <select aria-label={k.ui.moveSelected} defaultValue="" onChange={e => { if (e.target.value) onBulk({status: e.target.value}); }}><option value="">{k.moveToShort}</option>{names.filter(n => !isLockedTarget(n)).map(n => <option key={n} value={n}>{columnLabel(k, n)}</option>)}</select>
      <select aria-label={k.ui.assignSelected} defaultValue="" onChange={e => onBulk({assignee: e.target.value === '__unassign__' ? '' : e.target.value})}><option value="">{k.assign}</option>{assigneeChoices.map(p => <option key={p}>{p}</option>)}<option value="__unassign__">{k.unassignAction}</option></select>
      <button type="button" onClick={() => onBulk({archive: true})}>{k.archive}</button><button type="button" aria-label={k.ui.deleteSelected} onClick={onBulkDelete}>{k.delete}</button><button type="button" aria-label={k.clearSelection} onClick={() => onSelect(new Set())}><span aria-hidden="true">×</span></button>
    </div>}
    {meta?.default_workdir && <div className="kb-board-workspace">{k.ui.boardWorkspace(meta.default_workdir)}</div>}
    {orchestration && <div className="kb-board-workspace">{k.ui.defaultAssigneeFooter(orchestration.resolved_default_assignee || k.ui.none)}</div>}
  </>;
}

export function NewTaskDialog({
  target, board, slug, profiles, knownAssignees = [], existingAssignees = [], orchestration, modelOptions = null, modelOptionsError = '', parents, onClose, onCreated,
}: {
  target: string; board?: BoardMeta; slug: string; profiles: KanbanProfile[]; knownAssignees?: KanbanAssignee[]; existingAssignees?: string[];
  orchestration: OrchestrationSettings | null; modelOptions?: KanbanModelOptionsResponse | null; modelOptionsError?: string;
  parents: KanbanTask[]; onClose: () => void; onCreated: () => void;
}) {
  const k = useKanban();
  const [title, setTitle] = useState(''); const [body, setBody] = useState(''); const [priority, setPriority] = useState('0');
  const [workspaceKind, setWorkspaceKind] = useState(board?.default_workspace_kind || 'scratch'); const [workspacePath, setWorkspacePath] = useState('');
  const [assignee, setAssignee] = useState(''); const [skills, setSkills] = useState(''); const [parent, setParent] = useState('');
  const [modelOverride, setModelOverride] = useState(''); const [providerOverride, setProviderOverride] = useState(''); const [reasoningEffort, setReasoningEffort] = useState('');
  const [draftEstimate, setDraftEstimate] = useState<TaskEstimate | null>(null); const [estimating, setEstimating] = useState(false);
  const [goalMode, setGoalMode] = useState(false); const [goalTurns, setGoalTurns] = useState('20');
  const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  const assigneeOptions = useMemo(() => {
    const seen = new Set<string>();
    for (const p of profiles) if (p.name) seen.add(p.name);
    for (const a of knownAssignees) if (a.name) seen.add(a.name);
    for (const name of existingAssignees) if (name) seen.add(name);
    return [...seen].sort();
  }, [profiles, knownAssignees, existingAssignees]);
  const runDraftEstimate = async () => {
    if (!title.trim() || estimating) return;
    setEstimating(true); setError(''); setDraftEstimate(null);
    try {
      const res = await api.estimateDraft(title.trim(), body.trim() || undefined);
      if (!res.ok) setError(res.reason || k.couldNotEstimate);
      else setDraftEstimate(res);
    } catch (e) { setError(errText(e)); }
    finally { setEstimating(false); }
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault(); if (!title.trim() || busy) return; setBusy(true); setError('');
    try {
      const result = await api.createTask(slug, { title: title.trim(), body: body.trim() || undefined, priority: Number(priority) || 0,
        triage: target === 'triage', assignee: assignee === '__parked__' ? undefined : assignee || orchestration?.resolved_default_assignee || undefined,
        parents: parent ? [parent] : undefined, skills: skills.split(',').map(s => s.trim()).filter(Boolean),
        workspace_kind: workspaceKind, workspace_path: workspaceKind !== 'scratch' && workspacePath.trim() ? workspacePath.trim() : undefined,
        ...(modelOverride.trim() ? { model_override: modelOverride.trim() } : {}),
        ...(providerOverride.trim() ? { provider_override: providerOverride.trim() } : {}),
        ...(reasoningEffort.trim() ? { reasoning_effort: reasoningEffort.trim() } : {}),
        ...(goalMode ? { goal_mode: true, goal_max_turns: Number(goalTurns) } : {}),
      });
      if (result.task && result.task.status !== target) await api.patchTask(slug, result.task.id, {status: target});
      onCreated();
    } catch (e) { setError(errText(e)); setBusy(false); }
  };
  return <div className="kb-overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}><div role="dialog" aria-modal="true" aria-label={k.newTask} className="kb-dialog kb-task-create">
    <header><h3>{k.newTaskIn(columnLabel(k, target))}</h3><button type="button" aria-label={k.close} onClick={onClose}><span aria-hidden="true">×</span></button></header>
    <form onSubmit={submit}>
      <label>{k.ui.titleLabel}<input autoFocus required value={title} onChange={e => setTitle(e.target.value)} placeholder={target === 'triage' ? k.titlePlaceholderTriage : k.titlePlaceholder} /></label>
      <label>{k.description}<textarea value={body} onChange={e => setBody(e.target.value)} placeholder={k.descPlaceholder} /></label>
      <div className="kb-grid-two"><label>{k.priority}<input type="number" value={priority} onChange={e => setPriority(e.target.value)} /></label>
      <label>{k.workspace}<select value={workspaceKind} onChange={e => setWorkspaceKind(e.target.value)}><option value="scratch">scratch</option><option value="dir">dir</option><option value="worktree">worktree</option></select></label></div>
      {workspaceKind !== 'scratch' && <label>{k.ui.workspaceOverrideShort}<input value={workspacePath} onChange={e => setWorkspacePath(e.target.value)} placeholder={board?.default_workdir || k.workspaceInherit} /></label>}
      <label>{k.assignee}<select value={assignee} onChange={e => setAssignee(e.target.value)}><option value="">{orchestration?.resolved_default_assignee ? `Default: ${orchestration.resolved_default_assignee}` : k.ui.unassignedCap}</option>
        {assigneeOptions.map(name => <option key={name} value={name}>{name}</option>)}
        {orchestration?.resolved_default_assignee && <option value="__parked__">{k.ui.parkUnassigned}</option>}</select></label>
      <label>{k.ui.skillsShort}<input value={skills} onChange={e => setSkills(e.target.value)} placeholder={k.skillsPlaceholder} /></label>
      {parents.length > 0 && <label>{k.ui.parentShort}<select value={parent} onChange={e => setParent(e.target.value)}><option value="">{k.noParent}</option>{parents.map(p => <option key={p.id} value={p.id}>{p.title}</option>)}</select></label>}
      <div className="kb-inline-actions">
        <button type="button" disabled={!title.trim() || busy || estimating} onClick={() => void runDraftEstimate()}>{estimating ? k.estimating : k.estimateEffort}</button>
        {draftEstimate && <span role="status" className="kb-muted">{draftEstimate.complexity ? `${draftEstimate.complexity} · ` : ''}{typeof draftEstimate.est_tokens === 'number' ? `${draftEstimate.est_tokens} ${k.tokUnit}` : k.roughEstimate}{draftEstimate.rationale ? ` — ${draftEstimate.rationale}` : ''}</span>}
      </div>
      <details><summary>{k.ui.modelOverrides}</summary>
        {modelOptionsError && <p className="kb-muted">Option catalog: {modelOptionsError}</p>}
        {modelOptions?.models?.length ? <label>{k.model}<select aria-label={k.ui.modelOverrideLabel} value={modelOverride} onChange={e => setModelOverride(e.target.value)}><option value="">{k.modelInherit}</option>{modelOptions.models.map(m => <option key={m.id} value={m.id}>{m.label || m.id}</option>)}</select></label>
          : <label>{k.ui.modelOverrideLabel}<input aria-label={k.ui.modelOverrideLabel} value={modelOverride} onChange={e => setModelOverride(e.target.value)} placeholder={k.modelInherit} /></label>}
        <div className="kb-grid-two">
          <label>{k.ui.providerOverrideLabel}<input aria-label={k.ui.providerOverrideLabel} value={providerOverride} onChange={e => setProviderOverride(e.target.value)} placeholder={k.ui.optionalProvider} /></label>
          <label>{k.ui.reasoningEffort}<select aria-label={k.ui.reasoningEffort} value={reasoningEffort} onChange={e => setReasoningEffort(e.target.value)}><option value="">{k.ui.inheritCap}</option><option value="none">none</option><option value="low">low</option><option value="medium">medium</option><option value="high">high</option></select></label>
        </div>
      </details>
      {!['review', 'done'].includes(target) && <label><input type="checkbox" checked={goalMode} onChange={e => setGoalMode(e.target.checked)} />{k.goalMode}</label>}
      {goalMode && <label>{k.ui.goalTurns}<input type="number" required min={1} max={50} value={goalTurns} onChange={e => setGoalTurns(e.target.value)} /></label>}
      {error && <div role="alert" className="kb-alert">{error}</div>}
      <footer><button type="button" onClick={onClose}>{k.cancel}</button><button type="submit" disabled={!title.trim() || busy}>{busy ? k.creating : k.createTask}</button></footer>
    </form>
  </div></div>;
}
