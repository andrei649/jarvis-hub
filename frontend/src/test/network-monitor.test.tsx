// @ts-nocheck
/* H23.16 — the Console network-monitor panel reads the egress ledger
   (GET /api/admin/network/calls) and renders the local-only proof. fetch is mocked,
   like gap-panels.test.tsx — this asserts the wiring + the clean/violation display. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { showDate } from '../clock';
import { NetworkMonitorPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('NetworkMonitorPanel (H23.16) — egress ledger is live', () => {
  it('GETs /api/admin/network/calls and shows the clean local-only proof', async () => {
    const fn = mockFetch({
      plugins: { weather: { total: 2, allowed: 2, blocked: 0, external: 0, last_host: '127.0.0.1' } },
      recent: [], external_egress_total: 0, local_only_violations: [], clean: true, events_kept: 0,
    });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('weather')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/admin/network/calls'))).toBe(true);
    expect(screen.getByText('clean')).toBeTruthy();
    expect(screen.getByText('0 external')).toBeTruthy();
  });

  it('surfaces a local-only violation in red instead of hiding it', async () => {
    mockFetch({
      plugins: { 'system-control': { total: 1, allowed: 1, blocked: 0, external: 1, last_host: '8.8.8.8' } },
      recent: [], external_egress_total: 1, local_only_violations: ['system-control'], clean: false, events_kept: 0,
    });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText(/local-only egress: system-control/)).toBeTruthy());
    expect(screen.getByText('violation')).toBeTruthy();
  });
});

/* H035/H493 — which keys the hub lends as tokens, and which local servers hold a real one. */
describe('NetworkMonitorPanel (H035/H493) — credential boundary', () => {
  const base = { plugins: {}, recent: [], external_egress_total: 0, local_only_violations: [], clean: true, events_kept: 0 };

  it('names each bound key with its address, and each server that still holds a key', async () => {
    mockFetch({ ...base, credential_boundary: {
      bindings: [
        { name: 'WEATHER_API_KEY', origins: ['https://api.weather.example:443'], methods: ['GET', 'HEAD'], available: true },
        { name: 'REPO_TOKEN', origins: ['https://api.repo.example:443'], methods: ['GET'], available: false },
      ],
      raw_child_keys: 'allowed', uncovered_servers: [{ server: 'docs', names: ['DOCS_TOKEN'] }],
      refused_servers: [{ server: 'acp_0a1b2c3d_maps', names: ['MAPS_KEY'], allow_as: 'acp:maps' },
        { server: 'wiki', names: ['api-key in the command'], allow_as: 'wiki' }], never_exchanged: [],
    } });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('WEATHER_API_KEY → https://api.weather.example:443')).toBeTruthy());
    expect(screen.getByText('2 bound')).toBeTruthy();
    expect(screen.getAllByText('no value set')).toHaveLength(1);
    expect(screen.getByText('MCP server docs holds a real key: DOCS_TOKEN')).toBeTruthy();
    expect(screen.queryByText('real keys refused')).toBeNull();
    expect(screen.getByText(/acp_0a1b2c3d_maps was not started, it would hold a real key: MAPS_KEY\. Bind the key in .*add acp:maps to security\.raw_key_servers/)).toBeTruthy();
    expect(screen.getByText(/wiki was not started, .*: api-key in the command\. A key in the command cannot be bound there/)).toBeTruthy();
  });

  it('says when nothing is lent because the setting is broken, and claims nothing for an older hub', async () => {
    mockFetch({ ...base, credential_boundary: { bindings: [], problem: 'A_KEY is bound twice', raw_child_keys: 'refused', uncovered_servers: [] } });
    const { unmount } = render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('no key is lent: A_KEY is bound twice')).toBeTruthy());
    expect(screen.getByText('real keys refused')).toBeTruthy();
    unmount();
    mockFetch(base);
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('0 external')).toBeTruthy());
    expect(screen.queryByText(/keys lent to scripts/)).toBeNull();
  });
});

/* H645 — the programs the hub starts are held to the owner's network lists, or not started. */
describe('NetworkMonitorPanel (H645) — programs the hub starts', () => {
  const base = { plugins: {}, recent: [], external_egress_total: 0, local_only_violations: [], clean: true, events_kept: 0 };

  it('says that programs are held, to which hosts, and which are let out', async () => {
    mockFetch({ ...base, child_network: { restricted: true, can_hold: true, hosts: ['api.example.com'], open: ['mcp:files'] } });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('held to your lists')).toBeTruthy());
    expect(screen.getByText('programs may reach only api.example.com')).toBeTruthy();
    expect(screen.getByText('outside your network lists: mcp:files')).toBeTruthy();
    expect(screen.queryByText(/cannot hold a program/)).toBeNull();
  });

  it('says when the addresses of refused websites are not known', async () => {
    const held = { restricted: true, can_hold: true, hosts: [], open: [] };
    mockFetch({ ...base, child_network: { ...held, unknown_addresses: 3 } });
    const { unmount } = render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText(/addresses of 3 refused websites are not known.*security\.child_network_hosts/)).toBeTruthy());
    unmount();
    mockFetch({ ...base, child_network: held });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('held to your lists')).toBeTruthy());
    expect(screen.queryByText(/are not known/)).toBeNull();
  });

  it('says how to go on where a program cannot be held', async () => {
    mockFetch({ ...base, child_network: { restricted: true, can_hold: false, hosts: [], open: [] } });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText(/cannot hold a program .* security\.child_network_open/)).toBeTruthy());
    expect(screen.queryByText('held to your lists')).toBeNull();
  });

  it('claims nothing where nothing is restricted, nor for an older hub', async () => {
    mockFetch({ ...base, child_network: { restricted: false, hosts: [], open: ['hooks'] } });
    const { unmount } = render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('not restricted')).toBeTruthy());
    expect(screen.queryByText(/outside your network lists/)).toBeNull();
    unmount();
    mockFetch(base);
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('0 external')).toBeTruthy());
    expect(screen.queryByText('commands, hooks, local MCP servers')).toBeNull();
  });
});

/* H381 — the ledger survives a restart: the route serves rows recorded before this hub
   started (`origin: restored`) next to live ones, and the panel must show both and say
   since when the proof is kept — or that it is memory-only. */
describe('NetworkMonitorPanel (H381) — persisted + live egress rows', () => {
  const persisted = (over = {}) => ({
    plugins: { 'llm:anthropic': { total: 2, allowed: 2, blocked: 0, external: 2, last_host: 'api.anthropic.com' } },
    recent: [
      { ts: '2026-11-02T09:15:00.000000+00:00', plugin: 'llm:anthropic', host: 'api.anthropic.com', method: 'POST', allowed: true, local: false, reason: '', origin: 'live' },
      { ts: '2026-11-01T22:40:00.000000+00:00', plugin: 'llm:anthropic', host: 'api.anthropic.com', method: 'POST', allowed: true, local: false, reason: '', origin: 'restored' },
      { ts: '2026-11-01T22:39:00.000000+00:00', plugin: 'weather', host: 'wttr.in', method: 'GET', allowed: true, local: false, reason: '', origin: 'restored' },
    ],
    external_egress_total: 2, model_egress_total: 2, local_only_violations: [], clean: true, events_kept: 3,
    ledger: { persistent: true, store: 'egress_ledger.db', since: '2026-10-30T08:00:00.000000+00:00',
      stored_events: 3, restored_events: 2, live_events: 1, unsaved_events: 0, max_events: 1000, error: '' },
    ...over,
  });

  it('distinguishes local model ports, brackets IPv6 and never guesses a legacy port', async () => {
    mockFetch(persisted({recent: [
      {plugin:'llm:local', host:'127.0.0.1', port:8001, allowed:true, origin:'live'},
      {plugin:'llm:local', host:'127.0.0.1', port:8002, task:'session_title', allowed:true, origin:'restored'},
      {plugin:'llm:local', host:'::1', port:8001, allowed:true},
      {plugin:'llm:local', host:'127.0.0.1', allowed:true},
    ]}));
    render(<NetworkMonitorPanel />);
    await screen.findByText('llm:local → 127.0.0.1:8001');
    expect(screen.getByText('llm:local → 127.0.0.1:8002')).toBeTruthy();
    expect(screen.getByText('session_title')).toBeTruthy();
    expect(screen.getByText('llm:local → [::1]:8001')).toBeTruthy();
    expect(screen.getByText('llm:local → 127.0.0.1')).toBeTruthy();
  });

  it('shows since when the proof is kept and the restored + live model rows by host', async () => {
    mockFetch(persisted());
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText(`saved since ${showDate('2026-10-30T08:00:00+00:00')}`)).toBeTruthy());
    expect(screen.getByText('2 restored')).toBeTruthy();
    expect(screen.getByText('1 live')).toBeTruthy();
    expect(screen.getByText('requested model destinations')).toBeTruthy();
    const rows = screen.getAllByText('llm:anthropic → api.anthropic.com');
    expect(rows.length).toBe(2);                       // plugin rows are not listed as prompts
    expect(screen.queryByText('weather → wttr.in')).toBeNull();
    expect(screen.getByText('restored')).toBeTruthy();
    expect(screen.getByText('live')).toBeTruthy();
  });

  it('says the ledger is memory-only — and why — instead of implying it is kept', async () => {
    mockFetch(persisted({
      recent: [{ ts: '2026-11-02T09:15:00.000000+00:00', plugin: 'llm:gemini', host: 'generativelanguage.googleapis.com', method: 'POST', allowed: true, local: false, reason: '', origin: 'live' }],
      ledger: { persistent: false, store: 'egress_ledger.db', since: null, stored_events: 0, restored_events: 0,
        live_events: 1, unsaved_events: 1, max_events: 1000, error: 'read failed: OperationalError' },
    }));
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('memory only — lost on restart')).toBeTruthy());
    expect(screen.getByText('1 unsaved')).toBeTruthy();
    expect(screen.getByText(/ledger store: read failed: OperationalError/)).toBeTruthy();
    expect(screen.queryByText(/saved since/)).toBeNull();
    expect(screen.getByText('llm:gemini → generativelanguage.googleapis.com')).toBeTruthy();
  });

  it('a refused model call is listed as refused, with its origin', async () => {
    mockFetch(persisted({
      recent: [{ ts: '2026-11-01T22:40:00.000000+00:00', plugin: 'llm:openrouter', host: 'api.anthropic.com', method: 'POST', allowed: false, local: false, reason: 'refused', origin: 'restored' }],
    }));
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('llm:openrouter → api.anthropic.com')).toBeTruthy());
    expect(screen.getByText('refused')).toBeTruthy();
  });

  it('an older backend with no ledger block makes no persistence claim', async () => {
    const older = persisted();
    delete older.ledger;
    mockFetch(older);
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('llm:anthropic')).toBeTruthy());
    expect(screen.queryByText(/saved since/)).toBeNull();
    expect(screen.queryByText(/memory only/)).toBeNull();
  });
});

/* H281 — the declared proxy: which one, whether it can read the traffic, and why nothing goes out. */
describe('NetworkMonitorPanel (H281) — the way out', () => {
  const base = { plugins: {}, recent: [], external_egress_total: 0, local_only_violations: [], clean: true, events_kept: 0 };

  it('names the proxy, says when it can read the traffic, and marks the requests it carried', async () => {
    mockFetch({ ...base, way_out: { declared: true, source: 'NERVA_PROXY', proxy: ['proxy.example:3128'], problem: '', opens: 'yes' },
      recent: [{ ts: '2026-12-24T21:00:00', plugin: 'llm:openai', host: 'api.example.com', port: 443, method: 'POST', allowed: true, local: false, reason: '', via: 'proxy.example:3128', origin: 'live' }] });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('through proxy.example:3128')).toBeTruthy());
    expect(screen.getByText('the proxy can read the traffic')).toBeTruthy();
    expect(screen.getByText('via proxy')).toBeTruthy();
  });

  it('says why nothing goes out, and says nothing of a proxy where none is declared', async () => {
    mockFetch({ ...base, way_out: { declared: true, source: 'NERVA_PROXY', proxy: [], problem: 'a proxy address starts with http:// or https://', opens: 'unknown' } });
    const { unmount } = render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('nothing goes out')).toBeTruthy());
    expect(screen.getByText('NERVA_PROXY: a proxy address starts with http:// or https://. The local model still answers')).toBeTruthy();
    unmount();
    mockFetch({ ...base, way_out: { declared: false, source: '', proxy: [], problem: '', opens: 'unknown' } });
    render(<NetworkMonitorPanel />);
    await waitFor(() => expect(screen.getByText('0 external')).toBeTruthy());
    expect(screen.queryByText('way out')).toBeNull();
  });
});
