// @ts-nocheck
/* The seeded ADMIN/OBSERVE corpora survived live hydration (BACKLOG "seeded
 * ADMIN/OBSERVE corpora"). The quality/bench/resilience fixes in
 * observe-no-seed-fallback.test.tsx covered four numbers; these surfaces were
 * still 100% seed fiction in live mode:
 *
 *   OBSERVE.by_agent   — no fetch ever supplied it; seven fabricated latencies
 *                        (athena 3.2s … vision 6.8s) rendered as fact
 *   OBSERVE.arena      — seed rows ("gemma-4-26b · local · DEFAULT") kept when
 *                        /api/arena/leaderboard returned nothing
 *   OBSERVE.traces     — seed rows (tr-8f3a "what does my day look like?")
 *                        kept when /api/traces returned nothing
 *   mark('OBSERVE')    — fired on a neighbour's health alone, stamping LIVE over
 *                        a panel whose every Jarvis source could be pure seed
 *   ADMIN.keys         — "ANTHROPIC_API_KEY sk-ant-••••4f2a valid rotated 14d
 *                        ago" — never fetched, always fiction
 *   ADMIN.backups      — "02:30 today · verified" — no endpoint exists at all
 *   ADMIN.channels     — five "active" channels — no endpoint exists
 *   ADMIN.system       — "jarvis-prime · RTX 4090 · up 18d" — never fetched
 *   ADMIN.plugins      — eight fabricated rows (Gmail API … Cloud LLM Fallback)
 *                        rendered as the real registry, under a fabricated
 *                        "8/8 enabled" header with no empty state
 *   OBSERVE quality/bench/resilience — the scalar panels were left at the seed,
 *                        so a 503 from /bench/stats kept the 4.2s p50 while
 *                        /api/quality (200) stamped the LIVE badge
 *
 *   DOSSIER            — the sample model, channel, heartbeat, plugins, persona and
 *                        number of memory facts shown on the page of a live agent
 *
 * Rule under test: every number comes from the backend or renders as an
 * honest empty state. Demo mode keeps its labelled fiction corpus untouched.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, cleanup } from '@testing-library/react';
import React from 'react';
import { V2 } from '../data';
import {
  hydrateAdminKeys,
  hydrateByAgent,
  hydrateObserve,
  honestAdminSeed,
  honestObserveSeed,
  observeEvidence,
} from '../api/live';

beforeEach(() => { });
afterEach(() => { cleanup(); });

/* ---------- the real payload shapes ---------- */

// GET /api/admin/env → flat map; secrets masked server-side by mask_secret()
// (agents/core/web_helpers.py:79): `abcd…xy` or `****`; everything else clear.
const REAL_ENV = {
  ANTHROPIC_API_KEY: 'sk-a…2f',
  PATH: '/usr/bin:/bin',
  TELEGRAM_BOT_TOKEN: '****',
  DEBUG: '1',
};

// GET /api/admin/agents/stats → {agent_id: {status, model, tier, latency_ms}}
const REAL_AGENTS_STATS = {
  jarvis: { status: 'idle', model: 'gemma-4-26b', tier: 'core', latency_ms: 4123.0 },
  pepper: { status: 'idle', model: 'gemma-4-26b', tier: 'ambient', latency_ms: 0 },
};

describe('hydrateAdminKeys reads the env map, not the seed', () => {
  it('keeps only secret-named entries, with the server mask intact', () => {
    const keys = hydrateAdminKeys(REAL_ENV);
    expect(keys.map((k) => k.name)).toEqual(['ANTHROPIC_API_KEY', 'TELEGRAM_BOT_TOKEN']);
    expect(keys[0].masked).toBe('sk-a…2f');
    expect(keys[1].masked).toBe('****');
  });

  it('never claims rotation or validity it cannot know', () => {
    const keys = hydrateAdminKeys(REAL_ENV);
    for (const k of keys) {
      expect(k.rotated).toBe('');
      expect(k.status).not.toBe('valid');
      expect(k.status).not.toBe('expiring');
    }
  });

  it('returns an empty list, not the seed, when there is nothing to show', () => {
    expect(hydrateAdminKeys(null)).toEqual([]);
    expect(hydrateAdminKeys({})).toEqual([]);
    expect(hydrateAdminKeys({ PATH: '/usr/bin', DEBUG: '1' })).toEqual([]);
    for (const k of hydrateAdminKeys({ DEBUG: '1' })) {
      expect(k.masked).not.toBe('sk-ant-•••••••4f2a');
    }
  });
});

describe('hydrateByAgent reads /api/admin/agents/stats, not the seed', () => {
  it('converts latency_ms to seconds and drops zero-latency agents', () => {
    expect(hydrateByAgent(REAL_AGENTS_STATS)).toEqual([{ id: 'jarvis', v: 4.1 }]);
  });

  it('never returns a seed agent the backend did not report', () => {
    const ids = hydrateByAgent(REAL_AGENTS_STATS).map((a) => a.id);
    expect(ids).not.toContain('athena');
    expect(ids).not.toContain('vision');
  });

  it('returns an empty list on 503 ({error}) or junk', () => {
    expect(hydrateByAgent(null)).toEqual([]);
    expect(hydrateByAgent({ error: 'not initialized' })).toEqual([]);
  });
});

describe('honest seeds strip the fiction but keep the shape', () => {
  it('admin: models/plugins/keys/backups/channels empty, system null', () => {
    const A = honestAdminSeed();
    expect(A.models).toEqual([]);
    expect(A.keys).toEqual([]);
    expect(A.backups).toEqual([]);
    expect(A.channels).toEqual([]);
    expect(A.system).toBeNull();
    // GET /plugins answers {"plugins": [], "total": 0} with no orchestrator, so
    // the registry never overwrites the seed — it has to start empty.
    expect(A.plugins).toEqual([]);
  });

  it('observe: traces/arena/by_agent empty, scalar panels null', () => {
    const O = honestObserveSeed();
    expect(O.traces).toEqual([]);
    expect(O.arena).toEqual([]);
    expect(O.by_agent).toEqual([]);
    // toEqual on the whole object also pins that the objects stay objects —
    // ObserveMode reads O.quality.success_rate / O.bench.p50 unguarded.
    expect(O.bench).toEqual({ p50: null, p95: null, p99: null });
    expect(O.quality).toEqual({ success_rate: null, interactions: null, escalations: null });
    expect(O.resilience).toEqual({ uptime: null, ssrf_blocked: null, errors_24h: null, redactions: null });
  });
});

describe('a silent observe endpoint nulls its own block, even over the demo seed', () => {
  it('a 503 on /bench/stats nulls the block instead of keeping the seed 4.2', () => {
    // The reachable case: no orchestrator → /bench/stats 503s (null here) while
    // /api/quality answers 200, which is enough to stamp the panel LIVE.
    const O = hydrateObserve(null, { stats: {}, alert: { alerting: false } }, null, V2.OBSERVE);
    expect(O.bench).toEqual({ p50: null, p95: null, p99: null });
    expect(O.bench.p50).not.toBe(4.2);
    expect(O.resilience.uptime).toBeNull();
  });
});

describe('the OBSERVE badge requires Jarvis evidence, not neighbour health', () => {
  it('does not fire when every observe source is silent', () => {
    expect(observeEvidence(null, null, null, null, null)).toBe(false);
    expect(observeEvidence(null, null, null, [], [])).toBe(false);
  });

  it('fires on any real observe source', () => {
    expect(observeEvidence({ p50: 1 }, null, null, null, null)).toBe(true);
    expect(observeEvidence(null, { stats: {} }, null, null, null)).toBe(true);
    expect(observeEvidence(null, null, { metrics: {} }, null, null)).toBe(true);
    expect(observeEvidence(null, null, null, [{ model: 'x' }], null)).toBe(true);
    expect(observeEvidence(null, null, null, null, [{ id: 't1' }])).toBe(true);
  });
});

/* ---------- component level: honest corpus renders honest UI ---------- */

vi.mock('../api/actions', () => ({
  getNorthStar: vi.fn(() => Promise.resolve(null)),
  getAutonomyMode: vi.fn(() => Promise.resolve(null)),
  installSkill: vi.fn(),
  setAutonomyMode: vi.fn(),
  queueChannelReply: vi.fn(),
  togglePlugin: vi.fn(() => Promise.resolve({})),
  getEstopStatus: vi.fn(() => Promise.resolve({ engaged: false, state: null })),
  engageEstop: vi.fn(),
  resumeEstop: vi.fn(),
  getAgentSoul: vi.fn(() => Promise.reject(new Error('no hub'))),
  getAgentHistory: vi.fn(() => Promise.resolve({ runs: [] })),
}));
vi.mock('../agent-config', () => ({ AgentConfig: () => null }));
vi.mock('../gap', () => ({ RoomsPanel: () => null }));

import { ObserveMode } from '../modes2';
import { AdminMode } from '../modes3';
import { Dossier } from '../modes';
import { getAgentSoul } from '../api/actions';

const SEED_FICTION_OBSERVE = ['tr-8f3a', 'gemma-4-26b', 'athena'];
const SEED_FICTION_ADMIN = ['sk-ant', 'jarvis-prime', '02:30 today',
  'Gmail API', 'Google Calendar', 'Telegram Bot', 'Spotify',
  'Apple Health', 'Homebridge', 'Cloud LLM Fallback'];

describe('ObserveMode over the honest corpus shows no seed fiction', () => {
  let saved;
  beforeEach(() => {
    saved = V2.OBSERVE;
    V2.OBSERVE = honestObserveSeed();
  });
  afterEach(() => { V2.OBSERVE = saved; });

  it('renders empty states, none of the demo rows', async () => {
    render(<ObserveMode t={{ observe: 'Observe' }} />);
    for (const fiction of SEED_FICTION_OBSERVE) {
      expect(screen.queryByText(new RegExp(fiction))).toBeNull();
    }
    expect(screen.getAllByText(/not connected/i).length).toBeGreaterThanOrEqual(3);
    // The literal outputs of _pct(0.91) / _obs(847) / _obs(4.2,'s') / _obs('99.97%') —
    // exact strings, not regexes, because `.` would match any character.
    expect(screen.queryByText('4.2s')).toBeNull();
    expect(screen.queryByText('91%')).toBeNull();
    expect(screen.queryByText('847')).toBeNull();
    expect(screen.queryByText('99.97%')).toBeNull();
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(4);
    await act(async () => { await Promise.resolve(); }); // let getNorthStar settle
  });
});

describe('AdminMode over the honest corpus shows no seed fiction', () => {
  let saved;
  beforeEach(() => {
    saved = V2.ADMIN;
    V2.ADMIN = honestAdminSeed();
  });
  afterEach(() => { V2.ADMIN = saved; });

  it('renders empty states for keys/backups/channels/host', () => {
    render(<AdminMode t={{ admin: 'Admin' }} />);
    for (const fiction of SEED_FICTION_ADMIN) {
      expect(screen.queryByText(new RegExp(fiction))).toBeNull();
    }
    expect(screen.getAllByText(/not connected/i).length).toBeGreaterThanOrEqual(4);
  });

  it('renders an honest empty plugin registry, not a fabricated 8/8 count', () => {
    render(<AdminMode t={{ admin: 'Admin' }} />);
    expect(screen.getByText('PLUGIN REGISTRY')).toBeTruthy();   // exact: no count suffix
    expect(screen.queryByText(/\d+\/\d+ enabled/)).toBeNull();
    expect(screen.getByText(/not connected · no plugin registry/i)).toBeTruthy();
  });

  it('hydrated keys render the server mask, never the seed mask', () => {
    V2.ADMIN = { ...honestAdminSeed(), keys: hydrateAdminKeys(REAL_ENV) };
    render(<AdminMode t={{ admin: 'Admin' }} />);
    expect(screen.getByText('ANTHROPIC_API_KEY')).toBeTruthy();
    expect(screen.getByText('sk-a…2f')).toBeTruthy();
    expect(screen.queryByText(/4f2a/)).toBeNull();
  });

  it('a key names the layer it came from when the hub says (H273)', () => {
    const sources = { sources: [{ key: 'ANTHROPIC_API_KEY', layer: 'user_env', label: 'data-home .env',
      shadowed: [], masked: true }] };
    V2.ADMIN = { ...honestAdminSeed(), keys: hydrateAdminKeys(REAL_ENV, sources) };
    render(<AdminMode t={{ admin: 'Admin' }} />);
    expect(screen.getByText('sk-a…2f · data-home .env')).toBeTruthy();
    expect(screen.getByText('****')).toBeTruthy();                 // no layer known: the mask alone
  });
});

describe("an agent's page shows the roster row of a live hub, and its samples in Demo only", () => {
  // GET /api/agents, one row (agents/core/agent_card.py)
  const ROW = { id: 'jarvis', name: 'Jarvis', tier: 'CNS', role: 'Head of the house', status: 'ready', rosterSource: 'api',
    model: 'the-listed-model', answers: { provider: 'ollama', model: 'qwen3-8b', local: true }, skill_count: 5,
    channel: 'telegram', heartbeat: '3h', heartbeat_file: null, policy: 'local', plugins: ['gmail'] };
  const SAMPLE = V2.DOSSIER.jarvis;
  const page = () => document.querySelector('.dossier').textContent;
  // The Runtime part as {label: value}.
  const runtime = () => {
    const title = [...document.querySelectorAll('.dsec .dl')].find((one) => one.textContent === 'Runtime');
    return Object.fromEntries([...title.parentElement.querySelectorAll('[data-fact]')]
      .map((one) => [one.dataset.fact, one.lastElementChild.textContent]));
  };
  const open = async (row, props = {}) => {
    render(<Dossier id="jarvis" agents={row ? [row] : []} onClose={() => {}} onOpen={() => {}} {...props} />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  };
  const SAMPLES = [SAMPLE.model, 'gemma-4-26b', SAMPLE.personality, SAMPLE.soul, SAMPLE.archetype, 'Memory facts', '12h', 'cloud-llm', 'Collaborates with'];

  it('takes every value from the row, and says that the persona was not read', async () => {
    await open(ROW);
    expect(runtime()).toEqual({ Model: 'qwen3-8b', Channel: 'telegram', Heartbeat: '3h', Policy: 'local', Skills: '5' });
    expect([...document.querySelectorAll('.dep-link')].map((one) => one.textContent)).toEqual(['gmail']);
    expect(page()).toContain('Head of the house · CNS');
    expect(page()).toContain('The persona was not read · no answer from the hub');
    for (const sample of SAMPLES) expect(page()).not.toContain(sample);
  });

  it('leaves out what the hub does not give, for a row of an older hub and for an agent it does not list', async () => {
    await open({ id: 'jarvis', name: 'Jarvis', model: '' });
    expect(runtime()).toEqual({});
    for (const sample of SAMPLES) expect(page()).not.toContain(sample);
    cleanup();
    await open(null);
    expect(document.querySelector('.dossier-head .nm').textContent).toBe('Jarvis');
    expect(page()).toContain('The hub says nothing of how this agent runs.');
    for (const sample of SAMPLES) expect(page()).not.toContain(sample);
  });

  it.each([
    ['cron:0 6 * * 1-5', 'cron 0 6 * * 1-5 (its HEARTBEAT file)'], ['interval:7200', 'every 2 h (its HEARTBEAT file)'],
    ['interval:5400', 'every 90 min (its HEARTBEAT file)'], ['off', 'off (its HEARTBEAT file)'],
    ['refused', 'not scheduled: its HEARTBEAT file was refused'],
    ['unusable', 'not scheduled: its HEARTBEAT file names no time that can run'],
  ])('says the heartbeat that runs when the file of the agent says %s', async (heartbeat_file, said) => {
    await open({ ...ROW, heartbeat_file });
    expect(runtime().Heartbeat).toBe(said);
  });

  it('says that no model can answer, and that an agent has no plugins', async () => {
    await open({ ...ROW, answers: null, plugins: [] });
    expect(runtime().Model).toBe('—');
    expect(screen.getByText('none')).toBeTruthy();
  });

  it('never shows the persona of the agent that was open before', async () => {
    getAgentSoul.mockImplementation((id) => (id === 'jarvis' ? Promise.resolve({ soul: 'You are the first one.', description: 'Opens doors' }) : Promise.reject(new Error('no hub'))));
    try {
      const rows = [ROW, { ...ROW, id: 'friday', name: 'Friday' }];
      const props = { agents: rows, onClose: () => {}, onOpen: () => {} };
      const view = render(<Dossier id="jarvis" {...props} />);
      await screen.findByText('You are the first one.');
      view.rerender(<Dossier id="friday" {...props} />);
      await screen.findByText(/The persona was not read/);
      expect(page()).not.toContain('You are the first one.');
      expect(page()).not.toContain('Opens doors');
    } finally { getAgentSoul.mockImplementation(() => Promise.reject(new Error('no hub'))); }
  });

  it('keeps the samples in Demo', async () => {
    await open(V2.AGENTS.find((one) => one.id === 'jarvis'), { demo: true });
    expect(runtime()).toEqual({ Model: SAMPLE.model, Channel: 'voice', Heartbeat: '12h', Policy: 'auto', Skills: '3', 'Memory facts': '22' });
    for (const sample of [SAMPLE.personality, SAMPLE.soul, SAMPLE.archetype, 'cloud-llm', 'Collaborates with']) expect(page()).toContain(sample);
  });
});
