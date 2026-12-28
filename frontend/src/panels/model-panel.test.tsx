// @ts-nocheck
/* H144 — the model panel edits the main, background and ensemble roles, and shows what each
   model used. fetch is the only fake: it keeps the hub's answers and what was written. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ModelPanel, guessProvider, memberSpec } from './model-panel';
import { CONSOLE_PANEL_MAP } from '../console-routes';

const usage = { calls: 3, unmeasured_calls: 1, unpriced_calls: 0, input_tokens: 1200, output_tokens: 90, cost_usd: 0.0042 };
const auxRow = (task, extra = {}) => ({
  task, cloud_allowed: true, local_only_reason: '', sends: 'The first message of a new conversation, to name it.', managed: false,
  provider: 'lm-studio', model: null, base_url: 'http://127.0.0.1:1234', auto: true, egress: false, provider_default: false,
  source: 'active model', hold: null, hold_text: '', usage: null, last: null,
  local: { model: null, source: 'active model', fallback: 'gemma' }, ...extra,
});
const providers = [
  { id: 'anthropic', name: 'Anthropic Claude', configured: true, text: true, vision: false, default_model: 'claude-haiku-4-5',
    default_vision_model: 'claude-haiku-4-5', data_policy: 'no-training', data_policy_note: 'not used for training' },
  { id: 'gemini', name: 'Google Gemini', configured: true, text: true, vision: false, default_model: 'gemini-2.5-flash-lite',
    default_vision_model: '', data_policy: 'unknown', data_policy_note: 'depends on the key' },
  { id: 'openrouter', name: 'OpenRouter', configured: false, text: true, vision: true, default_model: 'google/gemini-2.5-flash-lite',
    default_vision_model: 'google/gemini-2.5-flash-lite', data_policy: 'unknown', data_policy_note: 'depends' },
];
const preset = { name: 'council', model_id: 'moa:council', description: 'two views', proposers: ['local', 'gemini:gemini-2.5-flash'],
  aggregator: 'claude:claude-sonnet-5', min_quorum: 1, timeout_s: 30, temperature: 0.9, pure_local: false };

let hub;
beforeEach(() => {
  localStorage.clear();
  hub = {
    writes: [], reads: 0, answer: null,
    aux: { revision: 'a'.repeat(64), active_model: 'gemma', providers,
      tasks: [auxRow('session_title'), auxRow('compression', { usage }),
        auxRow('review', { cloud_allowed: false, local_only_reason: 'It reads whole conversations.' }),
        auxRow('vision', { provider: null, base_url: '', local: null, source: 'off' })] },
    settings: { llm: [{ key: 'default_model', value: 'gemma' }, { key: 'claude_model', value: 'claude-sonnet-5' },
      { key: 'gemini_model', value: 'gemini-2.5-flash' }, { key: 'compatible_provider', value: '' }, { key: 'compatible_model', value: '' }] },
    models: [{ model: 'claude-sonnet-5', runs: 12, input_tokens: 45000, output_tokens: 3200, cost_usd: 0.183, unpriced_calls: 0 },
      { model: 'mystery-70b', runs: 2, input_tokens: 10, output_tokens: 5, cost_usd: 0, unpriced_calls: 2 }],
    taskModels: { revision: 'b'.repeat(64), tasks: [{ task: 'session_title', model: null, source: 'active model' }] },
  };
  vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const method = (init.method || 'GET').toUpperCase();
    const reply = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
    if (method === 'GET') {
      if (path === '/api/model/auxiliary') { hub.reads++; return reply(200, hub.aux); }
      if (path === '/api/admin/settings/llm') return reply(200, hub.settings);
      if (path === '/api/admin/apm') return reply(200, { by_model: hub.models });
      if (path === '/api/models/local') return reply(200, { models: [{ provider: 'ollama', id: 'gemma', available: true }, { provider: 'ollama', id: 'qwen3:8b', available: true }] });
      if (path === '/api/models/pace') return reply(hub.pace ? 200 : 503, { enabled: true, models: hub.pace });
      if (path === '/api/admin/task-models') return reply(200, hub.taskModels);
      if (path === '/api/llm/moa/presets') return reply(200, { presets: [preset], active: null, recent_runs: [] });
      return reply(404, {});
    }
    const body = init.body ? JSON.parse(init.body) : null;
    hub.writes.push({ method, path, body });
    const [status, answer] = hub.answer?.({ method, path, body }) || [200, { ok: true }];
    return reply(status, answer);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); document.documentElement.lang = 'en'; });

const open = async () => { render(<ModelPanel />); return screen.findByRole('group', { name: 'Assign a model' }); };
const task = (id) => within(screen.getByTestId(`aux-${id}`));

describe('model panel (H144)', () => {
  it('says how quickly each model answered in the chats', async () => {
    hub.pace = [{ model: 'gemma', answers: 34, first_words_ms: 1240, slow_ms: 12500, chars_per_second: 210 },
      { model: 'only-spoken-once', answers: 1, first_words_ms: 300, slow_ms: 300, chars_per_second: null }];
    render(<ModelPanel />);
    const gemma = within(await screen.findByRole('article', { name: 'gemma' }));
    expect(gemma.getByText('begins after 1.2 s · 210 characters a second').title).toBe('Over its last 34 answers. One in ten took 13 s or longer to begin.');
    expect(within(screen.getByRole('article', { name: 'only-spoken-once' })).getByText('begins after 0.3 s')).toBeTruthy();
    expect(within(screen.getByRole('article', { name: 'mystery-70b' })).queryByText(/begins after/)).toBeNull();
  });

  it('is a console page of its own', () => {
    expect(CONSOLE_PANEL_MAP.get('model-panel')?.component).toBe('ModelPanel');
  });

  it('shows one card per model with its tokens, cost, roles and what has no price', async () => {
    await open();
    const card = within(screen.getByRole('article', { name: 'claude-sonnet-5' }));
    expect(card.getByText('45,000 in · 3,200 out · 12 calls')).toBeTruthy();
    expect(card.getByText('$0.18')).toBeTruthy();
    expect(card.getByText('main · Claude')).toBeTruthy();
    expect(card.getByText('EGRESS')).toBeTruthy();
    expect(within(screen.getByRole('article', { name: 'mystery-70b' })).getByText('$0.00 + 2 calls without a price')).toBeTruthy();
    // an assigned model that never ran still has a card, and says so
    expect(within(screen.getByRole('article', { name: 'gemma' })).getByText('no recorded use')).toBeTruthy();
    expect(within(screen.getByRole('article', { name: 'gemma' })).queryByText('EGRESS')).toBeNull();
  });

  it('shows what each background task used and why some never leave', async () => {
    await open();
    expect(task('compression').getByText(/1,200 in · 90 out · \$0\.0042\d* · 4 calls \(1 without token counts\)/)).toBeTruthy();
    expect(task('review').getByText('It reads whole conversations.')).toBeTruthy();
    expect(task('session_title').getByText('local')).toBeTruthy();
  });

  it('gives a background task a cloud provider only after the owner agrees to what is sent', async () => {
    const editor = within(await open());
    fireEvent.click(screen.getByRole('button', { name: 'Change Conversation titles' }));
    fireEvent.change(editor.getByLabelText('Provider'), { target: { value: 'anthropic' } });
    expect(editor.getByLabelText('Model').placeholder).toBe('default: claude-haiku-4-5');
    expect(editor.getByText('EGRESS')).toBeTruthy();
    expect(editor.getByRole('button', { name: 'Save' }).disabled).toBe(true);
    fireEvent.click(editor.getByRole('checkbox', { name: /I agree to send this to Anthropic Claude: The first message/ }));
    hub.answer = () => {
      hub.aux = { ...hub.aux, tasks: hub.aux.tasks.map((r) => r.task === 'session_title'
        ? auxRow('session_title', { provider: 'anthropic', model: 'claude-haiku-4-5', egress: true, auto: false, provider_default: true, source: 'profile' }) : r) };
      return [200, hub.aux];
    };
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved · Conversation titles');
    expect(hub.writes).toEqual([{ method: 'PUT', path: '/api/model/auxiliary', body: {
      revision: 'a'.repeat(64), task: 'session_title', provider: 'anthropic', model: '', acknowledge_egress: true } }]);
    expect(task('session_title').getByText('EGRESS')).toBeTruthy();
    expect(within(screen.getByRole('article', { name: 'claude-haiku-4-5' })).getByText('Conversation titles', { selector: 'span' })).toBeTruthy();
  });

  it('offers no cloud for a task that stays on this machine', async () => {
    const editor = within(await open());
    fireEvent.click(screen.getByRole('button', { name: 'Change Background review' }));
    expect([...editor.getByLabelText('Provider').options].map((o) => o.value)).toEqual(['local']);
  });

  it('says that the environment decides image reading, and never reports it as changed', async () => {
    hub.aux.tasks[3] = auxRow('vision', { provider: 'openrouter', model: 'google/gemini-2.5-pro', egress: true, auto: false,
      local: null, source: 'environment', by_environment: true, saved: false });
    const editor = within(await open());
    expect(screen.getByRole('button', { name: 'Change Reading images' }).disabled).toBe(true);
    expect(task('vision').getByText(/The environment decides who reads images/)).toBeTruthy();
    fireEvent.change(editor.getByLabelText('Role'), { target: { value: 'vision' } });
    expect(editor.getByRole('note').textContent).toMatch(/Change it there and restart the hub/);
    expect(editor.getByRole('button', { name: 'Save' }).disabled).toBe(true);
    expect(hub.writes).toEqual([]);
    expect(screen.queryByText(/^Saved/)).toBeNull();
  });

  it('removes a saved image choice the environment overrides, and says images still go where it says', async () => {
    const row = { provider: 'openrouter', model: 'google/gemini-2.5-pro', egress: true, auto: false, local: null,
      source: 'environment', by_environment: true, saved: true, hold: 'environment', hold_text: 'The environment decides.' };
    hub.aux.tasks[3] = auxRow('vision', row);
    const editor = within(await open());
    fireEvent.change(editor.getByLabelText('Role'), { target: { value: 'vision' } });
    hub.answer = () => {
      hub.aux = { ...hub.aux, tasks: hub.aux.tasks.map((r) => r.task === 'vision' ? auxRow('vision', { ...row, saved: false, hold: null, hold_text: '' }) : r) };
      return [200, hub.aux];
    };
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    const said = await screen.findByText(/^Saved choice removed · The environment decides who reads images/);
    expect(said.textContent).not.toContain('Saved · ');
    expect(hub.writes.map((w) => [w.path, w.body.provider])).toEqual([['/api/model/auxiliary', null]]);
    expect(task('vision').getByText('EGRESS')).toBeTruthy();
  });

  it('assigns a local model to a task, and brings a cloud task home first', async () => {
    hub.aux.tasks[0] = auxRow('session_title', { provider: 'anthropic', model: 'claude-haiku-4-5', egress: true, provider_default: true, source: 'profile' });
    const editor = within(await open());
    fireEvent.change(editor.getByLabelText('Role'), { target: { value: 'session_title' } });
    fireEvent.change(editor.getByLabelText('Model'), { target: { value: 'qwen3:8b' } });
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved · Conversation titles');
    expect(hub.writes.map((w) => [w.path, w.body.provider, w.body.model])).toEqual([
      ['/api/model/auxiliary', null, ''], ['/api/admin/task-models', undefined, 'qwen3:8b']]);
    expect(hub.writes[1].body.revision).toBe('b'.repeat(64));
  });

  it('names the server of a model the chat’s own server does not have, and shows where a task failed', async () => {
    hub.taskModels.provider = 'lm-studio';
    hub.aux.tasks[2].failures = [{ provider: 'ollama', model: 'gemma', place: 'http://127.0.0.1:11434', reason: 'HTTP 503', at: 1766600000 }];
    const editor = within(await open());
    expect(screen.getByTestId('aux-review').textContent).toContain('ollama/gemma @ http://127.0.0.1:11434 · HTTP 503');
    fireEvent.change(editor.getByLabelText('Role'), { target: { value: 'session_title' } });
    fireEvent.change(editor.getByLabelText('Model'), { target: { value: 'qwen3:8b' } });
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved · Conversation titles');
    expect(hub.writes.map((w) => [w.path, w.body.provider, w.body.model])).toEqual([['/api/admin/task-models', 'ollama', 'qwen3:8b']]);
  });

  it('warns before an expensive main model and stores it only with the owner’s word', async () => {
    const editor = within(await open());
    fireEvent.click(screen.getByRole('button', { name: 'Change main Claude' }));
    fireEvent.change(editor.getByLabelText('Model'), { target: { value: 'claude-opus-x' } });
    hub.answer = ({ body }) => (body.confirm_expensive ? [200, { updated: 1 }] : [409, { error: 'selection_guard', needs: ['confirm_expensive'],
      guards: [{ guard: 'cost', needs: 'confirm_expensive', setting: 'llm.claude_model', provider: 'anthropic', model: 'claude-opus-x', message: 'claude-opus-x costs $75/M output' }] }]);
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    const ask = within(await screen.findByRole('alertdialog'));
    expect(ask.getByText(/costs \$75\/M output/)).toBeTruthy();
    expect(hub.writes).toHaveLength(1);
    const typed = ask.queryByRole('textbox');
    if (typed) fireEvent.change(typed, { target: { value: 'claude-opus-x' } });
    fireEvent.click(ask.getByRole('button', { name: /choose it anyway/ }));
    await waitFor(() => expect(hub.writes).toHaveLength(2));
    expect(hub.writes[1]).toEqual({ method: 'PUT', path: '/api/admin/settings/llm', body: { values: { claude_model: 'claude-opus-x' }, confirm_expensive: true } });
  });

  it('switches the local main model on the backend that has it', async () => {
    const editor = within(await open());
    fireEvent.change(editor.getByLabelText('Model'), { target: { value: 'qwen3:8b' } });
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved · main model');
    expect(hub.writes).toEqual([{ method: 'POST', path: '/api/models/local/switch', body: { model: 'qwen3:8b', provider: 'ollama' } }]);
  });

  it('fills the editor from a card’s “Use as” menu and stores nothing by itself', async () => {
    const editor = within(await open());
    fireEvent.change(screen.getByRole('combobox', { name: 'Use as · claude-sonnet-5' }), { target: { value: 'compression' } });
    expect(editor.getByLabelText('Role').value).toBe('compression');
    expect(editor.getByLabelText('Provider').value).toBe('anthropic');
    expect(editor.getByLabelText('Model').value).toBe('claude-sonnet-5');
    const menu = [...screen.getByRole('combobox', { name: 'Use as · claude-sonnet-5' }).options].map((o) => o.value);
    expect(menu).not.toContain('review');           // a cloud model is not offered a local-only task
    expect(hub.writes).toEqual([]);
  });

  it('edits an ensemble: its members, aggregator and temperature come back as they were', async () => {
    await open();
    fireEvent.click(await screen.findByRole('button', { name: 'edit council' }));
    expect(screen.getByLabelText('temperature').value).toBe('0.9');
    fireEvent.change(screen.getByRole('combobox', { name: 'Use as · claude-sonnet-5' }), { target: { value: 'ensemble:proposer' } });
    fireEvent.change(screen.getByRole('combobox', { name: 'Use as · gemma' }), { target: { value: 'ensemble:aggregator' } });
    expect(hub.writes).toEqual([]);
    fireEvent.click(screen.getByText('save preset'));
    await screen.findByText('saved moa:council');
    expect(hub.writes).toEqual([{ method: 'PUT', path: '/api/llm/moa/presets/council', body: {
      proposers: ['local', 'gemini:gemini-2.5-flash', 'claude:claude-sonnet-5'], aggregator: 'gemma',
      description: 'two views', min_quorum: 1, timeout_s: 30, temperature: 0.9,
      max_seconds: 0, max_output_tokens: 0, max_cost_usd: 0 } }]);      // H419: no budget set, so none is added
  });

  it('reads the choices again when the window gets the focus back', async () => {
    await open();
    const before = hub.reads;
    hub.aux = { ...hub.aux, tasks: hub.aux.tasks.map((r) => r.task === 'compression'
      ? auxRow('compression', { provider: 'gemini', model: 'gemini-2.5-flash-lite', egress: true, source: 'profile', hold: 'data_ack', hold_text: 'Acknowledge this provider first.' }) : r) };
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    await waitFor(() => expect(task('compression').getByText('EGRESS')).toBeTruthy());
    expect(hub.reads).toBe(before + 1);
    expect(task('compression').getByText('Not used now · Acknowledge this provider first.')).toBeTruthy();
  });

  it('says so and reads again when a choice changed elsewhere', async () => {
    const editor = within(await open());
    fireEvent.change(editor.getByLabelText('Role'), { target: { value: 'session_title' } });
    fireEvent.change(editor.getByLabelText('Provider'), { target: { value: 'anthropic' } });
    fireEvent.click(editor.getByRole('checkbox'));
    hub.answer = () => [409, { error: 'review_auxiliary_routes' }];
    const before = hub.reads;
    fireEvent.click(editor.getByRole('button', { name: 'Save' }));
    await screen.findByText(/Choices changed elsewhere/);
    await waitFor(() => expect(hub.reads).toBe(before + 1));
  });

  it('is written in Romanian when the hub is', async () => {
    document.documentElement.lang = 'ro';
    render(<ModelPanel />);
    await screen.findByRole('group', { name: 'Atribuie un model' });
    expect(screen.getByText('Titluri de conversații', { selector: 'strong' })).toBeTruthy();
  });

  it('guesses a provider and names it for an ensemble', () => {
    const local = [{ provider: 'ollama', id: 'gemma', available: true }];
    expect(['gemma', 'claude-x', 'gemini-x', 'gpt-4.1', 'unknown'].map((m) => guessProvider(m, local)))
      .toEqual(['local', 'anthropic', 'gemini', 'openai-responses', 'local']);
    expect(memberSpec('anthropic', 'claude-x')).toBe('claude:claude-x');
    expect(memberSpec('local', 'gemma')).toBe('gemma');
  });
});
