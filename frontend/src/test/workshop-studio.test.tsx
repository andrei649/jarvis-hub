// @ts-nocheck
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { stringProblems } from '../frame/strings';
import { WORKSHOP_STRINGS } from '../workshop-studio/strings';
import { ARTIFACTS_STRINGS } from '../pages/ArtifactsPage';
import { parseFlowchart, SvgDiagramRenderer } from '../workshop-studio/SvgDiagramRenderer';
import { parseDataset, DataChartLens } from '../workshop-studio/DataChartLens';
import { WorkshopPage } from '../pages/WorkshopPage';
import { RevisionSources, WorkshopSources } from '../workshop-studio/WorkshopSources';
import { apiGet } from '../api/client';
import * as workshopApi from '../workshop-studio/api';
import * as workshopImport from '../workshop-import';

vi.mock('../workshop-import', () => ({ readWorkshopImport: vi.fn(), editWorkshopImport: vi.fn(), clearWorkshopImport: vi.fn() }));

vi.mock('../workshop-studio/api', () => ({
  listWorkshopBoards: vi.fn(), getWorkshopBoard: vi.fn(), createWorkshopBoard: vi.fn(),
  updateWorkshopBoard: vi.fn(), deleteWorkshopBoard: vi.fn(), createWorkshopCard: vi.fn(),
  updateWorkshopCard: vi.fn(), deleteWorkshopCard: vi.fn(), mutateWorkshopComment: vi.fn(),
  refineWorkshopBoard: vi.fn(), fetchWorkshopCardDiff: vi.fn(),
  proposeWorkshopCard: vi.fn(), applyWorkshopProposal: vi.fn(),
  fetchLiveSessionTodos: vi.fn(), fetchLiveSubagents: vi.fn(), listOwnerCheckpoints: vi.fn(),
  fetchOwnerCheckpointDiff: vi.fn(),
  listDeepResearchReports: vi.fn(() => Promise.resolve({ ok: true, reports: [] })),
  createDeepResearchReport: vi.fn(),
  getDeepResearchReport: vi.fn(),
  exportDeepResearchToWorkshop: vi.fn(),
}));

const board = {
  id: 'board-1', title: 'Release notes', goal: '', instructions: '', style_preset: 'architect',
  context_refs: [], links: [], created_at: 1, updated_at: 2, markdown_export: '# Release notes',
  cards: [{ id: 'card-a', kind: 'markdown', title: 'Changes', pinned: false, col_span: 1,
    versions: [{ version: 1, content: '# Real heading', author: 'owner', summary: 'Initial', created_at: 1 }],
    comments: [{ id: 'comment-a', anchor: 'general', text: 'Tighten this', author: 'owner', resolved: false, created_at: 1 }],
  }],
};

function mockGalaxyNote(getNote) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    const note = String(url).includes('/brain/note?workshopId=') && getNote();
    return note ? Response.json(note) : new Response('', { status: 404 });
  });
}

function mockLiveBoard(initial = board) {
  vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ ok: true, boards: initial ? [{
    id: initial.id, title: initial.title, goal: '', style_preset: 'architect', card_count: initial.cards.length,
    link_count: 0, context_count: 0, open_comments: 1, updated_at: 2,
  }] : [], style_presets: [{ id: 'architect', label_en: 'Architect', label_ro: 'Arhitect', directive: '' }] } as any);
  vi.mocked(workshopApi.getWorkshopBoard).mockResolvedValue({ ok: true, board: initial } as any);
  vi.mocked(workshopApi.fetchLiveSessionTodos).mockResolvedValue({ plans: [{ session_id: 's1', todos: [
    { id: 't1', content: 'Review', status: 'in_progress' },
  ] }] });
  vi.mocked(workshopApi.fetchLiveSubagents).mockResolvedValue({ spawns: [{ id: 'sub1', role: 'Verifier', status: 'running' }] });
  vi.mocked(workshopApi.listOwnerCheckpoints).mockResolvedValue({ ok: true, items: [] });
  vi.mocked(workshopApi.listDeepResearchReports).mockResolvedValue({ ok: true, reports: [] } as any);
  vi.mocked(workshopApi.fetchWorkshopCardDiff).mockResolvedValue({ ok: true, diff: {
    card_id: 'card-a', from_version: 1, to_version: 1, from_label: 'v1', to_label: 'v1',
    unified: '', rows: [], stats: { added: 0, removed: 0, unchanged: 1 },
  } });
}

describe('Nerva Visual Workshop (/v2/workshop)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.removeItem('nerva.workshop.pending-proposals');
    vi.mocked(workshopImport.clearWorkshopImport).mockClear();
    vi.mocked(workshopImport.readWorkshopImport).mockReturnValue(null);
    mockLiveBoard();
  });

  it('offers a saved card to Chat only through an explicit callback, and blocks demo or unsaved editing', async () => {
    const discuss = vi.fn();
    const view = render(<WorkshopPage lang="en" onDiscussCard={discuss} />);
    await screen.findByRole('button', { name: 'Changes' });
    fireEvent.click(screen.getByRole('button', { name: 'Discuss in Chat' }));
    expect(discuss).toHaveBeenCalledWith({ boardId: 'board-1', cardId: 'card-a', version: 1 });
    fireEvent.click(screen.getByRole('button', { name: 'Edit source' }));
    expect(screen.getByRole('button', { name: 'Discuss in Chat' }).hasAttribute('disabled')).toBe(true);
    view.rerender(<WorkshopPage lang="ro" demo onDiscussCard={discuss} />);
    expect(screen.getByRole('button', { name: 'Discută în chat' }).hasAttribute('disabled')).toBe(true);
    expect(discuss).toHaveBeenCalledTimes(1);
  });

  it('returns to an exact card on another board and flags a changed version', async () => {
    const other = { ...board, id: 'board-2', title: 'Second board', cards: [{ ...board.cards[0], id: 'card-z',
      title: 'Target card', versions: [{ ...board.cards[0].versions[0], version: 3 }] }] };
    vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ ok: true, boards: [
      { id: board.id, title: board.title }, { id: other.id, title: other.title },
    ] } as any);
    vi.mocked(workshopApi.getWorkshopBoard).mockImplementation(async id => ({ ok: true, board: id === other.id ? other : board } as any));
    history.replaceState(null, '', '/v2/workshop#workshop-card=board-2/card-z/2');
    try {
      const { container } = render(<WorkshopPage lang="en" />);
      const title = await screen.findByRole('button', { name: 'Target card' });
      expect(workshopApi.getWorkshopBoard).toHaveBeenCalledWith('board-2', undefined);
      expect(container.querySelector('[data-card-id="card-z"]')?.className).toContain('n-ws-card--selected');
      await waitFor(() => expect(document.activeElement).toBe(title));
      expect(screen.getByText(/requested v2, current version is v3/)).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Changes' })).toBeNull();
    } finally { history.replaceState(null, '', '/'); }
  });

  it('does not silently open the first board when the returned board is unavailable', async () => {
    vi.mocked(workshopApi.getWorkshopBoard).mockRejectedValue(new Error('missing'));
    history.replaceState(null, '', '/v2/workshop#workshop-card=board-z/card-z/1');
    try {
      render(<WorkshopPage lang="en" />);
      expect(await screen.findByText(/requested board is unavailable/)).toBeTruthy();
      expect(workshopApi.getWorkshopBoard).toHaveBeenCalledWith('board-z', undefined);
      expect(screen.queryByRole('button', { name: 'Changes' })).toBeNull();
    } finally { history.replaceState(null, '', '/'); }
  });

  it('shows a missing-card warning on the exact returned board without selecting another card', async () => {
    history.replaceState(null, '', '/v2/workshop#workshop-card=board-1/removed-card/1');
    try {
      const { container } = render(<WorkshopPage lang="en" />);
      expect(await screen.findByText(/requested card is missing/)).toBeTruthy();
      expect(workshopApi.getWorkshopBoard).toHaveBeenCalledWith('board-1', undefined);
      expect(container.querySelector('.n-ws-card--selected')).toBeNull();
    } finally { history.replaceState(null, '', '/'); }
  });

  it('reviews a Galaxy passage, rereads it and attaches only the selected text to the named board', async () => {
    const key = 'a'.repeat(64);
    const note = { ok: true, relPath: 'Reports/Plan.md', title: 'Plan', body: 'Private draft\nSelected text\nOther detail' };
    vi.mocked(workshopApi.updateWorkshopBoard).mockClear();
    const read = mockGalaxyNote(() => note);
    const saved = { ...board, context_refs: [{ kind: 'vault', ref: note.relPath, label: 'Plan',
      excerpt: 'Selected text', source_id: 'src-' + 'b'.repeat(32), sha256: 'c'.repeat(64) }] };
    vi.mocked(workshopApi.updateWorkshopBoard).mockImplementation(async () => {
      vi.mocked(workshopApi.getWorkshopBoard).mockResolvedValue({ ok: true, board: saved });
      return { ok: true, board: saved };
    });
    history.replaceState(null, '', '/v2/workshop#galaxy-note=' + key);
    try {
      render(<WorkshopPage lang="en" />);
      const text = await screen.findByLabelText('Galaxy note text');
      expect(text.value).toBe(note.body);
      expect(workshopApi.updateWorkshopBoard).not.toHaveBeenCalled();
      text.focus();
      text.setSelectionRange(14, 27);
      fireEvent.select(text);
      fireEvent.click(screen.getByRole('button', { name: 'Attach selection to Release notes' }));
      await waitFor(() => expect(workshopApi.updateWorkshopBoard).toHaveBeenCalledWith(board.id, {
        context_refs: [{ kind: 'vault', ref: note.relPath, galaxy_id: key, label: 'Plan', excerpt: 'Selected text' }],
        expected_board_updated_at: board.updated_at,
      }));
      expect(read.mock.calls.filter(([url]) => String(url).endsWith('/brain/note?workshopId=' + key))).toHaveLength(2);
      expect(window.location.hash).toBe('');
      expect(screen.getByLabelText('Source passage').value).toBe(saved.context_refs[0].source_id);
    } finally { history.replaceState(null, '', '/'); }
  });

  it('compares a bound Galaxy excerpt and replaces only that excerpt after a matching reread', async () => {
    const galaxyId = 'a'.repeat(64);
    const savedRef = {kind:'vault',ref:'Notes/Plan.md',label:'Plan',excerpt:'Old decision',
      source_id:'src-'+'b'.repeat(32),sha256:'c'.repeat(64),galaxy_id:galaxyId};
    const otherRef = {kind:'file',ref:'rules.md',label:'Rules',excerpt:'Keep this',
      source_id:'src-'+'d'.repeat(32),sha256:'e'.repeat(64)};
    const currentBoard = {...board,updated_at:5,context_refs:[savedRef,otherRef]};
    const note = {ok:true,relPath:savedRef.ref,title:'Plan',body:'First line\nNew decision\nLast line'};
    mockLiveBoard(currentBoard);
    const read = mockGalaxyNote(() => note);
    vi.mocked(workshopApi.updateWorkshopBoard).mockResolvedValue({ok:true,board:{...currentBoard,
      context_refs:[{...savedRef,excerpt:'New decision',sha256:'f'.repeat(64)},otherRef]}} as any);
    render(<WorkshopPage lang="en" />);
    fireEvent.change(await screen.findByLabelText('Source passage'),{target:{value:savedRef.source_id}});
    fireEvent.click(screen.getByRole('button',{name:'Compare and refresh from Galaxy'}));
    const current = await screen.findByLabelText('Current note text');
    expect(screen.getByLabelText('Saved excerpt').textContent).toBe('Old decision');
    expect(workshopApi.updateWorkshopBoard).not.toHaveBeenCalled();
    current.focus();current.setSelectionRange(11,23);fireEvent.select(current);
    expect(screen.getByLabelText('Selected new excerpt').textContent).toBe('New decision');
    fireEvent.click(screen.getByRole('button',{name:'Confirm replacing saved excerpt'}));
    await waitFor(() => expect(workshopApi.updateWorkshopBoard).toHaveBeenCalledWith(board.id,{
      context_refs:[{...savedRef,excerpt:'New decision'},otherRef],expected_board_updated_at:5,
    }));
    expect(read.mock.calls.filter(([url]) => String(url).endsWith('/brain/note?workshopId='+galaxyId))).toHaveLength(2);
    expect(workshopApi.updateWorkshopBoard.mock.calls[0][1].cards).toBeUndefined();
  });

  it('does not refresh a bound excerpt when the note changes after comparison', async () => {
    const galaxyId = 'a'.repeat(64);
    const savedRef = {kind:'vault',ref:'Notes/Plan.md',label:'Plan',excerpt:'Old decision',
      source_id:'src-'+'b'.repeat(32),sha256:'c'.repeat(64),galaxy_id:galaxyId};
    mockLiveBoard({...board,context_refs:[savedRef]});
    let note = {ok:true,relPath:savedRef.ref,title:'Plan',body:'New decision'};
    mockGalaxyNote(() => note);
    render(<WorkshopPage lang="en" />);
    fireEvent.change(await screen.findByLabelText('Source passage'),{target:{value:savedRef.source_id}});
    fireEvent.click(screen.getByRole('button',{name:'Compare and refresh from Galaxy'}));
    await screen.findByLabelText('Current note text');
    fireEvent.click(screen.getByRole('button',{name:'Select whole current note'}));
    note = {...note,body:'Later private revision'};
    fireEvent.click(screen.getByRole('button',{name:'Confirm replacing saved excerpt'}));
    expect(await screen.findByText(/note changed. Compare it again/i)).toBeTruthy();
    expect(workshopApi.updateWorkshopBoard).not.toHaveBeenCalled();
  });

  it('does not refresh a bound excerpt if its note becomes private at confirmation', async () => {
    const galaxyId = 'a'.repeat(64);
    const savedRef = {kind:'vault',ref:'Notes/Plan.md',label:'Plan',excerpt:'Old decision',
      source_id:'src-'+'b'.repeat(32),sha256:'c'.repeat(64),galaxy_id:galaxyId};
    mockLiveBoard({...board,context_refs:[savedRef]});
    let note: any = {ok:true,relPath:savedRef.ref,title:'Plan',body:'New decision'};
    mockGalaxyNote(() => note);
    render(<WorkshopPage lang="en" />);
    fireEvent.change(await screen.findByLabelText('Source passage'),{target:{value:savedRef.source_id}});
    fireEvent.click(screen.getByRole('button',{name:'Compare and refresh from Galaxy'}));
    await screen.findByLabelText('Current note text');
    fireEvent.click(screen.getByRole('button',{name:'Select whole current note'}));
    note = null;
    fireEvent.click(screen.getByRole('button',{name:'Confirm replacing saved excerpt'}));
    expect(await screen.findByText(/note is unavailable or private/)).toBeTruthy();
    expect(workshopApi.updateWorkshopBoard).not.toHaveBeenCalled();
  });

  it('abandons an in-flight reread when the user switches boards', async () => {
    const galaxyId = 'a'.repeat(64);
    const savedRef = {kind:'vault',ref:'Notes/Plan.md',label:'Plan',excerpt:'Old decision',
      source_id:'src-'+'b'.repeat(32),sha256:'c'.repeat(64),galaxy_id:galaxyId};
    const first = {...board,context_refs:[savedRef]};
    const second = {...board,id:'board-2',title:'Second board',context_refs:[]};
    mockLiveBoard(first);
    vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ok:true,boards:[
      {id:first.id,title:first.title},{id:second.id,title:second.title}],style_presets:[]} as any);
    vi.mocked(workshopApi.getWorkshopBoard).mockImplementation(async id => ({ok:true,board:id === second.id ? second : first} as any));
    let reads = 0;
    let release!: () => void;
    vi.spyOn(globalThis,'fetch').mockImplementation(async url => {
      if (!String(url).includes('/brain/note?workshopId=')) return new Response('',{status:404});
      reads++;
      if (reads === 2) await new Promise<void>(resolve => {release=resolve;});
      return Response.json({ok:true,relPath:savedRef.ref,title:'Plan',body:'New decision'});
    });
    render(<WorkshopPage lang="en" />);
    fireEvent.change(await screen.findByLabelText('Source passage'),{target:{value:savedRef.source_id}});
    fireEvent.click(screen.getByRole('button',{name:'Compare and refresh from Galaxy'}));
    await screen.findByLabelText('Current note text');
    fireEvent.click(screen.getByRole('button',{name:'Select whole current note'}));
    fireEvent.click(screen.getByRole('button',{name:'Confirm replacing saved excerpt'}));
    await waitFor(() => expect(reads).toBe(2));
    fireEvent.change(screen.getByLabelText('Board'),{target:{value:second.id}});
    await screen.findByRole('option',{name:'Second board'});
    release();
    await waitFor(() => expect(screen.queryByLabelText('Current note text')).toBeNull());
    expect(workshopApi.updateWorkshopBoard).not.toHaveBeenCalled();
  });

  it('keeps the saved excerpt when the board revision conflicts at write time', async () => {
    const galaxyId = 'a'.repeat(64);
    const savedRef = {kind:'vault',ref:'Notes/Plan.md',label:'Plan',excerpt:'Old decision',
      source_id:'src-'+'b'.repeat(32),sha256:'c'.repeat(64),galaxy_id:galaxyId};
    mockLiveBoard({...board,context_refs:[savedRef]});
    mockGalaxyNote(() => ({ok:true,relPath:savedRef.ref,title:'Plan',body:'New decision'}));
    vi.mocked(workshopApi.updateWorkshopBoard).mockRejectedValue({status:409,body:{reason:'board_changed_during_refinement'}});
    render(<WorkshopPage lang="en" />);
    fireEvent.change(await screen.findByLabelText('Source passage'),{target:{value:savedRef.source_id}});
    fireEvent.click(screen.getByRole('button',{name:'Compare and refresh from Galaxy'}));
    await screen.findByLabelText('Current note text');
    fireEvent.click(screen.getByRole('button',{name:'Select whole current note'}));
    fireEvent.click(screen.getByRole('button',{name:'Confirm replacing saved excerpt'}));
    expect(await screen.findByText(/board or source changed. Reload the board/i)).toBeTruthy();
    expect(workshopApi.updateWorkshopBoard).toHaveBeenCalledWith(board.id,{
      context_refs:[{...savedRef,excerpt:'New decision'}],expected_board_updated_at:2,
    });
  });

  it('explains why a legacy vault source cannot refresh by path', async () => {
    const legacy = {kind:'vault',ref:'Notes/Old.md',label:'Old',excerpt:'Saved',
      source_id:'src-'+'b'.repeat(32),sha256:'c'.repeat(64)};
    mockLiveBoard({...board,context_refs:[legacy]});
    render(<WorkshopPage lang="en" />);
    fireEvent.change(await screen.findByLabelText('Source passage'),{target:{value:legacy.source_id}});
    expect(screen.getByText(/Reattach it from Galaxy to compare and refresh/)).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Compare and refresh from Galaxy'})).toBeNull();
  });

  it('withdraws a changed or newly private Galaxy preview without saving', async () => {
    const note = { ok: true, relPath: 'Notes/Plan.md', title: 'Plan', body: 'Original version' };
    let current = note;
    mockGalaxyNote(() => current);
    vi.mocked(workshopApi.updateWorkshopBoard).mockClear();
    history.replaceState(null, '', '/v2/workshop#galaxy-note=' + 'a'.repeat(64));
    try {
      render(<WorkshopPage lang="en" />);
      const attach = await screen.findByRole('button', { name: 'Attach note to Release notes' });
      current = { ...note, body: 'Changed version' };
      fireEvent.click(attach);
      expect(await screen.findByText(/note changed/i)).toBeTruthy();
      expect(screen.getByLabelText('Galaxy note text').value).toBe('Changed version');
      expect(screen.getByRole('button', { name: 'Attach selection to Release notes' }).disabled).toBe(true);
      fireEvent.click(screen.getByRole('button', { name: 'Use whole note' }));
      current = null;
      fireEvent.click(screen.getByRole('button', { name: 'Attach note to Release notes' }));
      expect(await screen.findByText(/note is unavailable/i)).toBeTruthy();
      expect(screen.queryByLabelText('Galaxy note text')).toBeNull();
      expect(workshopApi.updateWorkshopBoard).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Dismiss note' }));
      expect(window.location.hash).toBe('');
    } finally { history.replaceState(null, '', '/'); }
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

  it('keeps diagram node selection on its card and blocks an unanchored Enter submission', async () => {
    const source = 'graph TD\n A[Draft] --> B[Review]\n B --> C[Publish]\n A --> D[Review]';
    const cards = [
      { ...board.cards[0], id: 'diagram-one', kind: 'diagram', title: 'First diagram', comments: [],
        versions: [{ ...board.cards[0].versions[0], content: source }] },
      { ...board.cards[0], id: 'diagram-two', kind: 'diagram', title: 'Second diagram', comments: [],
        versions: [{ ...board.cards[0].versions[0], content: 'graph TD\n A[Draft] --> B[Review]' }] },
    ];
    mockLiveBoard({ ...board, cards });
    vi.mocked(workshopApi.proposeWorkshopCard).mockResolvedValue({ ok: true, proposal: {
      id: 'diagram-proposal', base_version: 1, board_updated_at: 2, selection: { kind: 'diagram_node', node_id: 'B' },
      expires_at: 9999999999, hunks: [],
    } } as any);
    const { container } = render(<WorkshopPage lang="en" />);
    await screen.findByRole('button', { name: 'First diagram' });
    const first = container.querySelector('[data-card-id="diagram-one"]');
    const second = container.querySelector('[data-card-id="diagram-two"]');
    fireEvent.click(within(first).getByRole('button', { name: 'Review (B)' }));
    expect(within(first).getByRole('button', { name: 'Review (B)' }).getAttribute('aria-pressed')).toBe('true');
    expect(within(second).getByRole('button', { name: 'Review' }).getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(screen.getByRole('button', { name: 'Second diagram' }));
    expect(within(first).getByRole('button', { name: 'Review (B)' }).getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByText('Click a diagram node first')).toBeTruthy();
    const prompt = screen.getByLabelText('Visual AI Co-Creator');
    fireEvent.change(prompt, { target: { value: 'Revise this node' } });
    expect(screen.getByRole('button', { name: 'Co-create with AI' }).hasAttribute('disabled')).toBe(true);
    fireEvent.keyDown(prompt, { key: 'Enter' });
    expect(workshopApi.proposeWorkshopCard).not.toHaveBeenCalled();
    fireEvent.click(within(second).getByRole('button', { name: 'Review' }));
    expect(within(second).getByRole('button', { name: 'Review' }).getAttribute('aria-pressed')).toBe('true');
    expect(within(first).getByRole('button', { name: 'Review (B)' }).getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(screen.getByRole('button', { name: 'Co-create with AI' }));
    await waitFor(() => expect(workshopApi.proposeWorkshopCard).toHaveBeenCalledWith('board-1', 'diagram-two', {
      instruction: 'Revise this node', selection: { kind: 'diagram_node', node_id: 'B' },
    }));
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

  it('handles quoted CSV and valid to invalid data changes without a hook crash', () => {
    const csv = 'Name,Score\n"A, B",96\n"He said ""go""",82';
    expect(parseDataset(csv)?.rows).toEqual([
      { Name: 'A, B', Score: 96 }, { Name: 'He said "go"', Score: 82 },
    ]);
    const view = render(<DataChartLens source={csv} lang="en" />);
    view.rerender(<DataChartLens source={'Name,Score\n"Unclosed,82'} lang="en" />);
    expect(screen.getByRole('alert').textContent).toContain('Invalid data');
    view.rerender(<DataChartLens source={csv} lang="en" />);
    fireEvent.click(screen.getByText('Table'));
    expect(screen.getByText('A, B')).toBeTruthy();
    expect(parseDataset('[{"Name":"A"},null]')).toBeNull();
  });

  it('renders persisted cards and actual nested live plans and spawns', async () => {
    render(<WorkshopPage lang="en" />);
    expect(await screen.findByText('Real heading')).toBeTruthy();
    expect(screen.getByText('Review')).toBeTruthy();
    expect(screen.getByText('Verifier')).toBeTruthy();
    expect(screen.queryByText('AI Workspace Capability Index')).toBeNull();
  });

  it('labels checklist controls and toggles only the chosen marker', async () => {
    const content = '- [ ] First\r\n\r\n- [ ] \r\n- [X] Done\n\n- [ ] Last\r';
    const checklist = { ...board, cards: [{ ...board.cards[0], kind: 'checklist',
      versions: [{ ...board.cards[0].versions[0], content }] }] };
    mockLiveBoard(checklist);
    vi.mocked(workshopApi.updateWorkshopCard).mockResolvedValue({ ok: true, card: checklist.cards[0] } as any);
    const view = render(<WorkshopPage lang="en" />);
    const first = await screen.findByRole('checkbox', { name: 'First' });
    expect(first.checked).toBe(false);
    expect(screen.getByRole('checkbox', { name: 'Done' }).checked).toBe(true);
    expect(screen.getByRole('checkbox', { name: 'Untitled item' })).toBeTruthy();
    fireEvent.click(screen.getByText('First'));
    await waitFor(() => expect(workshopApi.updateWorkshopCard).toHaveBeenCalledWith(
      'board-1', 'card-a', {
        content: '- [x] First\r\n\r\n- [ ] \r\n- [X] Done\n\n- [ ] Last\r',
        summary: 'Checklist toggle', expected_version: 1,
      },
    ));
    view.rerender(<WorkshopPage lang="ro" />);
    expect(screen.getByRole('checkbox', { name: 'Element fără text' })).toBeTruthy();
  });

  it('confirms the board by name and can delete the final board', async () => {
    mockLiveBoard();
    render(<WorkshopPage lang="en" />);
    const remove = await screen.findByRole('button', { name: 'Delete board' });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    try {
      fireEvent.click(remove);
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining(board.title));
      expect(workshopApi.deleteWorkshopBoard).not.toHaveBeenCalled();
      expect(screen.getByText('Changes')).toBeTruthy();
      confirm.mockReturnValue(true);
      vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ ok: true, boards: [], style_presets: [] });
      fireEvent.click(remove);
      await waitFor(() => expect(workshopApi.deleteWorkshopBoard).toHaveBeenCalledWith(board.id));
      expect(await screen.findByText('No boards yet. Create your first board.')).toBeTruthy();
    } finally { confirm.mockRestore(); }
  });

  it('opens the two composers at their first input and puts Save after the card source', async () => {
    mockLiveBoard();
    render(<WorkshopPage lang="ro" />);
    const openBoard = await screen.findByRole('button', { name: WORKSHOP_STRINGS.ro.newBoard });
    fireEvent.click(openBoard);
    expect(document.activeElement).toBe(screen.getByLabelText(WORKSHOP_STRINGS.ro.newBoardPlaceholder));
    fireEvent.click(screen.getByRole('button', { name: WORKSHOP_STRINGS.ro.cancelBtn }));
    expect(document.activeElement).toBe(openBoard);
    const openCard = screen.getByRole('button', { name: '+ ' + WORKSHOP_STRINGS.ro.newCard });
    fireEvent.click(openCard);
    expect(document.activeElement).toBe(screen.getByLabelText(WORKSHOP_STRINGS.ro.cardTitlePlaceholder));
    expect(screen.getByRole('combobox', { name: WORKSHOP_STRINGS.ro.cardKindLabel })).toBeTruthy();
    const source = screen.getByRole('textbox', { name: WORKSHOP_STRINGS.ro.editSource });
    const save = screen.getByRole('button', { name: WORKSHOP_STRINGS.ro.createCardBtn });
    expect(source.compareDocumentPosition(save) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: WORKSHOP_STRINGS.ro.cancelBtn }));
    expect(document.activeElement).toBe(openCard);
  });

  it('creates the first board from an empty collection', async () => {
    mockLiveBoard(null);
    vi.mocked(workshopApi.createWorkshopBoard).mockResolvedValue({ ok: true, board } as any);
    render(<WorkshopPage lang="en" />);
    expect(await screen.findByText('No boards yet. Create your first board.')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Board title (e.g. Q1 Product Architecture)'), { target: { value: 'Release notes' } });
    fireEvent.click(screen.getByText('Create board'));
    await waitFor(() => expect(workshopApi.createWorkshopBoard).toHaveBeenCalledWith({ title: 'Release notes', goal: '' }));
  });

  it('discards an unsaved card draft when the selected board changes', async () => {
    const second = { ...board, id: 'board-2', title: 'Other board', cards: [] };
    vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ ok: true, boards: [
      { id: 'board-1', title: 'Release notes', card_count: 1 },
      { id: 'board-2', title: 'Other board', card_count: 0 },
    ], style_presets: [] } as any);
    vi.mocked(workshopApi.getWorkshopBoard).mockImplementation(async (id) => ({
      ok: true, board: id === 'board-2' ? second : board,
    } as any));
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByRole('button', { name: /Add card/ }));
    fireEvent.change(screen.getByLabelText('Card title…'), { target: { value: 'Draft for first board' } });
    fireEvent.change(screen.getByLabelText('Board'), { target: { value: 'board-2' } });
    expect(await screen.findByText('This board has no cards yet. Add a card to start.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Add card/ }));
    expect((screen.getByLabelText('Card title…') as HTMLInputElement).value).toBe('');
  });

  it('continues a saved card with only the earlier requests checked by the owner', async () => {
    const receipt = (instruction: string) => ({ instruction, sources: [], models: [], comment_ids: [] });
    mockLiveBoard({ ...board, cards: [{ ...board.cards[0], versions: [
      { ...board.cards[0].versions[0], source_receipt: receipt('Use April') },
      { ...board.cards[0].versions[0], version: 2, source_receipt: receipt('Skip this request') },
    ] }] });
    vi.mocked(workshopApi.proposeWorkshopCard).mockRejectedValueOnce(new Error('Model unavailable'));
    render(<WorkshopPage lang="en" />);
    fireEvent.click(await screen.findByText('Continue with AI'));
    const earlier = screen.getByRole('checkbox', { name: /v1.*Use April/ });
    expect((earlier as HTMLInputElement).checked).toBe(false);
    fireEvent.click(earlier);
    const prompt = screen.getByLabelText('What should change in this card?');
    fireEvent.change(prompt, { target: { value: 'Add the month' } });
    fireEvent.click(screen.getByRole('button', { name: 'Propose revision' }));
    await waitFor(() => expect(workshopApi.proposeWorkshopCard).toHaveBeenCalledWith('board-1', 'card-a', {
      instruction: 'Add the month', prior_versions: [1],
    }));
    expect((prompt as HTMLTextAreaElement).value).toBe('Add the month');
  });

  it('lets the owner test and reject a calculator revision without replacing the saved card or pending review', async () => {
    const calculator = (op: string) => JSON.stringify({ nerva_preview: 1, title: 'Budget', calculator: {
      fields: [{ id: 'a', label: 'Income', initial: 100 }, { id: 'b', label: 'Rent', initial: 40 }],
      results: [{ id: 'total', label: 'Balance', op, inputs: ['a', 'b'] }],
    } });
    const content = calculator('sum');
    mockLiveBoard({ ...board, cards: [{ ...board.cards[0], kind: 'code',
      versions: [{ ...board.cards[0].versions[0], content }] }] });
    const ask = vi.mocked(workshopApi.proposeWorkshopCard).mockClear().mockResolvedValueOnce({ ok: true, proposal: {
      id: 'p', base_version: 1, board_updated_at: 2, selection: null, expires_at: 9999999999,
      hunks: [{ id: 'h', start_line: 1, end_line: 1, old_text: content, new_text: calculator('subtract') }],
    } });
    render(<WorkshopPage lang="en" />);
    fireEvent.click(await screen.findByText('Continue with AI'));
    fireEvent.change(screen.getByLabelText('What should change in this card?'), { target: { value: 'Subtract rent' } });
    fireEvent.click(screen.getByText('Propose revision'));
    await screen.findByText('Review pending proposal');
    fireEvent.change(screen.getAllByLabelText('Rent')[1], { target: { value: '25' } });
    expect(screen.getByLabelText('Balance: 75')).toBeTruthy();
    expect(screen.getByLabelText('Balance: 140')).toBeTruthy();
    const composer = screen.getByLabelText('Visual AI Co-Creator');
    fireEvent.change(composer, { target: { value: 'Second change' } });
    fireEvent.keyDown(composer, { key: 'Enter' });
    expect(ask).toHaveBeenCalledTimes(1);
    expect(workshopApi.refineWorkshopBoard).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Reject proposal'));
    expect(screen.queryByLabelText('Balance: 75')).toBeNull();
    expect(screen.getByLabelText('Balance: 140')).toBeTruthy();
  });

  it('keeps the editor open on failed save and targets review refinement explicitly', async () => {
    vi.mocked(workshopApi.updateWorkshopCard).mockRejectedValueOnce(new Error('Save refused'));
    vi.mocked(workshopApi.proposeWorkshopCard).mockRejectedValueOnce(new Error('No local model'));
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByText('Edit source'));
    fireEvent.change(screen.getByLabelText('Edit source: Changes'), { target: { value: '# Updated' } });
    fireEvent.click(screen.getByText('Save new version'));
    expect(await screen.findByText('Save refused')).toBeTruthy();
    expect(workshopApi.updateWorkshopCard).toHaveBeenCalledWith('board-1', 'card-a', {
      content: '# Updated', summary: 'Manual edit', expected_version: 1,
    });
    expect(screen.getByLabelText('Edit source: Changes')).toBeTruthy();
    fireEvent.click(screen.getByText(/History & review/));
    fireEvent.click(screen.getByText(/Propose changes from open comments/));
    await waitFor(() => expect(workshopApi.proposeWorkshopCard).toHaveBeenCalledWith('board-1', 'card-a', expect.objectContaining({
      instruction: 'Address all open inline margin review comments on this card.',
    })));
    expect(await screen.findByText('No local model')).toBeTruthy();
  });

  it('previews individual hunks, accepts a subset, and offers undo', async () => {
    const proposal = { id: 'proposal-1', base_version: 1, board_updated_at: 2, selection: { kind: 'lines', start_line: 1, end_line: 1 }, expires_at: 9999999999,
      hunks: [
        { id: 'h1', start_line: 1, end_line: 1, old_text: '# Real heading', new_text: '# Revised heading' },
        { id: 'h2', start_line: 3, end_line: 3, old_text: 'old', new_text: 'new' },
      ] };
    vi.mocked(workshopApi.proposeWorkshopCard).mockResolvedValue({ ok: true, proposal } as any);
    const changed = { ...board, updated_at: 3, cards: [{ ...board.cards[0], versions: [
      ...board.cards[0].versions, { version: 2, content: '# Real heading', author: 'workshop:strict-local', summary: 'Improve', created_at: 3 },
    ] }] };
    vi.mocked(workshopApi.applyWorkshopProposal).mockResolvedValue({ ok: true, card: changed.cards[0], applied: true } as any);
    let applied = false;
    vi.mocked(workshopApi.getWorkshopBoard).mockImplementation(async () => ({ ok: true, board: applied ? changed : board } as any));
    vi.mocked(workshopApi.applyWorkshopProposal).mockImplementation(async () => { applied = true; return { ok: true, card: changed.cards[0], applied: true } as any; });
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByRole('button', { name: 'Changes' }));
    fireEvent.change(screen.getByLabelText('Visual AI Co-Creator'), { target: { value: 'Improve' } });
    fireEvent.click(screen.getByText('Co-create with AI'));
    expect(await screen.findByText('Review proposed changes')).toBeTruthy();
    expect(workshopApi.updateWorkshopCard).not.toHaveBeenCalled();
    expect(workshopApi.proposeWorkshopCard).toHaveBeenCalledWith('board-1', 'card-a', {
      instruction: 'Improve', selection: { kind: 'lines', start_line: 1, end_line: 1 },
    });
    const boxes = screen.getAllByRole('checkbox').filter((el) => el.closest('.n-ws-proposal__hunk'));
    fireEvent.click(boxes[0]);
    fireEvent.click(screen.getByText(/Accept selected changes/));
    await waitFor(() => expect(workshopApi.applyWorkshopProposal).toHaveBeenCalledWith('board-1', 'card-a', {
      proposal_id: 'proposal-1', accepted_hunk_ids: ['h2'],
    }));
    expect(await screen.findByText('Undo accepted change')).toBeTruthy();
    fireEvent.click(screen.getByText('Undo accepted change'));
    await waitFor(() => expect(workshopApi.updateWorkshopCard).toHaveBeenCalledWith('board-1', 'card-a', {
      rollback_to_version: 1, expected_version: 2,
    }));
  });

  it('recovers only an opaque pending proposal ID after reload and requires selecting hunks again', async () => {
    const proposal = { id: 'proposal-reload', base_version: 1, board_updated_at: 2, selection: null, expires_at: 9999999999,
      hunks: [{ id: 'h1', start_line: 1, end_line: 1, old_text: '# Real heading', new_text: '# Revised heading' }] };
    vi.mocked(workshopApi.proposeWorkshopCard).mockResolvedValue({ ok: true, proposal } as any);
    const first = render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByRole('button', { name: 'Changes' }));
    fireEvent.change(screen.getByLabelText('Visual AI Co-Creator'), { target: { value: 'Improve wording' } });
    fireEvent.click(screen.getByText('Co-create with AI'));
    await screen.findByText('Review proposed changes');
    const stored = sessionStorage.getItem('nerva.workshop.pending-proposals') || '';
    expect(stored).toContain('proposal-reload');
    expect(stored).not.toContain('Improve wording');
    expect(stored).not.toContain('Revised heading');
    first.unmount();

    vi.mocked(workshopApi.getWorkshopBoard).mockImplementation(async (_id, proposalId) => ({
      ok: true, board, ...(proposalId === proposal.id && { pending: { card_id: 'card-a', proposal } }),
    } as any));
    render(<WorkshopPage lang="en" />);
    expect(await screen.findByText('Review proposed changes')).toBeTruthy();
    expect(screen.getByText(/Recovered pending proposal/)).toBeTruthy();
    expect(workshopApi.getWorkshopBoard).toHaveBeenCalledWith('board-1', 'proposal-reload');
    const box = screen.getAllByRole('checkbox').find((el) => el.closest('.n-ws-proposal__hunk')) as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(screen.getByRole('button', { name: /Accept selected changes/ })).toHaveProperty('disabled', true);
    fireEvent.click(screen.getByText('Reject proposal'));
    expect(sessionStorage.getItem('nerva.workshop.pending-proposals')).toBeNull();
  });

  it('keeps another board pending across switches and clears an expired lookup', async () => {
    const other = { ...board, id: 'board-2', title: 'Other board', cards: [{ ...board.cards[0], id: 'card-b' }] };
    const proposal = { id: 'pending-a', base_version: 1, board_updated_at: 2, selection: null, expires_at: 9999999999,
      hunks: [{ id: 'h1', start_line: 1, end_line: 1, old_text: '# Real heading', new_text: '# Revised heading' }] };
    sessionStorage.setItem('nerva.workshop.pending-proposals', JSON.stringify({ 'board-1': { cardId: 'card-a', proposalId: proposal.id } }));
    vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ ok: true, boards: [
      { id: 'board-2', title: 'Other board' }, { id: 'board-1', title: 'Release notes' },
    ], style_presets: [] } as any);
    let live = true;
    vi.mocked(workshopApi.getWorkshopBoard).mockImplementation(async (id, proposalId) => ({
      ok: true, board: id === 'board-2' ? other : board,
      ...(id === 'board-1' && proposalId === proposal.id && live && { pending: { card_id: 'card-a', proposal } }),
    } as any));
    render(<WorkshopPage lang="en" />);
    expect(await screen.findByText('Review proposed changes')).toBeTruthy();
    expect((screen.getByLabelText('Board') as HTMLSelectElement).value).toBe('board-1');
    fireEvent.change(screen.getByLabelText('Board'), { target: { value: 'board-2' } });
    await waitFor(() => expect((screen.getByLabelText('Board') as HTMLSelectElement).value).toBe('board-2'));
    expect(sessionStorage.getItem('nerva.workshop.pending-proposals')).toContain('pending-a');
    fireEvent.change(screen.getByLabelText('Board'), { target: { value: 'board-1' } });
    expect(await screen.findByText('Review proposed changes')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Board'), { target: { value: 'board-2' } });
    await waitFor(() => expect((screen.getByLabelText('Board') as HTMLSelectElement).value).toBe('board-2'));
    live = false;
    fireEvent.change(screen.getByLabelText('Board'), { target: { value: 'board-1' } });
    expect(await screen.findByText(/expired or is no longer available/)).toBeTruthy();
    expect(sessionStorage.getItem('nerva.workshop.pending-proposals')).toBeNull();
  });

  it('keeps fresh proposal review usable when session storage is blocked', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    const proposal = { id: 'p', base_version: 1, board_updated_at: 2, selection: null, expires_at: 9999999999,
      hunks: [{ id: 'h', start_line: 1, end_line: 1, old_text: '# Real heading', new_text: '# Revised heading' }] };
    vi.mocked(workshopApi.proposeWorkshopCard).mockResolvedValue({ ok: true, proposal } as any);
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByRole('button', { name: 'Changes' }));
    fireEvent.change(screen.getByLabelText('Visual AI Co-Creator'), { target: { value: 'Improve' } });
    fireEvent.click(screen.getByText('Co-create with AI'));
    expect(await screen.findByText('Review proposed changes')).toBeTruthy();
  });

  it('clears a proposal that expires before apply and directs the owner to request another', async () => {
    const proposal = { id: 'expired-on-apply', base_version: 1, board_updated_at: 2, selection: null, expires_at: 9999999999,
      hunks: [{ id: 'h1', start_line: 1, end_line: 1, old_text: '# Real heading', new_text: '# Revised heading' }] };
    sessionStorage.setItem('nerva.workshop.pending-proposals', JSON.stringify({ 'board-1': { cardId: 'card-a', proposalId: proposal.id } }));
    vi.mocked(workshopApi.getWorkshopBoard).mockResolvedValue({ ok: true, board, pending: { card_id: 'card-a', proposal } } as any);
    vi.mocked(workshopApi.applyWorkshopProposal).mockRejectedValue(Object.assign(new Error('gone'), { status: 404 }));
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Review proposed changes');
    const box = screen.getAllByRole('checkbox').find((el) => el.closest('.n-ws-proposal__hunk'))!;
    fireEvent.click(box);
    fireEvent.click(screen.getByRole('button', { name: /Accept selected changes/ }));
    expect(await screen.findByText(/expired or is no longer available/)).toBeTruthy();
    expect(screen.queryByText('Review proposed changes')).toBeNull();
    expect(sessionStorage.getItem('nerva.workshop.pending-proposals')).toBeNull();
  });

  it('sends an opaque pending ID only in the GET header', async () => {
    const actual = await vi.importActual<typeof import('../workshop-studio/api')>('../workshop-studio/api');
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true, board }), {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }));
    await actual.getWorkshopBoard('board-1', 'proposal_123');
    const [url, options] = fetcher.mock.calls.at(-1)!;
    expect(String(url)).not.toContain('proposal_123');
    expect(options.headers['X-Workshop-Proposal']).toBe('proposal_123');
    expect(options.cache).toBe('no-store');
  });

  it('rejects a proposal without saving and resolves a comment separately', async () => {
    vi.mocked(workshopApi.proposeWorkshopCard).mockResolvedValue({ ok: true, proposal: {
      id: 'proposal-2', base_version: 1, board_updated_at: 2, selection: null, expires_at: 9999999999,
      hunks: [{ id: 'h1', start_line: 1, end_line: 1, old_text: '# Real heading', new_text: '# Proposed heading' }],
    } } as any);
    vi.mocked(workshopApi.mutateWorkshopComment).mockResolvedValue({ ok: true, card: board.cards[0] } as any);
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByRole('button', { name: 'Changes' }));
    fireEvent.change(screen.getByLabelText('Visual AI Co-Creator'), { target: { value: 'Improve' } });
    fireEvent.click(screen.getByText('Co-create with AI'));
    await screen.findByText('Review proposed changes');
    fireEvent.click(screen.getByText('Reject proposal'));
    expect(screen.queryByText('Review proposed changes')).toBeNull();
    expect(workshopApi.applyWorkshopProposal).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Resolve'));
    await waitFor(() => expect(workshopApi.mutateWorkshopComment).toHaveBeenCalledWith('board-1', 'card-a', {
      resolve_comment_id: 'comment-a', resolved: true,
    }));
  });

  it('attaches only a user-selected UTF-8 excerpt and previews an actual checkpoint diff', async () => {
    vi.mocked(workshopApi.updateWorkshopBoard).mockResolvedValue({ ok: true, board } as any);
    vi.mocked(workshopApi.listOwnerCheckpoints).mockResolvedValue({ ok: true, items: [
      { id: 'file-123', path: 'notes.md', type: 'file' },
    ] });
    vi.mocked(workshopApi.fetchOwnerCheckpointDiff).mockResolvedValue({
      ok: true, storage_diff: { ok: true, binary: false, diff: '--- before\n+++ after\n+hello' },
    });
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByText(/Attach context/));
    fireEvent.change(screen.getByLabelText('Context lens'), { target: { value: 'file' } });
    const file = new File(['# Owner data'], 'brief.md', { type: 'text/markdown' });
    Object.defineProperty(file, 'arrayBuffer', { value: async () => new TextEncoder().encode('# Owner data').buffer });
    fireEvent.change(screen.getByLabelText('UTF-8 source file'), { target: { files: [file] } });
    fireEvent.click(screen.getAllByText('+').at(-1)!);
    await waitFor(() => expect(workshopApi.updateWorkshopBoard).toHaveBeenCalledWith('board-1', {
      context_refs: [{ kind: 'file', ref: 'brief.md', label: 'brief.md', excerpt: '# Owner data' }],
      expected_board_updated_at: 2,
    }));
    fireEvent.click(screen.getByText('Inspect diff'));
    expect(await screen.findByText(/\+hello/)).toBeTruthy();
  });

  it('opens a chat reply on the source board and saves only the reviewed draft as a linked new card', async () => {
    vi.mocked(workshopImport.editWorkshopImport).mockImplementation((id, patch) => {
      const edited = { ...workshopImport.readWorkshopImport(), ...patch };
      vi.mocked(workshopImport.readWorkshopImport).mockReturnValue(edited);
      return edited;
    });
    const source = { boardId: board.id, cardId: 'card-a', version: 1 };
    vi.mocked(workshopImport.readWorkshopImport).mockReturnValue({
      id: 'reply-1', title: 'Reply', kind: 'markdown', content: 'Long reply', fromChat: true, source,
    });
    vi.mocked(workshopApi.listWorkshopBoards).mockResolvedValue({ ok: true, boards: [{ id: 'other', title: 'Other' }, board] });
    vi.mocked(workshopApi.createWorkshopCard).mockClear().mockResolvedValue({ ok: true, card: { id: 'new-card' } });
    render(<WorkshopPage lang="en" />);
    const title = await screen.findByLabelText('New card title');
    fireEvent.change(title, { target: { value: 'Decision' } });
    fireEvent.change(screen.getByLabelText('Reply to add'), { target: { value: 'Edited answer' } });
    const link = await screen.findByRole('checkbox', { name: /Link to Changes/ });
    expect(link.checked).toBe(false);
    fireEvent.click(link);
    expect(workshopApi.createWorkshopCard).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Add to Release notes'));
    await waitFor(() => expect(workshopApi.createWorkshopCard).toHaveBeenCalledWith(board.id, {
      title: 'Decision', kind: 'markdown', content: 'Edited answer', link_from_card_id: 'card-a', link_label: 'Chat · v1', expected_board_updated_at: board.updated_at,
    }));
  });

  it('preserves pending import until the card is saved', async () => {
    vi.mocked(workshopImport.readWorkshopImport).mockReturnValue({
      id: 'handoff-1', title: 'Source draft', kind: 'markdown', content: '# Imported notes',
    });
    vi.mocked(workshopApi.createWorkshopCard).mockRejectedValueOnce(new Error('Storage unavailable'))
      .mockResolvedValueOnce({ ok: true, card: board.cards[0] } as any);
    render(<WorkshopPage lang="en" />);
    await screen.findByText('Real heading');
    fireEvent.click(screen.getByText('Add to Release notes'));
    expect(await screen.findByText('Storage unavailable')).toBeTruthy();
    expect(screen.getByText('Ready to add to board: Source draft')).toBeTruthy();
    expect(workshopImport.clearWorkshopImport).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Add to Release notes'));
    await waitFor(() => expect(workshopImport.clearWorkshopImport).toHaveBeenCalledWith('handoff-1'));
    expect(workshopApi.createWorkshopCard).toHaveBeenCalledWith('board-1', {
      title: 'Source draft', kind: 'markdown', content: '# Imported notes',
    });
  });

  it('aborts timed-out requests when timeoutMs is specified on apiGet', async () => {
    global.fetch = vi.fn().mockImplementation((_url, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => {
        reject(new DOMException('Timed out', 'TimeoutError'));
      });
    }));

    await expect(apiGet('/api/workshop/boards', { timeoutMs: 25 })).rejects.toThrow();
  });

  it('offers a keyboard skip link at page entry that moves focus directly to the board selector in EN and RO', async () => {
    const view = render(<WorkshopPage lang="en" />);
    const skipEn = await screen.findByRole('link', { name: 'Skip to board selector' });
    const selectEn = screen.getByLabelText('Board');
    expect(skipEn.compareDocumentPosition(screen.getAllByText('Find saved work')[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(skipEn);
    expect(document.activeElement).toBe(selectEn);

    view.rerender(<WorkshopPage lang="ro" />);
    const skipRo = await screen.findByRole('link', { name: 'Sari la selectorul planșei' });
    fireEvent.click(skipRo);
    expect(document.activeElement).toBe(screen.getByLabelText('Planșă'));
  });
});

it('shows only the chosen row until the user also selects the first line', () => {
  const csv = { kind: 'file', source_id: 'a', ref: 'units.csv', label: 'Units', sha256: 'v1',
    excerpt: 'region,units,price\r\nNorth,7,9\r\nSouth,4,11\r\n' };
  const range = { source_id: 'a', sha256: 'v1', start_line: 3, end_line: 3 };
  const onChange = vi.fn();
  const view = (selected) => <WorkshopSources refs={[csv]} range={selected} onChange={onChange}
    busy={false} ro={false} onReplace={vi.fn()} />;
  const { rerender } = render(view(range));
  const toggle = screen.getByRole('checkbox', { name: 'Also include line 1' });
  expect(toggle.checked).toBe(false);
  expect(screen.queryByText('region,units,price')).toBeNull();
  fireEvent.click(toggle);
  expect(onChange).toHaveBeenLastCalledWith({ ...range, include_first_line: true });
  rerender(view({ ...range, include_first_line: true }));
  expect(screen.getByText('region,units,price')).toBeTruthy();
  expect(screen.getByText('South,4,11')).toBeTruthy();
  expect(screen.queryByText('North,7,9')).toBeNull();
  fireEvent.click(toggle);
  expect(onChange.mock.lastCall[0].include_first_line).toBeFalsy();
});

it('opens the cited lines in their attachment and keeps the frozen quote after replacement or detachment', () => {
  const attachment = { kind: 'file', source_id: 'a', ref: 'rules.txt', label: 'Rules',
    sha256: 'original', excerpt: 'Heading\r\nOther reviewer\u2028Rule R-2\r\nFooter' };
  const cite = { ...attachment, start_line: 3, end_line: 3, quote: 'Rule R-2\r\n', status: 'current' };
  const version = { version: 2, author: 'local', source_receipt: { instruction: 'Label reviewer two',
    sources: [cite], models: [] } };
  const { rerender } = render(<RevisionSources versions={[version]} refs={[attachment]} ro={false} />);
  fireEvent.click(screen.getByText('Sources and generation history'));
  fireEvent.click(screen.getByText('Rules · L3–L3 · current'));
  fireEvent.click(screen.getByText('Read attached source'));
  const current = screen.getByLabelText('Attached source: Rules');
  expect(current.querySelector('mark')?.textContent).toBe(cite.quote);
  expect(current.textContent).toBe(attachment.excerpt);
  cite.status = 'changed';
  rerender(<RevisionSources versions={[version]} refs={[{ ...attachment, sha256: 'replacement', excerpt: 'Rule R-3' }]} ro={false} />);
  expect(screen.getByText('Review changed sources for v2')).toBeTruthy();
  expect(screen.getByText('Read current attachment')).toBeTruthy();
  expect(screen.getByLabelText('Attached source: Rules').querySelector('mark')).toBeNull();
  expect(screen.getByText('Rule R-2')).toBeTruthy();
  expect(screen.getByText('Rule R-3')).toBeTruthy();
  cite.status = 'detached';
  rerender(<RevisionSources versions={[version]} refs={[]} ro={false} />);
  expect(screen.queryByText('Read current attachment')).toBeNull();
  expect(screen.getByText('Rule R-2')).toBeTruthy();
});

it('discloses non-destructive rollback version target, keyboard-focusable diff region and localized aria-labels in VersionDiffView', async () => {
  expect(stringProblems(WORKSHOP_STRINGS)).toEqual([]);
  const { VersionDiffView } = await import('../workshop-studio/VersionDiffView');
  vi.mocked(workshopApi.fetchWorkshopCardDiff).mockResolvedValue({
    ok: true,
    diff: {
      stats: { added: 1, removed: 1, unchanged: 0 },
      rows: [{ kind: 'changed', left_line: 1, left_text: 'Draft v1', right_line: 1, right_text: 'Draft v2' }],
    },
  } as any);
  const card = {
    id: 'card-v',
    kind: 'markdown',
    title: 'Spec',
    pinned: false,
    col_span: 1,
    versions: [
      { version: 1, content: 'Draft v1', author: 'owner', summary: 'v1', created_at: 1 },
      { version: 2, content: 'Draft v2', author: 'jarvis', summary: 'v2', created_at: 2 },
    ],
    comments: [],
  };
  const onRollback = vi.fn();
  const view = render(
    <VersionDiffView
      boardId="board-1"
      card={card as any}
      lang="en"
      onRollback={onRollback}
      onAddComment={async () => true}
      onToggleResolveComment={vi.fn()}
      onRefineWithComments={vi.fn()}
      busy={false}
    />,
  );
  const diffEn = await screen.findByRole('region', { name: 'Side by side version diff' });
  expect(diffEn.tabIndex).toBe(0);
  expect(screen.getByRole('button', { name: 'Restore v1 as latest' }).hasAttribute('disabled')).toBe(false);
  expect(screen.getByText('Restoring v1 creates v3')).toBeTruthy();
  expect(screen.getByLabelText('Comment anchor')).toBeTruthy();
  expect(screen.getByLabelText('Comment text')).toBeTruthy();

  view.rerender(
    <VersionDiffView
      boardId="board-1"
      card={card as any}
      lang="ro"
      onRollback={onRollback}
      onAddComment={async () => true}
      onToggleResolveComment={vi.fn()}
      onRefineWithComments={vi.fn()}
      busy={true}
    />,
  );
  const diffRo = await screen.findByRole('region', { name: 'Diferențe alăturate între versiuni' });
  expect(diffRo.tabIndex).toBe(0);
  expect(screen.getByRole('button', { name: 'Restaurează v1 ca actuală' }).hasAttribute('disabled')).toBe(true);
  expect(screen.getByText('Restaurarea v1 creează v3')).toBeTruthy();
  expect(screen.getByLabelText('Ancora comentariului')).toBeTruthy();
  expect(screen.getByLabelText('Textul comentariului')).toBeTruthy();
});
