// @ts-nocheck
/* Smoke tests for the TASK-2 depth panels: each new Console panel must hit its REAL
   endpoint (method + path + body verified against agents/web.py). fetch is mocked —
   these assert the wiring through the component, like wired-controls.test.tsx. */
import { CONSOLE_PANELS } from '../console-routes';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import gapSource from '../gap.tsx?raw';
import { CapabilitiesPanel, DataSpacesPanel, LMStudioPanel, PairingPanel, RoomsPanel, SandboxPanel, SwarmPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(routes) {
  const fn = vi.fn().mockImplementation((url) => {
    const hit = Object.entries(routes).find(([p]) => String(url).includes(p));
    return Promise.resolve({ ok: true, status: 200, json: async () => (hit ? hit[1] : {}) });
  });
  global.fetch = fn;
  return fn;
}

describe('Console Build registry', () => {
  it('imports governed panels and keeps the read-only SwarmPanel honest', async () => {
    expect(gapSource).toMatch(/import\s+\{\s*OperatorPanel\s*\}\s+from\s+['"]\.\/operator-panel['"]/);
    expect(CONSOLE_PANELS).toContainEqual({ id: 'operator', label: 'Operator', group: 'Build', component: 'OperatorPanel' });
    expect(gapSource).toMatch(/\bSwarmPanel\b/);

    const summary = {
      generated_at: 1780900000,
      initialized: true,
      halted: false,
      agents: [
        { id: 'jarvis', model: 'local', events: 12, tokens_out: 400, cost_eur: 0, last_ts: 1780899000 },
        { id: 'friday', model: 'local', events: 0, tokens_out: 0, cost_eur: 0, last_ts: 0 },
      ],
      activity: [],
      autonomy: { stats: {}, mode: 'auto', budget: { remaining: 3, per_day: 4 }, pending_count: 2, pending_preview: [] },
      presence: null,
      missions: [{ id: 'm1' }],
      workflows: { runs: [{ id: 'r1' }, { id: 'r2' }] },
      subagents: { spawns: 5, stats: {} },
      a2a: { enabled: true, pending: 1 },
      dev_locks: {
        known: ['claude', 'codex', 'opencode', 'antigravity'],
        agents: [{ agent: 'opencode', message: 'building oracle', since: 't', age_s: 60, stale: false }],
        components: [{ component: 'web.py', path: '/x/web.py', entity: 'opencode', task: '', age_s: 60, stale: false }],
        available: true,
      },
    };

    const liveFetch = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => summary });
    global.fetch = liveFetch;
    const live = render(<SwarmPanel />);
    await waitFor(() => expect(screen.getByText('armed')).toBeTruthy());
    expect(liveFetch.mock.calls.some((c) => String(c[0]).includes('/api/swarm/summary'))).toBe(true);
    expect(screen.getByText('1/2 agents active')).toBeTruthy();
    expect(screen.getByText('2 pending')).toBeTruthy();
    expect(screen.getByText('opencode').style.color).toBe('var(--green)');
    expect(screen.getByText('claude').style.color).not.toBe('var(--green)');
    expect(screen.getByText('open full cockpit →').closest('a')?.getAttribute('href')).toBe('/mission-control');
    live.unmount();

    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ...summary, halted: true }),
    });
    const halted = render(<SwarmPanel />);
    expect((await screen.findByText('HALTED')).style.color).toBe('var(--red)');
    halted.unmount();

    global.fetch = vi.fn().mockRejectedValue(new Error('network down'));
    const offline = render(<SwarmPanel />);
    await waitFor(() => expect(screen.getByText(/offline/)).toBeTruthy());
    expect(screen.queryByText('armed')).toBeNull();
    offline.unmount();
  });
});

describe('PairingPanel (H12.19) — sender approvals are live', () => {
  it('lists pending senders and POSTs an approve decision with channel + sender_id', async () => {
    const fn = mockFetch({
      '/api/channels/pairing': {
        senders: [{ channel: 'telegram', sender_id: '12345', name: 'maria', status: 'pending' }],
        summary: { pending: 1 },
      },
    });
    render(<PairingPanel />);
    await waitFor(() => expect(screen.getByText('maria')).toBeTruthy());
    fireEvent.click(screen.getByTitle('approve'));
    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/channels/pairing/decide') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toMatchObject({ channel: 'telegram', sender_id: '12345', action: 'approve' });
    });
  });

  it('H051: an approved sender (store status "allowed") shows as approved and can be revoked', async () => {
    // The store writes ALLOWED = "allowed" (agents/core/channels/pairing.py); the panel
    // once keyed on 'paired', so an approved sender kept its approve button and could
    // only be "rejected" — a no-op for a non-pending record. Revoke must send `unpair`.
    const fn = mockFetch({
      '/api/channels/pairing': {
        senders: [
          { channel: 'telegram', sender_id: '777', name: 'ion', status: 'allowed' },
          { channel: 'telegram', sender_id: '888', name: 'spam', status: 'pending' },
          { channel: 'telegram', sender_id: '999', name: 'troll', status: 'blocked' },
        ],
        summary: { allowed: 1, pending: 1, blocked: 1 },
      },
    });
    render(<PairingPanel />);
    await waitFor(() => expect(screen.getByText('ion')).toBeTruthy());
    const allowedTag = screen.getByText('allowed');
    expect(allowedTag.style.color || allowedTag.getAttribute('style') || '').toMatch(/green/);
    // Approve shows for pending and blocked, never for the allowed sender; reject only
    // for the pending one; allowed and blocked are revoked (unpair → unknown).
    expect(screen.getAllByTitle('approve')).toHaveLength(2);
    expect(screen.getAllByTitle('reject')).toHaveLength(1);
    const revoke = screen.getAllByTitle('unpair');
    expect(revoke).toHaveLength(2);
    fireEvent.click(revoke[0]);
    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/channels/pairing/decide') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toMatchObject({ channel: 'telegram', sender_id: '777', action: 'unpair' });
    });
  });
});

describe('DataSpacesPanel (H10.26) — per-agent scope controls are live', () => {
  it('renders current assignments and POSTs assign/unassign decisions', async () => {
    const fn = mockFetch({
      '/api/memory/spaces': {
        spaces: [{ space: 'family', sources: ['family_facts'] }],
        assignments: { frigga: ['family'] },
      },
      '/api/memory/spaces/assign': { ok: true },
      '/api/memory/spaces/unassign': { ok: true },
    });
    render(<DataSpacesPanel />);

    await waitFor(() => expect(screen.getByText('frigga')).toBeTruthy());
    expect(screen.getAllByText('family').length).toBeGreaterThan(0);

    fireEvent.change(screen.getByPlaceholderText('agent id'), { target: { value: 'jarvis' } });
    fireEvent.change(screen.getByLabelText('space to assign'), { target: { value: 'family' } });
    fireEvent.click(screen.getByText('assign'));

    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/memory/spaces/assign') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toEqual({ agent: 'jarvis', space: 'family' });
    });

    fireEvent.click(screen.getByTitle('unassign frigga from family'));
    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/memory/spaces/unassign') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toEqual({ agent: 'frigga', space: 'family' });
    });
  });
});

describe('RoomsPanel (H10.20) — saved room history is visible', () => {
  it('opens the selected room history drawer from the real history endpoint', async () => {
    const fn = mockFetch({
      '/api/rooms/room-1/history': {
        history: [
          { role: 'user', content: '@jarvis plan the launch', at: '2026-07-04T12:00:00Z' },
          { role: 'assistant', agent: 'jarvis', content: 'Launch plan ready.', at: '2026-07-04T12:00:01Z' },
        ],
      },
      '/api/rooms': {
        rooms: [{ id: 'room-1', name: 'project-alpha', agents: ['jarvis'] }],
      },
    });
    render(<RoomsPanel />);

    await waitFor(() => expect(screen.getByText('project-alpha')).toBeTruthy());
    fireEvent.click(screen.getByText('project-alpha'));

    await waitFor(() => {
      const get = fn.mock.calls.find((c) => String(c[0]).includes('/api/rooms/room-1/history'));
      expect(get).toBeTruthy();
      expect(screen.getByText('@jarvis plan the launch')).toBeTruthy();
      expect(screen.getByText('Launch plan ready.')).toBeTruthy();
    });
  });
});

describe('RoomsPanel (H484) — the least a room asks', () => {
  const posts = (fn) => fn.mock.calls.filter((c) => String(c[0]).includes('/approval-mode')).map((c) => JSON.parse(c[1].body).mode);
  it('raises it in one step, lowers it only after a second one, and shows why the hub refused', async () => {
    const fn = mockFetch({
      '/api/rooms/room-1/approval-mode': { error: 'managed', detail: 'autonomy.room_modes is managed by your administrator' },
      '/api/rooms/room-1/history': { history: [] },
      '/api/rooms': { rooms: [{ id: 'room-1', name: 'guests', agents: [], approval_mode: 'ask' }] },
    });
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('guests'));
    const pick = await screen.findByLabelText('Approval floor of this room');
    expect(pick.value).toBe('ask');
    fireEvent.change(pick, { target: { value: 'auto' } });
    expect(posts(fn)).toEqual([]);
    fireEvent.click(await screen.findByText('Lower this room to auto'));
    await waitFor(() => expect(posts(fn)).toEqual(['auto']));
    expect((await screen.findByRole('alert')).textContent).toContain('managed by your administrator');
    fireEvent.change(pick, { target: { value: 'off' } });
    await waitFor(() => expect(posts(fn)).toEqual(['auto', 'off']));
  });
});

describe('RoomsPanel (H245) — which hub holds the room', () => {
  it('takes a copy over with the epoch on screen, and a copy that is behind only at a second step', async () => {
    const sent: any[] = [];
    global.fetch = vi.fn(async (url: any, init: any = {}) => {
      const method = init.method || 'GET'; const path = String(url);
      const body = init.body ? JSON.parse(init.body) : undefined;
      if (method !== 'GET') sent.push([method, path.replace(/^.*\/api/, '/api'), body]);
      const answer = (status: number, json: any) => ({ ok: status < 400, status, json: async () => json, text: async () => JSON.stringify(json) });
      if (path.endsWith('/replica-state')) return answer(200, { authority_role: 'fenced', authority_epoch: 4, authority_host: 'laptop', last_seq: 9 });
      if (path.endsWith('/history')) return answer(200, { history: [{ role: 'user', text: 'hello', seq: 1 }] });
      if (path.endsWith('/promote')) return body.force ? answer(200, { ok: true, authority_epoch: 5 }) : answer(409, { ok: false, error: 'copy_behind', detail: 'another hub took this room over' });
      if (path.endsWith('/stop')) return answer(200, { ok: true, stopped: 0 });
      if (method === 'PATCH') return answer(409, { ok: false, error: 'room_fenced', detail: 'held by laptop' });
      return answer(200, { rooms: [{ id: 'r1', name: 'Trip', agents: [], authority_role: 'fenced', authority_epoch: 4, approval_mode: 'auto' }] });
    }) as any;
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Trip'));
    fireEvent.click(await screen.findByText('failover'));
    await screen.findByText(/fenced · epoch 4/);
    fireEvent.click(screen.getByRole('checkbox'));
    expect(screen.queryByText('take it with what is here')).toBeNull();
    fireEvent.click(screen.getByText('promote replica'));
    await screen.findByText('another hub took this room over');
    fireEvent.click(screen.getByText('take it with what is here'));
    await screen.findByText(/this hub holds the room now @ epoch 5/);
    expect(sent).toEqual([['POST', '/api/rooms/r1/promote', { confirm: true, force: false, holder_off: false, expected_epoch: 4 }],
      ['POST', '/api/rooms/r1/promote', { confirm: true, force: true, holder_off: false, expected_epoch: 4 }]]);

    fireEvent.click(screen.getByText('stop'));
    await screen.findByText('nothing is being answered here');
    vi.spyOn(window, 'prompt').mockReturnValue('Trip to Lisbon');
    fireEvent.click(screen.getByText('rename…'));
    await screen.findByText('held by laptop');
    expect(sent.at(-1)).toEqual(['PATCH', '/api/rooms/r1', { name: 'Trip to Lisbon' }]);
  });
});

describe('RoomsPanel (H475) — one hub at a time takes messages', () => {
  it('says why the room takes no message, and takes it over from a silent hub only on the owner\'s word', async () => {
    const sent: any[] = [];
    global.fetch = vi.fn(async (url: any, init: any = {}) => {
      const method = init.method || 'GET'; const path = String(url);
      const body = init.body ? JSON.parse(init.body) : undefined;
      if (method !== 'GET') sent.push(body);
      const answer = (status: number, json: any) => ({ ok: status < 400, status, json: async () => json, text: async () => JSON.stringify(json) });
      if (path.endsWith('/replica-state')) return answer(200, { authority_role: 'owner', authority_epoch: 1, last_seq: 9, standing: { writable: false, why: 'laptop may have taken this room over' } });
      if (path.endsWith('/history')) return answer(200, { history: [] });
      if (path.endsWith('/message')) return answer(409, { ok: false, error: 'holder_unconfirmed', detail: 'laptop has not answered' });
      if (path.endsWith('/promote')) return body.holder_off ? answer(200, { ok: true, authority_epoch: 2 }) : answer(409, { ok: false, error: 'holder_may_write', detail: 'it may still write in 24 hours' });
      return answer(200, { rooms: [{ id: 'r1', name: 'Trip', agents: [], authority_role: 'owner', authority_epoch: 1, approval_mode: 'auto' }] });
    }) as any;
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Trip'));
    await screen.findByText(/takes no messages here now: laptop may have taken this room over/);
    fireEvent.change(screen.getByPlaceholderText(/message r1/), { target: { value: 'hello' } });
    fireEvent.click(screen.getByText('send'));
    await screen.findByText('laptop has not answered');
    fireEvent.click(screen.getByText('failover'));
    fireEvent.click(screen.getByRole('checkbox'));
    expect(screen.queryByText('the other hub is switched off, take it')).toBeNull();
    fireEvent.click(screen.getByText('promote replica'));
    await screen.findByText('it may still write in 24 hours');
    fireEvent.click(screen.getByText('the other hub is switched off, take it'));
    await screen.findByText(/this hub holds the room now @ epoch 2/);
    expect(sent.slice(1).map((b) => b.holder_off)).toEqual([false, true]);
  });
});

describe('RoomsPanel — deleting a room', () => {
  it('says whether the room or a copy of it goes, and deletes it after DELETE is typed', async () => {
    let rooms = [{ id: 'r1', name: 'Trip', agents: [], authority_role: 'owner', approval_mode: 'auto' }, { id: 'r2', name: 'Garage', agents: [], authority_role: 'replica', approval_mode: 'auto' }];
    const deleted: string[] = [];
    global.fetch = vi.fn(async (url: any, init: any = {}) => {
      const path = String(url).replace(/^.*\/api/, '/api');
      const answer = (status: number, json: any) => ({ ok: status < 400, status, json: async () => json, text: async () => JSON.stringify(json) });
      if (init.method === 'DELETE') {
        if (path.endsWith('/r2')) return answer(404, { error: 'not found' });
        deleted.push(path); rooms = rooms.filter((room) => !path.endsWith(room.id));
        return answer(200, { ok: true });
      }
      if (path.endsWith('/history')) return answer(200, { history: [] });
      if (path.endsWith('/replica-state')) return answer(200, {});
      return answer(200, { rooms });
    }) as any;
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Garage'));
    fireEvent.click(await screen.findByText('delete the copy…'));
    fireEvent.change(screen.getByPlaceholderText('DELETE'), { target: { value: 'DELETE' } });
    fireEvent.click(screen.getByText('Trip'));                             // another room: nothing is typed for it
    fireEvent.click(await screen.findByText('delete the room…'));
    expect(screen.getByText(/deleted for good/)).toBeTruthy();
    expect((screen.getByPlaceholderText('DELETE') as HTMLInputElement).value).toBe('');
    fireEvent.change(screen.getByPlaceholderText('DELETE'), { target: { value: 'DELETE' } });
    fireEvent.click(screen.getByText('delete'));
    await waitFor(() => expect(screen.queryByText('Trip')).toBeNull());
    expect(deleted).toEqual(['/api/rooms/r1']);

    fireEvent.click(screen.getByText('Garage'));
    fireEvent.click(await screen.findByText('delete the copy…'));
    fireEvent.change(screen.getByPlaceholderText('DELETE'), { target: { value: 'DELETE' } });
    fireEvent.click(screen.getByText('delete'));
    expect(await screen.findByText(/not deleted · /)).toBeTruthy();
  });
});

describe('RoomsPanel (D18) — the tool calls a turn completed', () => {
  it('names the agent, its child, the tool and the outcome, and keeps the question in sight', async () => {
    const call = (over: any) => ({ role: 'tool', agent: 'friday', child: '', tool: 'booking_lookup', outcome: 'ok', text: '{"seats": 14}', ...over });
    mockFetch({
      '/api/rooms/room-1/history': {
        history: [
          { role: 'user', text: 'are we booked?', ts: 1 },
          ...Array.from({ length: 9 }, () => call({})),
          call({ child: 'sub-7', outcome: 'not_found', text: 'no booking for [argument]' }),
          { role: 'assistant', agent: 'friday', text: 'One of them is.', ts: 2 },
        ],
      },
      '/api/rooms': { rooms: [{ id: 'room-1', name: 'trip', agents: ['friday'] }] },
    });
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('trip'));

    expect(await screen.findByText('One of them is.')).toBeTruthy();
    expect(screen.getByText('are we booked?')).toBeTruthy();
    expect(screen.getAllByText('{"seats": 14}')).toHaveLength(9);
    const childs = screen.getByText('no booking for [argument]');
    expect(childs.textContent).toBe('friday › sub-7 · booking_lookup no booking for [argument]');
    expect(screen.getByText('not_found')).toBeTruthy();
  });
});

describe('CapabilitiesPanel (H17.3) — grants can be issued and checked', () => {
  it('POSTs capability issue requests, lists the issued grant, and checks a token/capability pair', async () => {
    const fn = mockFetch({
      '/api/security/capabilities/issue': {
        ok: true,
        token: {
          id: 'tok-123',
          capabilities: ['memory.write'],
          expires_at: 1783180800,
        },
      },
      '/api/security/capabilities/check': {
        allowed: true,
        reason: '',
      },
    });
    render(<CapabilitiesPanel />);

    fireEvent.change(screen.getByPlaceholderText('capabilities csv'), { target: { value: 'memory.write' } });
    fireEvent.click(screen.getByText('issue'));

    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/security/capabilities/issue') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toEqual({ capabilities: ['memory.write'] });
      expect(screen.getByText('tok-123')).toBeTruthy();
      expect(screen.getByText('memory.write')).toBeTruthy();
    });

    fireEvent.change(screen.getByPlaceholderText('token id'), { target: { value: 'tok-123' } });
    fireEvent.change(screen.getByPlaceholderText('capability to check'), { target: { value: 'memory.write' } });
    fireEvent.click(screen.getByText('check'));

    await waitFor(() => {
      const get = fn.mock.calls.find((c) => String(c[0]).includes('/api/security/capabilities/check'));
      expect(get).toBeTruthy();
      expect(String(get[0])).toContain('token=tok-123');
      expect(String(get[0])).toContain('capability=memory.write');
      expect(screen.getByText('allowed')).toBeTruthy();
    });
  });
});

describe('SandboxPanel — code execution is live', () => {
  it('POSTs {code,language} to /sandbox/execute and renders stdout', async () => {
    const fn = mockFetch({
      '/sandbox/status': { backend: 'docker' },
      '/sandbox/execute': { stdout: 'hello from the sandbox', stderr: '', exit_code: 0 },
    });
    render(<SandboxPanel />);
    fireEvent.change(screen.getByPlaceholderText('print("hello from the sandbox")'), { target: { value: 'print(1)' } });
    fireEvent.click(screen.getByText('execute'));
    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/sandbox/execute') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      // DRA-08 — `tools` joined the body. The route's own default is False, so the
      // unticked path is the same run it always was; the checkbox is what makes the
      // governed ToolRPC pipeline reachable at all.
      expect(JSON.parse(post[1].body)).toEqual({ code: 'print(1)', language: 'python', tools: false });
      expect(screen.getByText(/hello from the sandbox/)).toBeTruthy();
    });
  });

  it('surfaces the DEV_MODE gate instead of pretending to run (403 → honest message)', async () => {
    const fn = vi.fn().mockImplementation((url) => Promise.resolve({
      ok: !String(url).includes('/sandbox/execute'),
      status: String(url).includes('/sandbox/execute') ? 403 : 200,
      json: async () => ({}),
    }));
    global.fetch = fn;
    render(<SandboxPanel />);
    fireEvent.change(screen.getByPlaceholderText('print("hello from the sandbox")'), { target: { value: 'x' } });
    fireEvent.click(screen.getByText('execute'));
    await waitFor(() => expect(screen.getByText(/sandbox disabled/)).toBeTruthy());
  });

  it('says a script that spells out a real key was refused, not that the hub is offline (H493)', async () => {
    global.fetch = vi.fn().mockImplementation((url) => Promise.resolve({
      ok: !String(url).includes('/sandbox/execute'),
      status: String(url).includes('/sandbox/execute') ? 400 : 200,
      json: async () => (String(url).includes('/sandbox/execute') ? { error: 'raw_credential_refused' } : {}),
    }));
    render(<SandboxPanel />);
    fireEvent.change(screen.getByPlaceholderText('print("hello from the sandbox")'), { target: { value: 'x' } });
    fireEvent.click(screen.getByText('execute'));
    await waitFor(() => expect(screen.getByText('refused · raw_credential_refused')).toBeTruthy());
  });
});

describe('LMStudioPanel — configuration stays separate from residency', () => {
  it('uses the exact provider-pair switch body without treating configuration as load', async () => {
    const fn = mockFetch({
      '/api/models/local/switch': { ok: true, active: 'qwen:7b' },
      '/api/models/local': {
        models: [{
          id: 'qwen:7b', provider: 'ollama', available: true, configured: false, resident: false,
          controls: { can_configure: true, can_load: false, can_unload: false },
        }],
      },
    });
    render(<LMStudioPanel />);
    await waitFor(() => expect(screen.getByText('qwen:7b')).toBeTruthy());
    fireEvent.click(screen.getByTitle('configure ollama:qwen:7b'));

    await waitFor(() => {
      const post = fn.mock.calls.find((c) => c[0] === '/api/models/local/switch' && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toEqual({ model: 'qwen:7b', provider: 'ollama' });
      expect(fn.mock.calls.some((c) => String(c[0]).startsWith('/api/llm/') && c[1]?.method === 'POST')).toBe(false);
    });
  });
});