/** Local Kanban transport. All ordinary mutations pass through the HUD failure sink. */
import { apiGet, apiPost, apiPatch, apiPut, apiDelete, editedProfileHeader, getAdminToken, getToken, namedWrite, profileReading } from '../../api/client';
import { openOwnerSocket } from '../../api/owner-socket';
import { pageOriginHeaders } from '../../api/page-origin';
import { fetchInTime, readLimit } from '../../api/read-limit';
import { appUrl } from '../../base-path';
import type {
  ActiveWorkersResponse,
  BoardDiagnosticsResponse,
  BoardExportResult,
  BoardImportResult,
  BoardMeta,
  BoardsResponse,
  DecomposeAnswer,
  DiagnosticPress,
  HomeChannelsResponse,
  KanbanAssignee,
  KanbanBoard,
  KanbanConfig,
  KanbanModelOptionsResponse,
  KanbanProfilesResponse,
  KanbanProject,
  KanbanRunDetail,
  KanbanStats,
  KanbanTask,
  KanbanTaskDetail,
  OrchestrationSettings,
  ReviewAnswer,
  ReviewStep,
  RunProcessInspection,
  SwarmPlan,
  SwarmView,
  TaskEstimate,
} from './types';

/** What the owner changes in the orchestration settings of the board. */
export type OrchestrationChange = Partial<Pick<OrchestrationSettings, 'orchestrator_profile' | 'default_assignee' | 'auto_decompose' | 'auto_promote_children'>>;
const root = '/api/kanban';
const boardQuery = (slug: string) => (slug ? '?' + new URLSearchParams({ board: slug }) : '');
export function scopedPath(path: string, slug: string): string {
  return root + path + boardQuery(slug);
}
export const boardPath = (slug: string, archived = false) => {
  const query = new URLSearchParams();
  if (slug) query.set('board', slug);
  if (archived) query.set('include_archived', 'true');
  return root + '/board' + (query.size ? '?' + query : '');
};
export const diagnosticsPath = (slug: string, severity?: string) => {
  const query = new URLSearchParams();
  if (slug) query.set('board', slug);
  if (severity) query.set('severity', severity);
  return root + '/diagnostics' + (query.size ? '?' + query : '');
};
export const homeChannelsPath = (slug: string, taskId?: string) => {
  const query = new URLSearchParams();
  if (slug) query.set('board', slug);
  if (taskId) query.set('task_id', taskId);
  return root + '/home-channels' + (query.size ? '?' + query : '');
};
export const unlinkPath = (slug: string, parent_id: string, child_id: string) => {
  const query = new URLSearchParams({ parent_id, child_id });
  if (slug) query.set('board', slug);
  return root + '/links?' + query;
};
const liveBoardRead = { admin: true, cache: 'no-store', redirect: 'error' } as const;
export const fetchBoard = (slug: string, archived = false) => apiGet<KanbanBoard>(boardPath(slug, archived), liveBoardRead);
export const fetchBoards = () => apiGet<BoardsResponse>(root + '/boards', liveBoardRead);
export const fetchTask = (slug: string, id: string) => apiGet<KanbanTaskDetail>(scopedPath(`/tasks/${encodeURIComponent(id)}`, slug), liveBoardRead);
export const fetchProjects = () => apiGet<{projects: KanbanProject[]}>(root + '/projects', { admin: true });
export const fetchProfiles = () => apiGet<KanbanProfilesResponse>(root + '/profiles', { admin: true });
export const fetchOrchestration = () => apiGet<OrchestrationSettings>(root + '/orchestration', { admin: true });
export const saveOrchestration = (change: OrchestrationChange) => apiPut<OrchestrationSettings>(root + '/orchestration', change, { admin: true });
export const fetchConfig = () => apiGet<KanbanConfig>(root + '/config', { admin: true });
export const fetchModelOptions = () => apiGet<KanbanModelOptionsResponse>(root + '/model-options', { admin: true });
export const fetchAssignees = (slug: string) => apiGet<{assignees: KanbanAssignee[]}>(scopedPath('/assignees', slug), { admin: true });
export const fetchStats = (slug: string) => apiGet<KanbanStats>(scopedPath('/stats', slug), { admin: true });
export const fetchActiveWorkers = (slug: string) => apiGet<ActiveWorkersResponse>(scopedPath('/workers/active', slug), { admin: true });
export const fetchDiagnostics = (slug: string, severity?: string) => apiGet<BoardDiagnosticsResponse>(diagnosticsPath(slug, severity), { admin: true });
export const fetchHomeChannels = (slug: string, taskId?: string) => apiGet<HomeChannelsResponse>(homeChannelsPath(slug, taskId), { admin: true });
export const fetchRun = (slug: string, runId: number | string) => apiGet<{run: KanbanRunDetail}>(scopedPath(`/runs/${encodeURIComponent(String(runId))}`, slug), { admin: true });
export const inspectRun = (slug: string, runId: number | string) => apiGet<RunProcessInspection>(scopedPath(`/runs/${encodeURIComponent(String(runId))}/inspect`, slug), { admin: true });
export const terminateRun = (slug: string, runId: number | string, reason?: string) => apiPost<{ok?: boolean; status?: string}>(scopedPath(`/runs/${encodeURIComponent(String(runId))}/terminate`, slug), reason ? { reason } : {}, { admin: true });
export const fetchLog = (slug: string, id: string) => apiGet<{exists: boolean; content: string}>(scopedPath(`/tasks/${encodeURIComponent(id)}/log`, slug), { admin: true });
export const createTask = (slug: string, body: Record<string, unknown>) => apiPost<{task: KanbanTask; warning?: string}>(scopedPath('/tasks', slug), body, { admin: true });
export const patchTask = (slug: string, id: string, body: Record<string, unknown>) => apiPatch(scopedPath(`/tasks/${encodeURIComponent(id)}`, slug), body, { admin: true });
export const bulkTasks = (slug: string, ids: string[], body: Record<string, unknown>) => apiPost<{results: Array<{id: string; ok: boolean; error?: string}>}>(scopedPath('/tasks/bulk', slug), { ids, ...body }, { admin: true });
export const deleteTask = (slug: string, id: string) => apiDelete(scopedPath(`/tasks/${encodeURIComponent(id)}`, slug), { admin: true });
export const addComment = (slug: string, id: string, body: string, resumeAfterEvent?: number) =>
  apiPost<{ok: boolean; status?: string}>(scopedPath(`/tasks/${encodeURIComponent(id)}/comments`, slug),
    { body, ...(resumeAfterEvent === undefined ? {} : { resume_after_event: resumeAfterEvent }) }, { admin: true });
export const addLink = (slug: string, parent_id: string, child_id: string) => apiPost<{ok: boolean; gated: boolean}>(scopedPath('/links', slug), { parent_id, child_id }, { admin: true });
export const removeLink = (slug: string, parent_id: string, child_id: string) => apiDelete<{ok: boolean}>(unlinkPath(slug, parent_id, child_id), { admin: true });
export const reassignTask = (slug: string, id: string, body: { profile?: string | null; reclaim_first?: boolean; expected_run_id?: number; reason?: string | null }) => apiPost<{ok: boolean; task_id: string; assignee: string | null; reclaimed_run_id?: number}>(scopedPath(`/tasks/${encodeURIComponent(id)}/reassign`, slug), body, { admin: true });
export const reviewTask = (slug: string, id: string, step: ReviewStep) => apiPost<ReviewAnswer>(`/api/kanban/tasks/${encodeURIComponent(id)}/review${boardQuery(slug)}`, step, { admin: true });
export const reclaimTask = (slug: string, id: string, expectedRunId: number, reason?: string) => apiPost<{ok?: boolean; status?: string}>(scopedPath(`/tasks/${encodeURIComponent(id)}/reclaim`, slug), { expected_run_id: expectedRunId, ...(reason ? { reason } : {}) }, { admin: true });
export const pressDiagnosticAction = (slug: string, id: string, press: DiagnosticPress) => apiPost<{ok: boolean; said: string; status: string | null}>(`/api/kanban/tasks/${encodeURIComponent(id)}/diagnostic-action${boardQuery(slug)}`, press, { admin: true });
export const specifyTask = (slug: string, id: string) => apiPost<{ok?: boolean}>(scopedPath(`/tasks/${encodeURIComponent(id)}/specify`, slug), {}, { admin: true });
export const decomposeTask = (slug: string, id: string) => apiPost<DecomposeAnswer>(scopedPath(`/tasks/${encodeURIComponent(id)}/decompose`, slug), {}, { admin: true });
export const createSwarm = (slug: string, plan: SwarmPlan) => apiPost<{ok: boolean; swarm: SwarmView & {created: boolean}}>(`/api/kanban/swarm${boardQuery(slug)}`, plan, { admin: true });
export const fetchSwarm = (slug: string, rootId: string) => apiGet<{swarm: SwarmView}>(`/api/kanban/swarm/${encodeURIComponent(rootId)}${boardQuery(slug)}`, { admin: true });
export const estimateDraft = (title: string, body?: string) => apiPost<TaskEstimate>(root + '/estimate', { title, ...(body ? { body } : {}) }, { admin: true });
export const estimateTask = (slug: string, id: string) => apiPost<TaskEstimate>(scopedPath(`/tasks/${encodeURIComponent(id)}/estimate`, slug), undefined, { admin: true });
export const subscribeTaskChannel = (slug: string, id: string, platform: string) => apiPost<{ok?: boolean}>(scopedPath(`/tasks/${encodeURIComponent(id)}/home-subscribe/${encodeURIComponent(platform)}`, slug), undefined, { admin: true });
export const unsubscribeTaskChannel = (slug: string, id: string, platform: string) => apiDelete<{ok?: boolean}>(scopedPath(`/tasks/${encodeURIComponent(id)}/home-subscribe/${encodeURIComponent(platform)}`, slug), { admin: true });
export const createBoard = (slug: string, name: string, project_id?: string) => apiPost<{board: BoardMeta}>(root + '/boards', { slug, name, ...(project_id ? {project_id} : {}) }, { admin: true });
export const updateBoard = (slug: string, body: Record<string, unknown>) => apiPatch<{board: BoardMeta}>(`${root}/boards/${encodeURIComponent(slug)}`, body, { admin: true });
export const deleteBoard = (slug: string) => apiDelete(`${root}/boards/${encodeURIComponent(slug)}`, { admin: true });
export const switchBoard = (slug: string) => apiPost<{ok: boolean; current: string}>(`${root}/boards/${encodeURIComponent(slug)}/switch`, undefined, { admin: true });
export const exportBoard = (slug: string, body: { output?: string; attachments?: boolean; logs?: boolean } = {}) => apiPost<BoardExportResult>(`${root}/boards/${encodeURIComponent(slug)}/export`, body, { admin: true });
export const importBoard = (body: { archive: string; slug?: string; switch?: boolean }) => apiPost<BoardImportResult>(root + '/boards/import', body, { admin: true });
export const updateProfileDescription = (profileName: string, description: string | null) => apiPatch<{ok?: boolean}>(`${root}/profiles/${encodeURIComponent(profileName)}`, { description }, { admin: true });
export const describeProfileAuto = (profileName: string, overwrite = false) => apiPost<{ok?: boolean; description?: string}>(`${root}/profiles/${encodeURIComponent(profileName)}/describe-auto`, { overwrite }, { admin: true });
export interface DispatchResult {
  ok: boolean;
  status: string;
  reason?: string;
  queued: Array<{ task_id: string; queue_id: number; status: string }>;
  skipped?: Array<{ task_id: string; reason: string; detail: string }>;
}
export const dispatch = (slug: string) => apiPost<DispatchResult>(scopedPath('/dispatch', slug), {}, { admin: true });

export function kanbanEventsQuery(slug: string, since: number): string {
  const query = new URLSearchParams();
  if (slug) query.set('board', slug);
  query.set('since', String(since));
  return query.toString();
}
export type KanbanEventsFrame = { cursor?: number; events?: Array<{id: number; task_id?: string}> };
export function createKanbanSocket(slug: string, since: number, onFrame: (frame: KanbanEventsFrame) => void, onDisconnect?: () => void) {
  let active = true;
  const close = openOwnerSocket(root + '/events', '/api/kanban/events/ticket', kanbanEventsQuery(slug, since), 'nerva-kanban', ws => {
    ws.onclose = () => { if (active) onDisconnect?.(); };
    ws.onmessage = event => {
      if (!active) return;
      try { const frame = JSON.parse(event.data) as KanbanEventsFrame; if (frame && Array.isArray(frame.events)) onFrame(frame); } catch { /* ignore malformed frame */ }
    };
  }, () => { if (active) onDisconnect?.(); });
  return { close: () => { active = false; close(); } };
}

function adminHeaders(): Record<string, string> {
  const h: Record<string, string> = pageOriginHeaders();
  if (getAdminToken()) h['X-Admin-Token'] = getAdminToken();
  if (getToken()) h['X-User-Token'] = getToken();
  return h;
}
async function checkedFetch(path: string, init: RequestInit): Promise<Response> {
  const all: RequestInit = { ...init, credentials: 'same-origin', redirect: 'error', cache: 'no-store' };
  const response = await (init.method === 'POST' ? namedWrite('POST', path, fetch(appUrl(path), all))
    : fetchInTime(appUrl(path), all, readLimit(path), 'start'));
  if (!response.ok) {
    let detail = '';
    try { const body = await response.json() as {detail?: string}; detail = body.detail || ''; } catch { /* non-JSON refusal */ }
    throw Object.assign(new Error(detail || `${init.method || 'GET'} ${path} -> ${response.status}`), { status: response.status });
  }
  return response;
}
export async function uploadAttachment(slug: string, id: string, file: File) {
  const body = new FormData();
  body.append('file', file, file.name);
  await profileReading('POST');
  const response = await checkedFetch(scopedPath(`/tasks/${encodeURIComponent(id)}/attachments`, slug), { method: 'POST', headers: { ...adminHeaders(), ...editedProfileHeader() }, body });
  return response.json() as Promise<{attachment: {id: number}}>;
}
export async function downloadAttachment(slug: string, id: number): Promise<Blob> {
  if (!Number.isSafeInteger(id) || id < 1) throw new Error('integer attachment ID required');
  const response = await checkedFetch(scopedPath(`/attachments/${id}`, slug), { method: 'GET', headers: adminHeaders() });
  return response.blob();
}
