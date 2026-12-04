import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { WorkshopBoardTasks } from '../workshop-studio/WorkshopBoardTasks';
import { apiGet, apiPost } from '../api/client';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

it('does not reopen an old board when its approval finishes after navigation', async () => {
  let finishApproval!: () => void;
  const approval = new Promise<void>((resolve) => { finishApproval = resolve; });
  const applied = vi.fn();
  const cards = [{ id: 'card-1', title: 'First' }] as any;
  const task = { id: 8, board_id: 'board-a', card_id: 'card-1', instruction: 'Improve', status: 'done',
    plan: [], context: { base_version: 1, base_content: 'old', source_receipt: {
      sources: [], comment_ids: [], prompt_sha256: 'abc' } },
    result: { content: 'draft', author: 'local', source_receipt: { models: [] } } };
  vi.mocked(apiGet).mockImplementation(async (path) => ({ ok: true,
    tasks: String(path).includes('board-a') ? [task] : [] }));
  vi.mocked(apiPost).mockImplementation(async () => { await approval; return { ok: true }; });

  const view = render(<WorkshopBoardTasks key="board-a" boardId="board-a" cards={cards}
    lang="en" onApplied={() => applied('board-a')} />);
  fireEvent.click(await screen.findByText('Approve and apply to card'));
  await waitFor(() => expect(apiPost).toHaveBeenCalledOnce());
  view.rerender(<WorkshopBoardTasks key="board-b" boardId="board-b" cards={cards}
    lang="en" onApplied={() => applied('board-b')} />);
  await screen.findByText('No board tasks yet.');
  finishApproval();
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(3));
  expect(applied).not.toHaveBeenCalled();
});
