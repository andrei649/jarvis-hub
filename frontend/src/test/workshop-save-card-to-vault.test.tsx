import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { SaveCardToVault } from '../workshop-studio/SaveCardToVault';
import type { WorkshopCard } from '../workshop-studio/types';

vi.mock('../api/owner-session', () => ({
  csrfToken: () => '',
  onOwnerSession: () => () => {},
}));

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const target = { id: 'v1-' + 'a'.repeat(64), vault: 'Fixture Vault', inbox: 'Inbox' };
const card = (content = 'flowchart LR\nA[Draft] --> B[Review]', version = 1): WorkshopCard => ({
  id: 'card-1', kind: 'diagram', title: 'Review map', col_span: 1, pinned: false, comments: [],
  versions: [{ version, content, author: 'owner', summary: 'Synthetic', created_at: 1 }],
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

it('sends only an explicitly reviewed card snapshot and links its exact receipt into Galaxy', async () => {
  const posts: any[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (String(url).endsWith('/api/os/status')) return json({ ok: true, captureTarget: target });
    if (String(url).endsWith('/api/os/brain/chat-note')) {
      posts.push(JSON.parse(String(init.body)));
      return json({ ok: true, relPath: 'Inbox/Review map.md', source: null });
    }
    return json({}, 404);
  }));
  render(<SaveCardToVault card={card()} boardId="board-1" ro={false} disabled={false} />);
  expect(posts).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: 'Save to Obsidian' }));
  await screen.findByText('Fixture Vault');
  const body = screen.getByRole('textbox', { name: 'Note' }) as HTMLTextAreaElement;
  expect(body.value).toContain('Workshop board: board-1 · card: card-1 · version: 1 · kind: diagram');
  expect(body.value).toContain('```mermaid\nflowchart LR\nA[Draft] --> B[Review]\n```');
  expect(posts).toHaveLength(0);
  fireEvent.change(body, { target: { value: body.value + '\nOwner reviewed.' } });
  const reviewed = body.value;
  fireEvent.click(screen.getByRole('button', { name: 'Save note' }));
  await screen.findByText(/Saved: Inbox\/Review map.md/);
  expect(posts).toEqual([{ targetId: target.id, requestId: expect.any(String),
    title: 'Review map', content: reviewed }]);
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(screen.getByRole('link', { name: 'Open in Galaxy' }).getAttribute('href'))
    .toBe('/os/?note=Inbox%2FReview%20map.md');
  expect(screen.getByRole('button', { name: 'Save to Obsidian' }).hasAttribute('disabled')).toBe(true);
});

it('pins an uncertain request to its reviewed revision across a card update and retries the same intent', async () => {
  const posts: any[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (String(url).endsWith('/api/os/status')) return json({ ok: true, captureTarget: target });
    if (String(url).endsWith('/api/os/brain/chat-note')) {
      posts.push(JSON.parse(String(init.body)));
      return posts.length === 1 ? json({ ok: false }, 503)
        : json({ ok: true, relPath: 'Inbox/Review map.md', source: null });
    }
    return json({}, 404);
  }));
  const view = render(<SaveCardToVault card={card('old source', 1)} boardId="board-1" ro={false} disabled={false} />);
  fireEvent.click(screen.getByRole('button', { name: 'Save to Obsidian' }));
  await screen.findByText('Fixture Vault');
  fireEvent.click(screen.getByRole('button', { name: 'Save note' }));
  await screen.findByRole('alert');
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  view.rerender(<SaveCardToVault card={card('new source', 2)} boardId="board-1" ro={false} disabled={false} />);
  fireEvent.click(screen.getByRole('button', { name: 'Save to Obsidian' }));
  await screen.findByText('Fixture Vault');
  expect((screen.getByRole('textbox', { name: 'Note' }) as HTMLTextAreaElement).value).toContain('old source');
  expect((screen.getByRole('textbox', { name: 'Note' }) as HTMLTextAreaElement).value).not.toContain('new source');
  fireEvent.click(screen.getByRole('button', { name: 'Retry save' }));
  await screen.findByText(/Saved: Inbox\/Review map.md/);
  expect(posts).toHaveLength(2);
  expect(posts[1]).toEqual(posts[0]);
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(screen.getByRole('status').textContent).toContain('Saved v1');
  fireEvent.click(screen.getByRole('button', { name: 'Save to Obsidian' }));
  await screen.findByText('Fixture Vault');
  expect((screen.getByRole('textbox', { name: 'Note' }) as HTMLTextAreaElement).value).toContain('new source');
});
