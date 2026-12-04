import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { WorkshopBoardTasks } from '../workshop-studio/WorkshopBoardTasks';
import { apiGet, apiPost } from '../api/client';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

const cards = [
  { id: 'card-1', title: 'First', versions: [{ version: 1 }] },
  { id: 'card-2', title: 'Second', versions: [{ version: 1 }] },
] as any;
const base = '/api/workshop/boards/board-1/tasks';

beforeEach(() => { vi.resetAllMocks(); });

it('launches two card tasks with bounded instructions and shows durable plan and result', async () => {
  let tasks: any[] = [];
  vi.mocked(apiGet).mockImplementation(async () => ({ ok: true, tasks }));
  vi.mocked(apiPost).mockImplementation(async (_path, body: any) => {
    tasks = [...tasks, { id: tasks.length + 1, board_id: 'board-1', card_id: body.card_id,
      instruction: body.instruction, status: 'active', plan: [{ title: 'Generate local draft', status: 'pending' }],
      context: { base_version: 1, base_content: 'old', source_receipt: { sources: [], comment_ids: [], prompt_sha256: 'abc' } }, result: null }];
    return { ok: true };
  });
  render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={vi.fn()} />);
  await screen.findByText('No board tasks yet.');
  fireEvent.change(screen.getByLabelText('Task instruction'), { target: { value: 'Draft first' } });
  fireEvent.click(screen.getByText('Launch local task'));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(base, { card_id: 'card-1', instruction: 'Draft first' }, { timeoutMs: 12000 }));
  await screen.findByText('#1 · First · active');
  fireEvent.change(screen.getByLabelText('Target card'), { target: { value: 'card-2' } });
  fireEvent.change(screen.getByLabelText('Task instruction'), { target: { value: 'Draft second' } });
  fireEvent.click(screen.getByText('Launch local task'));
  await screen.findByText('#2 · Second · active');
  fireEvent.click(screen.getAllByText('Inputs and plan')[0]);
  expect(screen.getAllByText('Generate local draft · pending')).toHaveLength(2);
});

it('requires explicit approval to apply a result and allows cancellation', async () => {
  const task = { id: 8, board_id: 'board-1', card_id: 'card-1', instruction: 'Improve', status: 'done',
    plan: [{ title: 'Generate local draft', status: 'done' }],
    context: { base_version: 1, base_content: 'old', source_receipt: { sources: [], comment_ids: [], prompt_sha256: 'abc' } },
    result: { content: 'proposed content', author: 'workshop:strict-local', source_receipt: { models: [] } } };
  const cancel = { ...task, id: 9, status: 'active', result: null };
  vi.mocked(apiGet).mockResolvedValue({ ok: true, tasks: [task, cancel] });
  vi.mocked(apiPost).mockResolvedValue({ ok: true });
  const applied = vi.fn();
  render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={applied} />);
  await screen.findByText('proposed content');
  expect(applied).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Approve and apply to card'));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${base}/8/approve`, {}, { timeoutMs: 12000 }));
  expect(applied).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByText('Cancel task'));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${base}/9/cancel`, {}, { timeoutMs: 12000 }));
});

it('selects an available card as cards arrive or disappear and keeps a valid choice', async () => {
  vi.mocked(apiGet).mockResolvedValue({ ok: true, tasks: [] });
  vi.mocked(apiPost).mockResolvedValue({ ok: true });
  const view = render(<WorkshopBoardTasks boardId="board-1" cards={[]} lang="en" onApplied={vi.fn()} />);
  const target = screen.getByLabelText('Target card') as HTMLSelectElement;
  const launch = screen.getByText('Launch local task') as HTMLButtonElement;
  fireEvent.change(screen.getByLabelText('Task instruction'), { target: { value: 'Draft' } });
  expect(launch.disabled).toBe(true);

  view.rerender(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={vi.fn()} />);
  await waitFor(() => expect(launch.disabled).toBe(false));
  fireEvent.click(launch);
  await waitFor(() => expect(apiPost).toHaveBeenLastCalledWith(base,
    { card_id: 'card-1', instruction: 'Draft' }, { timeoutMs: 12000 }));
  await waitFor(() => expect((screen.getByLabelText('Task instruction') as HTMLInputElement).value).toBe(''));
  fireEvent.change(screen.getByLabelText('Task instruction'), { target: { value: 'Draft choice' } });
  fireEvent.change(target, { target: { value: 'card-2' } });
  view.rerender(<WorkshopBoardTasks boardId="board-1" cards={[cards[1], cards[0]]} lang="en" onApplied={vi.fn()} />);
  expect(target.value).toBe('card-2');
  fireEvent.click(launch);
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(base,
    { card_id: 'card-2', instruction: 'Draft choice' }, { timeoutMs: 12000 }));
  await waitFor(() => expect((screen.getByLabelText('Task instruction') as HTMLInputElement).value).toBe(''));
  fireEvent.change(screen.getByLabelText('Task instruction'), { target: { value: 'Draft again' } });
  await waitFor(() => expect(launch.disabled).toBe(false));

  view.rerender(<WorkshopBoardTasks boardId="board-1" cards={[cards[0]]} lang="en" onApplied={vi.fn()} />);
  await waitFor(() => expect(target.value).toBe('card-1'));
  fireEvent.click(launch);
  await waitFor(() => expect(apiPost).toHaveBeenLastCalledWith(base,
    { card_id: 'card-1', instruction: 'Draft again' }, { timeoutMs: 12000 }));
});
