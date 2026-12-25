import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { WorkshopSearch } from '../workshop-studio/WorkshopSearch';
import { apiGet, apiPost } from '../api/client';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), getToken: () => '', getAdminToken: () => '' }));
let ownerChanged: (() => void) | null = null;
vi.mock('../api/owner-session', () => ({ csrfToken: () => '', onOwnerSession: (fn: () => void) => {
  ownerChanged = fn; return () => { ownerChanged = null; };
} }));

beforeEach(() => {
  vi.resetAllMocks();
  ownerChanged = null;
  vi.mocked(apiPost).mockResolvedValue({ hits: [], truncated: false });
});

it('pages chat results independently from workshop results, including an empty middle page', async () => {
  vi.mocked(apiGet).mockResolvedValue({ ok: true, hits: [{ kind: 'project', board_id: 'board-1',
    title: 'Board result', snippet: 'workshop match' }], truncated: false });
  vi.mocked(apiPost).mockReset().mockResolvedValueOnce({ hits: [{ session_id: 'chat-1', turn: 1,
    role: 'user', timestamp: null, agent_id: null, snippet: 'first chat' }], truncated: true,
    stopped_by: 'limit', next_cursor: 'c1' })
    .mockResolvedValueOnce({ hits: [], truncated: true, stopped_by: 'page_budget', next_cursor: 'c2' })
    .mockResolvedValueOnce({ hits: [{ session_id: 'chat-2', turn: 2, role: 'user',
      timestamp: null, agent_id: null, snippet: 'last chat' }], truncated: false });
  render(<WorkshopSearch lang="en" />);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'match' } });
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
  await screen.findByText('first chat');
  fireEvent.click(screen.getByRole('button', { name: 'Next chat page' }));
  await screen.findByText('Chat page 2');
  expect(screen.getByText('Board result')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Next chat page' }));
  await screen.findByText('last chat');
  fireEvent.click(screen.getByRole('button', { name: 'Previous chat page' }));
  expect(screen.getByText('Chat page 2')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Previous chat page' }));
  expect(screen.getByText('first chat')).toBeTruthy();
  expect(apiPost).toHaveBeenNthCalledWith(2, '/sessions/search',
    { query: 'match', limit: 20, cursor: 'c1' }, { admin: true, timeoutMs: 12000 });
  expect(apiPost).toHaveBeenCalledTimes(3);
});

it('keeps chat results on page failure and clears them after owner change', async () => {
  vi.mocked(apiGet).mockResolvedValue({ ok: true, hits: [], truncated: false });
  vi.mocked(apiPost).mockReset().mockResolvedValueOnce({ hits: [{ session_id: 'chat-1', turn: 1,
    role: 'user', timestamp: null, agent_id: null, snippet: 'first chat' }], truncated: true,
    stopped_by: 'limit', next_cursor: 'c1' })
    .mockRejectedValueOnce(new Error('offline'));
  render(<WorkshopSearch lang="ro" />);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'match' } });
  fireEvent.click(screen.getByRole('button', { name: 'Caută' }));
  await screen.findByText('first chat');
  fireEvent.click(screen.getByRole('button', { name: 'Pagina următoare din conversații' }));
  await screen.findByText('Căutarea conversațiilor nu este disponibilă. Încearcă din nou.');
  expect(screen.getByText('first chat')).toBeTruthy();
  act(() => ownerChanged?.());
  expect(screen.queryByText('first chat')).toBeNull();
});

it('offers the next chat page with a partial coverage warning and clears chats on 403', async () => {
  vi.mocked(apiGet).mockResolvedValue({ ok: true, hits: [], truncated: false });
  vi.mocked(apiPost).mockReset().mockResolvedValueOnce({ hits: [{ session_id: 'chat-1', turn: 1,
    role: 'user', timestamp: null, agent_id: null, snippet: 'first chat' }], truncated: false,
    stopped_by: 'scan_cap', next_cursor: 'c1' })
    .mockRejectedValueOnce(Object.assign(new Error('signed out'), { status: 403 }));
  render(<WorkshopSearch lang="en" />);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'match' } });
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
  await screen.findByText('first chat');
  expect(screen.getByText(/Results are limited/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Next chat page' }));
  await screen.findByText('Chat search needs owner access.');
  expect(screen.queryByText('first chat')).toBeNull();
});

it('searches a bounded server index and reopens the exact artifact version', async () => {
  vi.mocked(apiGet).mockImplementation(async (path) => path.startsWith('/api/workshop/search')
    ? { ok: true, hits: [{ kind: 'artifact', board_id: 'board-1', card_id: 'card-1', version: 1,
      title: 'Duplicate', snippet: 'old phrase' }], truncated: false }
    : { ok: true, item: { kind: 'artifact', board_id: 'board-1', card_id: 'card-1', title: 'Duplicate', version: 1,
      versions: [1, 2], content: 'old phrase', dependencies: { sources: [{ source_id: 'src-1', label: 'Attached',
        status: 'detached', start_line: 1, end_line: 1 }], cards: [] } } });
  const openBoard = vi.fn();
  render(<WorkshopSearch lang="en" onOpenBoard={openBoard} />);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'old phrase' } });
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
  await screen.findByText('Workshop results');
  expect(apiGet).toHaveBeenCalledWith('/api/workshop/search?query=old%20phrase&limit=20', { timeoutMs: 12000 });
  fireEvent.click(screen.getByRole('button', { name: 'Open exact result' }));
  await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/workshop/inspect?board_id=board-1&card_id=card-1&version=1',
    { timeoutMs: 12000 }));
  expect(await screen.findByText(/Source detached/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Open board' }));
  expect(openBoard).toHaveBeenCalledWith('board-1');
});

it('verifies a chat turn against the current redacted transcript', async () => {
  vi.mocked(apiPost).mockResolvedValue({ hits: [{ session_id: 'chat-1', turn: 2, role: 'user',
    timestamp: 'now', agent_id: null, snippet: 'exact words' }], truncated: false });
  vi.mocked(apiGet).mockImplementation(async (path) => path.startsWith('/api/workshop/search')
    ? { ok: true, hits: [], truncated: false }
    : { schema_version: 1, session_id: 'chat-1', scope: 'retained_current_history', redacted: true,
      turns: [{ turn: 2, role: 'user', timestamp: 'now', agent_id: null, content: 'the exact words here' }] });
  render(<WorkshopSearch lang="en" />);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'exact words' } });
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
  await screen.findByText('Chat results');
  fireEvent.click(screen.getByRole('button', { name: 'Open exact result' }));
  expect(await screen.findByText('the exact words here')).toBeTruthy();
  // H640: a long chat has the message only on the page that starts with it.
  expect(vi.mocked(apiGet).mock.lastCall![0]).toBe('/sessions/chat-1/transcript?references=true&from_turn=2');
});
