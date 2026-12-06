import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AppearanceProvider, type AppearanceApi } from '../theme/appearance-context';
import { BoardSwitcher } from '../panels/kanban/board-switcher';
import { NewTaskDialog } from '../panels/kanban/board';
import { TaskDrawer } from '../panels/kanban/drawer';
import * as kanbanApi from '../panels/kanban/api';
import { worksheet } from '../workshop-studio/worksheet';
import { parseFlowchart, SvgDiagramRenderer } from '../workshop-studio/SvgDiagramRenderer';
import { OfficeFileEditor } from '../workshop-studio/OfficeFileEditor';
import { WorkshopCalculator } from '../workshop-studio/WorkshopCalculator';
import { I18nProvider } from '../workspace/i18n';
import { WorkshopPublicationsPage } from '../workspace/pages/WorkshopPublications';

function makeAppearance(lang: string): AppearanceApi {
  return {
    preferences: { lang, look: 'ledger', scheme: 'dark', density: 'comfortable', motion: 'normal', typeface: 'default' },
    setPreference: vi.fn(),
    status: 'idle',
    error: '',
    retry: vi.fn(),
    motion: 'normal',
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('F49 Kanban TSX localization across dialogs and drawer', () => {
  it('renders BoardSwitcher, NewTaskDialog, and TaskDrawer in Romanian when lang="ro"', async () => {
    vi.spyOn(kanbanApi, 'fetchTask').mockResolvedValue({
      task: {
        id: 't_42',
        title: 'Audit OCR',
        body: 'Detalii sarcină',
        status: 'done',
        result: 'Rezultat validat',
        created_by: 'owner',
        created_at: 1700000000,
      },
      comments: [],
      events: [],
      runs: [],
      links: { parents: [], children: [] },
      attachments: [],
    } as any);
    vi.spyOn(kanbanApi, 'fetchHomeChannels').mockResolvedValue({ channels: [], subscribed: [] });

    render(
      <AppearanceProvider value={makeAppearance('ro')}>
        <BoardSwitcher
          boards={[{ slug: 'alpha', name: 'Alpha', project_id: null, default_workspace_kind: 'scratch' }]}
          current="alpha"
          projects={[]}
          onSwitch={vi.fn()}
          onRefresh={async () => {}}
          onError={vi.fn()}
        />
        <NewTaskDialog
          target="triage"
          slug="alpha"
          profiles={[]}
          orchestration={null}
          parents={[]}
          onClose={vi.fn()}
          onCreated={vi.fn()}
        />
        <TaskDrawer
          slug="alpha"
          id="t_42"
          columns={['triage', 'ready', 'done']}
          profiles={[]}
          onOpen={vi.fn()}
          onClose={vi.fn()}
          onChanged={vi.fn()}
          onDiscussResult={vi.fn()}
        />
      </AppearanceProvider>,
    );

    expect(screen.getByRole('button', { name: 'Setări panou' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Mai multe acțiuni pentru panou' }));
    expect(screen.getByRole('button', { name: 'Setează panoul activ' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Exportă panoul' })).toBeTruthy();

    expect(screen.getByRole('dialog', { name: 'Sarcină nouă' })).toBeTruthy();
    expect(screen.getByText('Suprascrieri model')).toBeTruthy();

    expect(await screen.findByRole('dialog', { name: 'Detalii sarcină' })).toBeTruthy();
    expect(await screen.findByRole('button', { name: 'Discută rezultatul în Chat' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Istoric worker' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Controale worker' })).toBeTruthy();
  });
});

describe('F49 Visual Workshop formulas, Mermaid & Calculator S-004', () => {
  it('evaluates MIN, MAX, COUNT, COUNTA, ROUND, and multi-argument SUM/AVERAGE formulas', () => {
    const sheet = worksheet(
      ['Label', 'Amount', 'Summary'],
      [
        ['Item A', 10.456, '=ROUND(B2, 2)'],
        ['Item B', 25.2, '=MIN(B2:B4, 5)'],
        ['Item C', 14.344, '=MAX(B2:B4)'],
        ['BlankNote', '', '=COUNT(B2:B5)'],
        ['Total', '=SUM(B2:B4, 10)', '=COUNTA(A2:B5)'],
      ],
      true,
    );
    expect(sheet).not.toBeNull();
    expect(sheet!.rows[0].Summary).toBe(10.46);
    expect(sheet!.rows[1].Summary).toBe(5);
    expect(sheet!.rows[2].Summary).toBe(25.2);
    expect(sheet!.rows[3].Summary).toBe(3);
    expect(sheet!.rows[4].Amount).toBe(60);
    expect(sheet!.rows[4].Summary).toBe(7);
  });

  it('expands & multi-node Mermaid edges and reverses rank order on BT and RL', () => {
    const parsed = parseFlowchart('flowchart RL\nA[Web] & B[CLI] --> C{Gate} --> D[Core]\n');
    expect(parsed.direction).toBe('LR');
    expect(parsed.reverse).toBe(true);
    expect(parsed.edges.map((e) => `${e.from}->${e.to}`)).toEqual([
      'A->C',
      'B->C',
      'C->D',
    ]);

    const { container } = render(
      <SvgDiagramRenderer
        lang="ro"
        source={'flowchart BT\ndirection BT\nStart[Pornire] --> End[Final]\n'}
      />,
    );
    const groups = container.querySelectorAll('g[data-node-id]');
    const coords = Object.fromEntries(
      Array.from(groups).map((g) => {
        const rect = g.querySelector('rect');
        return [g.getAttribute('data-node-id'), Number(rect?.getAttribute('y') || 0)];
      }),
    );
    expect(coords.End).toBeLessThan(coords.Start);
  });

  it('shows Romanian validation copy in OfficeFileEditor and supports Reset + Copy in WorkshopCalculator (S-004)', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const { container } = render(
      <div>
        <OfficeFileEditor boardId="b-ro" lang="ro" />
        <WorkshopCalculator
          title="Buget"
          lang="ro"
          source='{"title":"Buget","calculator":{"fields":[{"id":"qty","label":"Unități","initial":10},{"id":"price","label":"Preț","initial":5}],"results":[{"id":"tot","label":"Total","op":"multiply","inputs":["qty","price"]}]}}'
          calculator={{
            fields: [
              { id: 'qty', label: 'Unități', initial: 10 },
              { id: 'price', label: 'Preț', initial: 5 },
            ],
            results: [{ id: 'tot', label: 'Total', op: 'multiply', inputs: ['qty', 'price'] }],
          }}
        />
      </div>,
    );

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const badFile = new File(['bad'], 'notes.txt', { type: 'text/plain' });
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    expect(await screen.findByText('Alege un fișier DOCX, XLSX sau PPTX de cel mult 8 MiB.')).toBeTruthy();

    expect(screen.queryByRole('button', { name: 'Restabilește valorile' })).toBeNull();
    const qtyInput = screen.getByLabelText('Unități') as HTMLInputElement;
    fireEvent.change(qtyInput, { target: { value: '20' } });
    expect(screen.getByRole('button', { name: 'Restabilește valorile' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Copiază Total' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('100'));
    expect(screen.getByText('Total copiat (100).')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Restabilește valorile' }));
    expect(qtyInput.value).toBe('10');
  });
});

describe('F49 Workspace WorkshopPublicationsPage localization and UI kit', () => {
  it('renders Romanian pluralized counts and approved download button', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      JSON.stringify({
        items: [{
          id: 9,
          title: 'Planșă Trimestrială',
          current_revision_id: 2,
          sha256: 'b'.repeat(64),
          preview: {
            card_count: 2,
            version_count: 1,
            source_manifest: Array.from({ length: 20 }, (_, idx) => ({ source_id: `s${idx}`, sha256: 'c'.repeat(64) })),
          },
        }],
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    )));

    render(
      <I18nProvider initialLocale="ro">
        <WorkshopPublicationsPage />
      </I18nProvider>,
    );

    expect(await screen.findByText('Planșă Trimestrială')).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Publicări Workshop' })).toBeTruthy();
    expect(screen.getByText(/2 carduri · 1 versiune · 20 de surse/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Descarcă copia aprobată' })).toBeTruthy();
  });
});
