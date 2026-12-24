// @ts-nocheck
/* H496 — the Trust card lists the integrations shared with guests and changes a share
   through POST /api/security/credential-shares (admin). fetch is mocked. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { CredentialShares } from '../panels/credential-shares';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('CredentialShares', () => {
  it('says nothing is shared by default', () => {
    render(<CredentialShares value={{ kinds: [], shares: [] }} reload={() => {}} />);
    expect(screen.getByText('Nothing is shared.')).toBeTruthy();
  });

  it('shares one integration and stops sharing another', async () => {
    const fn = mockFetch({ integration: 'web_search:tavily', shared: true });
    const reload = vi.fn();
    render(<CredentialShares value={{ shares: [{ integration: 'mcp:github', note: 'issues' }] }} reload={reload} />);
    fireEvent.change(screen.getByLabelText('Credential kind'), { target: { value: 'web_search' } });
    fireEvent.change(screen.getByLabelText('Integration name'), { target: { value: 'tavily' } });
    fireEvent.click(screen.getByText('share with guests'));
    await waitFor(() => expect(reload).toHaveBeenCalled());
    const [url, init] = fn.mock.calls[0];
    expect(String(url)).toContain('/api/security/credential-shares');
    expect(JSON.parse(init.body)).toEqual({ integration: 'web_search:tavily', shared: true });
    fn.mockResolvedValue({ ok: true, status: 200, json: async () => ({ integration: 'mcp:github', shared: false }) });
    fireEvent.click(screen.getByLabelText('Stop sharing mcp:github'));
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(2));
    expect(JSON.parse(fn.mock.calls[1][1].body)).toEqual({ integration: 'mcp:github', shared: false });
  });

  const guestKeys = {
    held: [{ integration: 'web_search:tavily', guest: 'telegram:7' }],
    ownable: [{ integration: 'provider:gemini', display: 'Google Gemini' },
      { integration: 'web_search:tavily', display: 'Tavily' }],
  };
  const enter = (secret) => {
    fireEvent.change(screen.getByLabelText('Guest'), { target: { value: 'telegram:8' } });
    fireEvent.change(screen.getByLabelText("The guest's key"), { target: { value: secret } });
    fireEvent.click(screen.getByText('save key'));
  };

  it('keeps one guest\'s own key, forgets it on the page and removes it', async () => {
    const fn = mockFetch({ integration: 'web_search:tavily', guest: 'telegram:8', held: true });
    const reload = vi.fn();
    render(<CredentialShares value={{ shares: [], guest_keys: guestKeys }} reload={reload} />);
    expect(screen.getByLabelText("The guest's key").getAttribute('type')).toBe('password');
    fireEvent.change(screen.getByLabelText('Key for'), { target: { value: 'web_search:tavily' } });
    enter('synthetic-guest-key');
    await waitFor(() => expect(reload).toHaveBeenCalled());
    const [url, init] = fn.mock.calls.at(-1);
    expect(String(url)).toContain('/api/security/guest-credentials');
    expect(init.method).toBe('PUT');
    expect(JSON.parse(init.body)).toEqual({ integration: 'web_search:tavily', guest: 'telegram:8', value: 'synthetic-guest-key' });
    expect(screen.getByLabelText("The guest's key").value).toBe('');
    fn.mockResolvedValue({ ok: true, status: 200, json: async () => ({ held: false, changed: true }) });
    fireEvent.click(screen.getByLabelText('Remove the web_search:tavily key of telegram:7'));
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(2));
    const [gone, how] = fn.mock.calls.at(-1);
    expect(how.method).toBe('DELETE');
    expect(String(gone)).toContain('integration=web_search%3Atavily&guest=telegram%3A7');
  });

  it('asks before it keeps a key of a provider that may train on what it is sent', async () => {
    const fn = vi.fn().mockResolvedValue({ ok: false, status: 409, json: async () => ({
      error: 'selection_guard', detail: 'Google may use the prompts', needs: ['acknowledge_training'] }) });
    global.fetch = fn;
    const reload = vi.fn();
    render(<CredentialShares value={{ shares: [], guest_keys: guestKeys }} reload={reload} />);
    enter('synthetic-guest-key');
    await screen.findByText(/Google may use the prompts/);
    expect(reload).not.toHaveBeenCalled();
    fn.mockResolvedValue({ ok: true, status: 200, json: async () => ({ held: true }) });
    fireEvent.click(screen.getByText('I know, save it'));
    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(JSON.parse(fn.mock.calls.at(-1)[1].body)).toMatchObject({ integration: 'provider:gemini', acknowledge_training: true });
  });

  it('shows the refusal of the hub', async () => {
    global.fetch = vi.fn().mockResolvedValue({ ok: false, status: 409, json: async () => ({
      error: 'another_guest', detail: 'another guest already holds this key' }) });
    render(<CredentialShares value={{ shares: [], guest_keys: guestKeys }} reload={() => {}} />);
    enter('synthetic-guest-key');
    expect((await screen.findByRole('alert')).textContent).toContain('another guest already holds this key');
  });
});
