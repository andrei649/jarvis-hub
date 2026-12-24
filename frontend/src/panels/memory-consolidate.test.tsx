// @ts-nocheck
/* CONSOLIDATE panel — `fetch` is mocked (not api/client) so the REAL client path runs:
   apiPost THROWS on 4xx, so a refusal branch that is never wired would be dead code here.

   Claims pinned:
   · the preview is read from the backend and its rows are rendered, never fabricated;
   · `available:false` renders the backend's reason under an amber chip, not an empty list;
   · with zero existing rows the plan/apply controls are WITHHELD and the card says why
     (a plan against nothing is degenerate) — it never POSTs `existing: []`;
   · the plan POST carries the parsed candidates (`key: text` → {key, text}) and the
     preview's own `existing` rows verbatim;
   · a dry run POSTs `dry_run: true` and renders "nothing written"; a real apply renders the
     snapshot counts AND the persisted counts AND every skipped row with its reason;
   · a 422 refusal reaches the screen with the backend's `reason` verbatim and no success line. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryConsolidatePanel, parseCandidates } from './memory-consolidate';

const PREVIEW = {
  available: true,
  query: '',
  total: 2,
  tainted: false,
  action_origin: 'generated',
  existing: [
    { id: 'mem-1', key: 'home_city', text: 'User lives in Bucharest', source: 'vector', persistable: true, tainted: false },
    { id: 'Rex', key: null, text: 'User has a dog named Rex', source: 'graph', persistable: false, tainted: false },
  ],
};

const PLAN = {
  plan: [
    { op: 'UPDATE', target_id: 'mem-1', text: 'User lives in Cluj', key: 'home_city', reason: 'supersedes prior value' },
    { op: 'ADD', text: 'User works as an architect', key: 'job', reason: 'novel' },
  ],
  summary: { ADD: 1, UPDATE: 1, DELETE: 0, NOOP: 0 },
};
const REV = 'a'.repeat(64);
const SQLITE = { ...PREVIEW, vector_backend: 'sqlite', existing: [
  { ...PREVIEW.existing[0], vector_revision: REV },
  PREVIEW.existing[1],
] };

const ok = (payload) => ({ ok: true, status: 200, json: async () => payload });
const refuse = (status, payload) => ({ ok: false, status, json: async () => payload });

/* route-keyed, most-specific first (String(url).includes) */
function mockFetch(routes) {
  const fn = vi.fn().mockImplementation((url) => {
    const hit = Object.entries(routes).find(([p]) => String(url).includes(p));
    return Promise.resolve(hit ? hit[1] : ok({}));
  });
  global.fetch = fn;
  return fn;
}

const postTo = (fn, path) => fn.mock.calls.find((c) => String(c[0]).includes(path) && c[1] && c[1].method === 'POST');

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

describe('parseCandidates', () => {
  it('splits lines and lifts an optional key prefix', () => {
    expect(parseCandidates('home_city: User lives in Cluj\n\nno key here\n')).toEqual([
      { key: 'home_city', text: 'User lives in Cluj' },
      { text: 'no key here' },
    ]);
  });
});

describe('MemoryConsolidatePanel — the sixth hygiene leg, wired honestly', () => {
  it('shows all 20 returned rows and explains blank and searched queries', async () => {
    const rows = Array.from({ length: 20 }, (_, i) => ({ id: `m-${i}`, text: `memory ${i + 1}`, source: 'vector' }));
    mockFetch({ '/api/memory/consolidate/preview': ok({ ...SQLITE, existing: rows, total: 20 }) });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('memory 20')).toBeTruthy());
    expect(screen.getByText(/without contacting the embedding model/)).toBeTruthy();
    expect(screen.getByText(/neutral search terms/)).toBeTruthy();
  });

  it('shows a preview failure instead of old rows or an empty memory claim', async () => {
    const fn = vi.fn().mockImplementation((url) => Promise.resolve(String(url).includes('q=bad')
      ? ok({ available: true, error: 'memory recall failed', existing: [], total: 0 }) : ok(SQLITE)));
    global.fetch = fn;
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('recall query'), { target: { value: 'bad' } });
    fireEvent.click(screen.getByText('recall'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('memory recall failed'));
    expect(screen.queryByText('User lives in Bucharest')).toBeNull();
    expect(screen.queryByText(/nothing recalled/)).toBeNull();
    expect(screen.getByText('plan').disabled).toBe(true);
  });
  it('edits an eligible SQLite row with the reviewed snapshot, admin credential, and reloads after persistence', async () => {
    localStorage.setItem('hud.admin_token', 'test-admin');
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok(SQLITE),
      '/api/memory/consolidate/apply': ok({ ok: true, dry_run: false, persisted: { UPDATE: 1 }, skipped: [], errors: [] }),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'edit mem-1' }));
    expect(screen.getByText('User lives in Bucharest', { selector: 'div' })).toBeTruthy();
    fireEvent.change(screen.getByLabelText('replacement text'), { target: { value: 'User lives in Cluj' } });
    fireEvent.click(screen.getByRole('button', { name: 'save edit mem-1' }));
    fireEvent.click(screen.getByRole('button', { name: 'confirm save edit mem-1' }));
    await waitFor(() => expect(screen.getByText(/edit persisted/)).toBeTruthy());
    const post = postTo(fn, '/api/memory/consolidate/apply');
    expect(post[1].headers['X-Admin-Token']).toBeTruthy();
    expect(JSON.parse(post[1].body)).toEqual({ plan: [{ op: 'UPDATE', target_id: 'mem-1', text: 'User lives in Cluj' }], existing: [SQLITE.existing[0]], dry_run: false });
    expect(fn.mock.calls.filter((c) => String(c[0]).includes('/api/memory/consolidate/preview')).length).toBeGreaterThan(1);
  });

  it('says where a Qdrant memory came from and corrects it as the owner', async () => {
    localStorage.setItem('hud.admin_token', 'test-admin');
    const kept = { ...SQLITE.existing[0], origin: 'the rental contract', created_at: 1766000000, corrected_at: 1766500000 };
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok({ ...SQLITE, vector_backend: 'qdrant', existing: [kept, PREVIEW.existing[1]] }),
      '/api/memory/consolidate/apply': ok({ ok: true, dry_run: false, persisted: { DELETE: 1 }, skipped: [], errors: [] }),
    });
    render(<MemoryConsolidatePanel />);
    const from = await screen.findByText(/from the rental contract · saved .+ · corrected /);
    expect(from.textContent).toContain(new Date(1766000000 * 1000).toLocaleDateString());
    expect(screen.getByRole('button', { name: 'edit mem-1' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'delete mem-1' }));
    fireEvent.change(screen.getByLabelText(/type DELETE to confirm/), { target: { value: 'DELETE' } });
    fireEvent.click(screen.getByRole('button', { name: 'confirm delete mem-1' }));
    await screen.findByText(/delete persisted/);
    const post = postTo(fn, '/api/memory/consolidate/apply');
    expect(post[1].headers['X-Admin-Token']).toBeTruthy();
    expect(JSON.parse(post[1].body).existing).toEqual([kept]);
  });

  it('keeps an unsent edit on a stale response and blocks switching query', async () => {
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok(SQLITE),
      '/api/memory/consolidate/apply': ok({ ok: true, persisted: { UPDATE: 0 }, skipped: [{ op: 'UPDATE', index: 0, reason: 'stale_revision' }], errors: [] }),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'edit mem-1' }));
    fireEvent.change(screen.getByLabelText('replacement text'), { target: { value: 'User lives in Cluj' } });
    fireEvent.change(screen.getByLabelText('recall query'), { target: { value: 'other' } });
    fireEvent.click(screen.getByText('recall'));
    expect(screen.getByRole('alert').textContent.toLowerCase()).toContain('cancel');
    expect(screen.getByLabelText('replacement text').value).toBe('User lives in Cluj');
    fireEvent.click(screen.getByRole('button', { name: 'save edit mem-1' }));
    fireEvent.click(screen.getByRole('button', { name: 'confirm save edit mem-1' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('stale_revision'));
    expect(screen.getByLabelText('replacement text').value).toBe('User lives in Cluj');
    expect(fn.mock.calls.filter((c) => String(c[0]).includes('/api/memory/consolidate/preview')).length).toBe(1);
  });

  it('keeps the correction and shows the reason for an HTTP refusal', async () => {
    mockFetch({
      '/api/memory/consolidate/preview': ok(SQLITE),
      '/api/memory/consolidate/apply': refuse(409, { reason: 'stale_revision' }),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'edit mem-1' }));
    fireEvent.change(screen.getByLabelText('replacement text'), { target: { value: 'User lives in Cluj' } });
    fireEvent.click(screen.getByRole('button', { name: 'save edit mem-1' }));
    fireEvent.click(screen.getByRole('button', { name: 'confirm save edit mem-1' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('stale_revision'));
    expect(screen.getByLabelText('replacement text').value).toBe('User lives in Cluj');
  });

  it('requires typed confirmation for deletion and never offers edit for a flagged row', async () => {
    const flagged = { ...SQLITE.existing[0], text: '[redacted]', injection_flagged: true };
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok({ ...SQLITE, existing: [flagged] }),
      '/api/memory/consolidate/apply': ok({ ok: true, persisted: { DELETE: 1 }, skipped: [], errors: [] }),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('[redacted]')).toBeTruthy());
    expect(screen.queryByRole('button', { name: 'edit mem-1' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'delete mem-1' }));
    expect(screen.getByText(/permanently deletes/)).toBeTruthy();
    expect(postTo(fn, '/api/memory/consolidate/apply')).toBeUndefined();
    fireEvent.change(screen.getByLabelText(/type DELETE to confirm/), { target: { value: 'DELETE' } });
    fireEvent.click(screen.getByRole('button', { name: 'confirm delete mem-1' }));
    await waitFor(() => expect(screen.getByText(/delete persisted/)).toBeTruthy());
    expect(JSON.parse(postTo(fn, '/api/memory/consolidate/apply')[1].body)).toEqual({
      plan: [{ op: 'DELETE', target_id: 'mem-1' }], existing: [flagged], dry_run: false,
    });
  });

  it('keeps a planned snapshot until explicitly discarded before another recall query', async () => {
    const fn = mockFetch({ '/api/memory/consolidate/preview': ok(SQLITE), '/api/memory/consolidate': ok(PLAN) });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('candidate memories'), { target: { value: 'User lives in Cluj' } });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(screen.getByText('UPDATE')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('recall query'), { target: { value: 'other' } });
    fireEvent.click(screen.getByText('recall'));
    expect(screen.getByRole('alert').textContent).toContain('discard the plan');
    expect(screen.getByText('UPDATE')).toBeTruthy();
    fireEvent.click(screen.getByText('discard plan'));
    fireEvent.click(screen.getByText('recall'));
    await waitFor(() => expect(fn.mock.calls.some((c) => String(c[0]).includes('q=other'))).toBe(true));
  });
  it('GETs the preview and renders the existing rows with their provenance', async () => {
    const fn = mockFetch({ '/api/memory/consolidate/preview': ok(PREVIEW) });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    expect(screen.getByText('User has a dog named Rex')).toBeTruthy();
    expect(screen.getByText('graph-only')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'edit mem-1' })).toBeNull();
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/memory/consolidate/preview'))).toBe(true);
  });

  it('renders the backend reason when no memory manager is available', async () => {
    mockFetch({ '/api/memory/consolidate/preview': ok({ available: false, reason: 'memory_unavailable', existing: [], total: 0, query: '', tainted: false }) });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText(/memory_unavailable/)).toBeTruthy());
    expect(screen.getByText('SEED')).toBeTruthy();
  });

  it('withholds plan and apply when nothing was recalled and says why', async () => {
    const fn = mockFetch({ '/api/memory/consolidate/preview': ok({ ...PREVIEW, existing: [], total: 0 }) });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText(/degenerate/)).toBeTruthy());
    fireEvent.change(screen.getByLabelText('candidate memories'), { target: { value: 'User lives in Cluj' } });
    const plan = screen.getByText('plan');
    expect(plan.disabled).toBe(true);
    fireEvent.click(plan);
    expect(postTo(fn, '/api/memory/consolidate')).toBeUndefined();   // never `existing: []`
  });

  it('POSTs the plan with parsed candidates and the preview rows verbatim, then renders the ops', async () => {
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok(PREVIEW),
      '/api/memory/consolidate': ok(PLAN),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('candidate memories'), {
      target: { value: 'home_city: User lives in Cluj\nUser works as an architect' },
    });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(screen.getByText('UPDATE')).toBeTruthy());
    const post = postTo(fn, '/api/memory/consolidate');
    expect(JSON.parse(post[1].body)).toEqual({
      candidates: [{ key: 'home_city', text: 'User lives in Cluj' }, { text: 'User works as an architect' }],
      existing: PREVIEW.existing,
    });
    expect(screen.getByText('supersedes prior value')).toBeTruthy();
    expect(screen.getByText('ADD 1 · UPDATE 1 · DELETE 0 · NOOP 0')).toBeTruthy();
  });

  it('dry run POSTs dry_run:true and renders that nothing was written', async () => {
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok(PREVIEW),
      '/api/memory/consolidate/apply': ok({
        ok: true, dry_run: true, counts: { ADD: 1, UPDATE: 1, DELETE: 0, NOOP: 0 }, errors: [],
        memories: PREVIEW.existing, persisted: { ADD: 0, UPDATE: 0, DELETE: 0 }, skipped: [], persistence: 'dry_run',
      }),
      '/api/memory/consolidate': ok(PLAN),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('candidate memories'), { target: { value: 'User lives in Cluj' } });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(screen.getByText('UPDATE')).toBeTruthy());
    fireEvent.click(screen.getByText('dry run'));
    await waitFor(() => expect(screen.getByText(/nothing written/)).toBeTruthy());
    const post = postTo(fn, '/api/memory/consolidate/apply');
    expect(JSON.parse(post[1].body)).toEqual({ plan: PLAN.plan, existing: PREVIEW.existing, dry_run: true });
    expect(screen.queryByText(/^persisted/)).toBeNull();
  });

  it('apply renders the snapshot counts, the persisted counts and every skipped row with its reason', async () => {
    localStorage.setItem('hud.admin_token', 'test-admin');
    const fn = mockFetch({
      '/api/memory/consolidate/preview': ok(SQLITE),
      '/api/memory/consolidate/apply': ok({
        ok: true, dry_run: false, counts: { ADD: 1, UPDATE: 1, DELETE: 1, NOOP: 0 }, errors: [],
        memories: [], persisted: { ADD: 1, UPDATE: 1, DELETE: 0 },
        skipped: [{ index: 2, op: 'DELETE', reason: 'not_vector_backed' }], persistence: 'vector_store',
      }),
      '/api/memory/consolidate': ok(PLAN),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('candidate memories'), { target: { value: 'User lives in Cluj' } });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(screen.getByText('UPDATE')).toBeTruthy());
    fireEvent.click(screen.getByText('apply'));
    await waitFor(() => expect(screen.getByTestId('apply-result')).toBeTruthy());
    const text = screen.getByTestId('apply-result').textContent;
    expect(text).toContain('partial apply · snapshot ADD 1 · UPDATE 1 · DELETE 1 · NOOP 0');
    expect(text).toContain('persisted ADD 1 · UPDATE 1 · DELETE 0 · vector_store');
    expect(text).toContain('skipped DELETE #2 · not_vector_backed');
    expect(postTo(fn, '/api/memory/consolidate/apply')[1].headers['X-Admin-Token']).toBe('test-admin');
  });

  it('renders a 422 refusal with the backend reason verbatim and no success line', async () => {
    mockFetch({
      '/api/memory/consolidate/preview': ok(PREVIEW),
      '/api/memory/consolidate/apply': refuse(422, { error: 'plan not admissible', reason: 'unknown_target:0', reasons: ['unknown_target:0'] }),
      '/api/memory/consolidate': ok(PLAN),
    });
    render(<MemoryConsolidatePanel />);
    await waitFor(() => expect(screen.getByText('User lives in Bucharest')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('candidate memories'), { target: { value: 'User lives in Cluj' } });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(screen.getByText('UPDATE')).toBeTruthy());
    fireEvent.click(screen.getByText('apply'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('apply refused (422)'));
    expect(screen.getByRole('alert').textContent).toContain('unknown_target:0');
    expect(screen.queryByTestId('apply-result')).toBeNull();
  });
});
