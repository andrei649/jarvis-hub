// @ts-nocheck
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { stringProblems } from '../frame/strings';
import { WORKSHOP_STRINGS } from '../workshop-studio/strings';
import { ARTIFACTS_STRINGS } from '../pages/ArtifactsPage';
import { parseFlowchart, SvgDiagramRenderer } from '../workshop-studio/SvgDiagramRenderer';
import { parseDataset, DataChartLens } from '../workshop-studio/DataChartLens';
import { WorkshopPage } from '../pages/WorkshopPage';
import { apiGet } from '../api/client';

describe('Nerva Visual Workshop (/v2/workshop)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('has complete bilingual EN/RO strings with proper Romanian diacritics', () => {
    expect(stringProblems(WORKSHOP_STRINGS)).toEqual([]);
    expect(stringProblems(ARTIFACTS_STRINGS)).toEqual([]);
  });

  it('parses and renders pure-SVG flowcharts and handles node click anchoring', () => {
    const src = 'graph LR\n  Start[User Idea] -->|refines| Studio(Visual Board)\n  Studio --> Check{Audit}';
    const parsed = parseFlowchart(src);
    expect(parsed.direction).toBe('LR');
    expect(parsed.nodes).toHaveLength(3);
    expect(parsed.edges).toHaveLength(2);

    const onSelect = vi.fn();
    render(
      <SvgDiagramRenderer
        source={src}
        lang="en"
        commentedAnchors={new Set(['Studio'])}
        onSelectNode={onSelect}
      />,
    );
    expect(screen.getByText('User Idea')).toBeTruthy();
    fireEvent.click(screen.getByText('Visual Board'));
    expect(onSelect).toHaveBeenCalledWith('Studio', 'Visual Board');
  });

  it('parses JSON and CSV datasets and switches between SVG bar, line and table lenses', () => {
    const jsonSrc = JSON.stringify([
      { Tool: 'Nerva', Score: 96 },
      { Tool: 'Claude', Score: 86 },
    ]);
    const ds = parseDataset(jsonSrc);
    expect(ds?.numericColumns).toEqual(['Score']);

    render(<DataChartLens source={jsonSrc} lang="ro" />);
    expect(screen.getByText('Grafic bare')).toBeTruthy();
    fireEvent.click(screen.getByText('Linie trend'));
    expect(screen.getByText('96')).toBeTruthy();
    fireEvent.click(screen.getByText('Tabel'));
    expect(screen.getByText('Claude')).toBeTruthy();
  });

  it('renders WorkshopPage in demo mode and supports interactive co-creation', async () => {
    render(<WorkshopPage lang="en" demo={true} />);
    expect(screen.getByText('Visual Co-Creation Loop')).toBeTruthy();
    expect(screen.getByText('AI Workspace Capability Index')).toBeTruthy();

    const input = screen.getByLabelText('Visual AI Co-Creator');
    fireEvent.change(input, { target: { value: 'Release Roadmap Flow' } });
    fireEvent.click(screen.getByText('Co-create with AI'));
    await waitFor(() => expect(screen.getAllByText('Release Roadmap Flow').length).toBeGreaterThanOrEqual(2));
  });

  it('aborts timed-out requests when timeoutMs is specified on apiGet', async () => {
    global.fetch = vi.fn().mockImplementation((_url, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => {
        reject(new DOMException('Timed out', 'TimeoutError'));
      });
    }));

    await expect(apiGet('/api/workshop/boards', { timeoutMs: 25 })).rejects.toThrow();
  });
});
