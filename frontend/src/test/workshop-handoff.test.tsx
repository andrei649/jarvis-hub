import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { apiGetBlob, apiPost } from '../api/client';
import { WorkshopHandoff } from '../workshop-studio/WorkshopHandoff';

vi.mock('../api/client', () => ({ apiGetBlob: vi.fn(), apiPost: vi.fn() }));

const preview = { title: 'Board', sha256: 'a'.repeat(64), bytes: 300, card_count: 1, version_count: 2,
  source_manifest: [{ source_id: 'src-1', sha256: 'b'.repeat(64) }], source_labels: ['Notes'],
  cards: [{ title: 'Artifact', kind: 'markdown', versions: 2, latest_excerpt: 'latest' }], origin_verified: false };

beforeEach(() => { vi.resetAllMocks(); });

it('previews a frozen snapshot before saving to an explicitly chosen destination', async () => {
  vi.mocked(apiPost).mockResolvedValue({ snapshot_id: 'snapshot-1', preview });
  vi.mocked(apiGetBlob).mockResolvedValue(new Blob(['{"test":true}'], { type: 'application/json' }));
  const write = vi.fn().mockResolvedValue(undefined);
  const close = vi.fn().mockResolvedValue(undefined);
  const picker = vi.fn().mockResolvedValue({ createWritable: async () => ({ write, close }) });
  Object.defineProperty(window, 'showSaveFilePicker', { configurable: true, value: picker });
  render(<WorkshopHandoff boardId="board-1" lang="en" onImported={vi.fn()} />);
  expect(screen.getByText(/Office originals and edited binaries saved in this browser/)).toBeTruthy();
  fireEvent.click(screen.getByText('Preview copy'));
  await screen.findByText('latest');
  expect(apiPost).toHaveBeenCalledWith('/api/workshop/boards/board-1/handoff/preview', {}, { admin: true });
  expect(apiGetBlob).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Choose destination and save'));
  await waitFor(() => expect(picker).toHaveBeenCalled());
  expect(write).toHaveBeenCalledOnce();
  expect(close).toHaveBeenCalledOnce();
  expect(apiGetBlob).toHaveBeenCalledWith('/api/workshop/handoff/download/snapshot-1', { admin: true });
});

it('allows inspect and import on an empty profile only after a local file is chosen', async () => {
  vi.mocked(apiPost).mockImplementation(async (path) => path.endsWith('/inspect')
    ? { preview } : { board: { id: 'board-new' } });
  const imported = vi.fn();
  render(<WorkshopHandoff lang="ro" onImported={imported} />);
  expect(screen.queryByText('Importă ca planșă nouă')).toBeNull();
  const input = screen.getByLabelText('Alege un fișier portabil') as HTMLInputElement;
  const file = new File(['{"payload":{},"sha256":"test"}'], 'copy.json', { type: 'application/json' });
  Object.defineProperty(file, 'text', { value: async () => '{"payload":{},"sha256":"test"}' });
  fireEvent.change(input, { target: { files: [file] } });
  await waitFor(() => expect((screen.getByText('Verifică fișierul') as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByText('Verifică fișierul'));
  await screen.findByText('latest');
  fireEvent.click(screen.getByText('Importă ca planșă nouă'));
  await waitFor(() => expect(imported).toHaveBeenCalledWith('board-new'));
  expect(apiPost).toHaveBeenCalledWith(`/api/workshop/handoff/import?expected_sha256=${'a'.repeat(64)}`,
    { payload: {}, sha256: 'test' }, { admin: true });
});
