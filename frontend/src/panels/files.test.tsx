// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { FilesPanel, humanSize } from './files';
import { CONSOLE_PANELS } from '../console-routes';
import { useDocket } from '../docket/useDocket';
import { actionFailures, clearActionFailures } from '../api/client';

const ROOTS = { roots: [{ id: 'r1', label: 'share', path: '/srv/share' }], max_bytes: 104857600, preview_bytes: 262144,
  configured_by: 'JARVIS_FILE_BROWSER_DIRS' };
const TOP = { path: '', hidden: 3, truncated: false, max_bytes: 104857600, entries: [
  { name: 'docs', kind: 'dir', modified: 1 }, { name: 'notes.txt', kind: 'file', size: 12, modified: 1 }] };
const DOCS = { path: 'docs', hidden: 0, truncated: false, max_bytes: 104857600, entries: [
  { name: 'plan.md', kind: 'file', size: 7, modified: 1 }] };

function hub(routes) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : init.body;
    calls.push({ url: String(url), method, body, headers: init.headers });
    const answer = routes(String(url), method, body);
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body,
      blob: async () => new Blob(['x']) };
  });
  return calls;
}

const standard = (url, method) => {
  if (url.includes('/api/files/roots')) return { status: 200, body: ROOTS };
  if (url.includes('/api/files/list') && url.includes('path=docs')) return { status: 200, body: DOCS };
  if (url.includes('/api/files/list')) return { status: 200, body: TOP };
  if (url.includes('/api/files/read')) return { status: 200, body: { path: 'notes.txt', size: 12, binary: false, text: 'hello owner', truncated: false } };
  if (url.includes('/api/files/delete') && method === 'POST') return { status: 202, body: { pending: 41 } };
  if (url.includes('/api/files/rename') && method === 'POST') return { status: 202, body: { pending: 42 } };
  if (url.includes('/api/files/mkdir')) return { status: 201, body: { ok: true } };
  if (url.includes('/api/files/upload')) return { status: 403, body: { error: 'denied_name', detail: 'that name is never shown or written' } };
  return { status: 404, body: {} };
};

beforeEach(() => { localStorage.clear(); clearActionFailures(); vi.restoreAllMocks(); });

describe('Files panel', () => {
  it('is registered as an admin console panel', () => {
    expect(CONSOLE_PANELS).toContainEqual({ id: 'files', label: 'Files', group: 'Admin', component: 'FilesPanel' });
  });

  it('lists the approved folder, says how many names were hidden, and previews a file', async () => {
    const calls = hub(standard);
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    expect(screen.getByText(/3 hidden/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('open notes.txt'));
    expect(await screen.findByText('hello owner')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('open docs'));
    await screen.findByLabelText('open plan.md');
    expect(calls.some((c) => c.url.includes('/api/files/list') && c.url.includes('path=docs'))).toBe(true);
  });

  it('says what to do when no folder can be shown, and what is wrong with the ones that are listed', async () => {
    const none = (more) => (url) => url.includes('/api/files/roots') ? { status: 200, body: { ...ROOTS, roots: [], supported: true, separator: ':', listed: false, ...more } } : { status: 404, body: {} };
    hub(none({}));
    const first = render(<FilesPanel />);
    expect(await screen.findByText(/workspace, outputs and reports appear here once/)).toBeTruthy();
    expect(screen.getByText(/full path in the .env file of the hub, then restart the hub/)).toBeTruthy();
    expect(screen.getByTestId('files-example').textContent).toBe('NERVA_FILE_BROWSER_DIRS=/srv/papers:/srv/photos');
    first.unmount();
    hub(none({ listed: true, separator: ';' }));
    const second = render(<FilesPanel />);
    expect(await screen.findByText(/None of the folders you listed can be shown/)).toBeTruthy();
    expect(screen.getByTestId('files-example').textContent).toBe('NERVA_FILE_BROWSER_DIRS=D:\\Papers;D:\\Photos');
    second.unmount();
    hub(none({ supported: false }));
    render(<FilesPanel />);
    expect(await screen.findByText('This page does not work on this system.')).toBeTruthy();
  });

  it('asks the decision inbox for a delete and a rename instead of doing them', async () => {
    const calls = hub(standard);
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    fireEvent.click(screen.getAllByText('delete…')[1]);
    expect(await screen.findByText(/card #41 in the decision inbox/)).toBeTruthy();
    expect(calls.find((c) => c.url.includes('/api/files/delete')).body).toEqual({ root: 'r1', path: 'notes.txt' });
    fireEvent.click(screen.getAllByText('rename…')[1]);
    fireEvent.change(screen.getByLabelText('to'), { target: { value: 'renamed.txt' } });
    fireEvent.click(screen.getByText('ask'));
    expect(await screen.findByText(/card #42/)).toBeTruthy();
    expect(calls.find((c) => c.url.includes('/api/files/rename')).body).toEqual({ root: 'r1', path: 'notes.txt', new_name: 'renamed.txt' });
  });

  it('puts the card on the docket as soon as the hub has it, without waiting for the next poll', async () => {
    const waiting = [];
    hub((url, method) => {
      if (url.includes('/api/files/delete') && method === 'POST') {
        waiting.push({ id: 41, agent: 'owner', kind: 'files.delete', title: 'Delete notes.txt in share', status: 'blocked', risk_tier: 3, payload: {} });
      }
      return url.includes('/autonomy/tasks') ? { status: 200, body: { tasks: [...waiting], total: waiting.length } } : standard(url, method);
    });
    function Waiting() {
      const docket = useDocket({ demo: false });
      return <output>{`${docket.state} · ${(docket.value?.entries || []).map((e) => e.task.title).join()}`}</output>;
    }
    const { container } = render(<><FilesPanel /><Waiting /></>);
    await screen.findByLabelText('open notes.txt');
    await waitFor(() => expect(container.querySelector('output').textContent).toMatch(/^empty/));
    fireEvent.click(screen.getAllByText('delete…')[1]);
    await screen.findByText(/card #41 in the decision inbox/);
    await waitFor(() => expect(container.querySelector('output').textContent).toContain('Delete notes.txt in share'));
  });

  it('says why an upload was refused, and sends the raw bytes', async () => {
    const calls = hub(standard);
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    const file = new File(['k=v'], '.env');
    fireEvent.change(screen.getByLabelText('Upload'), { target: { files: [file] } });
    expect(await screen.findByText(/\.env not uploaded · that name is never shown or written/)).toBeTruthy();
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.url).toContain('name=.env');
    expect(put.headers['Content-Type']).toBe('application/octet-stream');
  });

  it('uploads every file dropped on the list', async () => {
    const calls = hub((url, method) => (method === 'PUT' ? { status: 201, body: { path: 'a.txt', size: 1 } } : standard(url, method)));
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    const files = [new File(['a'], 'a.txt'), new File(['b'], 'b.txt')];
    fireEvent.drop(screen.getByLabelText('drop files here to upload'), { dataTransfer: { files } });
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT').length).toBe(2));
    expect(calls.filter((c) => c.method === 'PUT').map((c) => new URL(c.url, 'http://x').searchParams.get('name'))).toEqual(['a.txt', 'b.txt']);
  });

  const TAKEN = { error: 'exists', detail: 'something with that name already exists', can_replace: true, free_name: 'notes (2).txt',
    existing: { path: 'notes.txt', kind: 'file', size: 12, modified: 1, mark: 'a'.repeat(32) } };

  it('shows the file that has the name, and replaces it or keeps both only when the owner says so', async () => {
    const calls = hub((url, method) => {
      if (method !== 'PUT') return standard(url, method);
      const asked = new URL(url, 'http://x').searchParams;
      if (asked.get('replace') === 'a'.repeat(32)) return { status: 201, body: { path: 'notes.txt', size: 3, replaced_kept_in: '/t/files/notes.txt' } };
      if (asked.get('keep_both') === 'true') return { status: 201, body: { path: 'notes (2).txt', size: 3 } };
      return { status: 409, body: TAKEN };
    });
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    const puts = () => calls.filter((c) => c.method === 'PUT').length;
    const send = () => fireEvent.change(screen.getByLabelText('Upload'), { target: { files: [new File(['new'], 'notes.txt')] } });
    send();
    const question = await screen.findByRole('alertdialog');
    expect(question.textContent).toMatch(/already there.*notes\.txt · 12 B · changed .*New: 3 B.*goes to the trash/s);
    expect(puts()).toBe(1);
    fireEvent.click(screen.getByText('do nothing'));
    expect(await screen.findByText(/notes\.txt not uploaded · the one that is there stays/)).toBeTruthy();
    expect(puts()).toBe(1);
    send();
    fireEvent.click(await screen.findByText('replace it'));
    expect(await screen.findByText(/the one it replaced is in the trash \(\/t\/files\/notes\.txt\)/)).toBeTruthy();
    send();
    fireEvent.click(await screen.findByText('keep both · as notes (2).txt'));
    expect(await screen.findByText(/uploaded notes \(2\)\.txt/)).toBeTruthy();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(actionFailures()).toEqual([]);   // a question is not a failed action
  });

  it('asks about a second taken name after the first, and leaves the folder the owner opened meanwhile', async () => {
    const calls = hub((url, method) => {
      const asked = new URL(url, 'http://x').searchParams;
      if (url.includes('/roots')) return { status: 200, body: { ...ROOTS, roots: [...ROOTS.roots, { id: 'r2', label: 'other', path: '/srv/other' }] } };
      if (url.includes('/list') && asked.get('root') === 'r2') return { status: 200, body: { path: '', hidden: 0, truncated: false, max_bytes: 1, entries: [{ name: 'two.txt', kind: 'file', size: 1, modified: 1 }] } };
      if (method !== 'PUT') return standard(url, method);
      return asked.get('keep_both') === 'true' ? { status: 201, body: { path: `kept ${asked.get('name')}`, size: 3 } } : { status: 409, body: TAKEN };
    });
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    const send = (name) => fireEvent.change(screen.getByLabelText('Upload'), { target: { files: [new File(['new'], name)] } });
    send('a.txt');
    await screen.findByText(/with the name a\.txt is already there/);
    send('b.txt');
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT').length).toBe(2));
    fireEvent.change(screen.getByLabelText('Folder'), { target: { value: 'r2' } });
    await screen.findByLabelText('open two.txt');
    fireEvent.click(screen.getByText(/^keep both/));
    await screen.findByText(/with the name b\.txt is already there/);
    fireEvent.click(screen.getByText(/^keep both/));
    expect(await screen.findByText(/uploaded kept b\.txt/)).toBeTruthy();
    expect(calls.filter((c) => c.url.includes('keep_both')).map((c) => new URL(c.url, 'http://x').searchParams.get('name'))).toEqual(['a.txt', 'b.txt']);
    expect(calls.filter((c) => c.url.includes('/list')).pop().url).toContain('root=r2');
    expect(screen.getByLabelText('open two.txt')).toBeTruthy();
  });

  it('offers no replace when the hub cannot keep the file that is there', async () => {
    hub((url, method) => (method === 'PUT' ? { status: 409, body: { ...TAKEN, error: 'no_trash', can_replace: false, detail: 'no trash here' } } : standard(url, method)));
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    fireEvent.change(screen.getByLabelText('Upload'), { target: { files: [new File(['new'], 'notes.txt')] } });
    expect((await screen.findByRole('alertdialog')).textContent).toContain('It is not replaced: no trash here.');
    expect(screen.queryByText('replace it')).toBeNull();
  });

  it('asks to move a file to a folder the owner picks, and what to do about a taken name', async () => {
    const calls = hub((url, method, body) => (url.includes('/api/files/move')
      ? (body.on_conflict === 'replace' ? { status: 202, body: { pending: 43 } } : { status: 409, body: TAKEN }) : standard(url, method)));
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    fireEvent.click(screen.getAllByText('move…')[1]);
    expect(await screen.findByText(/It is in this folder now/)).toBeTruthy();
    fireEvent.click(await within(await screen.findByRole('list', { name: 'folders to move to' })).findByText('▸ docs'));
    fireEvent.click(await screen.findByText('ask to move it to share/docs'));
    fireEvent.click(await screen.findByText('replace it'));
    expect(await screen.findByText(/move notes\.txt waits for your decision · card #43/)).toBeTruthy();
    expect(calls.filter((c) => c.url.includes('/api/files/move')).map((c) => c.body)).toEqual(['ask', 'replace'].map((on_conflict) => (
      { root: 'r1', path: 'notes.txt', to_root: 'r1', to_path: 'docs', on_conflict })));
  });

  it('makes a folder', async () => {
    const calls = hub(standard);
    render(<FilesPanel />);
    await screen.findByLabelText('open notes.txt');
    fireEvent.change(screen.getByLabelText('New folder'), { target: { value: 'drafts' } });
    fireEvent.click(screen.getByText('make'));
    await waitFor(() => expect(calls.find((c) => c.url.includes('/api/files/mkdir')).body).toEqual({ root: 'r1', path: '', name: 'drafts' }));
  });

  it('formats sizes', () => {
    expect(humanSize(12)).toBe('12 B');
    expect(humanSize(2048)).toBe('2.0 KiB');
    expect(humanSize(undefined)).toBe('');
  });
});
