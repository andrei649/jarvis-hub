/* Which model answers now: under each agent, and what "set default" on a local model sets. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { LMStudioPanel } from '../gap';
import { AgentsMode } from '../modes';

const answer = (body: unknown) => Promise.resolve({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) });

beforeEach(() => {
  globalThis.fetch = vi.fn((url: string) => answer(String(url).includes('/api/models/local')
    ? { models: [{ id: 'qwen3:8b', provider: 'ollama', available: true, configured: false, resident: false, controls: { can_configure: true } }] }
    : { agents: [] })) as unknown as typeof fetch;
});

const agent = (id: string, more: object) => ({ id, name: id, tier: 'CNS', role: 'x', status: 'idle', model: 'the-shipped-model', ...more });

describe('the Agents page', () => {
  it('shows the model that answers now, a dash when none can, and never the shipped list for a live hub', () => {
    const { container } = render(<AgentsMode t={{ roster: 'Roster' }} onOpen={() => {}} agents={[
      agent('friday', { answers: { provider: 'lm-studio', model: 'qwen3-8b', local: true } }),
      agent('vision', { answers: { provider: 'anthropic', model: 'claude-haiku-4-5', local: false } }),
      agent('athena', { answers: null }),
      agent('sample', {}),
    ]} />);
    const shown = [...container.querySelectorAll('.acard')].map((card) => card.querySelector('.ameta .am'));
    expect(shown.map((tag) => tag?.textContent)).toEqual(['qwen3-8b', 'claude-haiku-4-5', '\u2014', 'the-shipped-model']);
    expect(shown[0]?.className).toContain('local');
    expect(shown[1]?.className).toContain('cloud');
    expect(shown[1]?.getAttribute('title')).toBe('anthropic: claude-haiku-4-5');
  });
});

describe('Local models', () => {
  it('says what "set default" sets, and how to let Nerva choose the server again', async () => {
    render(<LMStudioPanel />);
    const said = (await screen.findByTestId('set-default-scope')).textContent;
    expect(screen.getByRole('button', { name: 'set default' })).toBeTruthy();
    expect(said).toContain('the model, and its server as the main one');
    expect(said).toContain('nerva config set llm.backend_type auto');
  });
});
