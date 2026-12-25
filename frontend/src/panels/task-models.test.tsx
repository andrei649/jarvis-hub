import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ModelSetupPanel } from './model-setup';
import { TaskModels } from './task-models';

const REV = 'a'.repeat(64);
const NEXT = 'b'.repeat(64);
const tasks = [
  { task: 'session_title', model: 'qwen3:4b', source: 'profile', fallback: 'qwen3:4b', env_name: 'JARVIS_AUX_SESSION_TITLE_MODEL' },
  { task: 'query_rewrite', model: null, source: 'active model', fallback: 'qwen3:4b', env_name: 'JARVIS_AUX_QUERY_REWRITE_MODEL' },
  { task: 'review', model: 'gemma:31b', source: 'environment', fallback: 'gemma:31b', env_name: 'JARVIS_AUX_REVIEW_MODEL' },
  { task: 'compression', model: 'qwen3:4b', source: 'managed setting', fallback: 'qwen3:4b', env_name: 'JARVIS_AUX_COMPRESSION_MODEL' },
  { task: 'acquisition_capability', model: null, source: 'active model', fallback: 'local', env_name: 'JARVIS_AUX_ACQUISITION_CAPABILITY_MODEL' },
  { task: 'acquisition_draft', model: null, source: 'active model', fallback: 'local', env_name: 'JARVIS_AUX_ACQUISITION_DRAFT_MODEL' },
  { task: 'soul_description', model: null, source: 'active model', fallback: 'qwen3:4b', env_name: 'JARVIS_AUX_SOUL_DESCRIPTION_MODEL' },
  { task: 'oneshot', model: null, source: 'active model', fallback: 'qwen3:4b', env_name: 'JARVIS_AUX_ONESHOT_MODEL' },
];
const VIEW = { profile: 'default', scope: 'default', revision: REV, active_model: 'llama:8b',
  provider: 'lm-studio', origin: 'http://127.0.0.1:1234', tasks };
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const calls: { url: string; method: string; body: any; headers: any }[] = [];

function hub(get: () => any = () => VIEW, put: (body: any) => any = () => ({ ...VIEW, revision: NEXT })) {
  global.fetch = vi.fn(async (url, init: RequestInit = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url: String(url), method, body, headers: init.headers });
    if (String(url).includes('/api/admin/task-models')) {
      const result = await (method === 'PUT' ? put(body) : get());
      return result?.ok === undefined ? reply(result) : result;
    }
    if (String(url).includes('/api/models/local')) return reply({ models: [
      { provider: 'lm-studio', available: true, id: 'listed-local' },
      { provider: 'lm-studio', available: false, id: 'unavailable-local' },
      { provider: 'ollama', available: true, id: 'another-server' },
    ] });
    return reply({});
  });
}

beforeEach(() => { calls.length = 0; localStorage.clear(); vi.restoreAllMocks(); });

describe('local task models', () => {
  it('lists only available IDs for the current backend on demand and waits for Save', async () => {
    hub();
    render(<TaskModels />);
    const list = await screen.findByRole('button', { name: 'List local models' });
    expect(calls.some(c => c.url.includes('/api/models/local'))).toBe(false);
    fireEvent.click(list);
    const select = await screen.findByRole('combobox', { name: 'Available models' });
    expect(select.textContent).toContain('listed-local');
    expect(select.textContent).not.toMatch(/unavailable-local|another-server/);
    fireEvent.change(select, { target: { value: 'listed-local' } });
    expect(screen.getByRole('textbox', { name: 'Model ID' })).toHaveProperty('value', 'listed-local');
    expect(calls.some(c => c.method === 'PUT')).toBe(false);
  });

  it('shows a withheld profile override by file name and lets it be cleared', async () => {
    const withheld = tasks.map(row => row.task === 'session_title'
      ? { ...row, model: null, withheld: true, label: 'local.gguf' } : row);
    const cleared = tasks.map(row => row.task === 'session_title' ? { ...row, model: null, source: 'active model' } : row);
    hub(() => ({ ...VIEW, tasks: withheld }), () => ({ ...VIEW, revision: NEXT, tasks: cleared }));
    render(<TaskModels />);
    expect((await screen.findAllByText('local.gguf · full ID hidden')).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: 'Clear profile override' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision: REV, task: 'session_title', model: null }));
    expect(await screen.findByText('Task model saved.')).toBeTruthy();
  });

  it.each([
    ['starts with a space', ' local.gguf'],
    ['ends with a space', 'local.gguf '],
    ['is longer than the page shows', '\u{1F600}'.repeat(200)],
  ])('lets a withheld profile override be cleared when its file name %s', async (_name, label) => {
    const withheld = tasks.map(row => row.task === 'session_title' ? { ...row, model: null, withheld: true, label } : row);
    const cleared = tasks.map(row => row.task === 'session_title' ? { ...row, model: null, source: 'active model' } : row);
    hub(() => ({ ...VIEW, tasks: withheld }), () => ({ ...VIEW, revision: NEXT, tasks: cleared }));
    render(<TaskModels />);
    expect((await screen.findByText(/^Current choice/)).querySelector('strong')?.textContent).toBe('full ID hidden');
    fireEvent.click(screen.getByRole('button', { name: 'Clear profile override' }));
    expect(await screen.findByText('Task model saved.')).toBeTruthy();
    expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision: REV, task: 'session_title', model: null });
    expect(screen.getByText(/^Current choice/).querySelector('strong')?.textContent).toBe('llama:8b');
  });

  it('fails closed on a saved file name that is not text', async () => {
    hub(() => ({ ...VIEW, tasks: tasks.map(row => row.task === 'session_title' ? { ...row, model: null, withheld: true, label: 7 } : row) }));
    render(<TaskModels />);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/unavailable/i));
  });

  const noActive = { ...VIEW, active_model: null,
    tasks: tasks.map(row => row.source === 'active model' ? { ...row, fallback: 'spare-local' } : row) };
  const hiddenActive = (label: string | null) => ({ ...noActive, active_model_withheld: true, active_model_label: label });

  it('names a withheld active model by file name and never shows the fallback as the current choice', async () => {
    hub(() => hiddenActive('local.gguf'));
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'query_rewrite' } });
    const current = screen.getByText(/^Current choice/);
    expect(current.querySelector('strong')?.textContent).toBe('local.gguf · full ID hidden');
    expect(screen.getAllByText('local.gguf · full ID hidden')).toHaveLength(6);
    expect(screen.getAllByText('spare-local')).toHaveLength(1);
    expect(current.textContent).toContain('If no model is active, use spare-local');
    fireEvent.change(screen.getByRole('combobox', { name: 'Task' }), { target: { value: 'review' } });
    expect(screen.getByText(/^Current choice/).querySelector('strong')?.textContent).toBe('gemma:31b');
  });

  it('hides a withheld active model that has no showable name, in Romanian too', async () => {
    document.documentElement.lang = 'ro';
    try {
      hub(() => hiddenActive(null));
      render(<TaskModels />);
      fireEvent.change(await screen.findByRole('combobox', { name: 'Sarcină' }), { target: { value: 'oneshot' } });
      expect(screen.getByText(/^Alegerea curentă/).querySelector('strong')?.textContent).toBe('ID complet ascuns');
      expect(screen.getAllByText('ID complet ascuns')).toHaveLength(6);
      expect(screen.getAllByText('spare-local')).toHaveLength(1);
    } finally { document.documentElement.lang = 'en'; }
  });

  it('shows the fallback as the current choice only when the hub reports no active model', async () => {
    hub(() => noActive);
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'query_rewrite' } });
    expect(screen.getByText(/^Current choice/).querySelector('strong')?.textContent).toBe('spare-local');
    expect(screen.queryByText(/full ID hidden/)).toBeNull();
  });

  it.each([
    ['no file name', null],
    ['a file name that starts with a space', ' local.gguf'],
    ['a file name that ends with a space', 'local.gguf '],
    ['a file name longer than the page shows', '\u{1F600}'.repeat(200)],
  ])('shows a withheld active model with %s as hidden and keeps the page readable', async (_name, label) => {
    hub(() => hiddenActive(label));
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'query_rewrite' } });
    expect(screen.getByText(/^Current choice/).querySelector('strong')?.textContent).toBe('full ID hidden');
    expect(screen.getAllByText('full ID hidden')).toHaveLength(6);
    expect(screen.getAllByText('spare-local')).toHaveLength(1);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('keeps a withheld active model as the current choice through a save and a clear', async () => {
    const saved = { ...hiddenActive('local.gguf'), revision: NEXT, tasks: noActive.tasks.map(row => row.task === 'query_rewrite'
      ? { ...row, model: 'qwen3:8b', source: 'profile' } : row) };
    hub(() => hiddenActive('local.gguf'), body => body.model === null ? { ...hiddenActive('local.gguf'), revision: 'c'.repeat(64) } : saved);
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'query_rewrite' } });
    const current = () => screen.getByText(/^Current choice/).querySelector('strong')?.textContent;
    fireEvent.change(screen.getByRole('textbox', { name: 'Model ID' }), { target: { value: 'qwen3:8b' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save model' }));
    expect(await screen.findByText('Task model saved.')).toBeTruthy();
    expect(current()).toBe('qwen3:8b');
    expect(screen.getAllByText('local.gguf · full ID hidden')).toHaveLength(4);
    expect(screen.queryByText('spare-local')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear profile override' }));
    await waitFor(() => expect(current()).toBe('local.gguf · full ID hidden'));
    expect(calls.filter(c => c.method === 'PUT').map(c => c.body)).toEqual([
      { revision: REV, task: 'query_rewrite', model: 'qwen3:8b' }, { revision: NEXT, task: 'query_rewrite', model: null }]);
    expect(screen.getAllByText('spare-local')).toHaveLength(1);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it.each([
    ['a visible ID next to the withheld mark', { active_model: 'llama:8b' }],
    ['a withheld mark that is not true', { active_model_withheld: 'yes' }],
    ['a file name that is not text', { active_model_label: 7 }],
  ])('fails closed on %s', async (_name, change) => {
    hub(() => ({ ...hiddenActive('local.gguf'), ...change }));
    render(<TaskModels />);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/unavailable/i));
    expect(screen.queryByText(/^Current choice/)).toBeNull();
  });

  it('keeps task settings disconnected in demo mode', async () => {
    history.replaceState(null, '', '/?demo=1');
    try {
      hub();
      render(<ModelSetupPanel />);
      await screen.findByText(/leave demo/i);
      expect(calls.some(c => c.url.includes('/api/admin/task-models'))).toBe(false);
    } finally { history.replaceState(null, '', '/'); }
  });

  it('loads only on opening Model Setup, even when onboarding has no Ollama plan', async () => {
    hub();
    render(<ModelSetupPanel />);
    expect(calls.some(c => c.url.includes('/api/admin/task-models'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: /task models/i }));
    expect(await screen.findByRole('combobox', { name: /task/i })).toBeTruthy();
    expect(calls.filter(c => c.url.includes('/api/admin/task-models'))).toHaveLength(1);
    expect(screen.getByText(/local only/i)).toBeTruthy();
    expect(screen.getByText(/not tested or installed/i)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Network Monitor' }).getAttribute('href')).toBe('/v2/console/network-monitor');
    expect(screen.getByRole('region', { name: 'Task models' }).textContent).toContain('Profile default');
    expect(screen.getByText('All task models').closest('details')?.open).toBe(false);
  });

  it('shows effective choices and saves one task with admin authentication and revision', async () => {
    hub(() => VIEW, () => ({ ...VIEW, revision: NEXT, tasks: tasks.map(row => row.task === 'query_rewrite'
      ? { ...row, model: 'qwen3:8b', source: 'profile' } : row) }));
    localStorage.setItem('hud.admin_token', 'owner-token');
    render(<TaskModels />);
    await screen.findByRole('combobox', { name: /task/i });
    expect(screen.getAllByText(/gemma:31b/).length).toBeGreaterThan(0);
    fireEvent.change(screen.getByRole('combobox', { name: /task/i }), { target: { value: 'query_rewrite' } });
    fireEvent.change(screen.getByRole('textbox', { name: /model id/i }), { target: { value: ' qwen3:8b ' } });
    fireEvent.click(screen.getByRole('button', { name: /^save/i }));
    await waitFor(() => expect(calls.some(c => c.method === 'PUT')).toBe(true));
    const put = calls.find(c => c.method === 'PUT')!;
    expect(put.body).toEqual({ revision: REV, task: 'query_rewrite', model: 'qwen3:8b' });
    expect(put.headers['X-Admin-Token']).toBe('owner-token');
    expect(await screen.findByText('Task model saved.')).toBeTruthy();
  });

  it('clears only a profile override and keeps managed and environment choices read only', async () => {
    hub(() => VIEW, () => ({ ...VIEW, revision: NEXT, tasks: tasks.map(row => row.task === 'session_title'
      ? { ...row, source: 'default' } : row) }));
    render(<TaskModels />);
    await screen.findByRole('combobox', { name: /task/i });
    fireEvent.click(screen.getByRole('button', { name: /^clear/i }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision: REV, task: 'session_title', model: null }));
    expect(await screen.findByText('Task model saved.')).toBeTruthy();
    fireEvent.change(screen.getByRole('combobox', { name: /task/i }), { target: { value: 'review' } });
    expect(screen.queryByRole('button', { name: /^save/i })).toBeNull();
    expect(screen.getByText(/read only/i)).toBeTruthy();
  });

  it('requires explicit reload after a 409 and never retries the write', async () => {
    hub(() => reply(VIEW), () => reply({ detail: 'revision_changed' }, 409));
    render(<TaskModels />);
    await screen.findByRole('combobox', { name: /task/i });
    fireEvent.change(screen.getByRole('textbox', { name: /model id/i }), { target: { value: 'qwen3:8b' } });
    fireEvent.click(screen.getByRole('button', { name: /^save/i }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/reload/i));
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
    expect((screen.getByRole('button', { name: /^save/i }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: /^reload task models/i }));
    await waitFor(() => expect(calls.filter(c => c.method === 'GET' && c.url.includes('/api/admin/task-models'))).toHaveLength(2));
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
  });

  it('fails closed on malformed data and forbidden access', async () => {
    hub(() => reply({ ...VIEW, revision: 'bad' }));
    const first = render(<TaskModels />);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/unavailable/i));
    expect(screen.queryByRole('button', { name: /^save/i })).toBeNull();
    first.unmount();
    hub(() => reply({ detail: 'forbidden' }, 403));
    render(<TaskModels />);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/sign in|admin/i));
  });

  it('ignores a stale read after reload and uses Romanian labels', async () => {
    document.documentElement.lang = 'ro';
    let release!: (response: any) => void;
    let reads = 0;
    hub(() => ++reads === 1 ? new Promise(resolve => { release = resolve; }) : reply({ ...VIEW, profile: 'nou' }));
    const first = render(<TaskModels />);
    first.unmount();
    render(<TaskModels />);
    await screen.findByRole('combobox', { name: 'Sarcină' });
    release(reply(VIEW));
    await waitFor(() => expect(screen.getByRole('region', { name: 'Modele pentru sarcini' }).textContent).toContain('Profil nou'));
    expect(screen.getByText('Titluri de sesiune')).toBeTruthy();
    document.documentElement.lang = 'en';
  });

  it('opens the fallback list of the task that is selected, and only when asked', async () => {
    hub();
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'review' } });
    expect(calls.some(c => c.url.includes('/local-fallbacks'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'If its model fails: Review' }));
    await waitFor(() => expect(calls.some(c => c.url.endsWith('/api/admin/local-fallbacks?task=review'))).toBe(true));
  });

  // H261
  const SERVERS = [{ provider: 'lm-studio', origin: 'http://127.0.0.1:1234' }, { provider: 'ollama', origin: 'http://127.0.0.1:11434' }];
  const FAILED = { provider: 'ollama', model: 'gemma:31b:local', place: 'http://127.0.0.1:11434', reason: 'connection failed', at: 1766600000 };

  it('sends one task to a named server, with that server’s models and the address it uses', async () => {
    const onOllama = { ...tasks[1], model: 'another-server', source: 'profile', provider: 'ollama', origin: 'http://127.0.0.1:11434' };
    hub(() => ({ ...VIEW, servers: SERVERS }), () => ({ ...VIEW, servers: SERVERS, revision: NEXT,
      tasks: tasks.map(row => row.task === 'query_rewrite' ? onOllama : row) }));
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'query_rewrite' } });
    fireEvent.change(screen.getByRole('combobox', { name: 'Server' }), { target: { value: 'ollama' } });
    expect(screen.getByText(/nothing is sent to the other one/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'List local models' }));
    const select = await screen.findByRole('combobox', { name: 'Available models' });
    expect(select.textContent).not.toContain('listed-local');
    fireEvent.change(select, { target: { value: 'another-server' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save model' }));
    expect(await screen.findByText('Task model saved.')).toBeTruthy();
    expect(calls.find(c => c.method === 'PUT')!.body).toEqual({ revision: REV, task: 'query_rewrite', model: 'another-server', provider: 'ollama' });
    expect(screen.getByRole('region', { name: 'Task models' }).textContent).toContain('Ollama http://127.0.0.1:11434');
    expect(screen.getByRole('combobox', { name: 'Server' })).toHaveProperty('value', 'ollama');
  });

  it('moves a saved model to another server without typing it again', async () => {
    hub(() => ({ ...VIEW, servers: SERVERS }));
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Server' }), { target: { value: 'ollama' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save model' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision: REV, task: 'session_title', model: 'qwen3:4b', provider: 'ollama' }));
  });

  it('says where a failed task was sent, and offers no server that is not on this machine', async () => {
    hub(() => ({ ...VIEW, servers: [SERVERS[0], { provider: 'ollama', origin: null }],
      tasks: tasks.map(row => row.task === 'review' ? { ...row, source: 'profile', provider: 'ollama', origin: null, failures: [FAILED] } : row) }));
    render(<TaskModels />);
    fireEvent.change(await screen.findByRole('combobox', { name: 'Task' }), { target: { value: 'review' } });
    const text = screen.getByRole('region', { name: 'Task models' }).textContent;
    expect(text).toContain('ollama/gemma:31b:local @ http://127.0.0.1:11434 · connection failed');
    expect(text).toContain('its address is not on this machine, so nothing is sent');
    expect(screen.getByRole('option', { name: 'Ollama · address not on this machine' })).toHaveProperty('disabled', true);
  });
});
