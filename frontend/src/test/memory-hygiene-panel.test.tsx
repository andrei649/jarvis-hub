// @ts-nocheck
/* DRA-27 (hygiene cut) — `GET /api/memory/decay/candidates` had no client caller, so the
   forget loop was half-built: KgPanel could forget an item by id, but nothing said which ids
   had decayed far enough to be worth forgetting. Also pins the KgPanel refusal fix: its old
   `r.error ? 'not found'` branch was DEAD because apiPost throws on the 404. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryHygienePanel, KgPanel, DecisionInboxPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } document.documentElement.lang = 'en'; });

const CANDIDATES = {
  threshold: 0.3,
  candidates: [
    { id: 'm-1', activation: 0.08, label: 'stale note about a closed ticket' },
    { id: 'm-2', activation: 0.21, label: '' },
  ],
};

const NOTHING_ELSE = { situations: [], search_copies: [], unread_places: [], unmarked_copies: 0 };

/* GET → gets; POST → posts. `posts` records every POST url for assertions. */
function mockApi({ get = CANDIDATES, preview = { ok: true, id: 'm-1', review: 'b'.repeat(64), tiers_available: true, ...NOTHING_ELSE, items: [
  { id: 'm-1', label: 'stale note about a closed ticket', depends_on: [], tier: 'working' },
  { id: 'm-9', label: 'related note', depends_on: ['m-1'], tier: null },
] }, confirm = { ok: true, pending: '77' }, previewStatus = 200, confirmStatus = 202 } = {}) {
  const fn = vi.fn().mockImplementation((url, init) => {
    const isPost = (init && init.method) === 'POST';
    const isConfirm = isPost && JSON.parse(init.body).confirm === true;
    const payload = isPost ? (isConfirm ? confirm : preview) : get;
    const status = isPost ? (isConfirm ? confirmStatus : previewStatus) : 200;
    return Promise.resolve({ ok: status < 400, status, json: async () => payload });
  });
  global.fetch = fn;
  return fn;
}

describe('MemoryHygienePanel — decay candidates are visible and forgettable', () => {
  it('lists candidates below the threshold with their activation', async () => {
    const fn = mockApi();
    render(<MemoryHygienePanel />);

    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/memory/decay/candidates?threshold=0.3'))).toBe(true);
    expect(screen.getByText('0.08')).toBeTruthy();
    // an unlabelled item still has to be identifiable — it falls back to its id
    expect(screen.getByText('m-2')).toBeTruthy();
  });

  it('refetches at a new threshold rather than filtering the old list client-side', async () => {
    const fn = mockApi();
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());

    fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '0.9' } });

    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('threshold=0.9')),
    ).toBe(true));
  });

  it('requires review and explicit confirmation, then reports a pending approval', async () => {
    const fn = mockApi();
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());

    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review memory removal' })).toBeTruthy());
    expect(screen.getByRole('dialog').textContent).toContain('related note');
    expect(screen.getByRole('dialog').textContent).toContain('working');
    expect(fn.mock.calls.filter((c) => c[1]?.method === 'POST')).toHaveLength(1);
    fireEvent.change(screen.getByRole('textbox', { name: /type REMOVE/ }), { target: { value: 'REMOVE' } });
    fireEvent.click(screen.getByRole('button', { name: 'request removal' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('Pending task 77'));
    expect(screen.getByRole('status').textContent).toContain('No records have been deleted');
    expect(fn.mock.calls.filter((c) => c[1]?.method === 'POST')).toHaveLength(2);
  });

  it('cancels the preview without removing anything', async () => {
    const fn = mockApi();
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review memory removal' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'cancel' }));
    expect(screen.queryByRole('dialog', { name: 'Review memory removal' })).toBeNull();
    expect(fn.mock.calls.filter((c) => c[1]?.method === 'POST')).toHaveLength(1);
  });

  it('allows a tracking-only request when no tier file exists', async () => {
    const fn = mockApi({ preview: { ok: true, id: 'm-1', review: 'b'.repeat(64), tiers_available: false, ...NOTHING_ELSE,
      items: [{ id: 'm-1', label: 'stale note', depends_on: [], tier: null }] } });
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    await waitFor(() => expect(screen.getByRole('dialog').textContent).toContain('decay tracking only'));
    fireEvent.change(screen.getByRole('textbox', { name: /type REMOVE/ }), { target: { value: 'REMOVE' } });
    fireEvent.click(screen.getByRole('button', { name: 'request removal' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('Pending task 77'));
    expect(fn.mock.calls.filter((c) => c[1]?.method === 'POST')).toHaveLength(2);
  });

  it('names every record made from the selected one, and counts the copies it cannot match', async () => {
    mockApi({ preview: { ok: true, id: 'm-1', review: 'b'.repeat(64), tiers_available: true,
      items: [{ id: 'm-1', label: 'a turn', depends_on: [], tier: 'working' }],
      situations: [{ id: 's-7', kind: 'digital_signal_warning', count: 3, facts: [12] }],
      search_copies: [{ id: 'mem-5', store: 'sqlite' }, { id: 'mem-5', store: 'qdrant at 127.0.0.1:6333/jarvis_memory' }],
      unread_places: ['127.0.0.1:7333/old'], unmarked_copies: 2 } });
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('s-7 · digital_signal_warning · seen 3× · facts: 12');
    expect(dialog.textContent).toContain('Copies in search memory (2)mem-5 · sqlitemem-5 · qdrant at 127.0.0.1:6333/jarvis_memory');
    const [away, unmarked] = screen.getAllByRole('note').map((note) => note.textContent);
    expect(away).toMatch(/^Qdrant at 127\.0\.0\.1:7333\/old, used before, does not answer.*deleted when it answers/);
    expect(unmarked).toMatch(/^2 older search copies .* so they stay/);
  });

  it('does not request removal when preview is unavailable', async () => {
    const fn = mockApi({ preview: { detail: 'tier file unavailable' }, previewStatus: 503 });
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Review unavailable'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(fn.mock.calls.filter((c) => c[1]?.method === 'POST')).toHaveLength(1);
  });

  it('uses Romanian review copy when the owner selects Romanian', async () => {
    document.documentElement.lang = 'ro';
    mockApi();
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('verifică ștergerea acestei înregistrări')[0]);
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Verifică ștergerea memoriei' })).toBeTruthy());
    expect(screen.getByRole('dialog').textContent).toContain('înregistrări de urmărire în total');
    expect(screen.getByRole('dialog').textContent).toContain('Conversațiile originale');
  });

  it('requires fresh review after a stale confirmation', async () => {
    const fn = mockApi({ confirm: { detail: 'changed' }, confirmStatus: 409 });
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review memory removal' })).toBeTruthy());
    fireEvent.change(screen.getByRole('textbox', { name: /type REMOVE/ }), { target: { value: 'REMOVE' } });
    fireEvent.click(screen.getByRole('button', { name: 'request removal' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/changed.*review again/i));
    expect(screen.queryByRole('dialog', { name: 'Review memory removal' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'review again' }));
    await waitFor(() => expect(fn.mock.calls.filter((c) => c[1]?.method === 'POST')).toHaveLength(3));
  });

  it('warns that queue state is uncertain after a failed request', async () => {
    mockApi({ confirm: { detail: 'tier failure' }, confirmStatus: 503 });
    render(<MemoryHygienePanel />);
    await waitFor(() => expect(screen.getByText('stale note about a closed ticket')).toBeTruthy());
    fireEvent.click(screen.getAllByTitle('review removal of this item')[0]);
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review memory removal' })).toBeTruthy());
    fireEvent.change(screen.getByRole('textbox', { name: /type REMOVE/ }), { target: { value: 'REMOVE' } });
    fireEvent.click(screen.getByRole('button', { name: 'request removal' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/Queue outcome uncertain.*Check Decision Inbox/));
  });
});

describe('DecisionInboxPanel — reviewed memory removal scope', () => {
  it('shows complete tracking and living tier ID lists and prevents payload editing', async () => {
    const task = { id: 77, kind: 'memory.forget', title: 'Remove reviewed memory', risk_tier: 3,
      payload: { id: 'm-1', review: 'b'.repeat(64), ids: ['m-1', 'm-9', 'm-10'], tier_ids: ['m-1'],
        situation_ids: ['m-9'], fact_ids: [12], copy_ids: ['mem-5'], unread_places: ['127.0.0.1:7333/old'],
        preview: { tracking_ids: ['m-1', 'm-9', 'm-10'], living_tier_ids: ['m-1'], situation_ids: ['m-9'],
          timeline_fact_ids: [12], search_copy_ids: ['mem-5'],
          deleted_when_they_answer: ['127.0.0.1:7333/old'], scope: 'Permanent removal' } } };
    global.fetch = vi.fn().mockImplementation((url) => Promise.resolve({ ok: true, status: 200,
      json: async () => String(url).includes('/autonomy/tasks?') ? { tasks: [task], groups: [] } : {} }));
    render(<DecisionInboxPanel />);
    const scope = await screen.findByRole('region', { name: 'Reviewed memory removal scope' });
    expect(scope.textContent).toContain('Tracking IDs (3)');
    expect(scope.textContent).toContain('Living tier IDs (1)');
    expect(Array.from(scope.querySelectorAll('li')).map((li) => li.textContent))
      .toEqual(['m-1', 'm-9', 'm-10', 'm-1', 'm-9', '12', 'mem-5', '127.0.0.1:7333/old']);
    expect(scope.textContent).toContain('Not answering now; their copies are deleted when they answer (1)');
    expect(screen.queryByTitle('edit')).toBeNull();
  });

  it.each([['tracking_ids', ['other']], ['search_copy_ids', []], ['deleted_when_they_answer', []]])('blocks approval when %s disagrees with the queued IDs', async (key, shown) => {
    const task = { id: 78, kind: 'memory.forget', title: 'Remove reviewed memory', risk_tier: 3,
      payload: { id: 'm-1', review: 'b'.repeat(64), ids: ['m-1'], tier_ids: [], situation_ids: [], fact_ids: [], copy_ids: ['mem-5'], unread_places: ['old/one'],
        preview: { tracking_ids: ['m-1'], living_tier_ids: [], situation_ids: [], timeline_fact_ids: [],
          search_copy_ids: ['mem-5'], deleted_when_they_answer: ['old/one'], [key]: shown } } };
    global.fetch = vi.fn().mockImplementation((url) => Promise.resolve({ ok: true, status: 200,
      json: async () => String(url).includes('/autonomy/tasks?') ? { tasks: [task], groups: [] } : {} }));
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('does not match the request'));
    expect(screen.getByTitle('accept').hasAttribute('disabled')).toBe(true);
  });
});

describe('KgPanel — the forget-by-id refusal was a dead branch', () => {
  it('shows a 404 for an unknown id rather than silently clearing the box', async () => {
    mockApi({ get: { entities: [] }, preview: { error: 'not found' }, previewStatus: 404 });
    render(<KgPanel />);

    fireEvent.change(screen.getByPlaceholderText('memory item id to forget'), { target: { value: 'nope' } });
    fireEvent.click(screen.getByText('review removal'));

    // apiPost throws on the 404, so this only appears because forget() passes onErr.
    await waitFor(() => expect(screen.getByText('not found · nope')).toBeTruthy());
  });
});
