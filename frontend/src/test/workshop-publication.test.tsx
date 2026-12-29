import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { WorkshopPublicationOwner } from '../workshop-studio/WorkshopPublication';
import { uploadDocument } from '../workspace/api/documents';
import { I18nProvider } from '../workspace/i18n';
import { WorkshopPublicationsPage } from '../workspace/pages/WorkshopPublications';

const digest = 'a'.repeat(64);
const url = (input: RequestInfo | URL) => String(input);
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body),
  { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => vi.unstubAllGlobals());

/* H509: over plain HTTP the hub accepts a cookie on a read only from a page that states its
   address, so a request that leaves it out reads as a signed-out browser. */
const PAGE = 'http://192.168.1.20:8080';
const openedFromTheNetwork = () => vi.stubGlobal('location', { hostname: '192.168.1.20', origin: PAGE, protocol: 'http:' });
const statedPages = (calls: [unknown, RequestInit?][]) => calls.map(([, init]) => new Headers(init?.headers).get('X-Nerva-Page-Origin'));

it('states the page address on every Workspace request a networked HUD makes', async () => {
  openedFromTheNetwork();
  const fetcher = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const path = url(input);
    if (path.endsWith('/api/workspace/session')) return json({ authenticated: true, csrf_token: 'c' });
    if (path.endsWith('/recipients')) return json({ users: [{ id: 8, name: 'Ana', email: 'ana@example.test' }] });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<WorkshopPublicationOwner boardId="board-1" lang="en" frozen={null} />);
  await screen.findByLabelText('Ana (ana@example.test)');
  expect(fetcher.mock.calls.length).toBeGreaterThan(2);
  expect(new Set(statedPages(fetcher.mock.calls))).toEqual(new Set([PAGE]));
});

it('states the page address when a publication or a file moves without the shared client', async () => {
  openedFromTheNetwork();
  const fetcher = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => (url(input).endsWith('/download')
    ? json({ error: 'not_found' }, 404)
    : json({ items: [{ id: 3, title: 'Reviewed board', current_revision_id: 5, sha256: digest,
      preview: { card_count: 2, version_count: 3, source_manifest: [] } }] })));
  vi.stubGlobal('fetch', fetcher);
  render(<I18nProvider initialLocale="en"><WorkshopPublicationsPage /></I18nProvider>);
  fireEvent.click(await screen.findByRole('button', { name: 'Download approved copy' }));
  await waitFor(() => expect(fetcher.mock.calls.length).toBe(2));
  expect(statedPages(fetcher.mock.calls)).toEqual([PAGE, PAGE]);

  const sent: Record<string, string> = {};
  vi.stubGlobal('XMLHttpRequest', class {
    upload = {};
    open() {}
    setRequestHeader(name: string, value: string) { sent[name] = value; }
    send() {}
  });
  void uploadDocument(new File(['x'], 'a.txt', { type: 'text/plain' }), 'company');
  expect(sent['X-Nerva-Page-Origin']).toBe(PAGE);
});

it('chooses a real recipient, freezes a reviewed digest, then separately requests approval', async () => {
  const calls: { path: string; method: string; body: Record<string, unknown> | null; csrf: string | null }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = url(input);
    const method = init?.method || 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
    const headers = new Headers(init?.headers);
    calls.push({ path, method, body, csrf: headers.get('X-CSRF-Token') });
    if (path.endsWith('/api/workspace/session')) return json({ authenticated: true, csrf_token: 'real-session-token' });
    if (path.endsWith('/recipients')) return json({ users: [{ id: 8, name: 'Ana', email: 'ana@example.test' }] });
    if (path.endsWith('/workshop-publications') && method === 'GET') return json({ items: [] });
    if (path.endsWith('/workshop-publications') && method === 'POST') return json({
      publication_id: 3, revision_id: 5, sha256: digest, expected_current_revision_id: null, expected_generation: 0,
    }, 201);
    if (path.endsWith('/3/activate')) return json({ status: 'pending' }, 201);
    throw new Error(`unexpected ${method} ${path}`);
  }));
  render(<WorkshopPublicationOwner boardId="board-1" lang="en"
    frozen={{ snapshot_id: 'f'.repeat(32), preview: { sha256: digest, title: 'Board', bytes: 420 } }} />);
  const create = screen.getByRole('button', { name: 'Create private draft' });
  expect((create as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(await screen.findByLabelText('Ana (ana@example.test)'));
  expect((create as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(create);
  await screen.findByRole('button', { name: 'Request approval for reviewed digest' });
  const post = calls.find((call) => call.path.endsWith('/workshop-publications') && call.method === 'POST');
  expect(post?.body).toEqual({ snapshot_id: 'f'.repeat(32), expected_sha256: digest,
    board_id: 'board-1', recipient_ids: [8] });
  expect(post?.csrf).toBe('real-session-token');
  expect(calls.some((call) => call.path.endsWith('/3/activate'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'Request approval for reviewed digest' }));
  await waitFor(() => expect(calls.find((call) => call.path.endsWith('/3/activate'))?.body).toEqual({
    revision_id: 5, sha256: digest, expected_current_revision_id: null, expected_generation: 0,
  }));
  expect(screen.getByRole('status').textContent).toContain('administrator');
});

it('shows only server-granted current publications and downloads an immutable copy', async () => {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = url(input);
    if (path.endsWith('/api/workspace/workshop-publications')) return json({ items: [{
      id: 3, title: 'Reviewed board', current_revision_id: 5, sha256: digest,
      preview: { card_count: 2, version_count: 3, source_manifest: [] },
    }] });
    if (path.endsWith('/3/download')) return new Response('{"payload":{}}', { status: 200 });
    throw new Error(`unexpected ${path}`);
  });
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('URL', { ...URL, createObjectURL: vi.fn(() => 'blob:copy'), revokeObjectURL: vi.fn() });
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  render(<I18nProvider initialLocale="en"><WorkshopPublicationsPage /></I18nProvider>);
  await screen.findByText('Reviewed board');
  expect(screen.getByText(/Only approved revisions granted/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Download approved copy' }));
  await waitFor(() => expect(fetcher.mock.calls.some((call) => url(call[0]).endsWith('/3/download'))).toBe(true));
  click.mockRestore();
});
