/* Browser recordings in the Operator panel: asking for one, opening it and deleting it. */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiDelete, apiGet, apiGetBlob, apiPost } from '../api/client';
import { OperatorPanel } from '../operator-panel';

vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  apiDelete: vi.fn(), apiGet: vi.fn(), apiGetBlob: vi.fn(), apiPost: vi.fn(),
}));

const get = vi.mocked(apiGet);
const post = vi.mocked(apiPost);
const NOTE = 'The video shows everything the visited pages display.';
const FILE = 'run-7-0011aabb.webm';
let kept: Record<string, unknown>;
let outcome: Record<string, unknown>;

beforeEach(() => {
  kept = { available: true, reason: '', detail: '', privacy_note: NOTE, recordings: [] };
  outcome = { found: true, status: 'blocked' };
  get.mockReset().mockImplementation(async (path) => {
    if (path === '/api/browser/recordings') return structuredClone(kept);
    if (path === '/api/browser/status') return { available: true };
    if (path === '/api/browser/tasks/7') return outcome;
    return { available: true, sessions: [] };
  });
  post.mockReset().mockResolvedValue({ reason: 'approval_required', task_id: 7 });
  vi.mocked(apiDelete).mockReset();
  vi.mocked(apiGetBlob).mockReset();
  vi.stubGlobal('URL', Object.assign(URL, {
    createObjectURL: vi.fn(() => 'blob:video'), revokeObjectURL: vi.fn() }));
});
afterEach(() => vi.unstubAllGlobals());

const STEP = { action: 'navigate', url: 'https://example.com/' };
function addStep() {
  fireEvent.change(screen.getByLabelText('Browser step URL'), { target: { value: STEP.url } });
  fireEvent.click(screen.getByRole('button', { name: 'add browser step' }));
}
const checked = (el: HTMLElement) => (el as HTMLInputElement).checked;
async function run() {
  const button = screen.getByRole('button', { name: 'Run with approval' }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  fireEvent.click(button);
}

describe('browser recordings', () => {
  it('asks for a video only when the box is ticked, for that one run', async () => {
    render(<OperatorPanel />);
    const box = await screen.findByLabelText('Record this run as a video');
    expect(checked(box)).toBe(false);
    addStep();
    await run();
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).toEqual({ tool: 'browser_run', args: { steps: [STEP] } });
    expect(screen.queryByText(NOTE)).toBeNull();

    fireEvent.click(box);
    expect(screen.getByText(NOTE)).toBeTruthy();
    await run();
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1][1]).toEqual({ tool: 'browser_run', args: { steps: [STEP], record: true } });
    await waitFor(() => expect(checked(box)).toBe(false));
  });

  it('says why no video can be made, and how to change that', async () => {
    kept = { ...kept, available: false, reason: 'browser_recording_ffmpeg_missing',
      detail: "Run 'python -m playwright install ffmpeg'." };
    render(<OperatorPanel />);
    expect((await screen.findByLabelText('Record this run as a video') as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByText("Run 'python -m playwright install ffmpeg'.")).toBeTruthy();
  });

  it('does not offer a video to someone who could not open it', async () => {
    get.mockImplementation(async (path) => {
      if (path === '/api/browser/status') return { available: true };
      throw new Error('owner required');
    });
    render(<OperatorPanel />);
    await screen.findByText('Browser execution available for server-approved domains');
    expect(screen.queryByLabelText('Record this run as a video')).toBeNull();
  });

  it('names the video of a finished run, plays it and deletes it after a second press', async () => {
    outcome = { found: true, status: 'done', ok: true, steps: 1,
      recording: { file: FILE, bytes: 2_400_000, stopped_early: true } };
    vi.mocked(apiGetBlob).mockResolvedValue(new Blob(['v']));
    vi.mocked(apiDelete).mockResolvedValue({ deleted: true });
    render(<OperatorPanel />);
    await screen.findByLabelText('Record this run as a video');
    addStep();
    kept = { ...kept, recordings: [{ file: FILE, bytes: 2_400_000, saved_at: '2026-12-24T10:00:00+00:00' }] };
    await run();
    expect(await screen.findByText(/Video: run-7-0011aabb\.webm · 2\.4 MB · stopped at the size limit/)).toBeTruthy();

    const list = await screen.findByRole('region', { name: 'Browser recordings' });
    fireEvent.click(within(list).getByRole('button', { name: `open ${FILE}` }));
    const video = await within(list).findByLabelText(`video ${FILE}`);
    expect(video.getAttribute('src')).toBe('blob:video');
    expect(apiGetBlob).toHaveBeenCalledWith(`/api/browser/recordings/${FILE}`, { admin: true });

    fireEvent.click(within(list).getByRole('button', { name: `delete ${FILE}` }));
    expect(apiDelete).not.toHaveBeenCalled();
    kept = { ...kept, recordings: [] };
    fireEvent.click(within(list).getByRole('button', { name: /confirm delete/ }));
    await waitFor(() => expect(apiDelete).toHaveBeenCalledWith(`/api/browser/recordings/${FILE}`, { admin: true }));
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Browser recordings' })).toBeNull());
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:video');
  });

  it('keeps a video on the list when it could not be deleted', async () => {
    kept = { ...kept, recordings: [{ file: FILE, bytes: 10, saved_at: '2026-12-24T10:00:00+00:00' }] };
    vi.mocked(apiDelete).mockRejectedValue(new Error('in use'));
    render(<OperatorPanel />);
    fireEvent.click(await screen.findByRole('button', { name: `delete ${FILE}` }));
    fireEvent.click(screen.getByRole('button', { name: /confirm delete/ }));
    expect(await screen.findByText(`${FILE} was not deleted: in use`)).toBeTruthy();
    expect(screen.getByRole('button', { name: `open ${FILE}` })).toBeTruthy();
  });
});
