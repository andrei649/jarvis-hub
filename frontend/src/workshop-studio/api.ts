import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import type {
  CardKind,
  StylePreset,
  StylePresetId,
  SourceRange,
  WorkshopBoard,
  WorkshopBoardSummary,
  WorkshopCard,
  WorkshopContextRef,
  WorkshopDiff,
  WorkshopLink,
  WorkshopProposal,
  WorkshopSelection,
} from './types';

export interface BoardsListResponse {
  ok: boolean;
  boards: WorkshopBoardSummary[];
  style_presets: StylePreset[];
}

export function listWorkshopBoards(): Promise<BoardsListResponse> {
  return apiGet<BoardsListResponse>('/api/workshop/boards', { timeoutMs: 12000 });
}

export function createWorkshopBoard(body: {
  title: string;
  goal?: string;
  instructions?: string;
  style_preset?: StylePresetId;
  context_refs?: WorkshopContextRef[];
}): Promise<{ ok: boolean; board: WorkshopBoard }> {
  return apiPost('/api/workshop/boards', body, { timeoutMs: 12000 });
}

export function getWorkshopBoard(boardId: string, proposalId?: string): Promise<{
  ok: boolean; board: WorkshopBoard; pending?: { card_id: string; proposal: WorkshopProposal };
}> {
  return apiGet(`/api/workshop/boards/${encodeURIComponent(boardId)}`, {
    timeoutMs: 12000, cache: 'no-store', ...(proposalId && { headers: { 'X-Workshop-Proposal': proposalId } }),
  });
}

export function updateWorkshopBoard(
  boardId: string,
  body: {
    title?: string;
    goal?: string;
    instructions?: string;
    style_preset?: StylePresetId;
    context_refs?: WorkshopContextRef[];
    links?: WorkshopLink[];
    expected_board_updated_at?: number;
  },
): Promise<{ ok: boolean; board: WorkshopBoard }> {
  return apiPut(`/api/workshop/boards/${encodeURIComponent(boardId)}`, body, { timeoutMs: 12000 });
}

export function deleteWorkshopBoard(boardId: string): Promise<{ ok: boolean; deleted: string }> {
  return apiDelete(`/api/workshop/boards/${encodeURIComponent(boardId)}`, { timeoutMs: 12000 });
}

export function createWorkshopCard(
  boardId: string,
  body: {
    title: string;
    kind: CardKind;
    content: string;
    col_span?: 1 | 2;
    pinned?: boolean;
    summary?: string;
    link_from_card_id?: string | null;
    link_label?: string;
    expected_board_updated_at?: number;
  },
): Promise<{ ok: boolean; card: WorkshopCard }> {
  return apiPost(`/api/workshop/boards/${encodeURIComponent(boardId)}/cards`, body, { timeoutMs: 12000 });
}

export function updateWorkshopCard(
  boardId: string,
  cardId: string,
  body: {
    title?: string;
    kind?: CardKind;
    content?: string;
    col_span?: 1 | 2;
    pinned?: boolean;
    summary?: string;
    rollback_to_version?: number;
    resolve_open_comments?: boolean;
    expected_version?: number;
  },
): Promise<{ ok: boolean; card: WorkshopCard }> {
  return apiPut(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/cards/${encodeURIComponent(cardId)}`,
    body,
    { timeoutMs: 12000 },
  );
}

export function deleteWorkshopCard(
  boardId: string,
  cardId: string,
): Promise<{ ok: boolean; deleted: string }> {
  return apiDelete(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/cards/${encodeURIComponent(cardId)}`,
    { timeoutMs: 12000 },
  );
}

export function fetchWorkshopCardDiff(
  boardId: string,
  cardId: string,
  fromV?: number,
  toV?: number,
): Promise<{ ok: boolean; diff: WorkshopDiff }> {
  const qs = new URLSearchParams();
  if (fromV !== undefined) qs.set('from_v', String(fromV));
  if (toV !== undefined) qs.set('to_v', String(toV));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiGet(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/cards/${encodeURIComponent(cardId)}/diff${suffix}`,
    { timeoutMs: 12000 },
  );
}

export function mutateWorkshopComment(
  boardId: string,
  cardId: string,
  body: {
    anchor?: string;
    text?: string;
    resolve_comment_id?: string;
    resolved?: boolean;
  },
): Promise<{ ok: boolean; card: WorkshopCard }> {
  return apiPost(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/cards/${encodeURIComponent(cardId)}/comments`,
    body,
    { timeoutMs: 12000 },
  );
}

export function refineWorkshopBoard(
  boardId: string,
  body: {
    instruction: string;
    card_id?: string | null;
    new_card_title?: string;
    target_kind?: CardKind;
    interactive?: boolean;
    link_from_card_id?: string | null;
    agent?: string;
    resolve_comments?: boolean;
    source_range?: SourceRange;
  },
): Promise<{
  ok: boolean;
  basis: string;
  author: string;
  card: WorkshopCard;
  board: WorkshopBoard;
}> {
  return apiPost(`/api/workshop/boards/${encodeURIComponent(boardId)}/refine`, body, { timeoutMs: 300000 });
}

export function proposeWorkshopCard(
  boardId: string, cardId: string, body: { instruction: string; selection?: WorkshopSelection; source_range?: SourceRange; prior_versions?: number[] },
): Promise<{ ok: boolean; proposal: WorkshopProposal }> {
  return apiPost(`/api/workshop/boards/${encodeURIComponent(boardId)}/cards/${encodeURIComponent(cardId)}/proposals`,
    body, { timeoutMs: 300000 });
}

export function applyWorkshopProposal(
  boardId: string, cardId: string, body: { proposal_id: string; accepted_hunk_ids: string[] },
): Promise<{ ok: boolean; card: WorkshopCard; applied: boolean }> {
  return apiPost(`/api/workshop/boards/${encodeURIComponent(boardId)}/cards/${encodeURIComponent(cardId)}/proposals/apply`,
    body, { timeoutMs: 12000 });
}

export function listOwnerCheckpoints(limit = 10): Promise<any> {
  return apiGet(`/api/admin/backup/checkpoints?limit=${limit}`, { admin: true, timeoutMs: 10000 });
}

export function fetchOwnerCheckpointDiff(checkpointId: string): Promise<any> {
  return apiGet(`/api/admin/backup/checkpoints/${encodeURIComponent(checkpointId)}/diff`, {
    admin: true,
    timeoutMs: 12000,
  });
}

export function fetchLiveSessionTodos(): Promise<any> {
  return apiGet('/sessions/todo', { timeoutMs: 8000 });
}

export function fetchLiveSubagents(): Promise<any> {
  return apiGet('/api/subagents', { timeoutMs: 8000 });
}

export interface BoardTaskPlanStep {
  step_id: string;
  title: string;
  description: string;
  enabled: boolean;
  note: string;
  status: 'pending' | 'running' | 'completed' | 'skipped' | 'failed';
}

export interface BoardTaskPlanStepInput {
  step_id?: string;
  title: string;
  description?: string;
  enabled: boolean;
  note?: string;
}

export interface BoardTask {
  id: number;
  board_id: string;
  card_id: string;
  instruction: string;
  mode?: 'immediate' | 'plan_first';
  status: string;
  return_key?: string | null;
  retry_pending?: boolean;
  correction?: { revision: number; text: string; status: 'empty' | 'held' | 'used' | 'returned' | 'discarded' };
  plan_revision?: number;
  approved_plan_revision?: number | null;
  steps?: BoardTaskPlanStep[];
  plan: { title: string; status: string }[];
  context: {
    base_version: number;
    base_content: string;
    source_receipt: {
      sources: { label: string; quote: string; start_line: number; end_line: number }[];
      comment_ids: string[];
      prompt_sha256: string;
    };
  };
  result: { content: string; author: string; source_receipt: { models?: unknown[] } } | null;
  created_at?: string;
}

export function listWorkshopBoardTasks(boardId: string): Promise<{ ok: boolean; tasks: BoardTask[]; truncated?: boolean }> {
  return apiGet(`/api/workshop/boards/${encodeURIComponent(boardId)}/tasks`, { timeoutMs: 12000 });
}

export function launchWorkshopBoardTask(
  boardId: string,
  body: { card_id: string; instruction: string; mode?: 'immediate' | 'plan_first'; return_key?: string },
): Promise<{ ok: boolean; task: BoardTask }> {
  return apiPost(`/api/workshop/boards/${encodeURIComponent(boardId)}/tasks`, body, { timeoutMs: 12000 });
}

export function changeWorkshopTaskCorrection(
  boardId: string,
  taskId: number,
  body: { action: 'save' | 'return' | 'discard'; expected_revision: number; text?: string; return_key?: string },
): Promise<{ ok: boolean; task: BoardTask }> {
  return apiPost(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/tasks/${taskId}/correction`,
    body,
    { timeoutMs: 12000 },
  );
}

export function updateWorkshopBoardTaskPlan(
  boardId: string,
  taskId: number,
  body: { expected_revision: number; steps: BoardTaskPlanStepInput[] },
): Promise<{ ok: boolean; task: BoardTask }> {
  return apiPut(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/tasks/${taskId}/plan`,
    body,
    { timeoutMs: 12000 },
  );
}

export function executeWorkshopBoardTaskPlan(
  boardId: string,
  taskId: number,
  body: { expected_revision?: number } = {},
): Promise<{ ok: boolean; task: BoardTask }> {
  return apiPost(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/tasks/${taskId}/execute`,
    body,
    { timeoutMs: 12000 },
  );
}

export function cancelWorkshopBoardTask(
  boardId: string,
  taskId: number,
): Promise<{ ok: boolean; task: BoardTask }> {
  return apiPost(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/tasks/${taskId}/cancel`,
    {},
    { timeoutMs: 12000 },
  );
}

export function approveWorkshopBoardTask(
  boardId: string,
  taskId: number,
): Promise<{ ok: boolean; card: WorkshopCard }> {
  return apiPost(
    `/api/workshop/boards/${encodeURIComponent(boardId)}/tasks/${taskId}/approve`,
    {},
    { timeoutMs: 12000 },
  );
}

export interface DeepResearchCitation {
  citation_id: string;
  section: string;
  statement: string;
  source_id: string;
  source_sha256: string;
  source_label: string;
  quote: string;
  status: 'exact_match' | 'normalized_match' | 'unverified_quote';
  start_offset: number | null;
  end_offset: number | null;
  start_line: number | null;
  end_line: number | null;
  matched_text: string;
}

export interface DeepResearchReport {
  report_id: string;
  question: string;
  subqueries: string[];
  citations: DeepResearchCitation[];
  grounding_summary: {
    total_citations: number;
    exact_match_count: number;
    normalized_match_count: number;
    unverified_quote_count: number;
    verified_ratio: number;
  };
  sources: {
    source_id: string;
    sha256: string;
    label: string;
    kind: string;
    ref: string;
  }[];
  markdown: string;
  created_at: number;
}

export function createDeepResearchReport(body: {
  question: string;
  board_id?: string | null;
  sources?: {
    source_id?: string;
    label: string;
    text: string;
    kind?: 'vault' | 'file' | 'skill' | 'session';
    ref?: string;
  }[];
  max_subqueries?: number;
}): Promise<{ ok: boolean; report: DeepResearchReport }> {
  return apiPost('/api/research/reports', body, { timeoutMs: 30000 });
}

export function listDeepResearchReports(limit = 15): Promise<{ ok: boolean; reports: DeepResearchReport[] }> {
  return apiGet(`/api/research/reports?limit=${limit}`, { timeoutMs: 12000 });
}

export function getDeepResearchReport(reportId: string): Promise<{ ok: boolean; report: DeepResearchReport }> {
  return apiGet(`/api/research/reports/${encodeURIComponent(reportId)}`, { timeoutMs: 12000 });
}

export function exportDeepResearchToWorkshop(
  reportId: string,
  body: { board_id: string; card_title?: string; col_span?: 1 | 2; pinned?: boolean },
): Promise<{ ok: boolean; card: WorkshopCard; report_id: string; verified_citations_attached: number }> {
  return apiPost(
    `/api/research/reports/${encodeURIComponent(reportId)}/to-workshop`,
    body,
    { timeoutMs: 12000 },
  );
}

