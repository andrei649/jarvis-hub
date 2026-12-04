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
