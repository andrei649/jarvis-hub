import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { SessionsPanel, spokenBy } from '../panels/sessions';
import { apiGet } from '../api/client';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), getAdminToken: () => '', getToken: () => '' }));

afterEach(() => { cleanup(); vi.resetAllMocks(); });

it('names who else spoke in a conversation and through which door, and nobody when only the owner did', () => {
  expect(spokenBy([{ surface: 'web', speaker: 'owner', messages: 4 }])).toBe('');
  expect(spokenBy([{ surface: 'widget', speaker: 'guest' }, { surface: 'web', speaker: 'house_guest' },
    { surface: 'web', speaker: 'owner' }])).toBe('guest via widget, user token via web');
  expect(spokenBy([{ surface: 'voice', speaker: 'unknown' }])).toBe('unidentified via voice');
  for (const odd of [undefined, null, 'x', [null, 7, {}, { surface: 1, speaker: 'guest' }, { surface: 'a', speaker: 'toString' }]]) {
    expect(spokenBy(odd)).toBe('');
  }
});

it('lists visitors apart from the owner\'s chats, on both tabs, and pages within that view', async () => {
  const asked: URLSearchParams[] = [];
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (!path.startsWith('/sessions/page?')) return {};
    const q = new URLSearchParams(path.split('?')[1]); asked.push(q);
    return q.get('visitors') === 'true'
      ? { sessions: [{ id: 'ch_widget_client_1', title: 'Opening hours', speakers: [{ surface: 'widget', speaker: 'guest' }] }],
        next_cursor: q.has('cursor') ? null : 'more' }
      : { sessions: [{ id: 'mine', title: 'My chat' }], next_cursor: null };
  });
  render(<SessionsPanel />);
  await screen.findByText('My chat');
  expect(asked[0].has('visitors')).toBe(false);
  const visitors = screen.getByRole('button', { name: 'visitors' });
  expect(visitors.getAttribute('aria-pressed')).toBe('false');
  fireEvent.click(visitors);
  expect((await screen.findByTestId('speakers-badge')).textContent).toBe('guest via widget');
  expect(screen.queryByText('My chat')).toBeNull();
  expect(screen.getByText(/put away after 7 idle days/)).toBeTruthy();
  fireEvent.click(await screen.findByRole('button', { name: /older/i }));
  await waitFor(() => expect(asked.some(q => q.get('cursor') === 'more' && q.get('visitors') === 'true')).toBe(true));
  fireEvent.click(screen.getByRole('tab', { name: 'archived' }));
  await waitFor(() => expect(asked.some(q => q.get('archived') === 'true' && q.get('visitors') === 'true')).toBe(true));
  fireEvent.click(screen.getByRole('button', { name: 'visitors' }));
  await screen.findByText('My chat');
});
