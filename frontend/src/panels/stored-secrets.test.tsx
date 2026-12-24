// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { StoredSecrets } from './stored-secrets';

const ring = { name: 'secret-service', label: 'the keyring of this desktop session', missing: '' };
const pass = { name: 'pass', label: 'the password store of pass', missing: 'the program pass is not installed here' };
const key = (over = {}) => ({ place: 'file', keychain: '', label: '', path: '/data/security/secrets.enc.key', problem: '', loose: 0,
  available: [ring, pass], ...over });

function hub(states, refused = null) {
  const calls = [];
  let turn = 0;
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    if (method !== 'GET') {
      calls.push([method, String(url), JSON.parse(init.body)]);
      if (refused) return { ok: false, status: 409, json: async () => refused };
      turn = Math.min(turn + 1, states.length - 1);
    }
    return { ok: true, status: 200, json: async () => states[turn] };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('The key to your stored secrets', () => {
  it('says that it is stored in plain text, and moves it into the keychain', async () => {
    const calls = hub([{ key: key(), in_plain_text: [] },
      { key: key({ place: 'keychain', keychain: ring.name, label: ring.label }), in_plain_text: [] }]);
    render(<StoredSecrets />);
    expect(await screen.findByText(/stored in plain text in/)).toBeTruthy();
    fireEvent.click(screen.getByText(`keep it in ${ring.label}`));
    expect(await screen.findByText(`kept in ${ring.label}`)).toBeTruthy();
    expect(screen.getByText(/recovery-key/)).toBeTruthy();
    expect(calls).toEqual([['PUT', '/api/admin/stored-secrets/key-place', { place: 'keychain', keychain: 'secret-service' }]]);
  });

  it('goes back into a file only after "stored in plain text" was confirmed', async () => {
    const calls = hub([{ key: key({ place: 'keychain', keychain: ring.name, label: ring.label }), in_plain_text: [] },
      { key: key(), in_plain_text: [] }]);
    render(<StoredSecrets />);
    const back = await screen.findByText('put it back into a file');
    expect(back.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('in a file it is stored in plain text'));
    fireEvent.click(back);
    await waitFor(() => expect(calls).toEqual([['PUT', '/api/admin/stored-secrets/key-place', { place: 'file', plain_text: true }]]));
    expect(await screen.findByText(/stored in plain text in/)).toBeTruthy();
  });

  it('names a locked keychain and offers no way to lose the key', async () => {
    hub([{ key: key({ place: 'keychain', keychain: ring.name, label: ring.label, problem: 'the keyring is locked' }), in_plain_text: [] }]);
    render(<StoredSecrets />);
    expect(await screen.findByText(/It cannot be read now: the keyring is locked/)).toBeTruthy();
    expect(screen.queryByText('put it back into a file')).toBeNull();
  });

  it('says why there is no keychain to use', async () => {
    hub([{ key: key({ available: [pass] }), in_plain_text: [] }]);
    render(<StoredSecrets />);
    expect(await screen.findByText(/the program pass is not installed here/)).toBeTruthy();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('moves a key out of .env, and shows a refusal as it is', async () => {
    const calls = hub([{ key: key(), in_plain_text: ['OPENROUTER_API_KEY'] }],
      { error: 'env_file', detail: 'OPENROUTER_API_KEY: not changed — .env is a link to another file' });
    render(<StoredSecrets />);
    fireEvent.click(await screen.findByLabelText('move OPENROUTER_API_KEY into the encrypted store'));
    expect(await screen.findByText(/is a link to another file/)).toBeTruthy();
    expect(calls).toEqual([['POST', '/api/admin/stored-secrets/move', { name: 'OPENROUTER_API_KEY' }]]);
  });

  it('names a line that still holds the moved key', async () => {
    hub([{ key: key(), in_plain_text: ['OPENROUTER_API_KEY'] },
      { key: key(), in_plain_text: [], still_in: [{ name: 'OPENROUTER_API_KEYS', file: '.env',
        text: 'OPENROUTER_API_KEYS in .env still holds the same key in plain text' }] }]);
    render(<StoredSecrets />);
    fireEvent.click(await screen.findByLabelText('move OPENROUTER_API_KEY into the encrypted store'));
    expect(await screen.findByText(/OPENROUTER_API_KEYS in \.env still holds the same key in plain text/)).toBeTruthy();
  });
});
