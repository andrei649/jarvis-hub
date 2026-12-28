/* HUD v2 · live-data loaders — fetch the real backend and map to the shapes the
   cockpit components expect. HONESTY CONTRACT: by default we show only what the
   backend actually returns; a tile with no real source stays EMPTY (the UI renders
   an honest "not connected" state) rather than inventing plausible data. The seeded
   demo corpus is used ONLY when `demo` is true (an explicit, watermarked mode), so
   the HUD never passes fiction off as fact. */
import { SAFE_MODE_OFF, readSafeMode, type SafeModeState } from '../safe-mode-banner';
import { apiGet } from './client';
import type {
  StatusResp, AgentsResp, DashboardResp, TickerResp, TasksResp,
  LlmLiveState, LocalModelRef, ModelState,
} from './types';
import { runningTasks } from '../task-state';
import { setOwnerZone } from '../clock';
import { STATUS_CHROME_UNKNOWN, readStatusChrome, type StatusChrome } from './status-chrome';
// data.ts is the prototype's (untyped) mock — used ONLY as the opt-in demo corpus.
import { V2 } from '../data';

export type LlmState = ModelState;

export interface LiveSources {
  tasks: boolean;
  trust: boolean;
  [source: string]: boolean;
}

export interface JarvisData {
  demo: boolean;
  serverUp: boolean;       // /status answered (server reachable)
  live: boolean;           // real (non-demo) content is present on screen
  llm: LlmLiveState;
  agents: any[];
  sys: StatusResp['sys'] | null;
  ticker: any[];
  weather: any | null;
  calendar: any[];
  heartbeat: any[];
  tasks: any[];
  decisions: any[];
  trust: { mic: string; strict_local: boolean; cloud_available?: boolean; claude_available?: boolean };
  sources: LiveSources;   // per-tile: did REAL data arrive in this load cycle?
  safeMode: SafeModeState; // H275: the hub was started in safe mode
  chrome: StatusChrome;    // H133: gateway / sessions / version for the top bar and rail
  /* Phase B (HubSnapshot, frame/types.ts HUB_LOADER_FIELDS): what /status said besides the above,
     raw, so the frame validates it (hubSnapshotFrom) and a missing field reads as "not reported".
     Absent unless /status answered and sent the field; never a default. */
  checkedAt?: number;      // when this cycle finished (epoch ms): "checked 10:50" in the running head
  llmBackend?: unknown;    // /status llm_backend ('ollama', 'lmstudio', the hub's own 'none')
  configuredModel?: unknown; // /status configured_model: a setting, not a measurement
  residencyState?: unknown;  // /status residency_state ('known' | 'unknown' | 'offline')
  slots?: unknown;         // /status slots: turns, lanes and sub-agents in use against what is allowed
}

/* A pending approval, projected into the shape the cockpit's decision cards read.
   Nothing here is composed prose: `body` is the task's own title, and the second line
   states the reversibility verdict the backend computed. The card gets exactly ONE
   action, labelled `Dismiss`, because that is the only thing pressing it does — the
   handler in app.tsx removes the card from this client's list. Approving or rejecting is
   `POST /autonomy/tasks/{id}/decision`, which lives in the Decision Inbox; a cockpit card
   offering "Approve" that merely dismissed would be the worst possible lie on this
   surface, since the operator would believe they had decided something. */
const APPROVAL_MODES = ['auto', 'ask', 'off'];
/* What each mode makes wait. `auto` is absent on purpose: under `auto` the mode is never
   why a task waits (its risk tier, a money cap or a safety check is). */
const MODE_HOLDS: Record<string, string> = {
  ask: 'anything with a side effect waits for you',
  off: 'nothing a machine approved runs',
};

/* What set the mode, beside the global dial: the agent's own override, or a floor above both
   (agents/core/autonomy/mode.py InForce). A source this build does not know is not named. */
const MODE_SOURCE: Record<string, { tag: string; why: string }> = {
  agent: { tag: 'agent override', why: '' },
  floor: { tag: 'hub floor', why: ' This hub never asks less than that (autonomy.mode_floor).' },
  managed: { tag: "administrator's policy", why: ' A policy managed by your administrator asks for it.' },
  room: { tag: 'room policy', why: ' The policy of the room it was asked in asks for it.' },
  unreadable: { tag: 'mode unreadable', why: ' The stored mode could not be read, so the action asked.' },
};
const modeSource = (source: unknown) => (typeof source === 'string' && Object.prototype.hasOwnProperty.call(MODE_SOURCE, source) ? MODE_SOURCE[source] : null);

/* H484 — the approval mode on an approval card, from what the backend sent:
   `approval_mode` ({effective, source, global}) is the mode in force NOW; `asked_under`
   ({mode, source, global, by_mode}) is the mode recorded when the task was held, and
   whether the mode itself is why it asks. The card states only what is known: a recorded
   mode is reported as recorded; without one, only today's mode, with the caveat that it
   may not be why the task waits. Fail-closed: only the three exact mode strings are
   shown; anything else is null and the card says nothing about the mode. */
export function approvalModeNote(shown: any, asked?: any): { label: string; why: string } | null {
  const current: string | null = shown && typeof shown === 'object' && APPROVAL_MODES.includes(shown.effective)
    ? shown.effective : null;
  if (asked && typeof asked === 'object' && APPROVAL_MODES.includes(asked.mode)) {
    const mode: string = asked.mode;
    const from = modeSource(asked.source);
    const label = `asked under ${mode}` + (from ? ` · ${from.tag}` : '');
    if (asked.by_mode === true && MODE_HOLDS[mode]) {
      const drift = current && current !== mode ? ` The mode is ${current} now.` : '';
      return { label, why: `Held because the approval mode was ${mode} when this was queued: ${MODE_HOLDS[mode]}.${from?.why ?? ''}${drift}` };
    }
    return { label, why: `Queued under approval mode ${mode}. The mode is not why it waits: its risk tier, a money cap or a safety check is.` };
  }
  if (!current) return null;
  const from = modeSource(shown.source);
  return {
    label: `mode now ${current}` + (from ? ` · ${from.tag}` : ''),
    why: `Approval mode is ${current} now.${from?.why ?? ''} The mode in force when this was queued was not recorded, so it may not be why this waits.`,
  };
}

export function decisionCard(task: any): any {
  const kind = String(task.kind || 'task');
  const who = String(task.agent || kind).toUpperCase().slice(0, 18);
  const reversible = task.reversible === true;
  return {
    id: task.id,
    who,
    kind: reversible ? 'signal' : 'alert',
    // A change to a file is not one that cannot be taken back: the hub says so on the request.
    kindLabel: `Needs approval · ${reversible ? 'reversible' : task.kept_copy?.label || 'irreversible'}`,
    body: String(task.title || kind),
    mode: approvalModeNote(task.approval_mode, task.asked_under),   // H484: the mode it was asked under
    actions: [{ l: 'Dismiss' }],
    live: true,
  };
}

const META: Record<string, { tier: string; role: string; name: string; model: string }> = {};
(V2.AGENTS as any[]).forEach((a) => { META[a.id] = { tier: a.tier, role: a.role, name: a.name, model: a.model }; });
const glyphFor: (id: string) => string = V2.glyphFor as any;
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

export async function loadJarvisData(demo = false, isCurrent: () => boolean = () => true): Promise<JarvisData> {
  // Default state is HONEST-EMPTY; only `demo` pre-fills the seeded corpus.
  const out: JarvisData = {
    demo,
    serverUp: false,
    safeMode: SAFE_MODE_OFF,
    live: false,
    llm: { state: 'unknown', model: null, residents: [] },
    agents: demo ? (V2.AGENTS as any[]) : [],
    sys: null,
    ticker: demo ? (V2.TICKER as any[]) : [],
    weather: demo ? V2.WEATHER : null,
    calendar: demo ? (V2.CALENDAR as any[]) : [],
    heartbeat: demo ? (V2.HEARTBEAT as any[]) : [],
    tasks: [],
    decisions: [],
    trust: { mic: 'on', strict_local: false },
    sources: { tasks: false, trust: false },
    chrome: STATUS_CHROME_UNKNOWN,
  };

  // One read that got no answer in time speaks for the rest of this cycle: seven of them, one after
  // another, would keep the page waiting for minutes.
  let silent: unknown = null;
  const read = async <T,>(path: string, opts?: Parameters<typeof apiGet>[1]): Promise<T> => {
    if (silent) throw silent;
    try { return await apiGet<T>(path, opts); }
    catch (err) { if ((err as { name?: unknown } | null)?.name === 'TimeoutError') silent = err; throw err; }
  };

  // 1) full enriched roster (real registry)
  let agents: any[] = [];
  try {
    const d = await read<AgentsResp>('/api/agents');
    agents = (d.agents || []).map((a) => {
      const m = META[a.id] || ({} as any);
      return {
        ...a,
        rosterSource: 'api',
        id: a.id,
        name: a.name || m.name || cap(a.id),
        tier: a.tier || m.tier || 'FND',
        role: a.role || m.role || '',
        status: a.status || 'idle',
        model: a.model || (demo && m.model) || '',
        glyph: glyphFor(a.id),
      };
    });
  } catch { /* fall through */ }
  if (!isCurrent()) return out;

  // 2) live system + LLM readiness; /status is unguarded so it usually succeeds
  let statusAgents: { id: string; status: string }[] = [];
  try {
    const d = await read<any>('/status');
    out.serverUp = true;
    out.safeMode = readSafeMode(d.safe_mode);
    out.chrome = readStatusChrome(d);
    if (d.sys) out.sys = d.sys;
    // Phase B: kept raw, only when /status sent them (HubSnapshot validates them).
    if (d.llm_backend !== undefined) out.llmBackend = d.llm_backend;
    if (d.configured_model !== undefined) out.configuredModel = d.configured_model;
    if (d.residency_state !== undefined) out.residencyState = d.residency_state;
    if (d.slots !== undefined) out.slots = d.slots;
    const residents: LocalModelRef[] = Array.isArray(d.resident_models)
      ? d.resident_models.flatMap((pair: unknown) => {
        if (!pair || typeof pair !== 'object') return [];
        const provider = typeof (pair as any).provider === 'string' ? (pair as any).provider.trim() : '';
        const id = typeof (pair as any).id === 'string' ? (pair as any).id.trim() : '';
        return provider && id ? [{ provider, id }] : [];
      })
      : [];
    if (d.model_state) out.llm = { state: d.model_state, model: d.loaded_model || null, residents };
    else if (d.lm_online !== undefined) out.llm = { state: d.lm_online ? 'no_model' : 'offline', model: null, residents };
    if (Array.isArray(d.agents)) statusAgents = d.agents;
  } catch { /* server unreachable */ }
  if (!isCurrent()) return out;

  // 3) if /api/agents failed, build the roster from /status + static meta.
  // Registry-only agents (ids the seed corpus never knew) must still appear —
  // the seed roster lags the backend registry by design, /status is live truth.
  if (agents.length === 0 && statusAgents.length) {
    // Bolt Optimization: Maintain O(1) statusAgentMap lookup to avoid O(N^2) array search during fallback roster construction
    const statusAgentMap = new Map(statusAgents.map((x) => [x.id, x]));
    const ids = new Set([...Object.keys(META), ...statusAgents.map((x) => x.id)]);
    agents = [...ids].map((id) => {
      const sa = statusAgentMap.get(id);
      const m = META[id];
      return { id, name: (m && m.name) || cap(id), tier: m ? m.tier : 'FND', role: m ? m.role : '', status: sa ? sa.status : 'idle', model: demo && m ? m.model : '', glyph: glyphFor(id) };
    });
  }
  if (agents.length) { out.agents = agents; out.sources.agents = true; }

  // 4) ambient: weather / calendar / heartbeat — real only when actually populated
  try {
    const d = await read<DashboardResp>('/dashboard');
    setOwnerZone(d.timezone);
    const w = (d as any).weather;
    if (w && w.temp != null && String(w.temp) !== '—' && String(w.temp) !== '') {
      out.weather = normWeather(w); out.sources.weather = true;
    }
    if (Array.isArray(d.calendar) && d.calendar.length) { out.calendar = d.calendar.map(normCal); out.sources.calendar = true; }
    if (Array.isArray(d.notifications) && d.notifications.length) { out.heartbeat = d.notifications.map(normHb); out.sources.heartbeat = true; }
  } catch { /* not connected */ }
  if (!isCurrent()) return out;

  // 5) tasks (autonomy queue) — empty is a valid, honest state
  try {
    const d = await read<TasksResp>('/tasks?view=running');
    if (Array.isArray(d.tasks)) {
      out.tasks = runningTasks(d.tasks);
      out.sources.tasks = true;
    }
  } catch { /* keep [] */ }
  if (!isCurrent()) return out;

  // 6) situation ticker — map backend {obj,pct,pri} → UI {text,bar,cls}
  try {
    const d = await read<TickerResp>('/ticker');
    if (Array.isArray(d.ticker) && d.ticker.length) {
      out.ticker = d.ticker.map((it) => ({
        agent: String(it.agent || '').toUpperCase(),
        verb: it.verb || '',
        text: it.text || it.obj || '',
        bar: it.bar != null ? it.bar : it.pct != null ? it.pct : 0,
        cls: it.cls || (({ high: 'hi', mid: 'mid', warn: 'warn', ok: 'ok' } as any)[it.pri || ''] || ''),
      }));
      out.sources.ticker = true;
    }
  } catch { /* keep [] */ }
  if (!isCurrent()) return out;

  /* 7) pending approvals — the live decision feed the wall's provenance said did not
     exist. `/autonomy/approvals` is ADMIN-guarded, so on a token-configured install with
     no admin token it 401s; that is the common case and it is handled as absence, not as
     emptiness. `sources.decisions` is set ONLY when the route actually answered, so the
     wall can say `live` when there is a feed and stay silent when there is not — it must
     never be able to render "0 pending" from a refusal, which would be an all-clear
     nobody measured. Fail-closed in both directions: a non-array payload leaves the flag
     false too. */
  try {
    const d = await read<any>('/autonomy/approvals', { admin: true });
    if (d && Array.isArray(d.pending)) {
      out.decisions = d.pending.map(decisionCard);
      out.sources.decisions = true;
    }
  } catch { /* keep [] and sources.decisions false — no evidence, not zero */ }
  if (!isCurrent()) return out;

  // 8) trust signal — mic state + strict-local (visible governance, H12.10)
  try {
    const d = await read<any>('/api/trust/status');
    if (d && typeof d === 'object') {
      out.sources.trust = true;
      // Fail-closed parse. `d.mic || 'on'` used to turn a missing, empty or otherwise
      // falsy value into an affirmative permission, which defeated the wall's
      // "exact mic === 'on'" rule before the value ever reached it. Only the literal
      // strings authorize anything; everything else is 'unknown' and refuses capture.
      // `!!d.strict_local` likewise made the STRING "false" true — a false governance
      // claim that also feeds a derived 100% locality figure.
      out.trust = {
        mic: d.mic === 'on' ? 'on' : d.mic === 'off' ? 'off' : 'unknown',
        strict_local: d.strict_local === true,
        cloud_available: d.cloud_available === true,
        claude_available: d.claude_available === true,
      };
    }
  } catch { /* keep default */ }
  if (!isCurrent()) return out;

  // "live" = at least one tile is showing REAL (non-demo) content
  out.live = Object.values(out.sources).some(Boolean);
  out.checkedAt = Date.now();   // Phase B: the cycle's end, for "checked 10:50"
  return out;
}

interface LatestRefreshRunnerOptions<TData, TLocality> {
  loadData: () => Promise<TData>;
  loadLocality?: () => Promise<TLocality>;
  commitData: (data: TData) => void;
  commitLocality: (locality: TLocality | null) => void;
}

/* Polls may overlap when a backend response takes longer than the interval.
   Only the newest cycle is allowed to publish either its primary snapshot or
   its follow-up locality evidence, so a late response cannot rewind the HUD. */
export function createLatestRefreshRunner<TData, TLocality>({
  loadData,
  loadLocality,
  commitData,
  commitLocality,
}: LatestRefreshRunnerOptions<TData, TLocality>) {
  let generation = 0;
  let stopped = false;
  const isCurrent = (id: number) => !stopped && id === generation;

  return {
    async refresh() {
      const id = ++generation;
      let data: TData;
      try {
        data = await loadData();
      } catch {
        return;
      }
      if (!isCurrent(id)) return;
      commitData(data);

      if (!loadLocality) {
        commitLocality(null);
        return;
      }
      try {
        const locality = await loadLocality();
        if (isCurrent(id)) commitLocality(locality);
      } catch {
        if (isCurrent(id)) commitLocality(null);
      }
    },
    stop() {
      stopped = true;
      generation += 1;
    },
  };
}

function normWeather(w: any) {
  return {
    city: typeof w.city === 'string' ? w.city.trim() : '', temp: w.temp ?? '—', desc: w.desc || '—',
    wind: w.wind || '—', humidity: w.humidity || '—', feels: w.feels || '—',
    updated: w.updated || '—', forecast: Array.isArray(w.forecast) ? w.forecast : [],
  };
}
function normCal(c: any) {
  return {
    tm: c.tm || c.time || c.start || '',
    ti: c.ti || c.title || c.summary || '',
    vw: c.vw || c.location || c.via || '',
    state: c.state || '',
    // The hub's own rows carry only `ts` (ISO date-time, or a bare date for an all-day event);
    // kept so the day register can read the start (home/day/schedule.ts).
    ts: typeof c.ts === 'string' ? c.ts : '',
  };
}
function normHb(n: any) {
  return {
    sev: n.sev || n.level || 'info',
    ag: String(n.ag || n.agent || '').toUpperCase(),
    t: n.t || n.time || '',
    x: n.x || n.text || n.message || '',
  };
}
