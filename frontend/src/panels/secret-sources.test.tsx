// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SecretSources } from './secret-sources';

const row = (over) => ({ name: 'OPENROUTER_API_KEY', source: 'vault', state: 'ok', kind: 'key', conflicts: [],
  checked_at: 1, seconds_left: 240, ...over });

function hub(answer, refresh = { status: 200, body: { ok: true, changed: ['TELEGRAM_BOT_TOKEN'] } }) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    calls.push({ url: String(url), method });
    const a = method === 'POST' ? refresh : { status: 200, body: answer };
    return { ok: a.status < 400, status: a.status, json: async () => a.body };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Where each key comes from', () => {
  it('names the source in use and every other copy that is not used', async () => {
    hub({ readable: true, keys: [row({ conflicts: ['env', 'hub'] })] });
    render(<SecretSources />);
    expect(await screen.findByText('OPENROUTER_API_KEY')).toBeTruthy();
    expect(screen.getByText('in use')).toBeTruthy();
    expect(screen.getByText(/from the vault/)).toBeTruthy();
    expect(screen.getByText(/also held by \.env, the key stored in Integrations; that copy is not used/)).toBeTruthy();
  });

  it('never calls a copy unused when something still reads it', async () => {
    hub({ readable: true, keys: [
      row({ name: 'GITHUB_TOKEN', kind: 'handle', state: 'on_use', conflicts: ['env'], still_read: ['env'], seconds_left: null }),
      row({ name: 'GROQ_API_KEY', source: 'env', conflicts: ['hub', 'broker'], still_read: ['broker'], seconds_left: null }),
    ] });
    render(<SecretSources />);
    expect(await screen.findByText(/also held by \.env; an approved action does not use it, any other part of Nerva that reads GITHUB_TOKEN does/)).toBeTruthy();
    expect(screen.getByText(/also held by the encrypted secret store; approved actions use that one/)).toBeTruthy();
    expect(screen.getAllByText(/that copy is not used/).map((x) => x.textContent)).toEqual(['also held by the key stored in Integrations; that copy is not used']);
  });

  it('names a library that still reads the copy in .env, and a name another bound one replaces', async () => {
    hub({ readable: true, keys: [
      row({ name: 'HF_TOKEN', state: 'revoked', conflicts: ['env'], still_read: ['env'], library: 'the speech model download' }),
      row({ name: 'KIMI_CODING_API_KEY', source: 'env', state: 'replaced', replaced_by: 'KIMI_API_KEY' }),
    ] });
    render(<SecretSources />);
    expect(await screen.findByText('also held by .env; the speech model download uses that one')).toBeTruthy();
    expect(screen.getByText('not used while KIMI_API_KEY comes from its source')).toBeTruthy();
    expect(screen.queryByText('in use')).toBeNull();
    expect(screen.queryByText(/that copy is not used/)).toBeNull();
  });

  it('says when the last change has not reached the bot yet', async () => {
    hub({ readable: true, keys: [row({ name: 'TELEGRAM_BOT_TOKEN', waiting: ['telegram'] })] });
    render(<SecretSources />);
    expect(await screen.findByText('the last change has not reached the Telegram bot yet; Nerva keeps trying')).toBeTruthy();
  });

  it('says a revoked key is refused, and treats an unknown state as refused', async () => {
    hub({ readable: true, keys: [row({ state: 'revoked', seconds_left: null }), row({ name: 'GROQ_API_KEY', state: 'new-state' })] });
    render(<SecretSources />);
    expect(await screen.findByText('refused: revoked')).toBeTruthy();
    expect(screen.getByText('refused')).toBeTruthy();
    expect(screen.queryByText('in use')).toBeNull();
  });

  it('asks the sources again and says what changed', async () => {
    const calls = hub({ readable: true, keys: [row({})] });
    const changed = vi.fn();
    render(<SecretSources onChanged={changed} />);
    await screen.findByText('OPENROUTER_API_KEY');
    fireEvent.click(screen.getByText('ask the sources again'));
    expect(await screen.findByText('changed: TELEGRAM_BOT_TOKEN')).toBeTruthy();
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(calls.filter((c) => c.method === 'POST').map((c) => c.url)).toEqual(['/api/admin/secret-sources/refresh']);
  });

  it('says when the encrypted store cannot be opened', async () => {
    hub({ readable: false, keys: [] });
    render(<SecretSources />);
    expect(await screen.findByText(/Keys bound to an external source are refused/)).toBeTruthy();
    expect(screen.queryByText('no key is stored yet')).toBeNull();
  });
});
