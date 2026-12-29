// @ts-nocheck
/* H184 — the save dialog of the system, paste, trash and "show in folder", through the Files page. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { FilesPanel } from '../panels/files';
import { FileTooLarge, pastedFiles, readBase64, readDataUrl, safeFileName, saveAs } from '../native-files';

const ROOTS = { roots: [{ id: 'r1', label: 'share', path: '/srv/share' }], max_bytes: 104857600, reveal: true };
const TOP = { path: '', hidden: 0, truncated: false, max_bytes: 1, entries: [{ name: 'notes.txt', kind: 'file', size: 5, modified: 1 }] };
const answer = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

let calls;
function hub(more = () => null, roots = ROOTS) {
  calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || 'GET', body: typeof init.body === 'string' ? JSON.parse(init.body) : init.body });
    return more(String(url), init) || (String(url).includes('/api/files/roots') ? answer(200, roots) : String(url).includes('/api/files/list') ? answer(200, TOP) : answer(404, {}));
  });
}
/** A system save dialog: where it was asked, what was written, how it ended. */
function dialog(pick = async () => null) {
  const seen = { asked: [], written: [], end: '' };
  globalThis.showSaveFilePicker = vi.fn(async (options) => {
    seen.asked.push(options.suggestedName);
    seen.loadedBefore = calls?.some((c) => c.url.includes('/download'));
    await pick();
    return { createWritable: async () => ({
      write: async (part) => { seen.written.push(part instanceof Blob ? part : new TextDecoder().decode(part)); },
      close: async () => { seen.end = 'closed'; }, abort: async () => { seen.end = 'aborted'; } }) };
  });
  return seen;
}
const parts = (chunks, length) => new Response(new ReadableStream({ start(c) { chunks.forEach((x) => c.enqueue(new TextEncoder().encode(x))); c.close(); } }),
  { status: 200, headers: { 'Content-Length': String(length) } });

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });
afterEach(() => { delete globalThis.showSaveFilePicker; });

describe('saving from the Files page', () => {
  it('asks where to save before it loads anything, then writes the file there as it arrives', async () => {
    hub((url) => (url.includes('/api/files/download') ? parts(['he', 'llo'], 5) : null));
    const seen = dialog();
    render(<FilesPanel />);
    fireEvent.click(await screen.findByText('download'));
    expect(await screen.findByText('saved notes.txt')).toBeTruthy();
    expect(seen).toMatchObject({ asked: ['notes.txt'], loadedBefore: false, written: ['he', 'llo'], end: 'closed' });
  });

  it('a closed dialog is no error and asks the hub for nothing', async () => {
    hub();
    dialog(async () => { throw new DOMException('closed', 'AbortError'); });
    render(<FilesPanel />);
    fireEvent.click(await screen.findByText('download'));
    await waitFor(() => expect(globalThis.showSaveFilePicker).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 10));
    expect(calls.some((c) => c.url.includes('/download'))).toBe(false);
    expect(screen.queryByText(/not downloaded/)).toBeNull();
  });

  it('a file that arrives short is thrown away, and the page says so', async () => {
    hub((url) => (url.includes('/api/files/download') ? parts(['he'], 5) : null));
    const seen = dialog();
    render(<FilesPanel />);
    fireEvent.click(await screen.findByText('download'));
    expect(await screen.findByText(/not downloaded/)).toBeTruthy();
    expect(seen.end).toBe('aborted');
  });

  it('without the dialog, or where the page may not open it, the browser downloads as before', async () => {
    const clicked = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click() { clicked.push(this.download); });
    URL.createObjectURL = vi.fn(() => 'blob:x'); URL.revokeObjectURL = vi.fn();
    expect(await saveAs('a.txt', async () => new Blob(['x']))).toBe('handed_over');
    dialog(async () => { throw new DOMException('no gesture', 'SecurityError'); });
    expect(await saveAs('../b\u202etxt.exe', async () => new Blob(['x']))).toBe('handed_over');
    expect(clicked).toEqual(['a.txt', '_btxt.exe']);
  });
});

describe('trash, show in folder and paste', () => {
  it('asks for the trash with a card, and shows a file in its folder', async () => {
    hub((url) => (url.includes('/trash') ? answer(202, { pending: 7 }) : url.includes('/reveal') ? answer(200, { ok: true }) : null));
    render(<FilesPanel />);
    fireEvent.click(await screen.findByText('to trash…'));
    expect(await screen.findByText(/notes\.txt to the trash waits for your decision · card #7/)).toBeTruthy();
    fireEvent.click(screen.getByText('show in folder'));
    expect(await screen.findByText('notes.txt is shown in the file manager')).toBeTruthy();
    expect(calls.filter((c) => /trash|reveal/.test(c.url)).map((c) => c.body)).toEqual([{ root: 'r1', path: 'notes.txt' }, { root: 'r1', path: 'notes.txt' }]);
  });

  it('does not offer to open a folder of another computer', async () => {
    hub(undefined, { ...ROOTS, reveal: false });
    render(<FilesPanel />);
    await screen.findByText('download');
    expect(screen.queryByText('show in folder')).toBeNull();
  });

  it('uploads a pasted picture under a name with its time', async () => {
    hub((url, init) => (init.method === 'PUT' ? answer(201, { path: 'x.png', size: 1 }) : null));
    render(<FilesPanel />);
    fireEvent.paste(await screen.findByLabelText('drop files here to upload'), { clipboardData: { files: [new File(['p'], 'image.png', { type: 'image/png' })] } });
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(new URL(calls.find((c) => c.method === 'PUT').url, 'http://x').searchParams.get('name')).toMatch(/^pasted \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.png$/);
    expect(pastedFiles({ files: [new File(['a'], 'my photo.png', { type: 'image/png' })] })[0].name).toBe('my photo.png');
    expect(pastedFiles(null)).toEqual([]);
  });
});

describe('names and base64', () => {
  it.each([['a/b\\c.txt', 'a_b_c.txt'], ['..\\..\\.bashrc', '_.._.bashrc'], ['CON.txt', '_CON.txt'], ['  .  ', 'file'], ['', 'file'],
    ['photo\u202egnp.exe', 'photognp.exe'], ['notițe 1.md', 'notițe 1.md'], [`${'x'.repeat(300)}.pdf`, `${'x'.repeat(176)}.pdf`]])(
    'offers %j as %j', (name, safe) => { expect(safeFileName(name)).toBe(safe); });

  it('refuses a file over the limit before it reads a byte', async () => {
    const read = vi.spyOn(FileReader.prototype, 'readAsDataURL');
    await expect(readDataUrl(new Blob(['12345']), 4)).rejects.toBeInstanceOf(FileTooLarge);
    expect(read).not.toHaveBeenCalled();
    expect(await readBase64(new Blob(['hi']))).toBe('aGk=');
  });
});
