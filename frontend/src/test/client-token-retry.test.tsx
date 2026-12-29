import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

/** TASK-4: a mistyped or cancelled user token can be entered again, without clearing the browser. */
const RIGHT = 'the-right-token';

describe('a loopback hub that asks for a user token', () => {
  let client: typeof import('../api/client');
  let prompt: ReturnType<typeof vi.fn>;
  let sent: { path: string; token: string }[];
  let open: string[];
  beforeEach(async () => {
    vi.resetModules();
    localStorage.clear();
    sent = []; open = [];
    prompt = vi.fn(() => null);
    window.prompt = prompt as any;
    global.fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
      const token = (init.headers as Record<string, string>)['X-User-Token'] || '';
      const path = String(url);
      sent.push({ path, token });
      const good = token === RIGHT && !path.startsWith('/api/admin/') || open.includes(path);
      return new Response(good ? '{"ok":true}' : '{"detail":"token required"}', { status: good ? 200 : 401 });
    }) as any;
    client = await import('../api/client');
  });
  afterEach(cleanup);

  it('drops a token the hub refuses and asks no prompt for another', async () => {
    localStorage.setItem('hud.user_token', 'mistyped');
    await expect(client.apiGet('/status')).rejects.toMatchObject({ status: 401 });
    expect(localStorage.getItem('hud.user_token')).toBeNull();
    expect(prompt).not.toHaveBeenCalled();
    expect(client.tokenWanted()).toBe(true);
    await expect(client.apiGet('/status')).rejects.toMatchObject({ status: 401 });
    expect(sent[sent.length - 1].token).toBe('');
  });

  it('keeps a good token when only the owner\'s route refuses it', async () => {
    localStorage.setItem('hud.user_token', RIGHT);
    await expect(client.apiGet('/api/admin/backup', { admin: true })).rejects.toMatchObject({ status: 401 });
    expect(localStorage.getItem('hud.user_token')).toBe(RIGHT);
    expect(client.tokenWanted()).toBe(false);
    localStorage.clear();
    open = ['/api/agents'];            // a hub that asks nothing of a user on this computer
    await expect(client.apiGet('/api/admin/backup', { admin: true })).rejects.toMatchObject({ status: 401 });
    expect(prompt).not.toHaveBeenCalled();
    expect(client.tokenWanted()).toBe(false);
  });

  it('opens one prompt for ten reads that fail together, and none after it was cancelled', async () => {
    await Promise.allSettled(Array.from({ length: 10 }, (_, i) => client.apiGet(`/api/panel/${i}`)));
    expect(prompt).toHaveBeenCalledTimes(1);
    await Promise.allSettled([client.apiGet('/status')]);
    expect(prompt).toHaveBeenCalledTimes(1);
  });

  it('gives the token of the prompt to the reads that failed beside it', async () => {
    prompt.mockReturnValue(RIGHT);
    const read = await Promise.all(Array.from({ length: 10 }, (_, i) => client.apiGet(`/api/panel/${i}`)));
    expect(read).toHaveLength(10);
    expect(prompt).toHaveBeenCalledTimes(1);
  });

  it('shows a control that says when the next token is wrong too, and takes the right one', async () => {
    const { OwnerSignIn } = await import('../owner-sign-in');
    const reload = vi.fn();
    vi.stubGlobal('location', { ...window.location, hostname: 'localhost', reload });
    render(<OwnerSignIn />);
    expect(screen.queryByTestId('user-token-ask')).toBeNull();
    await Promise.allSettled([client.apiGet('/status')]);          // the prompt is cancelled
    const field = await screen.findByLabelText('This Nerva asks for its user token');
    fireEvent.change(field, { target: { value: 'wrong again' } });
    fireEvent.click(screen.getByText('USE TOKEN'));
    expect((await screen.findByRole('alert')).textContent).toContain('refused this token');
    expect(localStorage.getItem('hud.user_token')).toBeNull();
    fireEvent.change(field, { target: { value: ` ${RIGHT} ` } });
    fireEvent.click(screen.getByText('USE TOKEN'));
    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(screen.queryByTestId('user-token-ask')).toBeNull();
    await expect(client.apiGet('/status')).resolves.toEqual({ ok: true });
    vi.unstubAllGlobals();
  });
});
