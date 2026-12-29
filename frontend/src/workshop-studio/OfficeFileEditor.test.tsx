import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { OfficeFileEditor, removeBoardOfficeFile } from './OfficeFileEditor';

const api = vi.hoisted(() => ({
  apiPostOfficePreview: vi.fn(),
  apiEditOffice: vi.fn(),
}));
vi.mock('../api/client', () => api);

const saved = new Map<string, unknown>();
const preview = (text: string) => Response.json({ kind: 'xlsx', total_segments: 1,
  segments: [{ label: 'Sheet1', text, truncated: false }] });

beforeEach(() => {
  saved.clear(); api.apiPostOfficePreview.mockReset(); api.apiEditOffice.mockReset();
  const db = {
    createObjectStore: vi.fn(), close: vi.fn(),
    transaction: () => {
      const tx: { oncomplete?: () => void; onabort?: () => void; onerror?: () => void;
        objectStore: () => Record<string, (key: unknown, other?: unknown) => unknown> } = {
        objectStore: () => ({
          get: (key: unknown) => request(saved.get(String(key))),
          put: (value: unknown, key: unknown) => { saved.set(String(key), value); return request(undefined); },
          delete: (key: unknown) => { saved.delete(String(key)); return request(undefined); },
        }),
      };
      function request(result: unknown) {
        const req = { result };
        queueMicrotask(() => tx.oncomplete?.());
        return req;
      }
      return tx;
    },
  };
  vi.stubGlobal('indexedDB', { open: () => {
    const request: { result: typeof db; onupgradeneeded?: () => void; onsuccess?: () => void } = { result: db };
    queueMicrotask(() => { request.onupgradeneeded?.(); request.onsuccess?.(); });
    return request;
  } });
  vi.stubGlobal('URL', { ...URL, createObjectURL: vi.fn(() => 'blob:office'), revokeObjectURL: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
});

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function choose(name = 'Budget.xlsx') {
  const file = new File(['native bytes'], name, { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
  Object.defineProperty(file, 'arrayBuffer', { value: async () => new TextEncoder().encode('native bytes').buffer });
  fireEvent.change(screen.getByLabelText(/Choose DOCX/), { target: { files: [file] } });
}

it('reviews a safe formula, applies a native copy, downloads the original, and reopens by board', async () => {
  api.apiPostOfficePreview.mockImplementation(async () => preview(api.apiPostOfficePreview.mock.calls.length === 1 ? 'A1: Old\nB1: keep' : 'A1: SUM(B1)\nB1: keep'));
  api.apiEditOffice.mockResolvedValue(new Blob(['edited native bytes'], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }));
  const first = render(<OfficeFileEditor boardId="board-1" lang="en" />);
  choose();
  await waitFor(() => expect(screen.getByLabelText('Current preview').textContent).toContain('Old'));
  fireEvent.change(screen.getByLabelText('Cell (A1)'), { target: { value: 'a1' } });
  fireEvent.click(screen.getByLabelText(/Safe formula/));
  fireEvent.change(screen.getByLabelText('Replacement'), { target: { value: "=cmd|'/C calc'!A0" } });
  fireEvent.click(screen.getByRole('button', { name: 'Review edit' }));
  expect(screen.getByRole('alert').textContent).toContain('Safe formulas use + - * / ^');
  expect(api.apiEditOffice).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Replacement'), { target: { value: '=(B1-1)/Costs!$B$2' } });
  fireEvent.click(screen.getByRole('button', { name: 'Review edit' }));
  await waitFor(() => expect(screen.getByLabelText('Edited preview').textContent).toContain('SUM(B1)'));
  expect(api.apiEditOffice.mock.calls[0][0]).toMatchObject({ kind: 'xlsx', target: 'A1', replacement: '=(B1-1)/Costs!$B$2', sheet: 'Sheet1', formula_mode: true });
  expect(saved.get('board-1')).toMatchObject({ edited: false });
  fireEvent.click(screen.getByRole('button', { name: 'Apply to copy' }));
  await waitFor(() => expect(saved.get('board-1')).toMatchObject({ edited: true }));
  fireEvent.click(screen.getByRole('button', { name: 'Download original' }));
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalled();
  first.unmount();
  render(<OfficeFileEditor boardId="board-1" lang="en" />);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Download edited copy' })).toBeTruthy());
  expect(screen.getByText(/Last applied edit/).textContent).toContain('=(B1-1)/Costs!$B$2');
  await removeBoardOfficeFile('board-1');
  expect(saved.has('board-1')).toBe(false);
});

it('flags an unsupported Office part during review before applying any bytes', async () => {
  api.apiPostOfficePreview.mockResolvedValue(preview('A1: Old'));
  api.apiEditOffice.mockRejectedValue({ status: 422, body: { reason: 'unsupported_office_feature' } });
  render(<OfficeFileEditor boardId="board-2" lang="en" />);
  choose('Report.xlsx');
  await waitFor(() => expect(screen.getByLabelText('Current preview').textContent).toContain('Old'));
  fireEvent.change(screen.getByLabelText('Cell (A1)'), { target: { value: 'A1' } });
  fireEvent.change(screen.getByLabelText('Replacement'), { target: { value: 'New' } });
  fireEvent.click(screen.getByRole('button', { name: 'Review edit' }));
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('unsupported Office part'));
  expect(screen.queryByRole('button', { name: 'Apply to copy' })).toBeNull();
  expect(saved.get('board-2')).toMatchObject({ edited: false });
});

it.each([
  ['docx', 'Report.docx', 'Document', 'Paragraph OLD', undefined],
  ['pptx', 'Deck.pptx', 'Slide 2: Plan', 'Metric OLD', 'Slide 2: Plan'],
] as const)('reviews a %s paragraph and keeps the selected native scope', async (kind, name, label, text, sheet) => {
  api.apiPostOfficePreview.mockResolvedValue(Response.json({ kind, total_segments: 1,
    segments: [{ label, text, truncated: false }] }));
  api.apiEditOffice.mockResolvedValue(new Blob(['copy']));
  render(<OfficeFileEditor boardId={`board-${kind}`} lang="en" />);
  choose(name);
  await waitFor(() => expect(screen.getByLabelText('Current preview').textContent).toContain(text));
  fireEvent.change(screen.getByLabelText('Exact text to replace'), { target: { value: 'OLD' } });
  fireEvent.change(screen.getByLabelText('Replacement'), { target: { value: 'NEW' } });
  fireEvent.click(screen.getByRole('button', { name: 'Review edit' }));
  await waitFor(() => expect(api.apiEditOffice).toHaveBeenCalled());
  expect(api.apiEditOffice.mock.calls[0][0]).toMatchObject({ kind, target: 'OLD', replacement: 'NEW',
    ...(sheet ? { sheet } : {}) });
  expect(api.apiEditOffice.mock.calls[0][0].formula_mode).toBeUndefined();
});
