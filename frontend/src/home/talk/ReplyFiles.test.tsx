/* H580: the files a reply handed over, under the reply, in a reopened chat and under a job's run. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fileNotes, ReplyFiles, replyFiles } from './ReplyFiles';
import { visibleTurns } from '../../app';

const id = (n: number) => `at-${String(n).repeat(32)}`;
const PICTURE = { id: id(1), name: 'chart.png', mime: 'image/png', size: 2048 };
const REPORT = { id: id(2), name: 'report.pdf', mime: 'application/pdf', size: 1258291 };
const SOUND = { id: id(3), name: 'note.ogg', mime: 'audio/ogg', size: 900 };

let paths: string[];
let status: number;
let blobs: Blob[];
let saved: string[];
beforeEach(() => {
  paths = []; status = 200; blobs = []; saved = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    return status === 200 ? new Response('bytes') : new Response('{}', { status });
  }));
  URL.createObjectURL = vi.fn((blob: Blob) => { blobs.push(blob); return `blob:${blobs.length}`; }) as any;
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { saved.push(`${this.download} ${this.getAttribute('href')}`); });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('draws a picture under the reply and offers a document to save', async () => {
  render(<ReplyFiles files={[PICTURE, REPORT]} lang="en" />);
  expect((await screen.findByRole('img', { name: 'chart.png' })).getAttribute('src')).toBe('blob:1');
  expect(paths).toEqual([`/api/chat/attachments/${PICTURE.id}`]);
  expect(screen.getByRole('group', { name: 'Attached files' }).textContent).toContain('report.pdf1.2 MB');
  fireEvent.click(screen.getByRole('button', { name: 'Save report.pdf' }));
  await waitFor(() => expect(saved).toEqual(['report.pdf blob:2']));
  expect(blobs.map(blob => blob.type)).toEqual(['image/png', 'application/octet-stream']);
});

it('plays a sound only when asked and lets the bytes go with the page', async () => {
  const view = render(<ReplyFiles files={[SOUND]} lang="en" />);
  expect(paths).toEqual([]);
  fireEvent.click(screen.getByRole('button', { name: 'Show note.ogg' }));
  await waitFor(() => expect(view.container.querySelector('audio')?.getAttribute('src')).toBe('blob:1'));
  view.unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:1');
});

it('says that a file is no longer kept, and why one was never attached', async () => {
  status = 404;
  render(<ReplyFiles files={[REPORT]} notes={['Attachment 2 was not sent: it does not exist.']} lang="ro" />);
  fireEvent.click(screen.getByRole('button', { name: 'Salvează report.pdf' }));
  expect((await screen.findByRole('status')).textContent).toContain('nu mai este păstrat');
  expect(screen.getByText('Attachment 2 was not sent: it does not exist.')).toBeTruthy();
  expect(saved).toEqual([]);
});

it('never draws a type that is not a picture, a sound or a video, nor follows a malformed row', () => {
  const page = { id: id(4), name: 'page.html', mime: 'text/html', size: 5 };
  const drawing = { id: id(5), name: 'logo.svg', mime: 'image/svg+xml', size: 5 };
  const rows = replyFiles([page, drawing, null, { ...page, id: '../../x' }, { ...page, size: '5' }, 'x']);
  expect(rows).toEqual([page, drawing]);
  const view = render(<ReplyFiles files={rows} lang="en" />);
  expect(paths).toEqual([]);
  expect(view.container.querySelectorAll('img, audio, video, iframe, a')).toHaveLength(0);
  expect(replyFiles(undefined)).toEqual([]); expect(fileNotes({})).toEqual([]);
});

it('keeps the files and the refusals of a reopened chat with their reply', () => {
  const [asked, answered] = visibleTurns([
    { role: 'user', content: 'make it', attachments: [REPORT] },
    { role: 'assistant', agent_id: 'jarvis', content: 'Ready.', attachments: [REPORT], attachment_notes: ['Attachment 2 was not sent: it is empty.'] },
  ]);
  expect(asked.files).toBeUndefined();
  expect(answered.files).toEqual([REPORT]);
  expect(answered.fileNotes).toEqual(['Attachment 2 was not sent: it is empty.']);
});
