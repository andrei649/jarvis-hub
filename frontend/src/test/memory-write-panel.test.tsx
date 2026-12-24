// @ts-nocheck
/* DRA-27 (write legs) — the memory cluster owned only its READ and FORGET halves: KgPanel
   listed entities and deleted them, MemoryHygienePanel listed decay candidates and forgot
   them. Nothing in any client ever WROTE: `/api/memory/remember`, `/api/kg/relations`,
   `/api/kg/ingest` and the two `/api/memory/eval/*` routes had zero callers repo-wide.

   These pin the write halves, and — the load-bearing part — pin that a refusal is VISIBLE.
   apiPost throws on 4xx (failMutation is typed `never`), so a control without an `onErr`
   silently reads as success; the KG writes are contract- and kernel-mediated and answer a
   real 403 "kernel denied: …", so that branch is exercised here rather than assumed. */
import { CONSOLE_PANELS } from '../console-routes';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { KgPanel, MemoryWritePanel, MemoryEvalPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

const ENTITIES = { entities: [{ name: 'Cosmina', type: 'person', mentions: 3 }] };

const CORPUS = {
  abilities: ['extraction', 'multi_session', 'temporal', 'update', 'abstention'],
  cases: [
    { id: 'ext-1', ability: 'extraction', facts: ['a'], question: 'q1', expected: ['a'], abstain: false },
    { id: 'ext-2', ability: 'extraction', facts: ['b'], question: 'q2', expected: ['b'], abstain: false },
    { id: 'abs-1', ability: 'abstention', facts: [], question: 'q3', expected: [], abstain: true },
  ],
};

const RUN = {
  overall: { n: 3, passed: 2, score: 0.667 },
  by_ability: {
    extraction: { n: 2, passed: 2, score: 1.0 },
    abstention: { n: 1, passed: 0, score: 0.0 },
  },
  results: [],
};

/* Route-aware fetch mock: `routes` maps a url substring -> {body, status}. Anything
   unmatched answers 200 {} so an unrelated panel read never explodes the test. */
const destination = { store: 'temporary memory', embedding: 'local fixture', revision: 'a'.repeat(64) };
function mockApi(routes) {
  routes = [...routes, { match: '/api/memory', method: 'GET', body: { vector_destination: destination } }];
  const calls = [];
  const fn = vi.fn().mockImplementation((url, init) => {
    const u = String(url);
    calls.push({ url: u, method: (init && init.method) || 'GET', body: init && init.body });
    const hit = routes.find((r) => u.includes(r.match) && (!r.method || r.method === ((init && init.method) || 'GET')));
    const status = hit ? (hit.status || 200) : 200;
    return Promise.resolve({ ok: status < 400, status, json: async () => (hit ? hit.body : {}) });
  });
  global.fetch = fn;
  return calls;
}

const bodyOf = (calls, match) => JSON.parse(calls.filter((c) => c.url.includes(match) && c.method === 'POST').pop().body);

describe('MemoryWritePanel — the write half of the memory loop', () => {
  it('posts the typed text (and its source) to /api/memory/remember and reports the id', async () => {
    const calls = mockApi([{ match: '/api/memory/remember', method: 'POST', body: { ok: true, id: 'mem-abc', verified: true, ...destination } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/temporary memory/);

    fireEvent.change(screen.getByPlaceholderText(/fact to remember/i), { target: { value: 'Andrei prefers dark mode' } });
    fireEvent.change(screen.getByPlaceholderText(/source/i), { target: { value: 'hud-test' } });
    fireEvent.click(screen.getByText('remember'));

    await waitFor(() => expect(screen.getByText(/stored · mem-abc/)).toBeTruthy());
    const body = bodyOf(calls, '/api/memory/remember');
    expect(body.destination_revision).toBe(destination.revision);
    expect(body.text).toBe('Andrei prefers dark mode');
    expect(body.metadata).toEqual({ source: 'hud-test' });
  });

  it('does NOT claim "stored" when the route answers 200 {ok:false} (no embedder)', async () => {
    mockApi([{ match: '/api/memory/remember', method: 'POST', body: { ok: false, id: null } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/temporary memory/);

    fireEvent.change(screen.getByPlaceholderText(/fact to remember/i), { target: { value: 'x' } });
    fireEvent.click(screen.getByText('remember'));

    await waitFor(() => expect(screen.getByText(/No write confirmed/)).toBeTruthy());
    expect(screen.queryByText(/^stored ·/)).toBeNull();
  });

  it('reports a 202 proposal as pending and links to the approval panel', async () => {
    mockApi([{ match: '/api/memory/remember', method: 'POST', status: 202,
      body: { ok: true, pending: true, proposal_id: 'mp-review', applied: false, id: null } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/temporary memory/);

    fireEvent.change(screen.getByPlaceholderText(/fact to remember/i), { target: { value: 'A fact for review' } });
    fireEvent.click(screen.getByText('remember'));

    await waitFor(() => expect(screen.getByText('pending approval · mp-review')).toBeTruthy());
    expect(screen.queryByText(/^stored ·/)).toBeNull();
    expect(screen.getByText('Review held memory writes').getAttribute('href')).toContain('/v2/console/long-term-memory');
  });

  it('does not claim stored for an incomplete success response', async () => {
    mockApi([{ match: '/api/memory/remember', method: 'POST', body: { ok: true, id: null } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/temporary memory/);
    fireEvent.change(screen.getByPlaceholderText(/fact to remember/i), { target: { value: 'x' } });
    fireEvent.click(screen.getByText('remember'));
    await waitFor(() => expect(screen.getByText(/No write confirmed/)).toBeTruthy());
    expect(screen.queryByText(/^stored ·/)).toBeNull();
  });

  it('keeps the draft and receipt when the store cannot confirm a write', async () => {
    mockApi([{ match: '/api/memory/remember', method: 'POST', body: { ok: false, verified: false, id: 'mem-check' } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/temporary memory/);
    const draft = screen.getByPlaceholderText(/fact to remember/i);
    fireEvent.change(draft, { target: { value: 'keep me' } });
    fireEvent.click(screen.getByText('remember'));
    await screen.findByText(/Check before retrying.*mem-check/);
    expect(screen.getByDisplayValue('keep me')).toBeTruthy();
    expect(screen.queryByText(/^stored ·/)).toBeNull();
  });

  it('blocks an unknown destination and still offers persistent owner facts with setup instructions', async () => {
    mockApi([
      { match: '/api/memory', body: { injected: false, cognition: false, switch: true } },
      { match: '/api/dashboard/today/entries', body: { entries: [] } },
    ]);
    render(<MemoryWritePanel />);
    await screen.findByText(/Destination unavailable/);
    fireEvent.change(screen.getByPlaceholderText(/fact to remember/i), { target: { value: 'draft' } });
    expect(screen.getByRole('button', { name: 'remember' }).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByText(/Keep an editable fact/));
    await screen.findByText(/Cognition master switch/);
    expect(screen.getByRole('link', { name: 'Settings' }).getAttribute('href')).toContain('/console/settings');
    expect(screen.getByRole('button', { name: 'Save fact' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByDisplayValue('draft')).toBeTruthy();
  });

  it('surfaces a refusal instead of silently reading as success', async () => {
    mockApi([{ match: '/api/memory/remember', method: 'POST', status: 503, body: { error: 'not initialized' } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/temporary memory/);

    fireEvent.change(screen.getByPlaceholderText(/fact to remember/i), { target: { value: 'x' } });
    fireEvent.click(screen.getByText('remember'));

    await waitFor(() => expect(screen.getByText(/Could not confirm.*503/)).toBeTruthy());
  });

  it('explains disabled search and where to select a persistent backend', async () => {
    mockApi([{ match: '/api/memory', body: { vector_backend: 'off', vector_destination: null } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/Vector search is off/);
    expect(screen.getByRole('link', { name: 'Search memory settings' }).getAttribute('href')).toContain('/console/settings');
    expect(screen.getByRole('button', { name: 'remember' }).hasAttribute('disabled')).toBe(true);
  });

  it('names the store that waits for a restart', async () => {
    mockApi([{ match: '/api/memory', body: { vector_backend: 'qdrant', vector_backend_saved: 'sqlite',
      vector_destination: { ...destination, store: 'Qdrant at 127.0.0.1:6333' } } }]);
    render(<MemoryWritePanel />);
    await screen.findByText('sqlite is used after a restart.');
    expect(screen.getByRole('link', { name: 'Find, correct or remove indexed text' })).toBeTruthy();
  });

  it('points to review and correction for a profile database', async () => {
    mockApi([{ match: '/api/memory', body: { vector_backend: 'sqlite', vector_destination: {
      ...destination, store: 'SQLite in this profile (kept after restart)',
    } } }]);
    render(<MemoryWritePanel />);
    await screen.findByText(/SQLite in this profile/);
    expect(screen.getByRole('link', { name: 'Find, correct or remove indexed text' }).getAttribute('href')).toContain('/console/memory-consolidate');
  });
});

describe('MemoryEvalPanel — the memory harness has a run button', () => {
  it('renders the corpus abilities and case count', async () => {
    mockApi([{ match: '/api/memory/eval/corpus', body: CORPUS }]);
    render(<MemoryEvalPanel />);

    await waitFor(() => expect(screen.getByText(/extraction · multi_session · temporal · update · abstention/)).toBeTruthy());
    expect(screen.getByText('3 cases')).toBeTruthy();
  });

  it('runs the keyword mode and renders the real per-ability scores', async () => {
    const calls = mockApi([
      { match: '/api/memory/eval/corpus', body: CORPUS },
      { match: '/api/memory/eval/run', method: 'POST', body: RUN },
    ]);
    render(<MemoryEvalPanel />);
    await waitFor(() => expect(screen.getByText('3 cases')).toBeTruthy());

    fireEvent.click(screen.getByText('run keyword'));

    await waitFor(() => expect(screen.getByText('2/3 passed')).toBeTruthy());
    expect(calls.some((c) => c.method === 'POST' && c.url.includes('/api/memory/eval/run?mode=keyword'))).toBe(true);
    expect(screen.getByText('extraction')).toBeTruthy();
    expect(screen.getByText('2/2 · 1')).toBeTruthy();
    expect(screen.getByText('0/1 · 0')).toBeTruthy();
  });

  it('states the recall mode writes the corpus into the vector store', async () => {
    mockApi([{ match: '/api/memory/eval/corpus', body: CORPUS }]);
    render(<MemoryEvalPanel />);
    await waitFor(() => expect(screen.getByText('3 cases')).toBeTruthy());
    expect(screen.getByText(/writes the corpus into the vector store/i)).toBeTruthy();
  });
});

describe('KgPanel — the graph is now writable, and a kernel denial is visible', () => {
  it('adds a relation and refetches the entity list', async () => {
    const calls = mockApi([
      { match: '/api/kg/entities', body: ENTITIES },
      { match: '/api/kg/relations', method: 'POST', body: { ok: true } },
    ]);
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Cosmina')).toBeTruthy());
    const getsBefore = calls.filter((c) => c.url.includes('/api/kg/entities')).length;

    fireEvent.change(screen.getByPlaceholderText('source'), { target: { value: 'Andrei' } });
    fireEvent.change(screen.getByPlaceholderText('relation'), { target: { value: 'PARENT_OF' } });
    fireEvent.change(screen.getByPlaceholderText('target'), { target: { value: 'Cosmina' } });
    fireEvent.click(screen.getByText('add relation'));

    await waitFor(() => expect(screen.getByText(/relation added/)).toBeTruthy());
    expect(bodyOf(calls, '/api/kg/relations')).toEqual({ source: 'Andrei', relation: 'PARENT_OF', target: 'Cosmina' });
    await waitFor(() => expect(calls.filter((c) => c.url.includes('/api/kg/entities')).length).toBeGreaterThan(getsBefore));
  });

  it('says a relation the owner had retracted was not added (H447)', async () => {
    mockApi([
      { match: '/api/kg/entities', body: ENTITIES },
      { match: '/api/kg/relations', method: 'POST', status: 202, body: { ok: true, fact: null, outcome: 'held', proposal: {} } },
    ]);
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Cosmina')).toBeTruthy());

    fireEvent.change(screen.getByPlaceholderText('source'), { target: { value: 'Dana' } });
    fireEvent.change(screen.getByPlaceholderText('relation'), { target: { value: 'lives_in' } });
    fireEvent.change(screen.getByPlaceholderText('target'), { target: { value: 'Cluj' } });
    fireEvent.click(screen.getByText('add relation'));

    await waitFor(() => expect(screen.getByText(/not added · waits for the owner/)).toBeTruthy());
    expect(screen.queryByText(/relation added/)).toBeNull();
  });

  it('says when a delete leaves facts of the owner, or was refused for them (H447)', async () => {
    const refused = { error: 'Only the owner can delete what the owner said or confirmed.', facts_kept: 1 };
    const routes = [
      { match: '/api/kg/entities/', method: 'DELETE', status: 200, body: { ok: true, facts_kept: 1 } },
      { match: '/api/kg/entities', body: ENTITIES },
    ];
    mockApi(routes);
    render(<KgPanel />);
    fireEvent.click(await screen.findByTitle('delete entity'));
    await waitFor(() => expect(screen.getByText(/1 fact\(s\) of the owner stay/)).toBeTruthy());
    routes[0] = { ...routes[0], status: 403, body: refused };
    mockApi(routes);
    fireEvent.click(screen.getByTitle('delete entity'));
    await waitFor(() => expect(screen.getByText(/not deleted · only the owner/)).toBeTruthy());
  });

  it('renders the 403 kernel denial rather than looking like a success', async () => {
    mockApi([
      { match: '/api/kg/entities', body: ENTITIES },
      { match: '/api/kg/relations', method: 'POST', status: 403, body: { error: 'kernel denied: halted' } },
    ]);
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Cosmina')).toBeTruthy());

    fireEvent.change(screen.getByPlaceholderText('source'), { target: { value: 'a' } });
    fireEvent.change(screen.getByPlaceholderText('relation'), { target: { value: 'B' } });
    fireEvent.change(screen.getByPlaceholderText('target'), { target: { value: 'c' } });
    fireEvent.click(screen.getByText('add relation'));

    await waitFor(() => expect(screen.getByText(/refused · 403/)).toBeTruthy());
    expect(screen.queryByText(/relation added/)).toBeNull();
  });

  it('names the 400 case — a non-identifier relation type is rejected, not coerced', async () => {
    mockApi([
      { match: '/api/kg/entities', body: ENTITIES },
      { match: '/api/kg/relations', method: 'POST', status: 400, body: { error: 'invalid relation type' } },
    ]);
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Cosmina')).toBeTruthy());

    fireEvent.change(screen.getByPlaceholderText('source'), { target: { value: 'a' } });
    fireEvent.change(screen.getByPlaceholderText('relation'), { target: { value: 'is friends with' } });
    fireEvent.change(screen.getByPlaceholderText('target'), { target: { value: 'c' } });
    fireEvent.click(screen.getByText('add relation'));

    await waitFor(() => expect(screen.getByText(/invalid relation type/)).toBeTruthy());
  });

  it('ingests text and shows the triples that were actually written, not just a count', async () => {
    const calls = mockApi([
      { match: '/api/kg/entities', body: ENTITIES },
      { match: '/api/kg/ingest', method: 'POST', body: {
        ok: true, added: 2,
        triples: [['Andrei', 'PARENT_OF', 'Cosmina'], ['Cosmina', 'LIKES', 'guitar']],
      } },
    ]);
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Cosmina')).toBeTruthy());

    fireEvent.change(screen.getByPlaceholderText(/text to extract triples from/i), { target: { value: 'Andrei is the parent of Cosmina.' } });
    fireEvent.click(screen.getByText('ingest'));

    await waitFor(() => expect(screen.getByText('added 2 triple(s)')).toBeTruthy());
    expect(bodyOf(calls, '/api/kg/ingest')).toEqual({ text: 'Andrei is the parent of Cosmina.' });
    expect(screen.getByText(/Andrei · PARENT_OF · Cosmina/)).toBeTruthy();
    expect(screen.getByText(/Cosmina · LIKES · guitar/)).toBeTruthy();
  });
});

describe('registration', () => {
  it('puts both new write panels in the Memory section, beside the read/forget halves', () => {
    const memory = CONSOLE_PANELS.filter(panel => panel.group === 'Memory').map(panel => panel.component);
    expect(memory).toContain('MemoryWritePanel');
    expect(memory).toContain('MemoryEvalPanel');
    // the forget half was already there — this must not have displaced it
    expect(memory).toContain('MemoryHygienePanel');
    expect(memory).toContain('KgPanel');
  });
});
