/* HUD v2 · response types for the endpoints the cockpit consumes.
   Hand-written (the backend declares response_model on ~1/228 routes, so OpenAPI
   gives thin response types). The generated request/param types from /openapi.json
   are a follow-up (`openapi-typescript`, needs a running server). */

export interface StatusSys {
  host: string; cpu: string;
  ram_used: number; ram_total: number;
  gpu: string; vram_used: number; vram_total: number; gpu_load: number;
  backend: string; model: string;
  latency: number; uptime: string; sessions: number;
}

export type ModelState = 'ready' | 'no_model' | 'offline' | 'unknown';

export interface LocalModelRef {
  provider: string;
  id: string;
}

export interface LlmLiveState {
  state: ModelState;
  model: string | null;
  residents: LocalModelRef[];
}

export interface StatusResp {
  version?: string;
  sys?: StatusSys;
  voice_state?: string;
  lm_online?: boolean;
  llm_backend?: string;
  active_model?: string | null;
  agents?: { id: string; status: string }[];
  agents_online?: number;
  agents_total?: number;
  model_state?: ModelState;
  loaded_model?: string | null;
  resident_models?: LocalModelRef[];
  residency_state?: 'known' | 'unknown' | 'offline';
  /** H133: which channels the gateway runs (the chrome's gateway badge and rail dot). */
  gateway?: { state?: 'running' | 'stopped' | 'none'; running?: string[]; running_count?: number; total?: number;
    /** H100: each channel that lost its connection, with why and when it tries again; absent when there is none. */
    trouble?: { id?: string; state?: string; error?: string | null; retry_in_s?: number | null }[] };
  /** H133: unarchived sessions active in the last `window_s`; `active: null` when unknown. */
  sessions?: { active?: number | null; window_s?: number; state?: 'known' | 'unknown' };
}

/** D12: whether an agent can answer now, and the page of this desktop that fixes it. */
export interface AgentReadiness {
  state: string;
  reason: string;
  detail: string;
  fix: { path: string; label: string } | null;
}

export interface AgentResp {
  id: string;
  name?: string;
  status?: string;
  model?: string;
  enabled?: boolean;
  chat_routing?: 'orchestrated' | 'local' | 'cloud_only' | 'cloud_preferred' | 'claude_preferred' | 'auto' | null;
  readiness?: AgentReadiness;
  has_heartbeat?: boolean;
  tier?: string;
  role?: string;
  /** What the registry says of it (agents/core/agent_card.py); null where the hub does not know. */
  channel?: string | null;
  heartbeat?: string | null;
  /** Its HEARTBEAT file, which runs in place of that interval: "cron:…", "interval:…", "off", "refused" or "unusable". */
  heartbeat_file?: string | null;
  policy?: string | null;
  plugins?: string[] | null;
}
export interface AgentsResp { agents: AgentResp[]; }

export interface WeatherResp {
  city: string; temp: string; desc: string; wind: string;
  humidity: string; feels: string; updated: string;
  forecast: { d: string; t: string }[];
}
export interface DashboardResp {
  weather?: WeatherResp;
  calendar?: Record<string, unknown>[];
  notifications?: Record<string, unknown>[];
  /** The owner's time zone, an IANA name (H284). */
  timezone?: string;
}

export interface TickerItem {
  agent: string; verb: string;
  obj?: string; text?: string;
  pct?: number; bar?: number;
  pri?: string; cls?: string;
}
export interface TickerResp { ticker: TickerItem[]; }

export interface Task extends Record<string, unknown> {
  state?: unknown;
  status?: unknown;
  owner?: unknown;
  agent_id?: unknown;
  agent?: unknown;
}

export interface TasksResp { tasks: Task[]; }

export interface LocalModelControls {
  can_configure: boolean;
  can_load: boolean;
  can_unload: boolean;
}

export interface LocalModelRow extends Record<string, unknown> {
  id: string;
  provider: string;
  available: boolean | null;
  configured: boolean;
  resident: boolean | null;
  controls: LocalModelControls;
  name?: string;
}
