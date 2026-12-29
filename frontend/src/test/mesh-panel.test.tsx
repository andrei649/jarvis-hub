// @ts-nocheck
/* HUD-v3 C10 — the Console Mesh Peers panel reads the admin-guarded A2A peer registry
   (/api/a2a/peers), lists allowlisted peers with the masked secret hint, and offers
   remove + add controls. fetch is mocked, like kernel-safety-panels.test.tsx. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MeshPeersPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('MeshPeersPanel — the A2A mesh peer registry is live', () => {
  it('GETs /api/a2a/peers and lists a peer with its masked secret hint', async () => {
    const fn = mockFetch({ peers: [
      { peer_id: 'laptop-2', name: 'Laptop', secret_hint: 'a1b2…', added_at: 1 },
    ] });
    render(<MeshPeersPanel />);
    await waitFor(() => expect(screen.getByText('Laptop')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/a2a/peers'))).toBe(true);
    expect(screen.getByText('a1b2…')).toBeTruthy();
  });

  it('DELETEs the peer when the remove control is clicked', async () => {
    const fn = mockFetch({ peers: [
      { peer_id: 'phone-9', name: 'Phone', secret_hint: 'ffff…', added_at: 2 },
    ] });
    render(<MeshPeersPanel />);
    await waitFor(() => expect(screen.getByText('Phone')).toBeTruthy());
    fireEvent.click(screen.getByTitle('remove'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/api/a2a/peers/phone-9') && (c[1]?.method === 'DELETE'))
    ).toBe(true));
  });

  it('H563: suspends a peer without revoking it, and allows a suspended one again', async () => {
    const fn = mockFetch({ peers: [
      { peer_id: 'desk-1', name: 'Desk', secret_hint: 'aaaa…', added_at: 3, allowed: true },
      { peer_id: 'old-2', name: 'Old', secret_hint: 'bbbb…', added_at: 4, allowed: false },
    ] });
    render(<MeshPeersPanel />);
    await waitFor(() => expect(screen.getByText('Desk')).toBeTruthy());
    fireEvent.click(screen.getByText('suspend'));
    fireEvent.click(screen.getByText('allow'));
    await waitFor(() => {
      const posts = fn.mock.calls.filter((c) => c[1]?.method === 'POST' && String(c[0]).includes('/policy'));
      expect(posts.some((c) => String(c[0]).includes('/api/a2a/peers/desk-1/policy')
        && JSON.parse(c[1].body).allowed === false)).toBe(true);
      expect(posts.some((c) => String(c[0]).includes('/api/a2a/peers/old-2/policy')
        && JSON.parse(c[1].body).allowed === true)).toBe(true);
    });
  });

  it('H563: shows where peers reach this hub, and why', async () => {
    const note = 'Peers reach 192.0.2.7:8770, and nothing else of the hub answers there.';
    mockFetch({ peers: [], listener: { enabled: true, own_port: true, address: '192.0.2.7:8770', network: true, note } });
    render(<MeshPeersPanel />);
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe(note));
  });

  it('POSTs a new peer (and only when a peer_id is given)', async () => {
    const fn = mockFetch({ peers: [] });
    render(<MeshPeersPanel />);
    await waitFor(() => expect(screen.getByText('add')).toBeTruthy());
    // empty peer_id → no POST
    fireEvent.click(screen.getByText('add'));
    expect(fn.mock.calls.some((c) => c[1]?.method === 'POST')).toBe(false);
    // with a peer_id → POST to /api/a2a/peers
    fireEvent.change(screen.getByPlaceholderText('peer_id'), { target: { value: 'tablet-3' } });
    fireEvent.click(screen.getByText('add'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/api/a2a/peers') && c[1]?.method === 'POST')
    ).toBe(true));
  });
});
