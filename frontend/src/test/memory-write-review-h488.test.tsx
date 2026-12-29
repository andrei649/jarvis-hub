// @ts-nocheck
/* H424 / H488 — with memory write approval on, a memory change answers 202 and nothing is
   written. Every HUD surface that sends one says it is waiting (never "saved", "added" or
   "deleted"), and the Long-Term Memory panel shows the held change and decides it. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { KgPanel } from '../gap';
import { removeEntity, saveEntity } from '../api/memory-graph';
import { DeleteEntityDialog, EditEntityDialog, describeError } from '../panels/memory-graph-dialogs';
import { LongTermMemoryPanel, decidePath, heldDetails } from '../panels/long-term-memory';
import { MemoryConsolidatePanel } from '../panels/memory-consolidate';

const HELD = { ok: true, pending: true, applied: false, proposal_id: 'mp-d-1' };
const reply = (code, data) => () => new Response(JSON.stringify(data), { status: code, headers: { 'Content-Type': 'application/json' } });
let routes;
let calls;

beforeEach(() => {
  cleanup();
  document.documentElement.lang = 'en';
  localStorage.setItem('hud.admin_token', 'adm');
  calls = [];
  routes = {};
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    calls.push({ url: String(url), method, body: init.body ? JSON.parse(init.body) : undefined });
    const hit = Object.entries(routes).find(([key]) => {
      const [verb, path] = key.split(' ');
      return verb === method && String(url).includes(path);
    });
    return (hit ? hit[1] : reply(200, {}))();
  });
});

describe('a held memory change is never shown as done', () => {
  it('says a graph relation, text and a deletion are waiting', async () => {
    routes = {
      'POST /api/kg/relations': reply(202, HELD), 'POST /api/kg/ingest': reply(202, HELD),
      'DELETE /api/kg/entities/Acme': reply(202, HELD),
      'GET /api/kg/entities': reply(200, { entities: [{ name: 'Acme', type: 'org' }], total: 1 }),
    };
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Acme')).toBeTruthy());
    const waiting = () => screen.getByText(/waiting for your approval in Long-Term Memory · mp-d-1 · nothing written yet/);
    fireEvent.click(screen.getByTitle('delete entity'));
    await waitFor(waiting);
    expect(screen.queryByText(/deleted ·/)).toBeNull();
    for (const [name, value] of [['source', 'a'], ['relation', 'KNOWS'], ['target', 'b']]) {
      fireEvent.change(screen.getByPlaceholderText(name), { target: { value } });
    }
    fireEvent.click(screen.getByText('add relation'));
    await waitFor(() => expect(calls.some((c) => c.url.includes('/api/kg/relations'))).toBe(true));
    await waitFor(waiting);
    expect(screen.queryByText(/relation added/)).toBeNull();
    fireEvent.change(screen.getByPlaceholderText(/text to extract triples/), { target: { value: 'Ana lives in Cluj' } });
    fireEvent.click(screen.getByText('ingest'));
    await waitFor(() => expect(calls.some((c) => c.url.includes('/api/kg/ingest'))).toBe(true));
    await waitFor(waiting);
    expect(screen.queryByText(/triple\(s\)/)).toBeNull();
  });

  it('keeps the map dialogs from reporting a save or a deletion that has not happened', async () => {
    routes = {
      'POST /api/kg/entities': reply(202, HELD), 'DELETE /api/kg/entities/Acme': reply(202, HELD),
      'GET /api/kg/entities/Acme': reply(200, { entity: { name: 'Acme', type: 'org', properties: {} } }),
    };
    await expect(saveEntity('Acme', 'org', {})).rejects.toMatchObject({ code: 'held', detail: 'mp-d-1' });
    await expect(removeEntity('Acme')).rejects.toMatchObject({ code: 'held' });
    expect(describeError({ code: 'held', detail: 'mp-d-1' }, 'Saving')).toMatch(/Waiting for your approval \(mp-d-1\)\. Nothing was changed yet/);

    const saved = vi.fn();
    render(<EditEntityDialog name="Acme" onClose={() => {}} onSaved={saved} />);
    await waitFor(() => screen.getByText('Save'));
    fireEvent.click(screen.getByText('Save'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/Waiting for your approval/));
    expect(saved).not.toHaveBeenCalled();
    expect(screen.queryByText('Save')).toBeNull();
    cleanup();

    const deleted = vi.fn();
    render(<DeleteEntityDialog name="Acme" onClose={() => {}} onDeleted={deleted} />);
    fireEvent.click(screen.getByText('Delete memory'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/Waiting for your approval/));
    expect(deleted).not.toHaveBeenCalled();
    expect(screen.queryByText('Delete memory')).toBeNull();
  });

  it('says a consolidation plan is waiting and shows no persisted counts', async () => {
    routes = {
      'GET /api/memory/consolidate/preview': reply(200, { available: true, query: '', total: 1, tainted: false,
        existing: [{ id: 'mem-1', key: null, text: 'lives in Iasi', source: 'vector', persistable: true }] }),
      'POST /api/memory/consolidate/apply': reply(202, HELD),
      'POST /api/memory/consolidate': reply(200, { plan: [{ op: 'UPDATE', target_id: 'mem-1', text: 'lives in Cluj' }],
        summary: { ADD: 0, UPDATE: 1, DELETE: 0, NOOP: 0 } }),
    };
    render(<MemoryConsolidatePanel />);
    await waitFor(() => screen.getByText('lives in Iasi'));
    fireEvent.change(screen.getByLabelText(/candidate/i), { target: { value: 'lives in Cluj' } });
    fireEvent.click(screen.getByRole('button', { name: /^plan/i }));
    const apply = await waitFor(() => screen.getByRole('button', { name: /^apply/i }));
    fireEvent.click(apply);
    const confirm = screen.queryByRole('button', { name: /confirm/i });
    if (confirm) fireEvent.click(confirm);
    await waitFor(() => expect(screen.getByRole('status').textContent)
      .toMatch(/plan waiting for your approval in Long-Term Memory · mp-d-1 · nothing written yet/));
    expect(screen.queryByTestId('apply-result')).toBeNull();
  });
});

describe('Long-Term Memory decides a held direct change', () => {
  const change = {
    id: 'mp-d-1', origin: 'kg_api', session_id: '', reason: 'write_approval', tainted: false, status: 'pending', ts: 1,
    operations: [{ target: 'graph', action: 'add_entity', text: 'save Ana (friend)', name: 'Ana', type: 'friend',
      properties: { city: 'Iasi' } }],
  };

  it('shows the whole change, then accepts or rejects it', async () => {
    let done = [];
    routes = {
      'GET /api/memory/core': reply(200, { enabled: true, memory: [], user: [], undoable: [] }),
      [`POST ${decidePath('mp-d-1')}`]: reply(200, { ok: true, applied: true, status: 'applied', written: 1,
        proposal: { ...change, status: 'applied', operations: [{ ...change.operations[0], outcome: 'changed' }] } }),
    };
    Object.defineProperty(routes, 'GET /api/memory/proposals', { enumerable: true,
      get: () => reply(200, { available: true, write_approval: true, pending: [change], decided: done }) });
    render(<LongTermMemoryPanel />);
    await waitFor(() => screen.getByText('save Ana (friend)'));
    expect(screen.getByText('knowledge graph')).toBeTruthy();
    expect(screen.getByText(/source: knowledge graph edit/)).toBeTruthy();
    expect(screen.getByText(/"city": "Iasi"/)).toBeTruthy();
    done = [{ ...change, status: 'applied', operations: [{ ...change.operations[0], outcome: 'changed' }] }];
    fireEvent.click(screen.getByLabelText('approve mp-d-1'));
    await waitFor(() => expect(screen.getByText(/approved · change applied/)).toBeTruthy());
    expect(calls.find((c) => c.url.endsWith(decidePath('mp-d-1'))).body).toEqual({ approved: true });
    await waitFor(() => expect(screen.getByLabelText('Recent direct memory decisions').textContent)
      .toMatch(/knowledge graph edit · applied · change applied/));
    fireEvent.click(screen.getByLabelText('reject mp-d-1'));
    await waitFor(() => expect(calls.filter((c) => c.url.endsWith(decidePath('mp-d-1'))).at(-1).body).toEqual({ approved: false }));
  });

  it('shows a note for the vault in full, and points a decision on an old list to the new one', async () => {
    const note = { ...change, origin: 'vault_note', operations: [{ target: 'vault', action: 'capture', text: 'save a note Office hours in the vault inbox',
      title: 'Office hours', note: 'closes at five', links: [] }] };
    routes = {
      'GET /api/memory/core': reply(200, { enabled: true, memory: [], user: [], undoable: [] }),
      'GET /api/memory/proposals': reply(200, { available: true, write_approval: true, pending: [note], decided: [] }),
      [`POST ${decidePath('mp-d-1')}`]: reply(409, { ok: false, reason: 'superseded', proposal_id: 'mp-d-2',
        error: 'more was added since you read it: read and decide mp-d-2 instead' }),
    };
    render(<LongTermMemoryPanel />);
    await waitFor(() => screen.getByText(/source: note for the vault/));
    expect(screen.getByText(/"note": "closes at five"/)).toBeTruthy();
    expect(screen.getByText(/new message exports, notes for the vault, situation awareness/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText('approve mp-d-1'));
    await waitFor(() => expect(screen.getByRole('status').textContent)
      .toBe('not decided · more was added since you read it: read and decide mp-d-2 instead'));
  });

  it('adds the details only where the text line does not already say everything', () => {
    expect(heldDetails({ target: 'graph', text: 'Ana KNOWS Mara' })).toBe('');
    expect(heldDetails({ target: 'user', action: 'replace', text: 'b', old_text: 'a' })).toBe('');
    expect(heldDetails({ target: 'documents', action: 'index', text: 'index 1 file(s)', digest: 'x', files: ['a.md'] }))
      .toBe(JSON.stringify({ files: ['a.md'] }, null, 2));
  });
});
