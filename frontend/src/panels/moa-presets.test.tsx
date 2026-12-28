// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MoaPresetsPanel } from './moa-presets';

const samplePreset = {
  name: 'council',
  model_id: 'moa:council',
  description: 'Local fast + deep synthesis',
  proposers: ['local', 'local-deep'],
  aggregator: 'local-deep',
  min_quorum: 2,
  timeout_s: 45,
  temperature: 0.6,
  pure_local: true,
};

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('MoaPresetsPanel (H032)', () => {
  it('lists presets, saves, activates, runs synthesis, clears active, and deletes', async () => {
    let presets = [];
    let active = null;
    const calls: Array<[string, string]> = [];

    global.fetch = vi.fn(async (url, init = {}) => {
      const u = String(url);
      const method = (init.method || 'GET').toUpperCase();
      calls.push([method, u]);

      if (method === 'GET' && u.endsWith('/api/llm/moa/presets')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ presets, active, recent_runs: [] }),
        };
      }
      if (method === 'PUT' && u.endsWith('/api/llm/moa/presets/council')) {
        presets = [samplePreset];
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, preset: samplePreset }),
        };
      }
      if (method === 'POST' && u.endsWith('/api/llm/moa/active')) {
        const body = JSON.parse(init.body || '{}');
        active = body.name || null;
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, active }),
        };
      }
      if (method === 'POST' && u.endsWith('/api/llm/moa/run')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            model: 'moa:council',
            route: 'local-moa',
            answer: 'Synthesized committee response',
            telemetry: {
              ts: 1,
              preset: 'council',
              agent: 'jarvis',
              ok: true,
              quorum_met: true,
              succeeded: 2,
              min_quorum: 2,
              total_proposers: 2,
              proposer_wall_ms: 82,
              sum_proposer_ms: 160,
              parallel_speedup: 1.95,
              total_ms: 110,
              proposers: [],
            },
          }),
        };
      }
      if (method === 'DELETE' && u.endsWith('/api/llm/moa/presets/council')) {
        presets = [];
        active = null;
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, deleted: 'council', active: null }),
        };
      }
      return { ok: false, status: 404, json: async () => ({ error: 'not_found' }) };
    });

    render(<MoaPresetsPanel />);
    await screen.findByText(/no MoA presets configured yet/);

    fireEvent.change(screen.getByLabelText('preset name'), { target: { value: 'council' } });
    fireEvent.change(screen.getByLabelText('proposer specs'), { target: { value: 'local,local-deep' } });
    fireEvent.change(screen.getByLabelText('aggregator spec'), { target: { value: 'local-deep' } });
    fireEvent.click(screen.getByText('save preset'));

    await screen.findByText('saved moa:council');
    expect(screen.getByText('moa:council')).toBeTruthy();
    // Contract §5: a status line is words (the interface face); the preset's model id keeps mono.
    expect(screen.getByText('saved moa:council').style.fontFamily).toBe('');
    expect(screen.getByText('moa:council').style.fontFamily).toBe('var(--font-mono)');

    fireEvent.click(screen.getByText('activate council'));
    await screen.findByText('activated moa:council');
    expect(screen.getByText('global active committee: moa:council').style.fontFamily).toBe('');

    fireEvent.change(screen.getByLabelText('committee prompt'), { target: { value: 'Compare RAID-1 vs ZFS mirror' } });
    fireEvent.click(screen.getByText('run committee'));
    await screen.findByText('Synthesized committee response');
    expect(screen.getByText(/speedup 1.95x/)).toBeTruthy();
    // The committee's answer is words; the quorum telemetry is figures and keeps mono.
    expect(screen.getByText('Synthesized committee response').style.fontFamily).toBe('');
    expect(screen.getByText(/speedup 1.95x/).style.fontFamily).toBe('var(--font-mono)');

    fireEvent.click(screen.getByText('clear active'));
    await screen.findByText('cleared active MoA preset');

    fireEvent.click(screen.getByText('delete council'));
    await screen.findByText('deleted moa:council');

    await waitFor(() => {
      expect(calls.some(([m, u]) => m === 'PUT' && u.endsWith('/api/llm/moa/presets/council'))).toBe(true);
      expect(calls.some(([m, u]) => m === 'POST' && u.endsWith('/api/llm/moa/active'))).toBe(true);
      expect(calls.some(([m, u]) => m === 'POST' && u.endsWith('/api/llm/moa/run'))).toBe(true);
      expect(calls.some(([m, u]) => m === 'DELETE' && u.endsWith('/api/llm/moa/presets/council'))).toBe(true);
    });
  });

  it('shows what each model did and cost and where they differ, and saves the preset\'s own rules (H599)', async () => {
    const saved: any[] = [];
    const run = {
      ts: 1, preset: 'council', agent: 'jarvis', ok: true, quorum_met: true, succeeded: 1, min_quorum: 1, total_proposers: 3,
      proposer_wall_ms: 1200, sum_proposer_ms: 1200, parallel_speedup: 1, total_ms: 2500, cost_usd: null,
      budget: { max_seconds: 90, max_output_tokens: 4000, max_cost_usd: 0.05, seconds: 2.5, output_tokens: 2081, output_basis: 'up to', cost_usd: 0.0203 },
      proposers: [
        { mark: 1, spec: 'lm-studio:a', model: 'a', route: 'local', ok: true, latency_ms: 1200, tokens_est: 7, asked: true, input_tokens: 1000, output_tokens: 7, cost_usd: 0 },
        { mark: 2, spec: 'gemini', model: 'g', route: 'cloud', ok: false, latency_ms: 2000, tokens_est: 0, reason: 'timeout', why: 'no answer within 2 s', asked: true, input_tokens: null, output_tokens: null, cost_usd: null },
        { mark: 3, spec: 'claude', model: 'c', route: 'claude', ok: true, latency_ms: 900, tokens_est: 0, asked: true, input_tokens: 10, output_tokens: 20, cost_usd: 0.0123 },
      ],
      aggregator: { spec: 'local', model: 'l', latency_ms: 1300, asked: true, input_tokens: 5, output_tokens: 6, cost_usd: 0 },
    };
    global.fetch = vi.fn(async (url, init = {}) => {
      const method = (init.method || 'GET').toUpperCase();
      if (method === 'PUT') saved.push(JSON.parse(init.body));
      const body = method === 'POST' ? {
        ok: true, model: 'moa:council', route: 'hybrid-moa', answer: 'Tea.', telemetry: run,
        said: [{ mark: 1, spec: 'lm-studio:a', model: 'a', text: 'coffee, I think' }],
        differences: [{ text: 'Drink: [M1] says coffee, [M3] says tea.', cites: [1, 3] }],
      } : { ok: true, presets: [{ ...samplePreset, local_only: true, proposer_max_tokens: 256, redact_proposals: true, max_seconds: 90, max_output_tokens: 4000, max_cost_usd: 0.05 }], active: null, recent_runs: [run] };
      return { ok: true, status: 200, json: async () => body };
    });
    render(<MoaPresetsPanel />);
    fireEvent.click(await screen.findByText('edit council'));
    expect(screen.getByLabelText('proposer token limit').value).toBe('256');
    expect(screen.getByLabelText(/only models on this computer/).checked).toBe(true);
    expect(screen.getByText(/budget 90 s, 4,000 tokens, \$0.05/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('budget dollars'), { target: { value: 'much' } });
    fireEvent.click(screen.getByText('save preset'));
    await screen.findByText('a budget is a number, and 0 is no limit');
    expect(saved).toEqual([]);
    fireEvent.change(screen.getByLabelText('budget dollars'), { target: { value: '0.02' } });
    fireEvent.click(screen.getByLabelText(/hide secrets and personal data/));
    fireEvent.click(screen.getByText('save preset'));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]).toMatchObject({ local_only: true, proposer_max_tokens: 256, max_seconds: 90, max_output_tokens: 4000, max_cost_usd: 0.02 });
    expect(saved[0]).not.toHaveProperty('redact_proposals');

    fireEvent.change(screen.getByLabelText('committee prompt'), { target: { value: 'tea or coffee?' } });
    await waitFor(() => expect(screen.getByText('run committee').disabled).toBe(false));
    fireEvent.click(screen.getByText('run committee'));
    await screen.findByText('Tea.');
    const rows = [...screen.getByLabelText('models of this answer').querySelectorAll('li')].map((row) => row.textContent);
    expect(rows).toEqual([
      'M1 · lm-studio:a · 1.2 s · 1,000 in, 7 out · no charge',
      'M2 · gemini · no answer within 2 s · tokens unknown · cost unknown',
      'M3 · claude · 0.9 s · 10 in, 20 out · $0.0123',
      'writer · local · 1.3 s · 5 in, 6 out · no charge',
      'together · 2.5 s · cost unknown',
      'budget · 2.5 s of 90 s · up to 2,081 of 4,000 output tokens · up to $0.0203 of $0.05',
    ]);
    expect(screen.getByText('Drink: [M1] says coffee, [M3] says tea.')).toBeTruthy();
    expect(screen.getByText('coffee, I think')).toBeTruthy();
  });
});
