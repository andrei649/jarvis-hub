// @ts-nocheck
/* H204 — one page switches a skill or a tool group, for every agent or for one, and shows beside the
   switch what it reaches. The hub's side of each route is tests/test_h204_capability_hub.py. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { SkillManagerPanel } from '../panels/skill-manager';
import { SkillSwitchesPanel } from '../panels/skill-switches';
import { CONSOLE_PANELS } from '../console-routes';
import { parseHudRoute } from '../hud-routing';

let calls, routes, hub, scope, skills, toolsets;
const reply = (status, data) => ({ ok: status < 400, status, headers: new Headers(), json: async () => data, text: async () => JSON.stringify(data) });
const sent = (path) => calls.filter((c) => c.path === path && c.method === 'POST').map((c) => c.body);
const skill = (name, more = {}) => ({ name, description: '', category: '', disabled: false, disabled_channels: [], disabled_agents: [], commands: [], ...more });

beforeEach(() => {
  cleanup();
  history.replaceState(null, '', '/v2/console/skills');
  calls = [];
  skills = { news: skill('news', { disabled_agents: ['frigga'] }), notes: skill('notes', { disabled: true }), ports: skill('ports', { essential: true }) };
  hub = { waiting: [], unused: ['news'], unused_days: 30, tool_loop: true, skills_in_prompt: true, profile: 'work', agents: [] };
  scope = {
    kind: 'skill', name: 'news', view: 'owner', essential: false, enabled: true, off_everywhere: false, off_for: ['frigga'], off_on: ['telegram'],
    tools: [{ name: 'web_search', available: true, approval: false }],
    provider: [{ toolset: 'web', label: 'Web', served_by: 'a search service', providers: [{ id: 'search.tavily', name: 'Tavily', host: 'api.tavily.com', set_up: true, in_use: true, problem: '' }] }],
    needs: [{ tool: 'web_extract', text: 'add a search key' }],
    agents: [{ id: 'jarvis', name: 'Jarvis', local_only: false, offered: 'all', reasons: [] },
      { id: 'frigga', name: 'Frigga', local_only: true, offered: 'none', reasons: [{ why: 'switched off for frigga', tools: [] }] }],
  };
  toolsets = [{ id: 'web', label: 'Web', about: 'search', available: true, enabled: true, off_everywhere: false, off_for: ['frigga'], integrations: null,
    tools: [{ name: 'web_search', available: true, approval: false }], settings: [], env: [], pages: [] }];
  routes = {
    'GET /skills': () => reply(200, { skills }),
    'GET /api/agents': () => reply(200, { agents: [] }),
    'GET /api/skills/installed': (_b, u) => reply(200, { name: u.searchParams.get('name'), folder: 'news', version: '1', agents: [], offered: true, files: [], warnings: [] }),
    'GET /api/skills/updates': () => reply(200, { behind: [], opted_out: [] }),
    'GET /api/capabilities/hub': () => reply(200, hub),
    'GET /api/capabilities/hub/scope': (_b, u) => reply(200, { ...scope, kind: u.searchParams.get('kind'), name: u.searchParams.get('name'), view: u.searchParams.get('view') }),
    'GET /api/tools/toolsets': () => reply(200, { wired: true, switches_readable: true, toolsets }),
  };
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = new URL(String(url), 'http://hub.test');
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ path: u.pathname, query: u.search, method, body });
    const route = routes[`${method} ${u.pathname}`];
    return route ? route(body, u) : reply(404, { error: 'no route' });
  });
});
afterEach(() => history.replaceState(null, '', '/'));

const openNews = async () => {
  render(<SkillManagerPanel />);
  fireEvent.click(await screen.findByLabelText('open news'));
  return within(await screen.findByLabelText('what news reaches'));
};
const openTools = async () => {
  render(<SkillManagerPanel />);
  fireEvent.click(await screen.findByRole('tab', { name: 'Tools' }));
  await screen.findByTestId('toolset-web');
};

describe('one hub for skills and tools — H204', () => {
  it('shows the tools, the provider and the agents beside the switch, and says pending until approved', async () => {
    routes['POST /api/skills/switch'] = () => {
      hub.waiting = [{ task_id: 7, kind: 'skill', names: ['news'], agent: 'frigga', channel: null, stale: false }];
      return reply(202, { ok: true, status: 'pending', task_id: 7, pending: ['news'], enabled: false });
    };
    const pane = await openNews();
    expect(pane.getByText('web_search')).toBeTruthy();
    expect(pane.getByText(/done by a search service/)).toBeTruthy();
    expect(pane.getByText('Tavily').parentElement.textContent).toContain('in use');
    expect(pane.getByText(/add a search key/)).toBeTruthy();
    expect(pane.getByText('switched off for frigga')).toBeTruthy();
    expect(pane.getByText('answers only on this computer')).toBeTruthy();
    expect(pane.getByText('it is also off on telegram')).toBeTruthy();
    fireEvent.click(pane.getByLabelText('switch news on for Frigga'));
    await screen.findByText(/for Frigga waits for your approval · task 7/);
    expect(sent('/api/skills/switch')).toEqual([{ skill: 'news', enabled: true, agent: 'frigga' }]);
    // Still off, and it is not asked for twice.
    await waitFor(() => expect(screen.getByLabelText('switch news on for Frigga').disabled).toBe(true));
    expect(screen.getByTestId('waiting-switch').textContent).toContain('switch on news for frigga');
    // The button goes to that request on the Decisions page.
    fireEvent.click(screen.getByRole('button', { name: 'open the approvals' }));
    expect(parseHudRoute(location.pathname)).toMatchObject({ valid: true, panel: 'decision-inbox' });
    expect(location.search).toBe('?card=7');
  });

  it('switches off for one agent at once, and asks again whose turn it is', async () => {
    routes['POST /api/skills/switch'] = () => reply(200, { ok: true, changed: ['news'] });
    const pane = await openNews();
    fireEvent.click(pane.getByLabelText('switch news off for Jarvis'));
    await screen.findByText('switched off for Jarvis: news');
    fireEvent.change(pane.getByLabelText('whose turn, for news'), { target: { value: 'inbound' } });
    await waitFor(() => expect(calls.some((c) => c.path === '/api/capabilities/hub/scope' && c.query.includes('view=inbound'))).toBe(true));
  });

  it('names what goes before it switches many, and the unused only while they are unused', async () => {
    routes['POST /api/skills/switch'] = () => reply(200, { ok: true, changed: [], used_since: ['news'] });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'switch off the unused (1)' }));
    const list = within(screen.getByLabelText('skills to switch'));
    expect(list.getByText('news')).toBeTruthy();
    expect(sent('/api/skills/switch')).toEqual([]);
    fireEvent.click(list.getByRole('button', { name: 'switch off these 1' }));
    await screen.findByText(/used meanwhile, left on: news/);
    expect(sent('/api/skills/switch')).toEqual([{ skills: ['news'], enabled: false, unused_days: 30 }]);
    // All shown: never the essential one, and on is one request.
    fireEvent.click(screen.getByRole('button', { name: 'switch on all shown (1)' }));
    fireEvent.click(screen.getByRole('button', { name: 'ask to switch on these 1' }));
    await waitFor(() => expect(sent('/api/skills/switch')[1]).toEqual({ skills: ['notes'], enabled: true }));
    expect(screen.getByRole('button', { name: 'switch off all shown (1)' })).toBeTruthy();
  });

  it('switches a tool group for every agent, and for one in its drawer', async () => {
    routes['POST /api/capabilities/toolsets/switch'] = (body) => (body.enabled
      ? reply(202, { ok: true, status: 'pending', task_id: 9, pending: ['web'] }) : reply(200, { ok: true, changed: ['web'] }));
    await openTools();
    expect(screen.getByTestId('toolset-web').textContent).toContain('off for frigga');
    fireEvent.click(screen.getByLabelText('Web is on'));
    await screen.findByText('switched off for every agent: web');
    fireEvent.click(screen.getByLabelText('configure toolset Web'));
    fireEvent.click(await screen.findByLabelText('switch web on for Frigga'));
    await screen.findByText(/for Frigga waits for your approval · task 9/);
    expect(sent('/api/capabilities/toolsets/switch')).toEqual([{ toolsets: ['web'], enabled: false }, { toolsets: ['web'], enabled: true, agent: 'frigga' }]);
  });

  it('never shows an unreadable switch as on, and says that no tool is used while the loop is off', async () => {
    toolsets[0] = { ...toolsets[0], enabled: null, off_everywhere: null };
    hub = { ...hub, tool_loop: false, waiting: null, unused: null };
    routes['GET /api/tools/toolsets'] = () => reply(200, { wired: true, switches_readable: false, toolsets });
    routes['GET /api/admin/settings/llm'] = () => reply(200, { llm: [{ key: 'tool_loop_enabled', kind: 'toggle', label: 'Tools in a chat', value: false }] });
    await openTools();
    const box = screen.getByLabelText('Web is on');
    expect([box.checked, box.disabled]).toEqual([false, true]);
    expect(screen.getByTestId('toolset-web').textContent).toContain('not known');
    expect(screen.getByText(/could not be read, so no agent is offered a tool of them/)).toBeTruthy();
    expect(await screen.findByLabelText('Tools in a chat')).toBeTruthy();
    expect(screen.getByText(/that wait for your approval could not be read/)).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: 'Skills' }));
    expect(screen.getByRole('button', { name: 'switch off the unused (0)' }).disabled).toBe(true);
    expect(screen.getByText('how often the skills were used could not be read')).toBeTruthy();
  });

  it('says when a request is out of date, and shows an agent switch on the Trust page too', async () => {
    hub.waiting = [{ task_id: 3, kind: 'toolset', names: ['web', 'files'], agent: null, channel: null, stale: true }];
    render(<SkillManagerPanel />);
    expect((await screen.findByTestId('waiting-switch')).textContent).toMatch(/out of date.*switch on web, files for every agent/);
    cleanup();
    render(<SkillSwitchesPanel />);
    expect(await screen.findByText('off for frigga')).toBeTruthy();
    expect(CONSOLE_PANELS.find((p) => p.id === 'capabilities').label).toBe('Capability tokens');
  });

  it('changes nothing while the demo sample is on', async () => {
    history.replaceState(null, '', '/v2/console/skills?demo=1');
    const pane = await openNews();
    expect(pane.getByLabelText('switch news off for Jarvis').disabled).toBe(true);
    for (const name of [/^switch off all shown/, /^switch off the unused/]) expect(screen.getByRole('button', { name }).disabled).toBe(true);
    fireEvent.click(screen.getByRole('tab', { name: 'Tools' }));
    expect((await screen.findByLabelText('Web is on')).disabled).toBe(true);
  });
});
