/* H211: the page of UI plugins, and Nerva's end of the channel to a frame. The browser's side of the wall is
   e2e/ui-plugin-isolation.spec.ts. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CHECK_MS, FLOOD, PluginHost, endReason, guardFocus, type Plugin } from './ui-plugin-frame';
import { UiPluginsPanel } from './ui-plugins';

const plugin: Plugin = {
  id: 'word-count', name: 'Word count', version: '1.0.0', package_sha256: 'a'.repeat(64), enabled: true,
  source: { kind: 'github', repo: 'example-org/word-count', commit: '1'.repeat(40) }, source_url: 'https://github.com/x',
  permissions: [{ id: 'theme', what: 'the colours of this page', on: true, kind: 'read' }, { id: 'navigate', what: 'ask you to open a page', on: true, kind: 'action' }],
};
const file = (path: string, text: string | null, notes: string[] = []) => ({ path, sha256: 'b'.repeat(64), bytes: 9, text, notes });
const review = {
  package_sha256: 'c'.repeat(64), id: 'word-count', name: 'Word count', version: '2.0.0', description: 'Counts words.', source: { ...plugin.source, repo: 'other-org/word-count', ref: 'main' },
  reads: [{ id: 'theme', what: 'the colours of this page' }], actions: [], files: [file('nerva-ui.json', '{}'), file('main.js', 'let a = "\\u{202e}"', ['hidden_characters']), file('logo.png', null)],
  installed: { version: '1.0.0', same: false, readable: true, asks_more: ['chats.today'], added: [], removed: [], changed: ['main.js'], diffs: { 'main.js': '-old line\n+new line' }, source: plugin.source },
};
let list: Record<string, unknown>, calls: [string, string, unknown][], answers: Record<string, [number, unknown]>;

beforeEach(() => {
  list = { plugins: [plugin], waiting: [], halted: null, folders: ['mine'], folders_path: '/data/ui_plugins/folders' };
  calls = [];
  answers = {};
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), method = init?.method || 'GET';
    calls.push([method, path, init?.body ? JSON.parse(String(init.body)) : undefined]);
    const [status, body] = answers[`${method} ${path}`] || [200, list];
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('the page', () => {
  it('shows every file, what is hidden in it, what it asks and what it changes, before it can be asked for', async () => {
    answers['POST /api/ui-plugins/review'] = [200, review];
    answers['POST /api/ui-plugins/install'] = [202, { task_id: 12 }];
    render(<UiPluginsPanel />);
    fireEvent.change(await screen.findByLabelText('owner/repository or its address'), { target: { value: ' other-org/word-count ' } });
    expect(screen.queryByRole('button', { name: 'ask to install' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'read its files' }));
    const seen = await screen.findByRole('region', { name: 'Review of the plugin' });
    for (const text of ['nerva-ui.json', 'logo.png', 'let a = "\\u{202e}"', 'the colours of this page', review.package_sha256]) {
      expect(within(seen).getAllByText(text, { exact: false }).length).toBeGreaterThan(0);
    }
    expect((seen)?.textContent).toContain('has hidden characters');
    expect((seen)?.textContent).toContain('It comes from another place than the installed one: example-org/word-count.');
    expect((seen)?.textContent).toContain('It asks for more than before: chats.today.');
    expect((seen)?.textContent).toContain('+new line');
    fireEvent.click(within(seen).getByRole('button', { name: 'ask to install' }));
    expect(await screen.findByText(/Request 12 waits on the Decisions page/)).toBeTruthy();
    expect(calls.filter(([method]) => method === 'POST')).toEqual([
      ['POST', '/api/ui-plugins/review', { repo: 'other-org/word-count', ref: '', path: '' }],
      ['POST', '/api/ui-plugins/install', { package_sha256: review.package_sha256 }]]);
  });

  it('says why a plugin is refused, and offers nothing to install', async () => {
    answers['POST /api/ui-plugins/review'] = [422, { error: 'invalid_manifest', detail: 'nerva-ui.json: areas must be ["panel"]' }];
    render(<UiPluginsPanel />);
    fireEvent.change(await screen.findByLabelText('owner/repository or its address'), { target: { value: 'a/b' } });
    fireEvent.click(screen.getByRole('button', { name: 'read its files' }));
    expect((await screen.findByRole('alert'))?.textContent).toContain('Refused: nerva-ui.json: areas must be ["panel"]');
    expect(screen.queryByRole('button', { name: 'ask to install' })).toBeNull();
  });

  it('takes one permission away, and opens nothing while the emergency stop is on', async () => {
    render(<UiPluginsPanel />);
    fireEvent.click(await screen.findByRole('checkbox', { name: 'may read the colours of this page' }));
    await waitFor(() => expect(calls).toContainEqual(['PATCH', '/api/ui-plugins/word-count', { permission: 'theme', on: false }]));
    list = { ...list, halted: 'emergency_stop' };
    fireEvent.click(await screen.findByRole('button', { name: 'Turn off Word count' }));
    expect(await screen.findByText(/The emergency stop is on/)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Open Word count' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('draws whose box it is, and closes it when the hub says that the plugin ended', async () => {
    answers['POST /api/ui-plugins/word-count/open'] = [200, { path: '/ui-plugins/frame/t/shell', granted: ['theme'] }];
    render(<UiPluginsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open Word count' }));
    const frame = await screen.findByTitle('Plugin Word count');
    expect(frame.getAttribute('src')).toBe('/ui-plugins/frame/t/shell');
    expect(calls).toContainEqual(['POST', '/api/ui-plugins/word-count/open', { base: location.origin }]);
    expect((frame.closest('section'))?.textContent).toContain('drawn by the plugin, not by Nerva. Nothing in it is a decision or a sign-in of Nerva.');
    list = { ...list, plugins: [{ ...plugin, enabled: false }] };
    expect(await screen.findByText('It was closed: the plugin was turned off.', undefined, { timeout: CHECK_MS + 2000 })).toBeTruthy();
    expect(screen.queryByTitle('Plugin Word count')).toBeNull();
  }, 15_000);
});

describe("Nerva's end of the channel", () => {
  const made = (granted: string[], navigate = vi.fn(async () => true)) => {
    const sent: any[] = [], stop = vi.fn();
    return { sent, stop, navigate, host: new PluginHost({ postMessage: (message: unknown) => { sent.push(message); } }, 'word-count', new Set(granted), navigate, stop) };
  };

  it('answers a fact the owner allowed, and refuses every other call', async () => {
    answers['GET /api/ui-plugins/word-count/read/chats.today'] = [200, { value: { count: 3 } }];
    answers['GET /api/ui-plugins/word-count/read/hub.status'] = [403, { error: 'not_granted', detail: 'text of the hub' }];
    const { host, sent } = made(['language', 'chats.today', 'hub.status']);
    for (const message of [{ id: 1, call: 'read', name: 'language' }, { id: 2, call: 'read', name: 'chats.today' }, { id: 3, call: 'read', name: 'theme' },
      { id: 4, call: 'read', name: '../../autonomy/approvals' }, { id: 5, call: 'read', name: { toString: () => 'language' } }, { id: 6, call: 'fetch', url: '/api' },
      { id: 7, call: 'navigate', page: 'appearance' }, { id: 8, call: 'read', name: 'hub.status' }, { id: 9, call: 'read', name: 'constructor' }]) await host.hear(message);
    expect(sent).toEqual([{ id: 1, ok: true, value: 'en' }, { id: 2, ok: true, value: { count: 3 } }, { id: 3, ok: false, error: 'not allowed' },
      { id: 4, ok: false, error: 'not allowed' }, { id: 5, ok: false, error: 'not allowed' }, { id: 6, ok: false, error: 'not a call of this version' },
      { id: 7, ok: false, error: 'not allowed' }, { id: 8, ok: false, error: 'no answer' }, { id: 9, ok: false, error: 'not allowed' }]);
    expect(calls.map(([, path]) => path)).toEqual(['/api/ui-plugins/word-count/read/chats.today', '/api/ui-plugins/word-count/read/hub.status']);
    for (const junk of [null, 'read', 7, [], { call: 'read', name: 'language' }, { id: '1', call: 'read', name: 'language' }, new Map()]) await host.hear(junk);
    expect(sent).toHaveLength(9);
  });

  it('asks the owner before it opens a page, and only one that Nerva has', async () => {
    const { host, sent, navigate } = made(['navigate'], vi.fn(async () => false));
    for (const page of ['appearance', 'no-such-page', '../x', 'https://evil.example', '__proto__', 5]) await host.hear({ id: 1, call: 'navigate', page });
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(sent[0]).toEqual({ id: 1, ok: true, value: false });
    expect(sent.slice(1).every((one) => one.error === 'no such page')).toBe(true);
  });

  it('stops a frame that floods it, and says nothing after the end', async () => {
    const { host, sent, stop } = made(['theme']);
    for (let i = 0; i <= FLOOD.messages; i += 1) await host.hear({ junk: i });
    expect(stop).toHaveBeenCalledExactlyOnceWith('flood');
    host.tell('theme');
    await host.hear({ id: 1, call: 'read', name: 'theme' });
    expect(sent).toEqual([]);
  });

  it('ends an open frame for every change of what the owner approved', () => {
    const now = (change: Partial<Plugin>) => ({ plugins: [{ ...plugin, ...change }] });
    expect([endReason(plugin, now({})), endReason(plugin, null), endReason(plugin, { plugins: [] }), endReason(plugin, { ...now({}), halted: 'safe_mode' }),
      endReason(plugin, now({ enabled: false })), endReason(plugin, now({ package_sha256: 'd'.repeat(64) })),
      endReason(plugin, now({ permissions: [{ ...plugin.permissions[0], on: false }, plugin.permissions[1]] }))])
      .toEqual(['', 'offline', 'removed', 'safe_mode', 'turned_off', 'updated', 'permissions']);
  });

  it('leaves the keyboard with the page until the owner clicks the frame, and stops a frame that takes it', async () => {
    render(<><input aria-label="field" /><div data-testid="box"><iframe title="frame" /></div></>);
    const field = screen.getByLabelText('field'), box = screen.getByTestId('box'), frame = screen.getByTitle('frame') as HTMLIFrameElement;
    const tell = vi.fn(), stolen = vi.fn(), { enter, release } = guardFocus(frame, box, tell, stolen);
    const press = (on: Element) => fireEvent(on, new MouseEvent('pointerdown', { bubbles: true, cancelable: true }));
    expect(frame.inert).toBe(true);
    press(box);
    expect([frame.inert, document.activeElement]).toEqual([false, frame]);
    press(field);
    expect(frame.inert).toBe(true);
    enter();
    field.focus();
    expect(frame.inert).toBe(true);
    enter();
    fireEvent.keyDown(document.body, { key: 'a' });
    expect(frame.inert).toBe(true);
    expect(tell.mock.calls.map(([inside]) => inside)).toEqual([true, false, true, false, true, false]);
    field.focus();
    expect(stolen).not.toHaveBeenCalled();
    // A script in the frame takes the focus: this page hears only that its window lost it.
    frame.focus();
    window.dispatchEvent(new Event('blur'));
    expect([stolen.mock.calls.length, document.activeElement]).toEqual([1, field]);
    release();
    press(box);
    expect(frame.inert).toBe(true);
  });
});
