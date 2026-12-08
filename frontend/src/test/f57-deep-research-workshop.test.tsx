import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { WorkshopDeepResearch } from '../workshop-studio/WorkshopDeepResearch';
import type { WorkshopBoard } from '../workshop-studio/types';

const SAMPLE_BOARD: WorkshopBoard = {
  id: 'brd-f57',
  title: 'Research Workbench',
  goal: 'Verify local quotes',
  instructions: '',
  style_preset: 'architect',
  context_refs: [],
  cards: [],
  links: [],
  created_at: 1700000000,
  updated_at: 1700000000,
};

beforeEach(() => {
  localStorage.setItem('hud.user_token', 'user-f57');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe('F57 WorkshopDeepResearch quote-verified report builder', () => {
  it('builds a quote-verified report, renders exact/normalized/unverified badges, and imports onto board', async () => {
    const calls: { method: string; url: string; body: any }[] = [];
    const onImported = vi.fn();

    const sampleReport = {
      report_id: 'rep-001122334455',
      question: 'Evaluate local-first quote grounding',
      subqueries: [
        'Evaluate local-first quote grounding: primary architecture & evidence',
        'Evaluate local-first quote grounding: verification, risks & actionable next steps',
      ],
      citations: [
        {
          citation_id: 'cit-01',
          section: 'Architecture',
          statement: 'Exact quote match',
          source_id: 'src-' + 'a'.repeat(32),
          source_sha256: 'b'.repeat(64),
          source_label: 'Spec A',
          quote: 'SQLite FTS5 runs locally.',
          status: 'exact_match',
          start_offset: 0,
          end_offset: 25,
          start_line: 1,
          end_line: 1,
          matched_text: 'SQLite FTS5 runs locally.',
        },
        {
          citation_id: 'cit-02',
          section: 'Normalization',
          statement: 'Normalized whitespace quote',
          source_id: 'src-' + 'a'.repeat(32),
          source_sha256: 'b'.repeat(64),
          source_label: 'Spec A',
          quote: 'Action kernel gates mutations',
          status: 'normalized_match',
          start_offset: 26,
          end_offset: 56,
          start_line: 2,
          end_line: 2,
          matched_text: 'Action Kernel gates mutations.',
        },
        {
          citation_id: 'cit-03',
          section: 'Audit',
          statement: 'Flagged hallucination',
          source_id: 'src-' + 'a'.repeat(32),
          source_sha256: 'b'.repeat(64),
          source_label: 'Spec A',
          quote: 'Silent cloud upload enabled.',
          status: 'unverified_quote',
          start_offset: null,
          end_offset: null,
          start_line: null,
          end_line: null,
          matched_text: '',
        },
      ],
      grounding_summary: {
        total_citations: 3,
        exact_match_count: 1,
        normalized_match_count: 1,
        unverified_quote_count: 1,
        verified_ratio: 0.6667,
      },
      sources: [],
      markdown: '# Evaluate local-first quote grounding',
      created_at: 1733550000,
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({ method, url, body });

        if (method === 'GET' && url.includes('/api/research/reports?')) {
          return new Response(JSON.stringify({ ok: true, reports: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (method === 'POST' && url.endsWith('/api/research/reports')) {
          return new Response(JSON.stringify({ ok: true, report: sampleReport }), {
            status: 201,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (method === 'POST' && url.endsWith('/api/research/reports/rep-001122334455/to-workshop')) {
          return new Response(
            JSON.stringify({
              ok: true,
              report_id: 'rep-001122334455',
              card: {
                id: 'card-rep1',
                kind: 'markdown',
                title: 'Deep Research',
                col_span: 2,
                pinned: false,
                versions: [{ version: 1, content: sampleReport.markdown, author: 'research', summary: 'init', created_at: 1 }],
                comments: [],
              },
              verified_citations_attached: 2,
            }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response(JSON.stringify({ ok: true, report: sampleReport }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );

    render(<WorkshopDeepResearch board={SAMPLE_BOARD} lang="en" onImported={onImported} />);

    fireEvent.change(screen.getByRole('textbox', { name: 'Research question' }), {
      target: { value: 'Evaluate local-first quote grounding' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: 'Local source text' }), {
      target: { value: 'SQLite FTS5 runs locally.\nAction Kernel gates mutations.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Build verified report' }));

    expect(await screen.findByText(/\[Verified quote\]/)).toBeTruthy();
    expect(screen.getByText(/\[Normalized match\]/)).toBeTruthy();
    expect(screen.getByText(/\[Unverified\]/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Import to board' }));
    await waitFor(() => expect(onImported).toHaveBeenCalledWith('brd-f57'));
    expect(
      calls.some(
        (c) =>
          c.method === 'POST' &&
          c.url.endsWith('/api/research/reports/rep-001122334455/to-workshop'),
      ),
    ).toBe(true);
  });

  it('renders Romanian Deep Research labels with comma-below diacritics', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ ok: true, reports: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );

    render(<WorkshopDeepResearch board={SAMPLE_BOARD} lang="ro" />);
    expect(await screen.findByText('Cercetare aprofundată cu citate verificate')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Construiește raport verificat' })).toBeTruthy();
  });
});
