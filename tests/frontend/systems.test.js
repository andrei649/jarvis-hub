// Systems panel (systems.js): the tab bar and the self-fetching Fused Recall
// search box.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadHud } from './harness.js';

let env, h;
beforeEach(() => {
  env = loadHud({
    files: ['i18n', 'data', 'components', 'systems'],
    expose: ['SystemsTabBar', 'FusedRecallBox'],
    lang: 'ro',
  });
  h = env.React.createElement;
});
afterEach(() => env.cleanup());

describe('SystemsTabBar', () => {
  it('renders the full set of tabs', () => {
    const { container } = env.render(h(env.hud.SystemsTabBar, { active: 'memory', onChange: vi.fn() }));
    const labels = [...container.querySelectorAll('.sys-tab')].map((b) => b.textContent);
    expect(labels).toEqual([
      'Memory', 'Plugins', 'Heartbeats', 'Learning',
      'Resilience', 'OAuth Status', 'Oracle Tab', 'Security & Bench',
    ]);
  });

  it('marks the active tab', () => {
    const { container } = env.render(h(env.hud.SystemsTabBar, { active: 'plugins', onChange: vi.fn() }));
    const active = container.querySelector('.sys-tab.active');
    expect(active.textContent).toBe('Plugins');
    expect(container.querySelectorAll('.sys-tab.active')).toHaveLength(1);
  });

  it('reports the clicked tab id', () => {
    const onChange = vi.fn();
    const { container } = env.render(h(env.hud.SystemsTabBar, { active: 'memory', onChange }));
    const learning = [...container.querySelectorAll('.sys-tab')].find((b) => b.textContent === 'Learning');
    env.click(learning);
    expect(onChange).toHaveBeenCalledWith('learning');
  });
});

describe('FusedRecallBox', () => {
  it('queries /api/memory/search and renders scored hits', async () => {
    env.window.fetch = vi.fn().mockResolvedValue({
      json: async () => ({
        total: 2,
        results: [
          { id: 'm1', score: 0.912, sources: ['vector', 'graph'] },
          { id: 'm2', score: 0.5, sources: ['vector'] },
        ],
      }),
    });

    const { container } = env.render(h(env.hud.FusedRecallBox));
    env.type(container.querySelector('.sys-recall-input'), 'andrei');
    env.click(container.querySelector('.sys-recall-btn'));

    // Let the awaited fetch + setState settle, then flush React.
    await env.flush();

    const url = env.window.fetch.mock.calls[0][0];
    expect(url).toContain('/api/memory/search?q=andrei');
    expect(url).toContain('top_k=8');

    const hits = container.querySelectorAll('.sys-recall-hit');
    expect(hits).toHaveLength(2);
    expect(container.querySelector('.sys-recall-score').textContent).toBe('0.912');
    expect(container.querySelector('.sys-recall-sources').textContent).toBe('vector+graph');
  });

  it('shows an empty state when there are no results', async () => {
    env.window.fetch = vi.fn().mockResolvedValue({ json: async () => ({ total: 0, results: [] }) });
    const { container } = env.render(h(env.hud.FusedRecallBox));
    env.type(container.querySelector('.sys-recall-input'), 'zzz');
    env.click(container.querySelector('.sys-recall-btn'));
    await env.flush();
    expect(container.querySelector('.sys-recall-empty').textContent).toBe('No results');
  });

  it('does not fetch on an empty query', () => {
    env.window.fetch = vi.fn();
    const { container } = env.render(h(env.hud.FusedRecallBox));
    env.click(container.querySelector('.sys-recall-btn'));
    expect(env.window.fetch).not.toHaveBeenCalled();
  });
});

describe('the OAuth tab', () => {
  const account = (over) => ({ label: 'Gmail', connected: false, configured: true, needs: [], ...over });
  const open = async (services, connect) => {
    const calls = [];
    env.cleanup();
    env = loadHud({
      files: ['i18n', 'data', 'components', 'systems', 'console'], expose: ['SystemsPanel'], lang: 'ro',
      fetch: vi.fn(async (url, init = {}) => {
        if (init.method === 'POST') { calls.push([url, init.method, init.body]); return connect; }
        return { ok: true, status: 200, json: async () => (url === '/api/oauth/status' ? services : {}) };
      }),
    });
    env.window.open = vi.fn();
    const { container } = env.render(env.React.createElement(env.hud.SystemsPanel, { agents: [], onRefresh: vi.fn() }));
    env.click([...container.querySelectorAll('.sys-tab')].find((b) => b.textContent === 'OAuth Status'));
    await env.flush();
    return { container, calls, button: [...container.querySelectorAll('button')].find((b) => b.textContent === 'Connect') };
  };
  const answer = (body) => ({ ok: true, status: 200, json: async () => body });

  it('connects an account: the hub begins the sign-in and its address opens (H188)', async () => {
    const url = 'http://127.0.0.1:8080/api/oauth/start?ticket=t';
    const { container, calls, button } = await open({ gmail: account() }, answer({ url, returns_here: true }));
    expect(calls).toEqual([]); // looking begins nothing
    env.click(button);
    await env.flush();
    expect(calls).toEqual([['/api/oauth/gmail/connect', 'POST', '{}']]);
    expect(env.window.open).toHaveBeenCalledWith(url, '_blank', 'noopener');
    expect(container.querySelector('[role=status] a').getAttribute('href')).toBe(url); // for a blocked pop-up
  });

  it('opens nothing when the browser would not come back to this hub, and says what to do', async () => {
    const { container, button } = await open({ gmail: account() }, answer({ url: 'https://accounts.google.com/x', returns_here: false }));
    env.click(button);
    await env.flush();
    expect(env.window.open).not.toHaveBeenCalled();
    expect(container.querySelector('[role=status]').textContent).toContain('Integrations');
  });

  it('says why a sign-in could not begin, and offers none without the app of the owner', async () => {
    const refused = await open({ gmail: account() }, { ok: false, status: 409, json: async () => ({}) });
    env.click(refused.button);
    await env.flush();
    expect(refused.container.querySelector('[role=status]').textContent).toContain('HTTP 409');
    const bare = await open({ gmail: account({ configured: false, needs: ['GOOGLE_CLIENT_ID'] }) });
    expect(bare.button).toBeUndefined();
    expect(bare.container.textContent).toContain('Set GOOGLE_CLIENT_ID first');
  });
});
