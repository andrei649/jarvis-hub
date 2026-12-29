/* Memory → Local documents: the owner names a folder on the page itself. The setting behind it
   (local_docs.folders) had no row until 2026-12-27, so nothing could name one. fetch is mocked. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { LocalDocsPanel } from '../gap';

let folders: Record<string, string>;
let owner: boolean;
let sent: { url: string; body: any }[];
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body), headers: new Headers() });

beforeEach(() => {
  folders = {}; owner = true; sent = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.body) sent.push({ url, body: JSON.parse(String(init.body)) });
    if (url.includes('/api/admin/settings')) {
      if (!owner) return reply({ detail: 'admin token required' }, 401);
      if (init?.method !== 'PUT') return reply({ local_docs: [{ key: 'folders', value: folders, kind: 'json' }] });
      const next = JSON.parse(String(init.body)).values.folders;
      if (Object.values(next).some((path) => !String(path).startsWith('/'))) return reply({ error: 'invalid settings', details: ['folders: papers: expected the full path of a folder, from the root of the disk'] }, 422);
      folders = next;
      return reply({ updated: 1 });
    }
    if (url.endsWith('/api/local-docs/index')) return reply({ files_indexed: 3 });
    return reply({ status: 'never run', available: Object.keys(folders) });
  }));
});

const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('LocalDocsPanel', () => {
  it('takes a folder, reads it, and takes it off the list again', async () => {
    render(<LocalDocsPanel />);
    expect(await screen.findByText(/^No folder yet\./)).toBeTruthy();
    type('name of the folder', 'papers');
    type('full path of the folder', '/home/you/papers');
    fireEvent.click(screen.getByRole('button', { name: 'add folder' }));
    expect(await screen.findByText('papers is on the list; press index to read it')).toBeTruthy();
    expect(sent[sent.length - 1].body).toEqual({ values: { folders: { papers: '/home/you/papers' } } });
    fireEvent.click(await screen.findByRole('button', { name: 'index' }));
    expect(await screen.findByText('indexed 3 file(s)')).toBeTruthy();
    expect(sent[sent.length - 1].body).toEqual({ key: 'papers' });
    fireEvent.click(screen.getByRole('button', { name: 'take off the list' }));
    await waitFor(() => expect(folders).toEqual({}));
  });

  it('says why a folder was refused and keeps what was typed', async () => {
    render(<LocalDocsPanel />);
    await screen.findByLabelText('name of the folder');
    type('name of the folder', 'papers');
    type('full path of the folder', 'papers');
    fireEvent.click(screen.getByRole('button', { name: 'add folder' }));
    expect(await screen.findByText(/expected the full path of a folder/)).toBeTruthy();
    expect((screen.getByLabelText('full path of the folder') as HTMLInputElement).value).toBe('papers');
  });

  it('shows the names and no form to who is not the owner', async () => {
    owner = false; folders = { papers: '/home/you/papers' };
    render(<LocalDocsPanel />);
    expect(await screen.findByText('papers')).toBeTruthy();
    expect(screen.queryByLabelText('name of the folder')).toBeNull();
    expect(screen.queryByText('/home/you/papers')).toBeNull();
  });
});
