import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';

import {useWorkshopCard} from '../composer-workshop-card';
import type {WorkshopCardRef} from '../workshop-card-ref';
import {WorkshopPage} from '../pages/WorkshopPage';
import {
  detectDiagramKind,
  parseErDiagram,
  parseMindmap,
  parseSequenceDiagram,
  parseStateDiagram,
  SvgDiagramRenderer,
} from '../workshop-studio/SvgDiagramRenderer';

beforeEach(() => {
  localStorage.setItem('hud.user_token', 'owner-f55');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

function StagedHarness({source}: {source: WorkshopCardRef}) {
  const {panel} = useWorkshopCard(source, 'frigga', 'sess-1', false);
  return <div>{panel}</div>;
}

describe('F55 Expanded Deterministic Local SVG Diagrams & Click-Node Ask in Chat', () => {
  it('renders sequenceDiagram, stateDiagram-v2, erDiagram, and mindmap with keyboard node selection and XSS safety', () => {
    const onSelect = vi.fn();

    const seqSource = [
      'sequenceDiagram',
      '  participant User as "Owner <script>alert(1)</script>"',
      '  participant Hub as Nerva Hub',
      '  User->>Hub: Submit plan',
      '  Note over User,Hub: Local SQLite CAS',
      '  Hub-->>User: Approved v2',
    ].join('\n');
    expect(detectDiagramKind(seqSource)).toBe('sequence');
    expect(parseSequenceDiagram(seqSource).messages).toHaveLength(2);
    const seqView = render(<SvgDiagramRenderer source={seqSource} lang="en" onSelectNode={onSelect} />);
    expect(screen.getByRole('group', {name: 'Workshop sequence diagram'})).toBeTruthy();
    expect(seqView.container.querySelector('script')).toBeNull();
    fireEvent.keyDown(screen.getByRole('button', {name: 'Nerva Hub'}), {key: 'Enter'});
    expect(onSelect).toHaveBeenLastCalledWith('Hub', 'Nerva Hub');
    cleanup();

    const stateSource = [
      'stateDiagram-v2',
      '  [*] --> Planned',
      '  state "Awaiting Approval" as Awaiting',
      '  Planned --> Awaiting : generate_plan',
      '  Awaiting --> [*]',
    ].join('\n');
    expect(detectDiagramKind(stateSource)).toBe('state');
    expect(parseStateDiagram(stateSource).edges).toHaveLength(3);
    const stateView = render(<SvgDiagramRenderer source={stateSource} lang="ro" onSelectNode={onSelect} />);
    expect(screen.getByRole('group', {name: 'Diagramă de stări Atelier'})).toBeTruthy();
    expect(stateView.container.querySelectorAll('[data-state-pseudo]')).toHaveLength(2);
    fireEvent.keyDown(screen.getByRole('button', {name: 'Awaiting Approval'}), {key: ' '});
    expect(onSelect).toHaveBeenLastCalledWith('Awaiting', 'Awaiting Approval');
    cleanup();

    const erSource = [
      'erDiagram',
      '  BOARD ||--o{ CARD : contains',
      '  BOARD {',
      '    string id PK',
      '    string title',
      '  }',
      '  CARD {',
      '    string card_id PK',
      '    string board_id FK',
      '  }',
    ].join('\n');
    expect(detectDiagramKind(erSource)).toBe('er');
    expect(parseErDiagram(erSource).entities).toHaveLength(2);
    render(<SvgDiagramRenderer source={erSource} lang="en" onSelectNode={onSelect} />);
    expect(screen.getByRole('group', {name: 'Workshop entity-relationship diagram'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: 'BOARD'}));
    expect(onSelect).toHaveBeenLastCalledWith('BOARD', 'BOARD');
    cleanup();

    const mmSource = [
      'mindmap',
      '  root((Nerva Core))',
      '    Local Memory',
      '      Vault Sync',
      '    Visual Workshop',
      '      Mind Maps',
    ].join('\n');
    expect(detectDiagramKind(mmSource)).toBe('mindmap');
    expect(parseMindmap(mmSource)).toHaveLength(5);
    render(<SvgDiagramRenderer source={mmSource} lang="ro" onSelectNode={onSelect} />);
    expect(screen.getByRole('group', {name: 'Hartă mentală Atelier'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: 'Mind Maps'}));
    expect(onSelect).toHaveBeenLastCalledWith('Mind-Maps', 'Mind Maps');
  });

  it('clicking a diagram node in WorkshopPage surfaces matching SourceRange citations and triggers Ask in Chat', async () => {
    const srcId = 'src-0123456789abcdef0123456789abcdef';
    const sha = 'a'.repeat(64);
    const boardPayload = {
      id: 'b-diag',
      title: 'System Design',
      goal: 'Verify grounded diagrams',
      instructions: '',
      style_preset: 'architect',
      created_at: 1,
      updated_at: 2,
      links: [],
      context_refs: [
        {
          kind: 'file',
          ref: 'spec.md',
          label: 'spec.md',
          source_id: srcId,
          sha256: sha,
          excerpt: 'Line 1 intro\nGateway enforces rate limits and mTLS.\nDatabase stores encrypted blobs.\n',
        },
      ],
      cards: [
        {
          id: 'c-seq',
          kind: 'diagram',
          title: 'Request Flow',
          col_span: 2,
          pinned: false,
          comments: [],
          versions: [
            {
              version: 2,
              content: 'sequenceDiagram\n  participant Client\n  participant Gateway\n  Client->>Gateway: HTTPS request',
              author: 'owner',
              summary: 'v2',
              created_at: 2,
            },
          ],
        },
      ],
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/workshop/boards')) {
          return new Response(
            JSON.stringify({
              ok: true,
              boards: [
                {
                  id: 'b-diag',
                  title: 'System Design',
                  goal: '',
                  style_preset: 'architect',
                  card_count: 1,
                  link_count: 0,
                  context_count: 1,
                  open_comments: 0,
                  updated_at: 2,
                },
              ],
              style_presets: [{id: 'architect', label_en: 'Architect', label_ro: 'Arhitect', directive: ''}],
            }),
            {status: 200, headers: {'Content-Type': 'application/json'}},
          );
        }
        if (url.includes('/api/workshop/boards/b-diag/tasks')) {
          return new Response(JSON.stringify({ok: true, tasks: []}), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (url.includes('/api/workshop/boards/b-diag')) {
          return new Response(JSON.stringify({ok: true, board: boardPayload}), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        return new Response(JSON.stringify({ok: true, todos: [], subagents: [], checkpoints: []}), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }),
    );

    const onDiscussCard = vi.fn();
    render(<WorkshopPage lang="ro" onDiscussCard={onDiscussCard} />);

    const gatewayNode = await screen.findByRole('button', {name: 'Gateway'});
    fireEvent.click(gatewayNode);

    const inspector = await screen.findByRole('region', {name: 'Nod selectat din diagramă: Gateway'});
    expect(inspector.textContent).toContain('spec.md · L1–L3');
    expect(inspector.textContent).toContain('Gateway enforces rate limits');

    fireEvent.click(screen.getByRole('button', {name: 'Întreabă în Chat'}));
    expect(onDiscussCard).toHaveBeenCalledTimes(1);
    const refArg = onDiscussCard.mock.calls[0][0] as WorkshopCardRef;
    expect(refArg.boardId).toBe('b-diag');
    expect(refArg.cardId).toBe('c-seq');
    expect(refArg.version).toBe(2);
    expect(refArg.focusNode).toEqual({
      nodeId: 'Gateway',
      label: 'Gateway',
      diagramKind: 'sequence',
    });
    expect(refArg.citations?.[0]?.source_id).toBe(srcId);
    expect(refArg.citations?.[0]?.quote).toContain('Gateway enforces rate limits');
  });

  it('stages focused node + SourceRange citation excerpt inside useWorkshopCard', async () => {
    const srcId = 'src-0123456789abcdef0123456789abcdef';
    const sha = 'b'.repeat(64);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: true,
            board: {
              id: 'b-diag',
              title: 'System Design',
              cards: [
                {
                  id: 'c-seq',
                  title: 'Request Flow',
                  kind: 'diagram',
                  col_span: 1,
                  pinned: false,
                  comments: [],
                  versions: [
                    {
                      version: 2,
                      content: 'sequenceDiagram\n  Client->>Gateway: HTTPS',
                      author: 'owner',
                      summary: 'v2',
                      created_at: 2,
                    },
                  ],
                },
              ],
            },
          }),
          {status: 200, headers: {'Content-Type': 'application/json'}},
        ),
      ),
    );

    render(
      <StagedHarness
        source={{
          boardId: 'b-diag',
          cardId: 'c-seq',
          version: 2,
          focusNode: {nodeId: 'Gateway', label: 'Gateway', diagramKind: 'sequence'},
          citations: [
            {
              source_id: srcId,
              sha256: sha,
              label: 'spec.md',
              start_line: 2,
              end_line: 2,
              quote: 'Gateway enforces rate limits and mTLS.',
            },
          ],
        }}
      />,
    );

    await waitFor(() => expect(screen.getByText(/\[Diagram node: Gateway \(Gateway\)\]/)).toBeTruthy());
    expect(screen.getByText(/\[Source spec\.md L2–L2\]: Gateway enforces rate limits/)).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Use full card'})).toBeTruthy();
  });
});
