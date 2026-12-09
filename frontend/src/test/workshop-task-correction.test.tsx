import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { apiGet, apiPost } from '../api/client';
import { WorkshopBoardTasks } from '../workshop-studio/WorkshopBoardTasks';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

const base = '/api/workshop/boards/board-1/tasks';
const cards = [{ id: 'card-1', title: 'First', versions: [{ version: 1 }] }] as any;
const task = (overrides: any = {}) => ({
  id: 8, board_id: 'board-1', card_id: 'card-1', instruction: 'Improve', status: 'done',
  return_key: 'chat-a', retry_pending: false,
  correction: { revision: 1, text: '', status: 'empty' },
  plan: [], context: { base_version: 1, base_content: 'old', source_receipt: { sources: [], comment_ids: [], prompt_sha256: 'abc' } },
  result: null, ...overrides,
});

beforeEach(() => vi.resetAllMocks());

it('binds launch to the current chat and saves editable correction with CAS', async () => {
  let current = task();
  vi.mocked(apiGet).mockImplementation(async () => ({ ok: true, tasks: [current] }));
  vi.mocked(apiPost).mockImplementation(async (path, body: any) => {
    if (path.endsWith('/correction')) {
      current = task({ correction: { revision: 2, text: body.text, status: 'held' } });
      return { ok: true, task: current };
    }
    return { ok: true, task: current };
  });
  render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={vi.fn()} chatReturnKey="chat-a" />);
  await screen.findByText(/#8 · First · done/);
  fireEvent.change(screen.getByLabelText('Task instruction'), { target: { value: 'Draft' } });
  fireEvent.click(screen.getByText('Launch local task'));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(base,
    { card_id: 'card-1', instruction: 'Draft', return_key: 'chat-a' }, { timeoutMs: 12000 }));
  expect(screen.getByText(/current conversation/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Correction for task #8'), { target: { value: 'Please fix the source' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save correction' }));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${base}/8/correction`,
    { action: 'save', expected_revision: 1, text: 'Please fix the source' }, { timeoutMs: 12000 }));
  expect(screen.getByText(/held for review.*no saved result/i)).toBeTruthy();
});

it('preserves unsaved text on refresh and conflict, then requires review of latest revision', async () => {
  let current = task();
  vi.mocked(apiGet).mockImplementation(async () => ({ ok: true, tasks: [current] }));
  vi.mocked(apiPost).mockRejectedValue({ status: 409, body: { error: 'correction_revision_conflict' } });
  render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={vi.fn()} />);
  const editor = await screen.findByLabelText('Correction for task #8') as HTMLTextAreaElement;
  fireEvent.change(editor, { target: { value: 'My newer draft' } });
  current = task({ correction: { revision: 2, text: 'Other saved text', status: 'held' } });
  fireEvent.click(screen.getByText('Refresh tasks'));
  await waitFor(() => expect(screen.getByText(/Saved revision 2/)).toBeTruthy());
  expect(editor.value).toBe('My newer draft');
  fireEvent.click(screen.getByRole('button', { name: 'Save correction' }));
  await waitFor(() => expect(screen.getAllByText(/Review the latest saved correction/).length).toBeGreaterThan(0));
  expect(editor.value).toBe('My newer draft');
  expect((screen.getByRole('button', { name: 'Save correction' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'Use latest revision' }));
  vi.mocked(apiPost).mockResolvedValue({ ok: true, task: task({ correction: { revision: 3, text: 'My newer draft', status: 'held' } }) });
  fireEvent.click(screen.getByRole('button', { name: 'Save correction' }));
  await waitFor(() => expect(apiPost).toHaveBeenLastCalledWith(`${base}/8/correction`,
    { action: 'save', expected_revision: 2, text: 'My newer draft' }, { timeoutMs: 12000 }));
});

it('offers return only for held inactive exact-key tasks, and keeps text available for manual recovery', async () => {
  let current = task({ correction: { revision: 2, text: 'Check the title', status: 'held' } });
  vi.mocked(apiGet).mockImplementation(async () => ({ ok: true, tasks: [current] }));
  const onReturnCorrection = vi.fn(async () => true);
  const view = render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="ro" onApplied={vi.fn()}
    chatReturnKey="chat-b" onReturnCorrection={onReturnCorrection} />);
  await screen.findByDisplayValue('Check the title');
  expect(screen.queryByRole('button', { name: 'Întoarce în Chat' })).toBeNull();
  expect(screen.getByText(/Revizuiește manual/)).toBeTruthy();
  view.rerender(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="ro" onApplied={vi.fn()}
    chatReturnKey="chat-a" onReturnCorrection={onReturnCorrection} />);
  fireEvent.click(screen.getByRole('button', { name: 'Întoarce în Chat' }));
  await waitFor(() => expect(onReturnCorrection).toHaveBeenCalledWith(current, expect.any(Function)));
  current = task({ status: 'active', retry_pending: true, correction: current.correction });
  fireEvent.click(screen.getByText('Actualizează sarcinile'));
  await waitFor(() => expect(screen.getByText(/Reîncercare în așteptare/)).toBeTruthy());
  expect(screen.queryByRole('button', { name: 'Întoarce în Chat' })).toBeNull();
});

it('keeps edits made during an in-flight save and exposes returned text for copying', async () => {
  let release!: (value: any) => void;
  const pending = new Promise<any>((resolve) => { release = resolve; });
  let current = task();
  vi.mocked(apiGet).mockImplementation(async () => ({ ok: true, tasks: [current] }));
  vi.mocked(apiPost).mockImplementation(async () => pending);
  render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={vi.fn()} />);
  const editor = await screen.findByLabelText('Correction for task #8') as HTMLTextAreaElement;
  fireEvent.change(editor, { target: { value: 'First edit' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save correction' }));
  fireEvent.change(editor, { target: { value: 'Newer edit' } });
  current = task({ correction: { revision: 2, text: 'First edit', status: 'held' } });
  release({ ok: true, task: current });
  await waitFor(() => expect(screen.getByText(/Saved revision 2/)).toBeTruthy());
  expect(editor.value).toBe('Newer edit');
  expect((screen.getByRole('button', { name: 'Save correction' }) as HTMLButtonElement).disabled).toBe(false);
  current = task({ correction: { revision: 3, text: 'First edit', status: 'returned' } });
  fireEvent.click(screen.getByText('Refresh tasks'));
  await waitFor(() => expect(screen.getByText(/Returned to Chat/)).toBeTruthy());
  expect(editor.value).toBe('Newer edit');
  expect(screen.getByText('First edit')).toBeTruthy();
});

it('discards held correction explicitly with its saved revision', async () => {
  let current = task({ correction: { revision: 4, text: 'Saved text', status: 'held' } });
  vi.mocked(apiGet).mockImplementation(async () => ({ ok: true, tasks: [current] }));
  vi.mocked(apiPost).mockImplementation(async () => {
    current = task({ correction: { revision: 5, text: '', status: 'discarded' } });
    return { ok: true, task: current };
  });
  render(<WorkshopBoardTasks boardId="board-1" cards={cards} lang="en" onApplied={vi.fn()} />);
  await screen.findByDisplayValue('Saved text');
  fireEvent.click(screen.getByRole('button', { name: 'Discard saved correction' }));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`${base}/8/correction`,
    { action: 'discard', expected_revision: 4 }, { timeoutMs: 12000 }));
  await screen.findByText(/Correction discarded/);
});
