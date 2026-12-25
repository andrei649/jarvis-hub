import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetchOnce } from '../api/client';
import { ProfilePicker, profileOrigin } from './ProfilePicker';

vi.mock('../api/client', () => ({ apiFetchOnce: vi.fn() }));
const get = vi.mocked(apiFetchOnce);
const answer = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const origin = `http://nerva-${'a'.repeat(32)}.localhost:8765`;
const routes = ['/v2/chat', '/v2/console/sessions', '/v2/console/skills', '/v2/jobs'];

beforeEach(() => get.mockReset());

describe('ProfilePicker', () => {
  it('fetches only when opened and gives fixed safe destinations without current URL state', async () => {
    history.replaceState(null, '', '/v2/chat?draft=private#secret');
    get.mockResolvedValue(answer({ active: 'default', profiles: [{ name: 'default', origin }, { name: 'work', origin: null }], truncated: false }));
    render(<ProfilePicker lang="en" demo={false} />);
    expect(get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Profiles' }));
    await screen.findByText('default');
    expect(get).toHaveBeenCalledWith('/api/admin/local-profiles', { admin: true });
    const links = within(screen.getByRole('navigation', { name: 'default Local profiles' })).getAllByRole('link');
    expect(links.map((link) => link.getAttribute('href'))).toEqual(routes.map((path) => origin + path));
    for (const link of links) {
      expect(link.getAttribute('target')).toBe('_blank');
      expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    }
    expect(screen.getByText('Current')).toBeTruthy();
    expect(screen.getByText('Unavailable')).toBeTruthy();
    expect(screen.getByText('python scripts/nerva.py profile start work --port 8123')).toBeTruthy();
    expect(screen.getByText(/--safe-mode/).textContent).toMatch(/jobs|sarcin/i);
    expect(screen.queryByText(/private|secret/)).toBeNull();
  });

  it('clears prior destinations on refresh errors and reports denial', async () => {
    get.mockResolvedValueOnce(answer({ active: 'default', profiles: [{ name: 'default', origin }], truncated: false }))
      .mockResolvedValueOnce(answer({}, 403));
    render(<ProfilePicker lang="ro" demo={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Profiluri' }));
    await screen.findByRole('link', { name: 'Sesiuni' });
    fireEvent.click(screen.getByRole('button', { name: 'Actualizează profilurile' }));
    await screen.findByRole('alert');
    expect(screen.queryByRole('link', { name: 'Sesiuni' })).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('refuzată');
  });

  it('rejects malformed or nonlocal origins before rendering links', async () => {
    get.mockResolvedValue(answer({ active: 'default', profiles: [{ name: 'default', origin: 'http://example.com:8765' }], truncated: false }));
    render(<ProfilePicker lang="en" demo={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Profiles' }));
    await screen.findByRole('alert');
    expect(screen.queryByRole('link')).toBeNull();
    for (const bad of [origin + '/path', origin + '?token=x', origin.replace('a'.repeat(32), 'A'.repeat(32)),
      origin.replace(':8765', ':0'), origin.replace(':8765', ':65536'), 'https://' + origin.slice(7)]) {
      expect(profileOrigin(bad)).toBe(false);
    }
    expect(profileOrigin(origin)).toBe(true);
  });

  it('never contacts the hub from demo mode', async () => {
    render(<ProfilePicker lang="en" demo />);
    fireEvent.click(screen.getByRole('button', { name: 'Profiles' }));
    await waitFor(() => expect(get).not.toHaveBeenCalled());
    expect(screen.getByText('Profiles are unavailable in demo mode.')).toBeTruthy();
  });

  it('leads to the screen that manages every profile', () => {
    history.replaceState(null, '', '/v2/chat');
    render(<ProfilePicker lang="en" demo />);
    fireEvent.click(screen.getByRole('button', { name: 'Profiles' }));
    fireEvent.click(screen.getByRole('button', { name: 'Manage jobs, skills and sessions of every profile' }));
    expect(location.pathname).toBe('/v2/console/profiles');
    expect(screen.queryByRole('region', { name: 'Local profiles' })).toBeNull();
  });

  it('closes on Escape or an outside pointer and returns focus after Escape', () => {
    render(<ProfilePicker lang="en" demo />);
    const trigger = screen.getByRole('button', { name: 'Profiles' });
    fireEvent.click(trigger);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    fireEvent.keyDown(screen.getByRole('region', { name: 'Local profiles' }), { key: 'Escape' });
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(trigger);
    fireEvent.click(trigger);
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole('region', { name: 'Local profiles' })).toBeNull();
  });
});
