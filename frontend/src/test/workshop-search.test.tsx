import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { WorkshopSearch } from '../workshop-studio/WorkshopSearch';
import { apiGet, apiPost } from '../api/client';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), getToken: () => '', getAdminToken: () => '' }));
vi.mock('../api/owner-session', () => ({ csrfToken: () => '' }));

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(apiPost).mockResolvedValue({ hits: [], truncated: false });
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
});
