import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { LocalFallbacks } from './local-fallbacks';

const REV = 'a'.repeat(64);
const NEXT = 'b'.repeat(64);
const base = { profile: 'default', scope: 'default', provider: 'ollama', origin: 'http://127.0.0.1:11434',
  primary: 'main', managed: false, blocked: null, revision: REV,
  rows: [{ provider: 'ollama', origin: 'http://127.0.0.1:11434', model: 'one' },
    { provider: 'lm-studio', origin: 'http://127.0.0.1:1234', model: 'elsewhere' }] };
const response = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const calls: { url: string; method: string; body: any; headers: any }[] = [];

function hub(get: () => any = () => base, put: (body: any) => any = body => ({ ...base, revision: NEXT, rows: body.rows })) {
  global.fetch = vi.fn(async (url, init: RequestInit = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url: String(url), method, body, headers: init.headers });
    if (String(url).includes('?include_models=true')) return response({ ...base, models: ['one', 'two'] });
    if (String(url).includes('/api/admin/local-fallbacks')) {
      const value = await (method === 'PUT' ? put(body) : get());
      return value?.ok === undefined ? response(value) : value;
    }
    return response({});
  });
}

beforeEach(() => { calls.length = 0; localStorage.clear(); vi.restoreAllMocks(); document.documentElement.lang = 'en'; });

describe('local conversation fallbacks', () => {
  it('loads on mount, lists exact current-route models only on demand, and saves after consent', async () => {
    hub(() => base, body => ({ ...base, revision: NEXT,
      rows: body.rows.map(({ model, origin, provider }: typeof base.rows[number]) => ({ model, origin, provider })) }));
    localStorage.setItem('hud.admin_token', 'owner-token');
    render(<LocalFallbacks />);
    expect(await screen.findByText('elsewhere')).toBeTruthy();
    expect(calls.some(c => c.url.includes('?include_models=true'))).toBe(false);
    expect(screen.getByText(/different local route/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'List available local models' }));
    const picker = await screen.findByRole('combobox', { name: 'Available local models' });
    expect(picker.textContent).toContain('two');
    expect(picker.textContent).not.toMatch(/main|one|offline|other/);
    fireEvent.change(picker, { target: { value: 'two' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add fallback' }));
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(0);
    fireEvent.click(screen.getByRole('checkbox', { name: /conversation and earlier tool results/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find(c => c.method === 'PUT')!;
    expect(put.body).toEqual({ revision: REV, acknowledge_context: true,
      rows: [...base.rows, { provider: 'ollama', origin: base.origin, model: 'two' }] });
    expect(put.headers['X-Admin-Token']).toBe('owner-token');
    expect(await screen.findByText('Fallback order saved.')).toBeTruthy();
  });

  it.each([
    ['starts with a space', ' local.gguf'],
    ['ends with a space', 'local.gguf '],
    ['is longer than the page shows', '\u{1F600}'.repeat(200)],
  ])('lets saved rows be cleared when the file name of a withheld primary %s', async (_name, primary_label) => {
    const view = { ...base, primary: null, primary_withheld: true, primary_label, blocked: 'no_local_route' };
    hub(() => view, body => ({ ...view, revision: NEXT, rows: body.rows }));
    render(<LocalFallbacks />);
    const profile = (await screen.findByText(/^Profile default/)).closest('p')!;
    expect(profile.textContent).toMatch(/Primary: +\(full ID hidden\)$/);
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByText('Fallback order saved.')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('fails closed on a primary file name that is not text', async () => {
    hub(() => ({ ...base, primary: null, primary_withheld: true, primary_label: 7 }));
    render(<LocalFallbacks />);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/unavailable/i));
  });

  it('allows clearing a blocked list without consent, but prevents adding', async () => {
    hub(() => ({ ...base, blocked: 'pinned_primary' }));
    render(<LocalFallbacks />);
    expect(await screen.findByText(/primary model is pinned/i)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'List available local models' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision: REV, rows: [], acknowledge_context: false }));
  });

  it('locks managed profiles and requires explicit reload after a conflict', async () => {
    hub(() => ({ ...base, managed: true }));
    const managed = render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    expect(screen.queryByRole('button', { name: 'Clear all fallbacks' })).toBeNull();
    managed.unmount();
    hub(() => base, () => response({ detail: 'revision_changed' }, 409));
    render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/reload and review/i));
    expect((screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
  });

  it('fails closed on an uncertain save result', async () => {
    hub(() => base, body => ({ ...base, rows: body.rows, revision: 'bad' }));
    render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/reload/i));
    expect((screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('resets consent after each edit and preserves the exact reordered rows', async () => {
    hub(); render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Move elsewhere up' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /conversation and earlier tool results/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body.rows).toEqual([...base.rows].reverse()));
    await screen.findByText('Fallback order saved.');
    fireEvent.click(screen.getByRole('button', { name: 'Remove one' }));
    expect((screen.getByRole('checkbox', { name: /conversation and earlier tool results/i }) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('treats a 422 as a reviewed failure and does not retry', async () => {
    hub(() => base, () => response({ error: 'invalid_local_fallbacks' }, 422));
    render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/invalid fallback order/i));
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
  });

  it('ignores a stale read after unmount and uses Romanian labels', async () => {
    document.documentElement.lang = 'ro';
    let release!: (value: any) => void;
    let reads = 0;
    hub(() => ++reads === 1 ? new Promise(resolve => { release = resolve; }) : response({ ...base, profile: 'nou' }));
    const first = render(<LocalFallbacks />);
    first.unmount();
    render(<LocalFallbacks />);
    expect(await screen.findByRole('region', { name: 'Modele locale de rezervă pentru conversație' })).toHaveProperty('textContent', expect.stringMatching(/Profil nou/));
    release(response(base));
    await waitFor(() => expect(screen.getByRole('region', { name: 'Modele locale de rezervă pentru conversație' }).textContent).toContain('Profil nou'));
  });

  const CLOUD = { provider: 'anthropic', name: 'Anthropic Claude', host: 'api.anthropic.com', models: ['claude-a', 'claude-b'] };
  const withCloud = (put: (body: any) => any) => {
    hub(() => ({ ...base, provider: null, origin: null, primary: null, blocked: 'no_local_route' }), put);
    const plain = global.fetch;
    global.fetch = vi.fn(async (url: any, init?: any) => String(url).includes('?include_models=true')
      ? response({ ...base, models: [], cloud: [CLOUD] }) as any : plain(url, init));
  };
  const addClaude = async (model: string) => {
    fireEvent.click(await screen.findByRole('button', { name: 'List cloud providers with a key' }));
    fireEvent.change(await screen.findByRole('combobox', { name: 'Cloud provider' }), { target: { value: 'anthropic' } });
    const field = screen.getByLabelText('Cloud model ID') as HTMLInputElement;
    expect(field.value).toBe('claude-a');
    fireEvent.change(field, { target: { value: model } });
    fireEvent.click(screen.getByRole('button', { name: 'Add cloud fallback' }));
  };

  it('adds a cloud model without a local route, after consent that names its host', async () => {
    withCloud(body => ({ ...base, revision: NEXT, rows: body.rows }));
    render(<LocalFallbacks />);
    await addClaude('claude-b');
    expect(screen.getByText('claude-b').closest('li')!.textContent).toMatch(/anthropic · api\.anthropic\.com · cloud/);
    const save = screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox', { name: /cloud models in this list \(api\.anthropic\.com\) can receive this conversation/i }));
    fireEvent.click(save);
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({
      revision: REV, acknowledge_context: true, acknowledge_cloud: true,
      rows: [...base.rows, { provider: 'anthropic', model: 'claude-b', host: 'api.anthropic.com' }] }));
    expect(await screen.findByText('Fallback order saved.')).toBeTruthy();
  });

  it('shows what the hub asks about a cloud model and sends the order again only once confirmed', async () => {
    let refused = false;
    withCloud(body => {
      if (body.acknowledge_training) return { ...base, revision: NEXT, rows: body.rows };
      refused = true;
      return response({ error: 'selection_guard', detail: 'asks', needs: ['acknowledge_training'], guards: [
        { guard: 'data_policy', needs: 'acknowledge_training', setting: 'llm.local_fallbacks', provider: 'anthropic',
          model: 'claude-b', message: 'the vendor may train on your prompts' }] }, 409);
    });
    render(<LocalFallbacks />);
    await addClaude('claude-b');
    fireEvent.click(screen.getByRole('checkbox', { name: /can receive this conversation/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(refused).toBe(true);
    expect(dialog.textContent).toContain('the vendor may train on your prompts');
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
    fireEvent.change(screen.getByPlaceholderText('claude-b'), { target: { value: 'claude-b' } });
    fireEvent.click(screen.getByRole('button', { name: 'choose it anyway' }));
    await waitFor(() => expect(calls.filter(c => c.method === 'PUT')).toHaveLength(2));
    expect(calls.filter(c => c.method === 'PUT')[1].body.acknowledge_training).toBe(true);
    expect(await screen.findByText('Fallback order saved.')).toBeTruthy();
  });

  it('names a model that rests and asks it again without losing an unsaved order', async () => {
    const rest = { provider: 'anthropic', place: 'api.anthropic.com', model: 'claude-a', until: 1, reason: 'HTTP 503',
      text: 'resting until 14:05:00 after HTTP 503' };
    hub(() => ({ ...base, resting: calls.some(c => c.method === 'DELETE') ? [] : [rest], notes: ['', 'The hub is not connected to this local server.'] }));
    render(<LocalFallbacks />);
    expect((await screen.findByText(/resting until 14:05:00 after HTTP 503/)).textContent).toContain('anthropic/claude-a');
    expect(screen.getByText('elsewhere').closest('li')!.textContent).toContain('not connected to this local server');
    fireEvent.click(screen.getByRole('button', { name: 'Remove elsewhere' }));
    fireEvent.click(screen.getByRole('button', { name: 'Ask them again now' }));
    await waitFor(() => expect(screen.queryByText(/resting until/)).toBeNull());
    expect(calls.find(c => c.method === 'DELETE')!.url).toContain('/api/admin/local-fallbacks/rests');
    expect(screen.queryByText('elsewhere')).toBeNull();
  });

  it('edits the list of one background task, names what a cloud would get and shows who answered last', async () => {
    const task = { ...base, rows: [], notes: [], task: 'session_title', local_only_reason: '',
      sends: 'The first message of a new conversation, to name it.',
      last: { provider: 'ollama', model: 'one', tried: [{ provider: 'ollama', model: 'main', reason: 'HTTP 503' }] } };
    hub(() => task, body => ({ ...task, revision: NEXT, notes: body.rows.map(() => ''), rows: body.rows }));
    const plain = global.fetch;
    global.fetch = vi.fn(async (url: any, init?: any) => String(url).includes('?include_models=true')
      ? response({ ...task, models: [], cloud: [CLOUD] }) as any : plain(url, init));
    render(<LocalFallbacks task="session_title" name="Session titles" />);
    const section = await screen.findByRole('region', { name: 'Fallback models: Session titles' });
    await waitFor(() => expect(section.textContent).toContain('answered by ollama/one'));
    expect(section.textContent).toContain('ollama/main (HTTP 503)');
    await addClaude('claude-b');
    fireEvent.click(screen.getByRole('checkbox', { name: /api\.anthropic\.com can receive the text of this task .* The first message of a new conversation/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body.acknowledge_cloud).toBe(true));
    expect(calls.every(c => c.url.endsWith('/api/admin/local-fallbacks?task=session_title'))).toBe(true);
  });

  it('offers no cloud for a task that stays on this computer', async () => {
    const reason = 'It reads whole conversations and writes memory, so it stays on this machine.';
    hub(() => ({ ...base, rows: [], notes: [], task: 'review', local_only_reason: reason }));
    render(<LocalFallbacks task="review" name="Review" />);
    expect(await screen.findByText(reason)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'List cloud providers with a key' })).toBeNull();
    expect(screen.getByRole('button', { name: 'List available local models' })).toBeTruthy();
  });
});
