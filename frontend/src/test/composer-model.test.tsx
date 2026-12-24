/* H364: the composer's model for one message. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { InputBar } from '../cockpit';
import { openComposerMenu } from '../home/talk/test-support';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../api/loaders', () => ({
  loadJarvisData: async () => ({
    agents: [{ id: 'jarvis', name: 'Jarvis', rosterSource: 'api', chat_routing: 'orchestrated', enabled: true }],
    ticker: [], tasks: [], calendar: [], heartbeat: [], weather: null, sys: null,
    live: true, serverUp: true, sources: { agents: true, tasks: false, trust: false },
    llm: { state: 'unknown', model: null, residents: [] }, trust: { mic: 'on', strict_local: false },
  }),
  createLatestRefreshRunner: ({ loadData, commitData }: any) => ({ refresh: async () => commitData(await loadData()), stop: () => {} }),
}));

const LABEL = 'Model for this message only';
const PRO = { context_tokens: 1048576, vision: true, tools: true, efforts: ['low', 'medium', 'high'], input_usd: 1.25, output_usd: 10, price_checked: '2026-08-18' };
const requests: Array<{ path: string; body?: any }> = [];
let refuse = '';
let cloudProblem = '';
let committees: any[] | undefined;
const event = (payload: unknown) => `data: ${JSON.stringify(payload)}\n\n`;
beforeEach(() => {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1');
  history.replaceState(null, '', '/v2/chat');
  requests.length = 0; refuse = ''; cloudProblem = ''; committees = undefined;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    const body = init?.body ? JSON.parse(init.body) : undefined;
    requests.push({ path: String(path), body });
    if (String(path).endsWith('/api/chat/models')) return Response.json({
      local: [{ provider: 'ollama', model: 'qwen3:8b', about: {} }],
      cloud: [{ provider: 'gemini', name: 'Google Gemini', problem: cloudProblem, models: [{ model: 'gemini-2.5-pro', about: PRO }] }], committees });
    if (String(path).endsWith('/chat/stream')) {
      if (refuse) return Response.json({ error: 'message_model_unavailable', detail: refuse }, { status: 409 });
      return new Response(event({ type: 'start', agent: body.agent }) + event({ type: 'end', agent: body.agent, text: 'Done', session_id: 'session-a', session_instance: 'first-instance' }),
        { headers: { 'Content-Type': 'text/event-stream' } });
    }
    return Response.json({});
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const sent = () => requests.filter(request => request.path.endsWith('/chat/stream')).map(request => request.body);
const draft = () => document.querySelector<HTMLTextAreaElement>('[data-composer="1"]')!;
async function choose(model: string) {
  render(<App />);
  await screen.findByRole('combobox', { name: 'To' });
  openComposerMenu('options');
  const picker = await screen.findByRole('combobox', { name: LABEL });
  const option = await within(picker).findByRole<HTMLOptionElement>('option', { name: model });
  fireEvent.change(picker, { target: { value: option.value } });
  return picker;
}
const write = (text: string) => { fireEvent.change(draft(), { target: { value: text } }); fireEvent.keyDown(draft(), { key: 'Enter' }); };

it('sends the chosen model with one message and nothing with the next', async () => {
  await choose('gemini-2.5-pro');
  expect(screen.getByText(/\$1\.25 in, \$10 out per million tokens · context 1,048,576 · images yes · tools yes · effort low\/medium\/high/)).toBeTruthy();
  expect(document.querySelector('[data-turn-model]')?.textContent).toContain('This message only: gemini · gemini-2.5-pro');
  write('with the big one');
  await waitFor(() => expect(sent()).toHaveLength(1));
  expect(sent()[0]).toMatchObject({ message: 'with the big one', provider: 'gemini', model: 'gemini-2.5-pro' });
  await waitFor(() => expect(document.querySelector('[data-turn-model]')).toBeNull());
  expect(draft().value).toBe('');
  await new Promise(done => setTimeout(done, 20));
  write('and the usual one');
  await waitFor(() => expect(sent()).toHaveLength(2));
  expect(sent()[1]).not.toHaveProperty('model');
  expect(sent()[1]).not.toHaveProperty('provider');
});

it('keeps the draft and the choice, and says why, when the hub refuses the model', async () => {
  refuse = 'Ollama is not running, so its models cannot be checked. Nothing was sent.';
  await choose('qwen3:8b');
  write('for the local one');
  expect((await screen.findAllByText(/Ollama is not running, so its models cannot be checked/)).length).toBeGreaterThan(0);
  expect(draft().value).toBe('for the local one');
  expect(document.querySelector('[data-turn-model]')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Drop the chosen model' }));
  refuse = '';
  await new Promise(done => setTimeout(done, 20));
  fireEvent.keyDown(draft(), { key: 'Enter' });
  await waitFor(() => expect(sent()).toHaveLength(2));
  expect(sent()[1]).not.toHaveProperty('model');
});

it('says why a cloud model cannot be chosen, and never offers it', async () => {
  cloudProblem = 'chat may not choose a cloud model while the admin setting llm.chat_cloud_models is off';
  const picker = await choose('qwen3:8b');
  expect(within(picker).getByRole('group', { name: 'Google Gemini' })).toHaveProperty('disabled', true);
  expect(screen.getByText(/Google Gemini: chat may not choose a cloud model/)).toBeTruthy();
});

it('offers a preset of several models, says who it asks, and sends one message to it (H599)', async () => {
  committees = [
    { provider: 'moa', model: 'council', about: '', local: true, members: ['lm-studio:a', 'ollama:b', 'local'], problem: '' },
    { provider: 'moa', model: 'mixed', about: '', local: false, members: ['local', 'gemini', 'local'], problem: 'its member gemini cannot be asked: the daily limit is reached' },
  ];
  const picker = await choose('council');
  expect(screen.getByText(/lm-studio:a, ollama:b → local writes the answer; all run on the hub's local servers/)).toBeTruthy();
  expect(within(picker).getByRole('option', { name: 'mixed' })).toHaveProperty('disabled', true);
  expect(screen.getByText(/mixed: its member gemini cannot be asked: the daily limit is reached/)).toBeTruthy();
  write('tea or coffee?');
  await waitFor(() => expect(sent()).toHaveLength(1));
  expect(sent()[0]).toMatchObject({ message: 'tea or coffee?', provider: 'moa', model: 'council' });
});

it('goes with plain text only, and names the model the earlier messages would go to', async () => {
  const onSubmit = vi.fn(async (..._args: any[]) => true);
  vi.mocked(fetch).mockImplementation((async (path: string, init?: { body?: string }) => {
    requests.push({ path: String(path), body: init?.body ? JSON.parse(init.body) : undefined });
    if (String(path).endsWith('/cloud-history/preview')) return Response.json({ session_id: 'one', agent: 'jarvis', provider: 'gemini', model: 'gemini-2.5-pro', revision: 'a'.repeat(64) });
    return Response.json({ local: [], cloud: [{ provider: 'gemini', name: 'Google Gemini', problem: '', models: [{ model: 'gemini-2.5-pro', about: null }] }] });
  }) as any);
  render(<InputBar selectedTurn agent="jarvis" sessionId="one" onSubmit={onSubmit} agents={[{ id: 'jarvis', rosterSource: 'api' }]} />);
  openComposerMenu('options');
  const picker = await screen.findByRole('combobox', { name: LABEL });
  fireEvent.change(picker, { target: { value: (await within(picker).findByRole<HTMLOptionElement>('option', { name: 'gemini-2.5-pro' })).value } });
  fireEvent.change(draft(), { target: { value: 'next' } });
  fireEvent.click(screen.getByRole('button', { name: 'Make editable Blender model' }));
  expect(screen.getByText(/A model for one message goes with plain text only/)).toBeTruthy();
  fireEvent.keyDown(draft(), { key: 'Enter' });
  expect(onSubmit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Make editable Blender model' }));

  fireEvent.click(screen.getByRole('button', { name: 'Review earlier turns' }));
  const dialog = await screen.findByRole('dialog', { name: 'Send earlier turns' });
  expect(requests.find(request => request.path.endsWith('/cloud-history/preview'))?.body)
    .toEqual({ session_id: 'one', agent: 'jarvis', message: 'next', provider: 'gemini', model: 'gemini-2.5-pro' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Include and send' }));
  await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
  expect(onSubmit.mock.calls[0][4]).toMatchObject({ turnModel: { provider: 'gemini', model: 'gemini-2.5-pro' }, cloudHistory: { model: 'gemini-2.5-pro' } });
  await waitFor(() => expect(document.querySelector('[data-turn-model]')).toBeNull());
});
