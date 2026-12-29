import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { InputBar } from '../cockpit';

/* H576: a document in **Attach → Files**: its pages, what its text leaves out, and why one is not read. */
const t = { transmit: 'Transmit', placeholder: 'Message', channel: 'Chat' };
const choose = (container: HTMLElement, name: string) =>
  fireEvent.change(container.querySelector('.office-file-input')!, { target: { files: [new File(['%PDF-'], name)] } });
const page = (number: number, text = `Words of page ${number}`) =>
  ({ label: `Page ${number}`, text, truncated: false, offset: 0, total_characters: text.length, number });
const pages = (first: number, last: number) => Array.from({ length: last - first + 1 }, (_, i) => page(first + i));
const area = () => screen.getByRole('textbox', { name: 'Select a passage' }) as HTMLTextAreaElement;

it('shows a PDF by page with what its text leaves out, goes to other pages and sends one of them', async () => {
  const notes = ['pages 3-4 of its 70 hold no text that can be read, such as a scan'];
  const fetcher = vi.fn(async (url: string) => {
    const asked = new URL(url, 'http://local').searchParams.get('pages');
    return Response.json({ kind: 'pdf', segments: asked ? pages(69, 70) : [page(1), page(2), page(3, ''), ...pages(4, 32)],
      total_segments: 70, pages: { unit: 'page', total: 70 }, notes });
  });
  vi.stubGlobal('fetch', fetcher);
  const submit = vi.fn();
  const { container } = render(<InputBar onSubmit={submit} t={t}/>);
  fireEvent.change(screen.getByPlaceholderText('Message'), { target: { value: 'What is decided?' } });
  choose(container, 'Report.pdf');
  await waitFor(() => expect(area().value).toBe('Words of page 1'));
  expect(screen.getByRole('note').textContent).toContain(notes[0]);
  expect(screen.getByText(/32 \/ 70 pages/)).toBeTruthy();
  fireEvent.change(screen.getByRole('combobox', { name: 'Choose a sheet or document' }), { target: { value: '2' } });
  expect(screen.getByText('There is no text to read here.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Attach shown text' }));
  expect(screen.queryByText(/Passage attached/)).toBeNull();

  const range = screen.getByRole('textbox', { name: /Show other parts/ });
  fireEvent.change(range, { target: { value: 'last' } });
  fireEvent.click(screen.getByRole('button', { name: 'Show' }));
  expect(screen.getByRole('status').textContent).toContain('one number or a range');
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.change(range, { target: { value: '69-70' } });
  fireEvent.click(screen.getByRole('button', { name: 'Show' }));
  await waitFor(() => expect(area().value).toBe('Words of page 69'));
  expect(fetcher.mock.calls[1][0]).toBe('/api/canvas/office-preview?kind=pdf&pages=69-70');
  fireEvent.click(screen.getByRole('button', { name: 'Attach shown text' }));
  fireEvent.click(screen.getByRole('button', { name: 'Done reviewing' }));
  fireEvent.click(screen.getByRole('button', { name: 'Transmit' }));
  expect(submit).toHaveBeenCalledExactlyOnceWith('What is decided?', undefined,
    [{ name: 'Report.pdf · Page 69', text: 'Words of page 69' }], false, { awaitAdmission: true });
});

it('reads on in one long sheet and keeps the other sheets', async () => {
  const sheet = (label: string, number: number, offset: number, total: number, text: string) =>
    ({ label, text, truncated: offset + 12000 < total, offset, total_characters: total, number });
  const fetcher = vi.fn(async (url: string) => Response.json({ kind: 'xlsx', total_segments: 2, pages: { unit: 'sheet', total: 2 },
    segments: url.includes('offset') ? [sheet('Long', 2, 12000, 12010, 'the end')]
      : [sheet('Short', 1, 0, 5, 'short'), sheet('Long', 2, 0, 12010, 'the start')] }));
  vi.stubGlobal('fetch', fetcher);
  const { container } = render(<InputBar onSubmit={vi.fn()} t={t}/>);
  choose(container, 'Costs.xlsx');
  await waitFor(() => expect(area().value).toBe('short'));
  expect(screen.queryByRole('button', { name: 'Next page' })).toBeNull();
  fireEvent.change(screen.getByRole('combobox', { name: 'Choose a sheet or document' }), { target: { value: '1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  await waitFor(() => expect(area().value).toBe('the end'));
  expect(fetcher.mock.calls[1][0]).toBe('/api/canvas/office-preview?kind=xlsx&offset=12000&pages=2');
  fireEvent.change(screen.getByRole('combobox', { name: 'Choose a sheet or document' }), { target: { value: '0' } });
  expect(area().value).toBe('short');
});

it('says in the words of the hub why an old format is not read, and takes no other kind of file', async () => {
  const detail = 'This is a Word file of the old format, which Nerva does not read: open it in the program that made it and save it as .docx.';
  const fetcher = vi.fn(async () => Response.json({ error: 'This document is not read', detail }, { status: 422 }));
  vi.stubGlobal('fetch', fetcher);
  const { container } = render(<InputBar onSubmit={vi.fn()} t={t}/>);
  choose(container, 'Minutes.doc');
  await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(detail));
  expect(fetcher.mock.calls[0]).toEqual(['/api/canvas/office-preview?kind=doc', expect.anything()]);
  choose(container, 'setup.exe');
  expect(screen.getByRole('alert').textContent).toContain('Choose a PDF');
  expect(fetcher).toHaveBeenCalledTimes(1);
});
