// @ts-nocheck
/* H198 — one type at a time, in pages, with the pictures and documents shown in place. */
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ArtifactsPanel } from '../artifacts';

const id = (n) => `ba-${String(n).padStart(32, '0')}`;
const picture = (n, more = {}) => ({ id: id(n), mime: 'image/png', size: 3, agent: 'owner', pinned: false, created_at: 5000 + n, ...more });
const pdf = { id: id(900), mime: 'application/pdf', size: 900, agent: 'owner', pinned: false, created_at: 9000 };
const note = (n) => ({ id: `n${n}`, agent: 'jarvis', type: 'text', payload: { title: '', body: `note ${n}` }, pinned: false, created_at: 1000 + n });
const image = (n) => ({ id: `i${n}`, agent: 'jarvis', type: 'image_ref', payload: { title: `drawn ${n}`, src: `/static/${n}.png` }, pinned: false, created_at: 3000 + n });

let state; let calls; let made;
beforeEach(() => {
  calls = []; made = [];
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => { made.push(`blob:${made.length + 1}`); return made[made.length - 1]; });
    static revokeObjectURL = vi.fn();
  });
  state = { elements: [], items: [], text: null };
  const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
    const path = String(url); const method = init.method || 'GET';
    calls.push(`${method} ${path}`);
    if (path === '/api/canvas') return json(200, { elements: state.elements });
    if (path === '/api/artifacts') return json(200, { enabled: true, items: state.items });
    if (path.endsWith('/blob')) return { ok: true, status: 200, headers: new Headers(), blob: async () => new Blob(['png'], { type: 'image/png' }) };
    if (path.endsWith('/text')) return state.text;
    if (method === 'DELETE' && path.startsWith('/api/canvas/')) return json(200, { removed: true });
    if (method === 'DELETE') { state.items = state.items.filter((item) => !path.includes(item.id)); return json(200, { ok: true }); }
    return json(404, {});
  }));
});
afterEach(() => vi.unstubAllGlobals());

const chips = () => within(screen.getByRole('group', { name: 'show one type' })).getAllByRole('button').map((b) => b.textContent);
const cards = (container) => container.querySelectorAll('.art-grid > .art-card').length;

it('shows one type at a time and walks its pages, each thing once', async () => {
  state.elements = [...Array(30).keys()].map(note).concat([...Array(20).keys()].map(image));
  state.items = [...Array(10).keys()].map((n) => picture(n)).concat([pdf]);
  const { container } = render(<ArtifactsPanel lang="en" />);
  await screen.findByText('61 artifacts');
  expect(chips()).toEqual(['All', '30 images', '1 file', '30 notes']);
  expect(cards(container)).toBe(24);
  expect(screen.getByRole('navigation', { name: 'pages' }).textContent).toContain('1–24 of 61 artifacts');

  fireEvent.click(screen.getByText('30 notes'));
  const seen = new Set();
  const read = () => container.querySelectorAll('.art-plain').forEach((el) => seen.add(el.textContent));
  read();
  expect(screen.getByText('1–24 of 30 notes')).toBeTruthy();
  expect(screen.getByText('← newer').disabled).toBe(true);
  fireEvent.click(screen.getByText('older →'));
  read();
  expect(screen.getByText('25–30 of 30 notes')).toBeTruthy();
  expect(screen.getByText('older →').disabled).toBe(true);
  expect(seen.size).toBe(30);
  // Another type starts at its own first page, and one page of it needs no page buttons.
  fireEvent.click(screen.getByText('1 file'));
  expect(cards(container)).toBe(1);
  expect(screen.queryByRole('navigation', { name: 'pages' })).toBeNull();
  expect(screen.getByText('1 file').getAttribute('aria-pressed')).toBe('true');
});

it('shows the pictures of the page without a click, a few at a time, and leaves a large one to the owner', async () => {
  state.items = [...Array(30).keys()].map((n) => picture(n)).concat([picture(99, { size: 9 * 1024 * 1024 })]);
  const { container } = render(<ArtifactsPanel lang="en" />);
  await screen.findByText('31 images');
  await waitFor(() => expect(container.querySelectorAll('.art-grid img').length).toBe(23));
  expect(calls.filter((c) => c.endsWith('/blob')).length).toBe(23);      // of this page alone, and not the 9 MB one
  expect(calls.some((c) => c.includes(id(99)))).toBe(false);
  expect(screen.getAllByText('Load attachment').length).toBe(1);
  fireEvent.click(screen.getByText('older →'));
  await waitFor(() => expect(container.querySelectorAll('.art-grid img').length).toBe(7));
  expect(URL.revokeObjectURL).toHaveBeenCalledTimes(23);
});

it('a picture waits until its card is seen, where the browser can tell', async () => {
  const watched = [];
  vi.stubGlobal('IntersectionObserver', class { constructor(cb) { this.cb = cb; watched.push(this); } observe() {} disconnect() {} });
  state.items = [picture(1)];
  const { container } = render(<ArtifactsPanel lang="en" />);
  await screen.findByText('1 image');
  expect(calls.some((c) => c.endsWith('/blob'))).toBe(false);
  watched[watched.length - 1].cb([{ isIntersecting: true }]);
  await waitFor(() => expect(container.querySelector('.art-grid img')).toBeTruthy());
});

it('shows the text of a document page by page, as text', async () => {
  state.items = [pdf];
  state.text = new Response(JSON.stringify({ page_count: 3, truncated: false, pages: [{ page: 1, text: '<img src=x onerror=alert(1)>' }, { page: 3, text: 'the end' }] }), { status: 200 });
  const { container } = render(<ArtifactsPanel lang="en" />);
  fireEvent.click(await screen.findByText('Show text'));
  expect(await screen.findByText('<img src=x onerror=alert(1)>')).toBeTruthy();
  expect(container.querySelector('.art-doc img')).toBeNull();
  expect(screen.getByText('page 1 of 3')).toBeTruthy();
  fireEvent.click(screen.getByText('Page after'));
  expect(screen.getByText('the end')).toBeTruthy();
  fireEvent.click(screen.getByText('Hide text'));
  expect(screen.queryByText('the end')).toBeNull();
});

it('steps back a page when the last thing of the last page is deleted, and the counts follow', async () => {
  state.items = [...Array(25).keys()].map((n) => ({ ...pdf, id: id(n), created_at: n }));
  const { container } = render(<ArtifactsPanel lang="en" />);
  fireEvent.click(await screen.findByText('older →'));
  expect(cards(container)).toBe(1);
  fireEvent.click(screen.getByText('Delete attachment'));
  await screen.findByText('24 files');
  expect(cards(container)).toBe(24);
  expect(screen.queryByRole('navigation', { name: 'pages' })).toBeNull();
});

it('keeps the attachments on the page when the saved replies cannot be read', async () => {
  state.items = [pdf];
  const real = fetch.getMockImplementation();
  fetch.mockImplementation(async (url, init) => (String(url) === '/api/canvas' ? new Response('{}', { status: 500 }) : real(url, init)));
  render(<ArtifactsPanel lang="en" />);
  expect(await screen.findByText(/Couldn’t load artifacts/)).toBeTruthy();
  expect(await screen.findByText('application/pdf · 900 bytes')).toBeTruthy();
});

it('counts in Romanian as Romanian does', async () => {
  state.elements = [...Array(25).keys()].map(note);
  render(<ArtifactsPanel lang="ro" />);
  expect(await screen.findByText('1–24 din 25 de artefacte')).toBeTruthy();
  expect(screen.getByText('25 de note')).toBeTruthy();
});
