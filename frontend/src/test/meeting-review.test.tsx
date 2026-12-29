import React from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { apiFetchOnce } from '../api/client';
import { MeetingReview } from '../workshop-studio/MeetingReview';
import type { WorkshopBoard } from '../workshop-studio/types';

const ownerEvents = vi.hoisted(() => ({ publish: null as null | ((session: { signed_in: boolean; csrf?: string }) => void) }));
vi.mock('../api/client', () => ({ apiFetchOnce: vi.fn() }));
vi.mock('../api/owner-session', () => ({
  ownerSession: () => ({ signed_in: true, csrf: 'first' }),
  onOwnerSession: (fn: typeof ownerEvents.publish) => { ownerEvents.publish = fn; return () => { ownerEvents.publish = null; }; },
}));

const board = { id: 'board-1', title: 'Test board', updated_at: 4, context_refs: [], cards: [] } as unknown as WorkshopBoard;
const response = (items: unknown[], truncated = false, suspicious = false) =>
  Response.json({ ok: true, items, truncated, suspicious });

beforeEach(() => { vi.mocked(apiFetchOnce).mockReset(); ownerEvents.publish = null; });

it('previews locally, keeps evidence visible, and saves only selected escaped Markdown', async () => {
  const save = vi.fn().mockResolvedValue(true);
  vi.mocked(apiFetchOnce).mockResolvedValue(response([
    { kind: 'decision', text: 'Choose A', assignee: '', line: 2, quote: 'Quoted decision' },
    { kind: 'action', text: 'Send private text', assignee: 'Other', line: 5, quote: 'Private quote' },
  ]));
  render(<MeetingReview board={board} ro={false} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  fireEvent.change(screen.getByLabelText('Meeting text'), { target: { value: 'A meeting transcript' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview suggestions' }));
  await waitFor(() => expect(screen.getAllByLabelText('Include')).toHaveLength(2));
  expect(apiFetchOnce).toHaveBeenCalledWith('/api/workshop/transcript/preview', expect.objectContaining({
    method: 'POST', body: { transcript: 'A meeting transcript' },
  }));
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByText('Quoted decision')).toBeTruthy();
  expect(screen.getByText(/Line 2/)).toBeTruthy();
  fireEvent.click(screen.getAllByLabelText('Include')[0]);
  fireEvent.change(screen.getAllByLabelText('Wording')[0], { target: { value: 'Use ![hidden](https://elsewhere)' } });
  fireEvent.change(screen.getAllByLabelText('Owner')[0], { target: { value: 'Alice' } });
  const markdown = screen.getByText(/## Decisions/);
  expect(markdown.textContent).toContain('!\\[hidden\\](https://elsewhere)');
  expect(markdown.textContent).not.toContain('Send private text');
  fireEvent.click(screen.getByRole('button', { name: 'Save to Test board' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save).toHaveBeenCalledWith('Meeting review', markdown.textContent, 4);
  expect((screen.getByLabelText('Meeting text') as HTMLTextAreaElement).value).toBe('');
});

it('drops stale previews after the transcript or board changes', async () => {
  const pending: Array<(value: Response) => void> = [];
  vi.mocked(apiFetchOnce).mockImplementation(() => new Promise(resolve => pending.push(resolve)));
  const save = vi.fn().mockResolvedValue(true);
  const view = render(<MeetingReview board={board} ro={false} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  fireEvent.change(screen.getByLabelText('Meeting text'), { target: { value: 'First' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview suggestions' }));
  fireEvent.change(screen.getByLabelText('Meeting text'), { target: { value: 'Second' } });
  pending[0](response([{ kind: 'decision', text: 'Stale', assignee: '', line: 1, quote: 'old' }]));
  await waitFor(() => expect(screen.queryByText('Stale')).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: 'Preview suggestions' }));
  view.rerender(<MeetingReview board={{ ...board, id: 'board-2', title: 'Other' }} ro={false} busy={false} save={save} />);
  pending[1](response([{ kind: 'decision', text: 'Wrong board', assignee: '', line: 1, quote: 'old' }]));
  await waitFor(() => expect((screen.getByLabelText('Meeting text') as HTMLTextAreaElement).value).toBe(''));
  expect(screen.queryByText('Wrong board')).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it('requires warning review, supports manual items, and surfaces failed saves', async () => {
  const save = vi.fn().mockResolvedValue(false);
  vi.mocked(apiFetchOnce).mockResolvedValue(response([], true, true));
  render(<MeetingReview board={board} ro={true} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Revizuiește notițele ședinței sau un document'));
  fireEvent.change(screen.getByLabelText('Textul ședinței'), { target: { value: 'Întâlnire' } });
  fireEvent.click(screen.getByRole('button', { name: 'Previzualizează' }));
  await waitFor(() => expect(screen.getByText(/Nu s-au găsit sugestii/)).toBeTruthy());
  fireEvent.click(screen.getByRole('button', { name: 'Adaugă acțiune' }));
  fireEvent.change(screen.getByLabelText('Formulare'), { target: { value: 'Trimite raportul' } });
  fireEvent.change(screen.getByLabelText('Responsabil'), { target: { value: 'Ana' } });
  expect(screen.getByText(/## Acțiuni/).textContent).toContain('Responsabil: Ana');
  expect((screen.getByRole('button', { name: 'Salvează pe Test board' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByLabelText('Am verificat avertismentele'));
  fireEvent.click(screen.getByRole('button', { name: 'Salvează pe Test board' }));
  await waitFor(() => expect(screen.getByText(/Nu s-a salvat/)).toBeTruthy());
  expect(save).toHaveBeenCalledWith('Rezumatul ședinței', expect.stringContaining('Trimite raportul'), 4);
});

it('keeps a selected blank action from disappearing silently on save', () => {
  render(<MeetingReview board={board} ro={false} busy={false} save={vi.fn()} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  fireEvent.click(screen.getByRole('button', { name: 'Add decision' }));
  fireEvent.change(screen.getByLabelText('Wording'), { target: { value: 'Keep the budget' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add action' }));
  const save = screen.getByRole('button', { name: 'Save to Test board' }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.click(screen.getAllByLabelText('Include')[1]);
  expect(save.disabled).toBe(false);
});

it('accepts a source quote longer than 4,000 characters without storing it in the card', async () => {
  const save = vi.fn().mockResolvedValue(true);
  const quote = 'Source line. '.repeat(400);
  vi.mocked(apiFetchOnce).mockResolvedValue(response([
    { kind: 'decision', text: 'Keep punctuation: one (two).', assignee: '', line: 42, quote },
  ]));
  render(<MeetingReview board={board} ro={false} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  fireEvent.change(screen.getByLabelText('Meeting text'), { target: { value: 'Short transcript' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview suggestions' }));
  await waitFor(() => expect(document.querySelector('blockquote')?.textContent).toBe(quote));
  fireEvent.click(screen.getByLabelText('Include'));
  expect(screen.getByText(/## Decisions/).textContent).toContain('Keep punctuation: one (two).');
  fireEvent.click(screen.getByRole('button', { name: 'Save to Test board' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save.mock.calls[0][1]).not.toContain('Source line.');
});

it('discards transcript on owner session change even when the board is unchanged', async () => {
  const save = vi.fn();
  render(<MeetingReview board={board} ro={false} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  fireEvent.change(screen.getByLabelText('Meeting text'), { target: { value: 'Private transcript' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add decision' }));
  expect((screen.getByLabelText('Meeting text') as HTMLTextAreaElement).value).toBe('Private transcript');
  ownerEvents.publish?.({ signed_in: true, csrf: 'second' });
  await waitFor(() => expect((screen.getByLabelText('Meeting text') as HTMLTextAreaElement).value).toBe(''));
  expect(screen.queryByLabelText('Include')).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it('rejects invalid UTF-8 files before preview and leaves the board untouched', async () => {
  const save = vi.fn();
  render(<MeetingReview board={board} ro={false} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  const file = new File([new Uint8Array([0xff])], 'invalid.txt', { type: 'text/plain' });
  Object.defineProperty(file, 'arrayBuffer', { value: vi.fn().mockResolvedValue(new Uint8Array([0xff]).buffer) });
  const input = screen.getByLabelText('Or open a UTF-8 text file');
  fireEvent.change(input, { target: { files: [file] } });
  await waitFor(() => expect(screen.getByText(/valid UTF-8 text/)).toBeTruthy());
  expect(file.arrayBuffer).toHaveBeenCalledTimes(1);
  expect(apiFetchOnce).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
});

it('reads a document by sentence and keeps each task with its source on the card', async () => {
  const save = vi.fn().mockResolvedValue(true);
  vi.mocked(apiFetchOnce).mockResolvedValue(response([
    { kind: 'action', text: 'Staff must lock their screens.', assignee: '', line: 4, page: 2, quote: 'Staff must\nlock their screens.' },
    { kind: 'action', text: 'Visitors shall sign in.', assignee: '', line: 9, page: null, quote: 'Visitors shall sign in.' },
  ]));
  render(<MeetingReview board={board} ro={false} busy={false} save={save} />);
  fireEvent.click(screen.getByText('Review meeting notes or a document'));
  fireEvent.change(screen.getByLabelText('What the text is'), { target: { value: 'document' } });
  fireEvent.change(screen.getByLabelText('Document text'), { target: { value: 'A policy memo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview suggestions' }));
  await waitFor(() => expect(screen.getAllByLabelText('Include')).toHaveLength(2));
  expect(apiFetchOnce).toHaveBeenCalledWith('/api/workshop/transcript/preview', expect.objectContaining({
    body: { transcript: 'A policy memo', source: 'document' },
  }));
  expect(screen.getByText(/Page 2 · Line 4/)).toBeTruthy();
  expect(document.querySelector('blockquote')?.textContent).toBe('Staff must\nlock their screens.');
  screen.getAllByLabelText('Include').forEach(box => fireEvent.click(box));
  fireEvent.change(screen.getAllByLabelText('Wording')[1], { target: { value: 'Buy a visitor book' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save to Test board' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save).toHaveBeenCalledWith('Tasks from a document', [
    '## Actions',
    '- [ ] Staff must lock their screens. (Source: Page 2 · Line 4)',
    '- [ ] Buy a visitor book (Source: Line 9, “Visitors shall sign in.”)',
  ].join('\n'), 4);
});

it('drops what one reading found when the text is read the other way', async () => {
  vi.mocked(apiFetchOnce).mockResolvedValue(response([{ kind: 'decision', text: 'Choose A', assignee: '', line: 1, quote: 'Decision: Choose A' }]));
  render(<MeetingReview board={board} ro={true} busy={false} save={vi.fn()} />);
  fireEvent.click(screen.getByText('Revizuiește notițele ședinței sau un document'));
  fireEvent.change(screen.getByLabelText('Textul ședinței'), { target: { value: 'Decision: Choose A' } });
  fireEvent.click(screen.getByRole('button', { name: 'Previzualizează' }));
  await waitFor(() => expect(screen.getAllByLabelText('Include')).toHaveLength(1));
  fireEvent.change(screen.getByLabelText('Ce este textul'), { target: { value: 'document' } });
  expect(screen.queryByLabelText('Include')).toBeNull();
  expect((screen.getByLabelText('Textul documentului') as HTMLTextAreaElement).value).toBe('Decision: Choose A');
});
