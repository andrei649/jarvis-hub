/** The slice of the kanban REST contract the board renders. The backend
 *  (`plugins/kanban/dashboard/plugin_api.py`) returns much more per task; we
 *  type only what the UI reads so a schema addition never breaks the build. */

/** One card. `status` is the column id (see COLUMN_META). */
export interface KanbanTask {
  id: string
  title: string
  body?: null | string
  status: string
  assignee?: null | string
  priority?: number
  tenant?: null | string
  created_at?: number
  result?: null | string
  latest_summary?: null | string
  board_source_sha256?: null | string
  comment_count?: number
  link_counts?: { parents: number; children: number }
  /** N-of-M child completion, or null when the task has no children. */
  progress?: null | { done: number; total: number }
  /** Compact diagnostics rollup — present only when a card has warnings. */
  warnings?: null | { count: number; highest_severity?: null | string }
  /** Worker liveness (present on running cards) — drives the arc + run clock. */
  started_at?: null | number
  /** Start of the CURRENT run row; null/absent when the task has no active
   *  run (or the backend predates it) — the clock falls back to started_at. */
  current_run_started_at?: null | number
  worker_pid?: null | number
  last_heartbeat_at?: null | number
  current_run_id?: null | number
  /** `swarm:<root>` on the cards of one swarm. */
  workflow_template_id?: null | string
  /** Present only when the native hub can check this exact run for recovery. */
  recoverable_run_id?: null | number
  /** When a parked card goes on by itself, in seconds; null when it waits for you. */
  wake_at?: null | number
}

export interface KanbanColumn {
  name: string
  tasks: KanbanTask[]
}

export interface KanbanBoard {
  /** The owner paused this board: nothing on it is proposed or started. */
  dispatch_paused?: boolean
  columns: KanbanColumn[]
  tenants: string[]
  assignees: string[]
  latest_event_id: number
  now: number
}

/** The tab of a card that a button opens. */
export type DiagnosticTab = 'comments' | 'activity' | 'runs'

/** A structured recovery action attached to a diagnostic. From `id` on, the server's word about
 *  the card as it is now (diagnostic_actions.py). */
export interface DiagnosticAction {
  kind: string
  label: string
  payload?: Record<string, unknown>
  suggested?: boolean
  id?: string
  /** `run`: the hub does it; `open`: the page shows `tab`; `copy`: a command for a terminal. */
  does?: 'run' | 'open' | 'copy'
  tab?: DiagnosticTab
  /** What the owner gives with the press: an agent of `choices`, or a text that starts as `current`. */
  needs?: 'profile' | 'text'
  choices?: string[]
  current?: string
  enabled?: boolean
  disabled_reason?: string | null
}

/** POST /tasks/:id/diagnostic-action — one button, and the card as the page showed it. */
export interface DiagnosticPress {
  diagnostic: string
  action: string
  state: string
  profile?: string
  text?: string
  reason?: string
}

/** One active distress signal on a task (kanban_diagnostics.Diagnostic). */
export interface Diagnostic {
  kind: string
  severity: 'critical' | 'error' | 'warning'
  title: string
  detail: string
  actions: DiagnosticAction[]
  count: number
  last_seen_at: number
  data: Record<string, unknown>
  /** The card as it was read; a press sends it back. */
  state?: string
}

export interface KanbanRun {
  id: number | string
  profile?: null | string
  status: string
  outcome?: null | string
  summary?: null | string
  error?: null | string
  metadata?: null | Record<string, unknown> | string
  worker_pid?: null | number
  started_at?: null | number
  ended_at?: null | number
}

export interface KanbanComment {
  id: number | string
  author: string
  body: string
  created_at: number
}

export interface KanbanEvent {
  id: number
  kind: string
  payload: unknown
  created_at: number
  /** The attempt it belongs to, when it belongs to one. */
  run_id?: null | number
}

export interface KanbanAttachment {
  id: number | string
  filename: string
  stored_path?: null | string
  size?: null | number
}

/** GET /tasks/:id `link_tasks` — one resolved row per linked task, so the UI
 *  renders titles instead of raw ids. Additive: older backends omit it and
 *  the drawer falls back to shortId chips. */
export interface KanbanLinkTask {
  id: string
  title: string
  status: string
}

/** Fields present only on the detail endpoint (beyond the card's KanbanTask).
 *  `started_at`/`worker_pid`/`last_heartbeat_at` are inherited — they live on
 *  KanbanTask now that the board's liveness arc reads them. */
export interface KanbanTaskFull extends KanbanTask {
  /** A judge has to agree before this card is done. */
  goal_mode?: boolean
  goal_verdict?: null | { passed: boolean; judged: boolean; reason?: null | string; at: number }
  created_by?: null | string
  /** Per-task worker overrides. Null/absent = the assigned profile's own
   *  model, provider, and reasoning effort decide. */
  model_override?: null | string
  provider_override?: null | string
  reasoning_effort?: null | string
  completed_at?: null | number
  last_failure_error?: null | string
  workspace_kind?: null | string
  workspace_path?: null | string
  branch_name?: null | string
  consecutive_failures?: number
  block_kind?: null | string
  diagnostics?: Diagnostic[]
}

/** GET /tasks/:id — the task plus its related collections, which are SIBLINGS
 *  of `task`, not nested inside it. */
export interface KanbanTaskDetail {
  task: KanbanTaskFull
  comments: KanbanComment[]
  events: KanbanEvent[]
  /** Kanban backends before attachments landed (#35395, May 2026) omit this
   *  key and have no /tasks/{id}/attachments endpoints; absent/null hides the
   *  section instead of offering uploads the backend would 404 on. */
  attachments?: KanbanAttachment[] | null
  links: { parents: string[]; children: string[] }
  link_tasks?: KanbanLinkTask[] | null
  child_results?: (KanbanLinkTask & Pick<KanbanTaskFull, 'assignee' | 'result' | 'latest_summary'>)[] | null
  runs: KanbanRun[]
}

/** GET /boards — every board on disk + which one is the server's current. */
export interface BoardMeta {
  slug: string
  name?: null | string
  description?: null | string
  is_current?: boolean
  /** null for a board that cannot be read. */
  total?: null | number
  dispatch_paused?: null | boolean
  /** Board-level project directory new tasks inherit (empty = none). */
  default_workdir?: null | string
  /** Recommended workspace kind derived from default_workdir by the backend
   *  (`scratch` when unset, `worktree` in a git repo, else `dir`). */
  default_workspace_kind?: null | string
  /** First-class Project the board is scoped to (id) + resolved name. */
  project_id?: null | string
  project_name?: null | string
}

/** POST /boards/{slug}/export — the archive the backend wrote. */
export interface BoardExportResult {
  board: string
  archive: string
  size: number
}

/** POST /boards/import — the NEW board the archive landed as. */
export interface BoardImportResult {
  board: string
  name: string
  /** True when the archive's slug was taken and the import got a suffix. */
  renamed: boolean
  requested_board: string
  counts: Record<string, number>
  /** Cards that could start and wait, blocked, for the owner instead. */
  held: number
  /** Human-readable notes (cards that wait, a missing folder or project, dropped attachments). */
  warnings: string[]
}

/** GET /projects — first-class Hermes projects available to scope a board. */
export interface KanbanProject {
  id: string
  slug: string
  name: string
  primary_path?: null | string
  icon?: null | string
  color?: null | string
}

/** POST /tasks/:id/estimate — rough auxiliary-model estimate (never dollars). */
export interface TaskEstimate {
  ok: boolean
  reason?: null | string
  est_tokens?: number
  complexity?: 'L' | 'M' | 'S' | null
  rationale?: null | string
  model?: null | string
}
export interface BoardsResponse {
  boards: BoardMeta[]
  current: string
}

/** GET /tasks/:id/log — the worker's stdout/stderr tail. */
export interface WorkerLog {
  exists: boolean
  size_bytes: number
  content: string
  truncated: boolean
}

/** GET /orchestration — dispatcher knobs from config.yaml + resolved values. */
export interface OrchestrationSettings {
  orchestrator_profile: null | string
  default_assignee: null | string
  auto_decompose: boolean
  /** False: a card made by Decompose is blocked until the owner unblocks it. */
  auto_promote_children?: boolean
  /** What the local model may be asked for the board; `used` is null when it cannot be counted. */
  planning?: { used: number | null; daily: number; per_pass: number }
  /** The same, as long as the hub still has that agent. */
  resolved_orchestrator_profile: null | string
  resolved_default_assignee: null | string
}

/** POST /tasks/:id/review — hand a card in for review, or decide about one that waits there. */
export interface ReviewStep {
  action: 'request_review' | 'request_changes' | 'reopen' | 'accept'
  reason?: string
  summary?: string
  reviewer?: string
  /** The hand-in that was read; the hub refuses a decision about an older one. */
  reviewed_event?: number
  /** Take the card from the worker that is on it; needs a reason. */
  force?: boolean
  expected_run_id?: number
}

export interface ReviewAnswer {
  ok: boolean
  task: KanbanTask
  ended_run_id?: number
  workspace_kept?: string
}

/** POST /tasks/:id/decompose. Without `children` the card itself was written out as one clear task. */
export interface DecomposeAnswer {
  ok: boolean
  children: string[]
  /** What was made waits until the owner has read it. */
  held: boolean
}

export interface SwarmPlan {
  goal: string
  workers: Array<{ profile: string; title: string }>
  verifier: string
  synthesizer: string
  /** The same plan sent again with this key is not made twice. */
  idempotency_key: string
}

/** A swarm as its cards stand now (GET /swarm/:root). */
export interface SwarmView {
  root: string
  goal: string
  state: 'open' | 'blocked' | 'done' | 'stopped'
  waits_for_you: string[]
  cards: Array<{ id: string; step: 'worker' | 'verifier' | 'synthesizer'; title: null | string; status: string; assignee: null | string }>
  blackboard: Record<string, { value: unknown; by: string }>
  answer: null | string
}

/** GET /profiles — the roster the decomposer routes across. */
export interface KanbanProfile {
  name: string
  is_default: boolean
  description: string
  description_auto: boolean
}

export interface KanbanProfilesResponse {
  profiles: KanbanProfile[]
  /** Native registered agents can be assigned here but their descriptions are read-only. */
  editable?: boolean
}

/** GET /assignees — on-disk profiles + task assignees with per-status counts. */
export interface KanbanAssignee {
  name: string
  on_disk: boolean
  counts: Record<string, number>
}

/** GET /stats — live SQLite board status/assignee rollup + oldest ready SLA age. */
export interface KanbanStats {
  by_status: Record<string, number>
  by_assignee: Record<string, Record<string, number>>
  oldest_ready_age_seconds: number | null
  now: number
}

/** GET /workers/active — currently claimed running task workers. */
export interface ActiveWorker {
  run_id: number
  task_id: string
  task_title: string
  task_status: string
  task_assignee?: null | string
  profile?: null | string
  worker_pid?: null | number
  started_at?: null | number
  claim_lock?: null | string
  claim_expires?: null | number
  last_heartbeat_at?: null | number
  max_runtime_seconds?: null | number
}

export interface ActiveWorkersResponse {
  workers: ActiveWorker[]
  count: number
  checked_at: number
}

/** GET /diagnostics — board-wide distress signals grouped by task. */
export interface BoardDiagnosticRow {
  task_id: string
  task_title?: null | string
  task_status?: null | string
  task_assignee?: null | string
  diagnostics: Diagnostic[]
}

export interface BoardDiagnosticsResponse {
  diagnostics: BoardDiagnosticRow[]
  count: number
}

/** GET /runs/:run_id — full single-run SQLite row. */
export interface KanbanRunDetail extends KanbanRun {
  task_id?: string
  claim_lock?: null | string
  claim_expires?: null | number
  last_heartbeat_at?: null | number
  max_runtime_seconds?: null | number
}

/** GET /runs/:run_id/inspect — bound worker process inspection. */
export interface RunProcessInspection {
  run_id?: number
  worker_pid?: null | number
  alive?: boolean
  state?: null | string
  detail?: null | string
}

/** GET /config — scoped runtime dashboard configuration. */
export type KanbanConfig = Record<string, unknown>

/** GET /model-options — available provider/model override inventory. */
export interface KanbanModelOption {
  id: string
  label?: string
  provider?: string
}

export interface KanbanModelOptionsResponse {
  models?: KanbanModelOption[]
  providers?: string[]
  reasoning_efforts?: string[]
}

/** GET /home-channels — notification channel targets and task subscriptions. */
export interface HomeChannel {
  platform: string
  label?: string
  configured?: boolean
  /** Why nothing can be sent there now. */
  reason?: string
  subscribed?: boolean
}

/** How the last message of one subscription ended. */
export interface BoardUpdate {
  to: string
  /** 'notify' for a line; with 'wake' in it the conversation is woken. */
  mode?: string
  state?: null | 'sending' | 'sent' | 'waiting' | 'unknown' | 'held' | 'waking' | 'woken' | 'failed'
  reason?: string | null
}

export interface HomeChannelsResponse {
  channels?: HomeChannel[]
  subscribed?: string[]
  updates?: BoardUpdate[]
}

/** Column presentation — codicon + tone only. Labels + help live in i18n
 *  (plugin bundles); see `columnLabel`/`columnHelp` in i18n.ts. Order follows
 *  the backend's BOARD_COLUMNS; anything the backend adds renders via the
 *  fallback. */
export const COLUMN_META: Record<string, { codicon: string; tone: string }> = {
  triage: { codicon: 'inbox', tone: 'var(--ui-text-tertiary)' },
  todo: { codicon: 'circle-outline', tone: 'var(--ui-text-secondary)' },
  scheduled: { codicon: 'watch', tone: '#a78bfa' },
  ready: { codicon: 'play-circle', tone: '#60a5fa' },
  running: { codicon: 'sync', tone: '#34d399' },
  blocked: { codicon: 'error', tone: '#f87171' },
  review: { codicon: 'eye', tone: '#fbbf24' },
  done: { codicon: 'pass', tone: 'var(--ui-text-tertiary)' },
  archived: { codicon: 'archive', tone: 'var(--ui-text-quaternary)' }
}

export const columnMeta = (name: string) =>
  COLUMN_META[name] ?? { codicon: 'circle-outline', tone: 'var(--ui-text-secondary)' }

export const SEVERITY_TONE: Record<Diagnostic['severity'], string> = {
  critical: 'var(--destructive, #f87171)',
  error: 'var(--destructive, #f87171)',
  warning: '#fbbf24'
}
