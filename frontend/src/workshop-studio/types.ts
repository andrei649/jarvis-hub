export type CardKind = 'diagram' | 'data' | 'markdown' | 'code' | 'checklist' | 'note';
export type ContextRefKind = 'vault' | 'file' | 'skill' | 'session';
export type StylePresetId = 'architect' | 'visual' | 'concise' | 'audit' | 'custom';

export interface StylePreset {
  id: StylePresetId;
  label_en: string;
  label_ro: string;
  directive: string;
}

export interface WorkshopContextRef {
  kind: ContextRefKind;
  ref: string;
  label: string;
  excerpt?: string;
  source_id?: string;
  sha256?: string;
  galaxy_id?: string;
}

export interface SourceRange {
  source_id: string;
  sha256: string;
  start_line: number;
  end_line: number;
  include_first_line?: boolean;
}

export interface WorkshopVersion {
  source_receipt?: {
    instruction: string;
    prior_versions?: number[];
    prompt_sha256: string;
    task_id?: number;
    base_version: number | null;
    comment_ids: string[];
    models: { provider: string; model: string }[];
    sources: (SourceRange & { ref: string; label: string; quote: string; status: 'current' | 'changed' | 'detached' })[];
  };
  version: number;
  content: string;
  author: string;
  summary: string;
  created_at: number;
}

export interface WorkshopComment {
  id: string;
  anchor: string;
  text: string;
  author: string;
  resolved: boolean;
  created_at: number;
}

export interface WorkshopCard {
  id: string;
  kind: CardKind;
  title: string;
  col_span: 1 | 2;
  pinned: boolean;
  versions: WorkshopVersion[];
  comments: WorkshopComment[];
}

export interface WorkshopLink {
  id: string;
  from_card_id: string;
  to_card_id: string;
  label: string;
}

export interface WorkshopBoardSummary {
  id: string;
  title: string;
  goal: string;
  style_preset: StylePresetId;
  card_count: number;
  link_count: number;
  context_count: number;
  open_comments: number;
  updated_at: number;
}

export interface WorkshopBoard {
  id: string;
  title: string;
  goal: string;
  instructions: string;
  style_preset: StylePresetId;
  context_refs: WorkshopContextRef[];
  cards: WorkshopCard[];
  links: WorkshopLink[];
  created_at: number;
  updated_at: number;
  markdown_export?: string;
}

export interface DiffRow {
  kind: 'equal' | 'add' | 'del' | 'change';
  left_line: number | null;
  right_line: number | null;
  left_text: string;
  right_text: string;
}

export interface WorkshopDiff {
  card_id: string;
  from_version: number;
  to_version: number;
  from_label: string;
  to_label: string;
  unified: string;
  rows: DiffRow[];
  stats: { added: number; removed: number; unchanged: number };
}

export type WorkshopSelection =
  | { kind: 'lines'; start_line: number; end_line: number }
  | { kind: 'data_row'; index: number }
  | { kind: 'diagram_node'; node_id: string };

export interface WorkshopProposal {
  id: string;
  base_version: number;
  board_updated_at: number;
  selection: WorkshopSelection | null;
  expires_at: number;
  hunks: { id: string; start_line: number; end_line: number; old_text: string; new_text: string }[];
}
