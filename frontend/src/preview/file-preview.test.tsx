/* H216 — a file in the page: shown as what it is, shown anew when it changes, and back by itself when the hub is. The
   same over a real hub that is killed: frontend/e2e/preview-recovery.spec.ts. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { V2 } from '../data';
import { initialHubSnapshot } from '../frame/types';
import { ChatPage } from '../home/ChatPage';
import type { TalkInput } from '../home/talk/types';
import { pageForRoute } from '../nav/routes';
import { FilesPanel } from '../panels/files';
import { resetPolling } from '../signals/poll';
import { FilePreview } from './FilePreview';

const TARGET = { root: 'r1', path: 'docs/a & b.png', label: 'share' };
type File = { path: string; size: number; modified: number; text: string | null; binary: boolean; truncated: boolean; media: string | null };
let file: File;
let mode: 'up' | 'silent' | number;
let media: { type: string }[];
let asked: string[];

beforeEach(() => {
  resetPolling(); sessionStorage.clear();
  file = { path: TARGET.path, size: 10, modified: 1, text: null, binary: true, truncated: false, media: 'image/png' };
  mode = 'up'; media = []; asked = [];
  vi.stubGlobal('fetch', async (input: any) => {
    const url = String(input);
    asked.push(url);
    if (mode === 'silent') throw new TypeError('no hub');
    const answer = (status: number, body: unknown) => ({ ok: status < 400, status, headers: new Headers(), clone() { return this; },
      json: async () => structuredClone(body), blob: async () => new Blob(['bytes']) }) as any;
    if (typeof mode === 'number') return answer(mode, {});
    if (url.includes('/api/files/roots')) return answer(200, { roots: [{ id: 'r1', label: 'share', path: '/srv/share' }], max_bytes: 1000 });
    if (url.includes('/api/files/list')) return answer(200, { path: '', hidden: 0, truncated: false, max_bytes: 1000, entries: [{ name: 'costs.txt', kind: 'file', size: 9, modified: 1 }] });
    if (url.includes('/api/files/')) return answer(200, file);
    return answer(503, {});
  });
  URL.createObjectURL = vi.fn((blob: Blob) => { media.push({ type: blob.type }); return `blob:${media.length}`; }) as any;
  URL.revokeObjectURL = vi.fn();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});
afterEach(() => { cleanup(); vi.useRealTimers(); resetPolling(); vi.unstubAllGlobals(); });
const later = (ms = 5_100) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const mediaCalls = () => asked.filter((url) => url.includes('/api/files/media')).length;

describe('a file in the preview', () => {
  it.each([['image/png', 'img'], ['audio/mpeg', 'audio'], ['video/mp4', 'video']])('shows %s as itself, fetched once for each version of the file', async (kind, tag) => {
    file.media = kind;
    const { container } = render(<FilePreview target={TARGET} />);
    await waitFor(() => expect(container.querySelector(tag)?.getAttribute('src')).toBe('blob:1'));
    expect(asked.some((url) => url.endsWith('/api/files/media?root=r1&path=docs%2Fa+%26+b.png'))).toBe(true);
    expect(media).toEqual([{ type: kind }]);
    await later(12_000);
    expect(mediaCalls()).toBe(1);
    file = { ...file, modified: 2 };
    await later();
    await waitFor(() => expect(container.querySelector(tag)?.getAttribute('src')).toBe('blob:2'));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:1');
  });

  it('takes no other kind from the hub, and says when the browser cannot show one', async () => {
    file.media = 'image/svg+xml';
    const { container, rerender } = render(<FilePreview target={TARGET} />);
    expect(await screen.findByText(/binary file/)).toBeTruthy();
    expect(mediaCalls()).toBe(0);
    file = { ...file, media: 'image/avif' };
    rerender(<FilePreview target={TARGET} />);
    await later();
    await waitFor(() => expect(container.querySelector('img')).toBeTruthy());
    fireEvent.error(container.querySelector('img')!);
    expect(screen.getByText(/This browser cannot show the file/)).toBeTruthy();
  });

  it('keeps what it showed while the hub is silent, and shows the file as it is when the hub is back', async () => {
    file = { ...file, media: null, binary: false, text: 'Water: 90' };
    const { container } = render(<FilePreview target={TARGET} />);
    expect(await screen.findByText('Water: 90')).toBeTruthy();
    mode = 'silent';
    await later();
    expect(screen.getByText(/Nerva does not answer/)).toBeTruthy();
    expect(screen.getByText('Water: 90')).toBeTruthy();
    expect(container.querySelector('[data-file-state="hub-silent"]')).toBeTruthy();
    mode = 'up';
    file = { ...file, text: '<b>Water: 120</b>', size: 17, modified: 2 };
    await later();
    expect(screen.getByText('<b>Water: 120</b>')).toBeTruthy();
    expect(screen.queryByText(/Nerva does not answer/)).toBeNull();
    // A hub that is up and refuses is not said to be silent.
    mode = 404;
    await later();
    expect(screen.getByText('The file is not there any more.')).toBeTruthy();
    expect(screen.queryByText('<b>Water: 120</b>')).toBeNull();
    mode = 500;                                                       // it is there and cannot be read
    await later();
    expect(screen.getByText('The hub does not show this file.')).toBeTruthy();
    expect(screen.queryByText(/Nerva does not answer/)).toBeNull();
  });

  it('is opened in Settings, Files, goes beside the conversation, and is put away there', async () => {
    file = { ...file, path: 'costs.txt', media: null, binary: false, text: 'Water: 90' };
    render(<FilesPanel />);
    fireEvent.click(await screen.findByLabelText('open costs.txt'));
    expect(await screen.findByText('Water: 90')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'show beside the conversation' }));
    expect(window.location.pathname).toBe('/v2/chat');
    cleanup();

    const talk = { messages: [], thinking: null, onStop: () => {}, onProv: () => {}, lang: 'en', t: V2.I18N.en, onSubmit: () => true, onSelectAgent: () => {},
      agent: 'jarvis', agents: [], recipientStatus: 'ready', sessionId: '', selectedTurn: true } as unknown as TalkInput;
    render(<ChatPage variant="chat" page={pageForRoute({ mode: 'chat', panel: null })} attention={{}} onFind={() => {}} talk={talk} turns={[]}
      hub={initialHubSnapshot()} lang="en" demo={false} navigate={() => {}} />);
    const pane = within(screen.getByRole('complementary', { name: 'Preview' }));
    expect(await pane.findByText('Water: 90')).toBeTruthy();
    expect(JSON.stringify(sessionStorage)).not.toContain('Water');     // where it is, not what is in it
    fireEvent.click(pane.getByRole('button', { name: 'Put the file away' }));
    expect(pane.queryByText('Water: 90')).toBeNull();
    expect(sessionStorage.getItem('nerva.preview')).not.toContain('costs.txt');
  });
});
