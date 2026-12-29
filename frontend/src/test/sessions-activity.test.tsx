import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SessionsPanel } from '../panels/sessions';
const { apiGet } = vi.hoisted(() => ({ apiGet: vi.fn<(path: string) => Promise<unknown>>() }));

vi.mock('../api/client', () => ({ apiGet, apiPost: vi.fn(), apiPatch: vi.fn(), apiDelete: vi.fn(), apiDownload: vi.fn() }));
const rows = [
  { id: 'zero', title: 'Zero', source: 'hermes', tool_calls: 0 },
  { id: 'one', title: 'One', source: 'codex', tool_calls: 1 },
  { id: 'three', title: 'Three', source: 'codex', tool_calls: 3 },
  { id: 'unknown', title: 'Unknown', source: 'unknown', tool_calls: null },
];
const ids = () => screen.queryAllByRole('button', { name: /^resume / }).map(button => button.getAttribute('aria-label')!.slice(7));
const choose = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it('requests activity only after opt-in and combines source, no-tools and inclusive bounds on loaded pages', async () => {
  apiGet.mockImplementation(async path => {
    const url = new URL(path, 'http://test');
    return { sessions: url.searchParams.has('activity') ? rows : rows.map(({source, tool_calls, ...row}) => row), next_cursor: null };
  });
  render(<SessionsPanel />);
  await screen.findByText('Zero');
  expect(apiGet.mock.calls[0][0]).not.toContain('activity=');
  expect(screen.queryByTestId('session-tool-count')).toBeNull();
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findAllByText('No recorded calls');
  expect(apiGet.mock.lastCall![0]).toContain('activity=true');
  choose('Filter loaded sessions by source', 'codex');
  expect(ids()).toEqual(['one', 'three']);
  choose('Minimum tool calls', '1'); choose('Maximum tool calls', '1');
  expect(ids()).toEqual(['one']);
  choose('Filter loaded sessions by source', 'all');
  expect(ids()).toEqual(['one']);
  choose('Minimum tool calls', '2');
  expect(screen.getByText('The minimum cannot exceed the maximum.')).toBeTruthy();
  expect(screen.queryByText('No loaded sessions match these filters')).toBeNull();
  choose('Minimum tool calls', ''); choose('Maximum tool calls', '0');
  expect(ids()).toEqual(['zero']);
  fireEvent.click(screen.getByLabelText('Only sessions with no recorded calls'));
  expect(ids()).toEqual(['zero']);
  fireEvent.click(screen.getByRole('button', { name: 'Reset filters for sessions' }));
  expect(ids()).toEqual(['zero', 'one', 'three', 'unknown']);
  expect(screen.getByText('Unknown recorded calls')).toBeTruthy();
  choose('Filter loaded sessions by source', 'unknown');
  expect(ids()).toEqual(['unknown']);
});

it('filters activity on older archived project pages without fetching again for local choices', async () => {
  apiGet.mockImplementation(async path => {
    const url = new URL(path, 'http://test');
    const project = url.searchParams.get('project_id');
    if (!project) return { sessions: [{ id: 'filed', title: 'Filed', project_id: 'board_1', source: 'hermes', tool_calls: 0 }], next_cursor: null };
    return { project_id: project, sessions: url.searchParams.has('cursor')
      ? [{ id: 'older', title: 'Older', project_id: project, source: 'codex', tool_calls: 4 }]
      : [{ id: 'recent', title: 'Recent', project_id: project, source: 'hermes', tool_calls: 0 }],
    next_cursor: url.searchParams.has('cursor') ? null : 'older' };
  });
  render(<SessionsPanel />);
  await screen.findByText('Filed');
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findAllByText('No recorded calls');
  fireEvent.click(screen.getByRole('tab', { name: 'archived' }));
  await screen.findByText('Filed');
  fireEvent.click(screen.getByLabelText('Filter sessions by project board_1'));
  await screen.findByText('Recent');
  fireEvent.click(screen.getByLabelText('Load older sessions'));
  await screen.findByText('Older');
  const reads = apiGet.mock.calls.length;
  choose('Filter loaded sessions by source', 'codex');
  choose('Minimum tool calls', '4'); choose('Maximum tool calls', '4');
  expect(ids()).toEqual(['older']);
  expect(apiGet.mock.calls.length).toBe(reads);
  expect(apiGet.mock.lastCall![0]).toContain('activity=true');
  expect(apiGet.mock.lastCall![0]).toContain('archived=true');
  expect(apiGet.mock.lastCall![0]).toContain('project_id=board_1');
});

it('does not present invented activity values on a legacy guest list', async () => {
  apiGet.mockImplementation(async path => {
    if (path.startsWith('/sessions/page')) throw { status: 403 };
    return { sessions: [{ id: 'legacy', title: 'Legacy' }] };
  });
  render(<SessionsPanel />);
  await screen.findByText('Legacy');
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findByText('Source and tool counts are unavailable on this account or hub.');
  expect(screen.getByText('Legacy')).toBeTruthy();
  expect(screen.queryByTestId('session-tool-count')).toBeNull();
  expect(screen.queryByLabelText('Filter loaded sessions by source')).toBeNull();
});

it('keeps browsing older pages when the hub ignores the activity option', async () => {
  apiGet.mockImplementation(async path => path.includes('cursor=')
    ? { sessions: [{ id: 'older', title: 'Older' }], next_cursor: null }
    : { sessions: [{ id: 'plain', title: 'Plain' }], next_cursor: 'more' });
  render(<SessionsPanel />);
  await screen.findByText('Plain');
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findByText('Source and tool counts are unavailable on this account or hub.');
  fireEvent.click(screen.getByLabelText('Load older sessions'));
  await screen.findByText('Older');
  expect(screen.getByText('Plain')).toBeTruthy();
  expect(apiGet.mock.lastCall![0]).not.toContain('activity=');
  expect(screen.queryByTestId('session-tool-count')).toBeNull();
});

it('rejects mixed activity rows instead of treating them as an older hub', async () => {
  apiGet.mockResolvedValue({ sessions: [rows[0], { id: 'partial', source: 'hermes' }], next_cursor: null });
  render(<SessionsPanel />);
  await screen.findByText('Zero');
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findByText(/invalid session page/);
  expect(screen.queryByTestId('session-tool-count')).toBeNull();
});

it('keeps activity on archive pages and discards a late activity page after turning it off', async () => {
  let release!: (value: unknown) => void;
  apiGet.mockImplementation(path => {
    const url = new URL(path, 'http://test');
    if (url.searchParams.has('cursor')) return new Promise(resolve => { release = resolve; });
    return Promise.resolve({ sessions: url.searchParams.has('activity') ? rows : [{ id: 'plain', title: 'Plain' }], next_cursor: url.searchParams.has('activity') ? 'older' : null });
  });
  render(<SessionsPanel />);
  await screen.findByText('Plain');
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findAllByText('No recorded calls');
  fireEvent.click(screen.getByLabelText('Load older sessions'));
  await waitFor(() => expect(release).toBeDefined());
  fireEvent.click(screen.getByLabelText('Show source and tool counts'));
  await screen.findByText('Plain');
  await act(async () => release({ sessions: [{ id: 'stale', title: 'Stale', source: 'native', tool_calls: 4 }], next_cursor: null }));
  expect(screen.queryByText('Stale')).toBeNull();
  fireEvent.click(screen.getByRole('tab', { name: 'archived' }));
  await screen.findByText('Plain');
  expect(apiGet.mock.lastCall![0]).toContain('archived=true');
  expect(apiGet.mock.lastCall![0]).not.toContain('activity=true');
});

it('asks the hub for Telegram chats on every page, keeps the project, and keeps the import source apart', async () => {
  const saved = [
    { id: 'desk', title: 'Desk', project_id: 'board_1', delivery_channel: 'unknown', source: 'native', tool_calls: 0 },
    { id: 'moved', title: 'Moved', project_id: 'board_1', delivery_channel: 'unknown', source: 'hermes', tool_calls: 0 },
    { id: 'phone', title: 'Phone', project_id: 'board_1', delivery_channel: 'telegram', source: 'native', tool_calls: 0 },
    { id: 'ride', title: 'Ride', project_id: 'board_1', delivery_channel: 'telegram', source: 'native', tool_calls: 0 },
  ];
  apiGet.mockImplementation(async path => {
    const asked = new URL(path, 'http://test').searchParams;
    const telegram = asked.get('telegram');
    const project = asked.get('project_id');
    const kept = saved.filter(row => !telegram || (row.delivery_channel === 'telegram') === (telegram === 'only'));
    const at = asked.has('cursor') ? 1 : 0;
    return { sessions: kept.slice(at, at + 1), next_cursor: at ? null : 'older',
      ...(project ? { project_id: project } : {}), ...(telegram ? { telegram } : {}) };
  });
  render(<SessionsPanel />);
  await screen.findByText('Desk');
  expect(screen.queryByTestId('telegram-badge')).toBeNull();
  fireEvent.click(screen.getByLabelText('Filter sessions by project board_1'));
  await screen.findByText('Desk');

  choose('Filter sessions by Telegram', 'only');
  await screen.findByText('Phone');       // two pages away without the filter
  expect(screen.getByTestId('telegram-badge')).toBeTruthy();
  fireEvent.click(screen.getByLabelText('Load older sessions'));
  await screen.findByText('Ride');
  expect(ids()).toEqual(['phone', 'ride']);
  const older = new URL(apiGet.mock.lastCall![0], 'http://test').searchParams;
  expect([older.get('telegram'), older.get('project_id'), older.get('cursor')]).toEqual(['only', 'board_1', 'older']);

  choose('Filter sessions by Telegram', 'hide');
  await screen.findByText('Desk');
  fireEvent.click(screen.getByLabelText('Load older sessions'));
  await screen.findByText('Moved');
  expect(ids()).toEqual(['desk', 'moved']);
  fireEvent.click(screen.getByRole('tab', { name: 'archived' }));
  await screen.findByText('Desk');
  const archived = new URL(apiGet.mock.lastCall![0], 'http://test').searchParams;
  expect([archived.get('archived'), archived.get('telegram'), archived.get('project_id')]).toEqual(['true', 'hide', 'board_1']);
  fireEvent.click(screen.getByRole('button', { name: 'Reset filters for sessions' }));
  await screen.findByText('Desk');
  expect(apiGet.mock.lastCall![0]).not.toMatch(/telegram=|project_id=/);
});

it('says so instead of listing everything when an older hub does not know the Telegram filter', async () => {
  apiGet.mockResolvedValue({ sessions: [{ id: 'desk', title: 'Desk' }], next_cursor: null });
  render(<SessionsPanel />);
  await screen.findByText('Desk');
  choose('Filter sessions by Telegram', 'only');
  await screen.findByText(/This hub cannot filter Telegram chats/);
  expect(screen.queryByText('Desk')).toBeNull();
  choose('Filter sessions by Telegram', '');
  await screen.findByText('Desk');
});
