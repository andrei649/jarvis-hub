import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { AppearanceProvider, type AppearanceApi } from '../theme/appearance-context';
import { KANBAN_LOCALES, en, ro } from '../panels/kanban/i18n';
import { KanbanView } from '../panels/kanban/KanbanView';
import * as api from '../panels/kanban/api';

vi.mock('../panels/kanban/api', () => ({
  fetchBoards: vi.fn(),
  fetchBoard: vi.fn(),
  fetchProjects: vi.fn(),
  fetchProfiles: vi.fn(),
  fetchAssignees: vi.fn(),
  fetchOrchestration: vi.fn(),
  createKanbanSocket: vi.fn(),
  createTask: vi.fn(),
  patchTask: vi.fn(),
  bulkTasks: vi.fn(),
  deleteTask: vi.fn(),
  createBoard: vi.fn(),
  updateBoard: vi.fn(),
  deleteBoard: vi.fn(),
  dispatch: vi.fn(),
  fetchTask: vi.fn(),
  fetchLog: vi.fn(),
  addComment: vi.fn(),
  uploadAttachment: vi.fn(),
  downloadAttachment: vi.fn(),
  fetchActiveWorkers: vi.fn(),
  reassignTask: vi.fn(),
  updateProfileDescription: vi.fn(),
}));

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

beforeEach(() => {
  localStorage.clear();
  vi.mocked(api.fetchBoards).mockResolvedValue({
    current: 'alpha',
    boards: [{ slug: 'alpha', name: 'Alpha', project_id: null, default_workspace_kind: 'scratch' }],
  });
  vi.mocked(api.fetchBoard).mockResolvedValue({
    columns: [
      { name: 'triage', tasks: [{ id: 't_1', title: 'Alpha card', status: 'triage' }] },
      { name: 'ready', tasks: [] },
      { name: 'running', tasks: [] },
      { name: 'done', tasks: [] },
    ],
    assignees: [],
    tenants: [],
    latest_event_id: 1,
    now: 1,
  });
  vi.mocked(api.fetchProjects).mockResolvedValue({ projects: [] });
  vi.mocked(api.fetchProfiles).mockResolvedValue({ profiles: [], editable: false });
  vi.mocked(api.fetchAssignees).mockResolvedValue({ assignees: [] });
  vi.mocked(api.fetchOrchestration).mockResolvedValue({
    orchestrator_profile: null,
    resolved_orchestrator_profile: '',
    default_assignee: null,
    resolved_default_assignee: '',
    auto_decompose: false,
  });
  vi.mocked(api.fetchActiveWorkers).mockResolvedValue({ workers: [], count: 0, checked_at: 1 });
  vi.mocked(api.createKanbanSocket).mockReturnValue({ close: vi.fn(), socket: {} as WebSocket });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('F45 Kanban Romanian locale, live switching, and Nerva rebrand', () => {
  it('ships a complete ro bundle in KANBAN_LOCALES with Nerva project and notification copy', () => {
    expect(KANBAN_LOCALES.ro).toBe(ro);
    expect(Object.keys(ro).sort()).toEqual(Object.keys(en).sort());
    expect(Object.keys(ro.col).sort()).toEqual(Object.keys(en.col).sort());
    expect(Object.keys(ro.notify).sort()).toEqual(Object.keys(en.notify).sort());
    expect(Object.keys(ro.ui).sort()).toEqual(Object.keys(en.ui).sort());
    for (const bundle of Object.values(KANBAN_LOCALES)) {
      expect(bundle.projectHintCmd).toBe('nerva project');
      expect(bundle.notify.gaveUpBody).not.toContain('Hermes');
      expect(bundle.notify.crashedTitle).not.toContain('Hermes');
      expect(bundle.notify.timedOutTitle).not.toContain('Hermes');
    }
  });

  it('re-renders Kanban column labels and actions live when AppearanceProvider switches EN to RO', async () => {
    const { rerender } = render(
      <AppearanceProvider value={makeAppearance('en')}>
        <KanbanView />
      </AppearanceProvider>,
    );
    expect(await screen.findByText('Alpha card')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Collapse Triage/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'New board' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Kanban board' })).toBeTruthy();

    rerender(
      <AppearanceProvider value={makeAppearance('ro')}>
        <KanbanView />
      </AppearanceProvider>,
    );
    expect(screen.getByRole('button', { name: /Restrânge Triaj/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Sarcină nouă în Triaj' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Panou nou' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Sarcină nouă' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Statistici și diagnostice' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Cere dispecerizare' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Panou Kanban' })).toBeTruthy();
  });
});
