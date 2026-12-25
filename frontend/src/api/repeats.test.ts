/* A refusal that repeats the secret it was sent leaves no words in the list of failed changes, which
   stays on the page; every other reason is kept. fetch is mocked. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { actionFailures, apiPatch, apiPost, apiPut, clearActionFailures } from './client';
import { secretsIn } from './repeats';

const KEY = ['sk', 'synthetic', '0123456789'].join('-');
let answer: unknown;

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.admin_token', 'adm');
  clearActionFailures();
  globalThis.fetch = vi.fn(async () => ({ ok: false, status: 400, headers: new Headers(), json: async () => answer })) as never;
});

describe('the list of failed changes', () => {
  it.each([
    ['a key in the Integrations panel', () => apiPost('/api/integrations/openai', { api_key: KEY }, { admin: true })],
    ['a setting inside its category', () => apiPut('/api/admin/settings/plugins', { values: { notion_integration_token: KEY } }, { admin: true })],
    ['a header of a server', () => apiPatch('/api/mcp/servers/x', { headers: { Authorization: `Bearer ${KEY}` } }, { admin: true })],
  ])('keeps no refusal that repeats %s', async (_name, change) => {
    for (const quoted of [KEY, btoa(KEY), encodeURIComponent(KEY)]) {
      answer = { error: `the provider said: bad key ${quoted}` };
      await expect(change()).rejects.toThrow('400');
    }
    expect(actionFailures()).toHaveLength(3);
    expect(actionFailures().every((failure) => failure.status === 400 && failure.said === undefined)).toBe(true);
  });

  it('keeps the reason that repeats only a name or an address', async () => {
    answer = { error: 'OPENAI_API_KEY is managed by your administrator' };
    await expect(apiPost('/api/integrations/openai', { name: 'OPENAI_API_KEY', api_key: KEY }, { admin: true })).rejects.toThrow('400');
    expect(actionFailures()[0].said).toBe('OPENAI_API_KEY is managed by your administrator');
  });

  it('finds the secrets of a request at any depth and nothing else', () => {
    expect(secretsIn({ name: 'x', env: [{ name: 'A', value: 'one' }], password: 'two', max_tokens: 5, key: 'llm.temperature' })).toEqual(['one', 'two']);
    expect(secretsIn('a plain text')).toEqual([]);
  });
});
