// @ts-nocheck
/* HUD-v3 C3 — the Console Knowledge-Graph panel reads /api/kg/entities, deletes an
   entity (DELETE /api/kg/entities/{name}) and forgets a memory item by id
   (POST /api/memory/decay/forget). fetch is mocked, like kernel-safety-panels.test.tsx. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { KgPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } document.documentElement.lang = 'en'; });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('KgPanel — knowledge-graph entity controls are live', () => {
  it('GETs /api/kg/entities and lists an entity with type + mention count', async () => {
    const fn = mockFetch({ entities: [
      { name: 'Andrei', type: 'person', mentions: 12 },
    ], total: 1 });
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Andrei')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/kg/entities'))).toBe(true);
    expect(screen.getByText('person')).toBeTruthy();
    expect(screen.getByText('12×')).toBeTruthy();
  });

  it('DELETEs an entity when its ✕ is clicked', async () => {
    const fn = mockFetch({ entities: [{ name: 'Acme', type: 'org', mentions: 3 }], total: 1 });
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('Acme')).toBeTruthy());
    fireEvent.click(screen.getByTitle('delete entity'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/api/kg/entities/Acme') && c[1]?.method === 'DELETE')
    ).toBe(true));
  });

  it('deletes an entity and adds a relation as the owner when their token is stored (H447)', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    const fn = mockFetch({ entities: [{ name: 'Acme', type: 'org' }], total: 1 });
    render(<KgPanel />);
    fireEvent.click(await screen.findByTitle('delete entity'));
    for (const [field, value] of [['source', 'Dana'], ['relation', 'works_at'], ['target', 'Acme']]) {
      fireEvent.change(screen.getByPlaceholderText(field), { target: { value } });
    }
    fireEvent.click(screen.getByText('add relation'));
    const sent = () => fn.mock.calls.filter((c) => ['DELETE', 'POST'].includes(c[1]?.method))
      .map((c) => [c[1].method, String(c[0]), c[1].headers['X-Admin-Token']]);
    await waitFor(() => expect(sent()).toEqual([
      ['DELETE', '/api/kg/entities/Acme', 'adm'], ['POST', '/api/kg/relations', 'adm']]));
  });

  it('reviews an id before requesting a separate approval', async () => {
    localStorage.setItem('hud.admin_token', 'test-admin');
    const fn = vi.fn().mockImplementation((_url, init) => Promise.resolve({ ok: true, status: 200, json: async () =>
      init?.method === 'POST' && JSON.parse(init.body).confirm
        ? { ok: true, pending: '42' }
        : init?.method === 'POST'
          ? { ok: true, id: 'fact-99', review: 'a'.repeat(64), tiers_available: true, situations: [], search_copies: [], unread_places: [], unmarked_copies: 0, items: [
              { id: 'fact-99', label: 'Original fact', depends_on: [], tier: 'long_term' },
              { id: 'child', label: 'Dependent fact', depends_on: ['fact-99', 'surviving'], tier: null },
            ] }
          : { entities: [], total: 0 } }));
    global.fetch = fn;
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText('review removal')).toBeTruthy());
    // empty id → no POST
    fireEvent.click(screen.getByText('review removal'));
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/memory/decay/forget'))).toBe(false);
    fireEvent.change(screen.getByPlaceholderText('memory item id to forget'), { target: { value: 'fact-99' } });
    fireEvent.click(screen.getByText('review removal'));
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review memory removal' })).toBeTruthy());
    expect(screen.getByRole('dialog').textContent).toContain('Original fact');
    expect(screen.getByRole('dialog').textContent).toContain('Dependent fact');
    expect(screen.getByRole('dialog').textContent).toContain('depends on fact-99');
    expect(screen.getByRole('dialog').textContent).toContain('surviving (kept)');
    expect(screen.getByRole('dialog').textContent).toContain('1 additional dependent record');
    expect(screen.getByRole('dialog').textContent).toContain('long_term');
    const previewCall = fn.mock.calls.find((c) => String(c[0]).includes('/api/memory/decay/forget'));
    expect(JSON.parse(previewCall[1].body)).toEqual({ id: 'fact-99', preview: true });
    expect(previewCall[1].headers['X-Admin-Token']).toBe('test-admin');
    expect(fn.mock.calls.filter((c) => String(c[0]).includes('/api/memory/decay/forget'))).toHaveLength(1);
    fireEvent.change(screen.getByRole('textbox', { name: /type REMOVE/ }), { target: { value: 'REMOVE' } });
    fireEvent.click(screen.getByRole('button', { name: 'request removal' }));
    await waitFor(() => expect(fn.mock.calls.filter((c) => String(c[0]).includes('/api/memory/decay/forget'))).toHaveLength(2));
    const requestCall = fn.mock.calls.filter((c) => String(c[0]).includes('/api/memory/decay/forget'))[1];
    expect(JSON.parse(requestCall[1].body)).toEqual({ id: 'fact-99', confirm: true, review: 'a'.repeat(64) });
    expect(requestCall[1].headers['X-Admin-Token']).toBe('test-admin');
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('Pending task 42'));
    expect(screen.getByRole('status').textContent).toContain('No records have been deleted');
    expect(screen.getByRole('link', { name: 'Open Decision Inbox' }).getAttribute('href')).toBe('/v2/console/decision-inbox?card=42');
  });
});
