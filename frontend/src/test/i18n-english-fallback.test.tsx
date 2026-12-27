/* H136 — a translation that is not finished. The real pages are drawn in Romanian after some of the Romanian texts
   have been taken out of the tables, or left blank, before anything reads them: each is the English one on the page,
   and the rest of the page stays Romanian. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { V2 } from '../data';
import { catalogProblems, catalogs, defineCatalog, defineStrings, pick, plural, stringProblems, textsOf } from '../frame/strings';
import { InputBar } from '../cockpit';
import { KanbanView } from '../panels/kanban/KanbanView';
import * as kanban from '../panels/kanban/api';
import { AppearanceProvider, type AppearanceApi } from '../theme/appearance-context';
import { TurnFailureNote } from '../turn-failure';
import type { TurnFailure } from '../turn-failure';
import { statusWord } from '../panels/job-words';
import { WorkshopSearch } from '../workshop-studio/WorkshopSearch';
import { translate, translatePlural } from '../workspace/i18n';
import { mockFetch, SIGNED_OUT } from '../workspace/test/mockApi';
import { renderApp } from '../workspace/test/render';

/** What Romanian has not been given yet, and what is blank in it. A path is `key.key`, as the table is nested. */
const { MISSING, BLANK } = vi.hoisted(() => ({
  MISSING: ['transmit', 'newBoard', 'collapse', 'col.triage', 'query', 'auth.login.title', 'usage.count.questions.few'],
  BLANK: ['search', 'auth.login.desc'],
}));

vi.mock('../frame/strings', async (original) => {
  const real = await original<typeof import('../frame/strings')>();
  const cut = (table: any, path = ''): any => (!table || typeof table !== 'object' || Array.isArray(table) ? table
    : Object.fromEntries(Object.entries(table).map(([key, value]) => [key, path ? `${path}.${key}` : key, value] as const)
      .filter(([, at]) => !MISSING.includes(at)).map(([key, at, value]) => [key, BLANK.includes(at) ? ' ' : cut(value, at)])));
  const unfinished = (tables: any): any => Object.fromEntries(Object.entries(tables).map(([lang, table]) => [lang, lang === 'ro' ? cut(table) : table]));
  return { ...real,
    defineCatalog: ((tables: any) => real.defineCatalog(unfinished(tables))) as typeof real.defineCatalog,
    defineStrings: ((tables: any) => real.defineStrings(unfinished(tables))) as typeof real.defineStrings };
});
vi.mock('../panels/kanban/api', async (original) => ({ ...await original<object>(), fetchBoards: vi.fn(), fetchBoard: vi.fn(), fetchProjects: vi.fn(),
  fetchProfiles: vi.fn(), fetchAssignees: vi.fn(), fetchOrchestration: vi.fn(), createKanbanSocket: vi.fn(), fetchActiveWorkers: vi.fn() }));

beforeEach(() => { document.documentElement.lang = 'ro'; });
afterEach(() => { cleanup(); document.documentElement.lang = 'en'; });

const inRomanian = (page: React.ReactNode) => render(<AppearanceProvider value={{ preferences: { lang: 'ro' }, setPreference: vi.fn(), status: 'idle',
  error: '', retry: vi.fn(), motion: 'normal' } as unknown as AppearanceApi}>{page}</AppearanceProvider>);

describe('a page whose Romanian is not finished', () => {
  it('names the button of the message box in English when that name is missing', () => {
    render(<InputBar t={pick<any>(V2.I18N, 'ro')} lang="ro" agent="jarvis" agents={[]} selectedTurn sessionId="s" onSubmit={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy();
    expect(V2.I18N.ro.directReply).toBe('Răspuns direct');
  });

  it('draws the board with English where a text, a whole column or a sentence with a name in it is missing', async () => {
    vi.mocked(kanban.fetchBoards).mockResolvedValue({ current: 'alpha', boards: [{ slug: 'alpha', name: 'Alpha' }] } as any);
    vi.mocked(kanban.fetchBoard).mockResolvedValue({ columns: [{ name: 'triage', tasks: [{ id: 't_1', title: 'Alpha card', status: 'triage' }] }, { name: 'ready', tasks: [] }],
      assignees: [], tenants: [], latest_event_id: 1, now: 1 } as any);
    vi.mocked(kanban.fetchProjects).mockResolvedValue({ projects: [] } as any);
    vi.mocked(kanban.fetchProfiles).mockResolvedValue({ profiles: [], editable: false } as any);
    vi.mocked(kanban.fetchAssignees).mockResolvedValue({ assignees: [] } as any);
    vi.mocked(kanban.fetchOrchestration).mockResolvedValue({ orchestrator_profile: null, resolved_orchestrator_profile: '', default_assignee: null,
      resolved_default_assignee: '', auto_decompose: false } as any);
    vi.mocked(kanban.fetchActiveWorkers).mockResolvedValue({ workers: [], count: 0, checked_at: 1 } as any);
    vi.mocked(kanban.createKanbanSocket).mockReturnValue({ close: vi.fn() } as any);
    const { container } = inRomanian(<KanbanView />);
    expect(await screen.findByText('Alpha card')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'New board' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Collapse Triage' })).toBeTruthy();
    expect(container.textContent).toContain('Pregătite');          // the column beside it
    expect(container.innerHTML).not.toMatch(/undefined|newBoard|col\.triage/);
  });

  it('labels a field of the workshop in English when its label is missing, and a button when its name is blank', () => {
    render(<WorkshopSearch lang="ro" />);
    expect(screen.getByText('Găsește lucrări salvate')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Search' })).toBeTruthy();
    expect(screen.getByLabelText('Search projects, sources, artifacts and chats')).toBeTruthy();
  });

  it('asks an employee of the Workspace to sign in, in English where Romanian has no words', async () => {
    mockFetch({ 'GET /api/workspace/session': SIGNED_OUT });
    renderApp('/workspace/');
    expect(await screen.findByRole('heading', { level: 1, name: 'Sign in' })).toBeTruthy();
    expect(screen.getByText('Use the email and password of your work account.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Conectează-te' }));
    expect(await screen.findByText('Introdu parola.')).toBeTruthy();
    expect(translate('ro', 'auth.login.title')).toBe('Sign in');
    expect(translatePlural('ro', 'usage.count.questions', 3)).toBe('3 questions');
    expect(translatePlural('ro', 'usage.count.questions', 20)).toBe('20 de întrebări');
    expect(translate('de' as 'en', 'auth.login.submit')).toBe('Sign in');        // a language the app does not have
  });

  it('shows a text of a panel in English when the catalogue of the pages has it blank', async () => {
    vi.resetModules();
    vi.doMock('../romanian/catalogue.json', () => ({ default: { Cancel: ' ', Close: 'Închide' } }));
    const pages = await import('../romanian/words');
    await act(async () => { await pages.loadRomanian(); });
    expect([pages.say('Cancel'), pages.say('Close'), pages.say('Not in it at all')]).toEqual(['Cancel', 'Închide', 'Not in it at all']);
    vi.doUnmock('../romanian/catalogue.json');
  });
});

describe('what the hub names', () => {
  const failed = (failure: object) => {
    const { container } = render(<TurnFailureNote lang="ro" failure={{ source: 'provider', title: 'It went wrong', action: 'Do this.', model: null, status: 401,
      retryable: false, retry_after: null, billing_url: null, ...failure } as unknown as TurnFailure} />);
    return container.textContent;
  };

  it('is said as the hub wrote it, in English, when the page has no Romanian for it', () => {
    expect(failed({ code: 'a_new_kind', provider: 'openai' })).toMatch(/It went wrong\..*Do this\./);
    expect([statusWord('failed', true), statusWord('postponed', true)]).toEqual(['eșuată', 'postponed']);
  });

  it('is said in Romanian for a sign-in that Nous Portal refused, without sending the owner to a key', () => {
    expect(failed({ code: 'auth', provider: 'nous-portal' })).toMatch(/Nous Portal nu a acceptat conectarea ta\..*conectează-te din nou/);
    expect(failed({ code: 'auth', provider: 'openai' })).toContain('Înlocuiește cheia');
  });
});

describe('the English under every catalogue', () => {
  it('fills each text that any language lacks, whatever is missing from it', () => {
    /** *table* without every other text, list entry and function. */
    let n = 0;
    const half = (table: any): any => (Array.isArray(table) ? table.map(half)
      : table && typeof table === 'object' ? Object.fromEntries(Object.entries(table).filter(([, value]) => typeof value === 'object' || (n += 1) % 2).map(([key, value]) => [key, half(value)])) : table);
    expect(catalogs().length).toBeGreaterThan(20);
    for (const written of [...catalogs()]) {
      const english = new Map(textsOf(written.en));
      const made = defineCatalog(Object.fromEntries(Object.entries(written).map(([lang, table]) => [lang, lang === 'en' ? table : half(table)])) as { en: object; ro: object });
      for (const [lang, table] of Object.entries(made)) {
        const shown = new Map(textsOf(table));
        expect([...shown.keys()].filter((path) => english.has(path)).sort(), lang).toEqual([...english.keys()].sort());
        for (const [path, text] of shown) expect(text.trim() || !english.get(path)?.trim(), `${lang}.${path}`).toBeTruthy();
      }
    }
  });

  it('is told by the check all the same: a gap that English fills is still a gap', () => {
    const words = defineCatalog<any, 'ro' | 'ja'>({
      en: { open: 'Open', of: (a: string, b: string) => `${a} of ${b}`, days: ['Mon', 'Tue'], state: { on: 'On', off: 'Off' } },
      ro: { of: (a: string) => `${a} din`, days: ['Lun'], state: { on: '', off: 'Oprit', gone: 'Dus' } },
      ja: { open: '開く', of: (a: string, b: string) => `${b}の${a}`, days: ['月', '火'], state: 'オン' },
    });
    expect([words.ro.open, words.ro.of('1', '2'), words.ro.days, words.ro.state.on, words.ro.state.off]).toEqual(['Open', '1 din', ['Lun', 'Tue'], 'On', 'Oprit']);
    expect([words.ja.open, words.ja.state]).toEqual(['開く', { on: 'On', off: 'Off' }]);
    expect(catalogProblems(words).sort()).toEqual([
      '"of" has placeholders {⟦0⟧,⟦1⟧} in en but {⟦0⟧} in ro', '"state" is a table in en but not in ja',
      'ro has "state.gone", which en does not', 'ro is missing "days.1"', 'ro is missing "open"', 'ro.state.on is blank']);
    const days = defineStrings({ en: { left: { one: '{n} day', few: '{n} days', other: '{n} days' } }, ro: { left: { one: '{n} zi', few: '', other: '{n} de zile' } } });
    expect([plural('ro', pick(days, 'ro').left, 3), plural('ro', pick(days, 'ro').left, 21)]).toEqual(['3 days', '21 de zile']);
    expect(stringProblems(days)).toEqual(['ro.left is blank']);
  });
});
