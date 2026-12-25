// @ts-nocheck
/* The Transcript panel tells the owner what became of each action item: how many wait for
   approval, and why the others were refused. fetch is mocked, like capture-panel.test.tsx. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { ConsolePanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

async function ingest(answer) {
  global.fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => answer });
  render(<ConsolePanel panelId="transcript" showFailures={false} />);
  fireEvent.change(screen.getByPlaceholderText(/paste a meeting transcript/), { target: { value: 'TODO: x' } });
  fireEvent.click(screen.getByText('ingest'));
  await waitFor(() => expect(screen.getByText(/action item\(s\)/)).toBeTruthy());
  return screen.getByText(/action item\(s\)/).textContent;
}

describe('TranscriptPanel', () => {
  it('counts what waits for approval and says why the rest was refused', async () => {
    const said = await ingest({ enqueued: 1, items: [
      { title: 'Book the room', queued: true, task_id: 4 },
      { title: 'Too long', queued: false, reason: 'request_cannot_be_signed', detail: 'does not fit on a card' },
      { title: 'Odd', queued: false, reason: 'enqueue_failed' }] });
    expect(said).toContain('3 action item(s) · 1 waiting for approval · 2 refused: does not fit on a card; enqueue_failed');
  });
  it('says it is only a preview when the hub has no queue', async () => {
    expect(await ingest({ items: [{ title: 'Book the room', queued: false }] })).toContain('preview only');
  });
});
