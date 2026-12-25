// @ts-nocheck
/* T-0.50 — the Console PublishReadinessPanel over POST /api/creative/publish/*.
   The rule under test is the governance one: this panel never publishes. It
   shows checks and, at best, "ready to REQUEST approval" — and it says so on
   screen so nobody reads a green checklist as "it went out". */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PublishReadinessPanel } from '../gap';

/* The request a filled-in panel sends. tests/test_creative_publish_routes.py posts this very
   file to the real route and gets a ready package back, so the two halves cannot drift. */
const REQUEST = JSON.parse(readFileSync(join(process.cwd(), '..', 'tests', 'fixtures', 'publish_panel_request.json'), 'utf8'));

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });
afterEach(() => { vi.restoreAllMocks(); });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('PublishReadinessPanel — readiness without publishing', () => {
  it('POSTs the checklist and renders each check with its state', async () => {
    const fn = mockFetch({
      platform: 'youtube',
      checklist: [
        { id: 'platform.known', ok: true },
        { id: 'asset.valid', ok: false },
        { id: 'disclosure.confirmed', ok: false },
      ],
      violations: ['missing required field: thumbnail'],
    });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('check'));
    await waitFor(() => expect(screen.getByText('platform.known')).toBeTruthy());
    const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/creative/publish/checklist'));
    expect(post).toBeTruthy();
    expect(screen.getByText('asset.valid')).toBeTruthy();
    expect(screen.getByText(/missing required field: thumbnail/)).toBeTruthy();
  });

  it('sends the manual confirmations the owner ticked', async () => {
    const fn = mockFetch({ checklist: [], violations: [] });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('rights'));
    fireEvent.click(screen.getByText('check'));
    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/publish/checklist'));
      expect(JSON.parse(post[1].body).confirmations).toEqual({
        disclosure: false, rights: true, preview: false,
      });
    });
  });

  it('says "still not published" even when approval-ready', async () => {
    mockFetch({ checklist: [], violations: [], ready_for_approval: true, release_payload: { x: 1 } });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('package'));
    await waitFor(() => expect(screen.getByText(/still not published/)).toBeTruthy());
  });

  it('reports a withheld payload when not ready', async () => {
    mockFetch({ checklist: [], violations: [], ready_for_approval: false, release_payload: null });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('package'));
    await waitFor(() => expect(screen.getByText(/release payload withheld/)).toBeTruthy());
  });

  it('refuses invalid metadata JSON without calling the API', async () => {
    const fn = mockFetch({});
    render(<PublishReadinessPanel />);
    fireEvent.change(screen.getByPlaceholderText('metadata JSON'), { target: { value: '{not json' } });
    fireEvent.click(screen.getByText('check'));
    await waitFor(() => expect(screen.getByText(/not valid JSON/)).toBeTruthy());
    expect(fn.mock.calls.filter((c) => String(c[0]).includes('/publish/'))).toHaveLength(0);
  });

  it('always shows the never-uploads disclaimer', async () => {
    mockFetch({});
    render(<PublishReadinessPanel />);
    expect(screen.getByText(/never uploads/)).toBeTruthy();
  });
});

const field = (label) => screen.getByLabelText(label);
const type = (label, value) => fireEvent.change(field(label), { target: { value } });
const sent = (fn, path = '/api/creative/publish/') =>
  fn.mock.calls.filter((c) => String(c[0]).includes(path)).map((c) => JSON.parse(c[1].body));
const nameTheFile = () => {
  type('artifact id', 'render-0042');
  type('file name', 'finished-cut.mp4');
  type('media type', 'video/mp4');
  type('size in bytes', '7340032');
  type('length in seconds', '61.5');
};
/* The metadata a browser reports for a video it can open, without a real decoder. */
function fakeVideo() {
  URL.createObjectURL = vi.fn().mockReturnValue('blob:cut');
  URL.revokeObjectURL = vi.fn();
  const made = [];
  const real = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((tag, ...rest) => {
    const el = real(tag, ...rest);
    if (tag === 'video') made.push(el);
    return el;
  });
  return made;
}
const lengthIs = (video, seconds) => {
  Object.defineProperty(video, 'duration', { configurable: true, value: seconds });
  fireEvent(video, new Event('loadedmetadata'));
};
const pick = (file) => fireEvent.change(field('finished file'), { target: { files: [file] } });

describe('PublishReadinessPanel — a named finished file', () => {
  it('sends the finished file with the fields the server reads', async () => {
    const fn = mockFetch({ checklist: [], violations: [], ready_for_approval: true, package_id: 'abc123', release_payload: { filename: 'finished-cut.mp4' } });
    render(<PublishReadinessPanel />);
    fireEvent.change(screen.getByPlaceholderText('metadata JSON'), { target: { value: JSON.stringify(REQUEST.meta) } });
    nameTheFile();
    for (const k of ['disclosure', 'rights', 'preview']) fireEvent.click(screen.getByText(k));
    fireEvent.click(screen.getByText('package'));
    await waitFor(() => expect(screen.getByText(/still not published/)).toBeTruthy());
    expect(sent(fn, '/publish/package')).toEqual([REQUEST]);
    expect(screen.getByText(/abc123/)).toBeTruthy();
    expect(screen.getByText(/nothing has been published/)).toBeTruthy();
  });

  it('sends what is still blank as missing, and an unreadable number as it was typed', async () => {
    const fn = mockFetch({ checklist: [], violations: [] });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('check'));
    await waitFor(() => expect(sent(fn)).toHaveLength(1));
    expect(sent(fn)[0].asset).toEqual({ artifact_id: '', filename: '', media_type: '', bytes: null, duration_seconds: null });
    type('size in bytes', '7 MB');
    type('length in seconds', '1:01');
    fireEvent.click(screen.getByText('check'));
    await waitFor(() => expect(sent(fn)).toHaveLength(2));
    expect(sent(fn)[1].asset).toMatchObject({ bytes: '7 MB', duration_seconds: '1:01' });
  });

  it('gives the reason beside each confirmation that holds a package back', async () => {
    mockFetch({
      checklist: [{ id: 'rights.confirmed', ok: false, status: 'manual', detail: 'owner confirmation required' }],
      violations: [], ready_for_approval: false, release_payload: null,
    });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('package'));
    await waitFor(() => expect(screen.getByText('owner confirmation required')).toBeTruthy());
  });

  it('reads name, type, size and length from a chosen file and uploads nothing', async () => {
    const fn = mockFetch({});
    const videos = fakeVideo();
    render(<PublishReadinessPanel />);
    pick(new File(['1234567'], 'cut.mp4', { type: 'video/mp4' }));
    lengthIs(videos[0], 12.25);
    expect(field('file name').value).toBe('cut.mp4');
    expect(field('media type').value).toBe('video/mp4');
    expect(field('size in bytes').value).toBe('7');
    expect(field('length in seconds').value).toBe('12.25');
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:cut');
    expect(fn).not.toHaveBeenCalled();
  });

  it('a second file takes nothing over from the first, not its id, length or confirmations', async () => {
    mockFetch({});
    const videos = fakeVideo();
    render(<PublishReadinessPanel />);
    pick(new File(['1'], 'first.mp4', { type: 'video/mp4' }));
    type('artifact id', 'first-id');
    fireEvent.click(screen.getByText('rights'));
    pick(new File(['22'], 'second.mp4', { type: 'video/mp4' }));
    lengthIs(videos[0], 99);   // the first file answers late
    expect(field('artifact id').value).toBe('');
    expect(field('length in seconds').value).toBe('');
    expect(screen.getByLabelText('rights').checked).toBe(false);
    lengthIs(videos[1], 5);
    expect(field('length in seconds').value).toBe('5');
  });

  it('asks for the length when the browser cannot read it', async () => {
    mockFetch({});
    const videos = fakeVideo();
    render(<PublishReadinessPanel />);
    pick(new File(['1'], 'odd.mp4', { type: 'video/mp4' }));
    fireEvent(videos[0], new Event('error'));
    expect(screen.getByText(/could not read its length/)).toBeTruthy();
    expect(field('length in seconds').value).toBe('');
  });

  it.each([
    ['the file', () => type('file name', 'other.mov')],
    ['the platform', () => fireEvent.click(screen.getByText('instagram'))],
    ['the metadata', () => fireEvent.change(screen.getByPlaceholderText('metadata JSON'), { target: { value: '{}' } })],
    ['a confirmation', () => fireEvent.click(screen.getByText('rights'))],
  ])('drops a ready answer once %s changes', async (_what, change) => {
    mockFetch({ checklist: [], violations: [], ready_for_approval: true, release_payload: { x: 1 } });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('package'));
    await waitFor(() => expect(screen.getByText(/ready to REQUEST/)).toBeTruthy());
    change();
    expect(screen.queryByText(/ready to REQUEST/)).toBeNull();
  });

  it('ignores an answer about details that changed while it was on its way', async () => {
    let answer;
    global.fetch = vi.fn(() => new Promise((resolve) => { answer = resolve; }));
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('package'));
    await waitFor(() => expect(answer).toBeTruthy());
    type('file name', 'other.mov');
    await act(async () => {
      answer({ ok: true, status: 200, json: async () => ({ checklist: [], violations: [], ready_for_approval: true }) });
    });
    expect(screen.queryByText(/ready to REQUEST/)).toBeNull();
  });

  it('shows the hub refusal instead of staying silent', async () => {
    global.fetch = vi.fn().mockResolvedValue({ ok: false, status: 403, json: async () => ({ error: 'user routes disabled' }) });
    render(<PublishReadinessPanel />);
    fireEvent.click(screen.getByText('check'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/user routes disabled/));
  });
});
