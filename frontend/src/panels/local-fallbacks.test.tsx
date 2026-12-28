import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { LocalFallbacks } from './local-fallbacks';

const REV = 'a'.repeat(64);
const NEXT = 'b'.repeat(64);
const base = { profile: 'default', scope: 'default', provider: 'ollama', origin: 'http://127.0.0.1:11434',
  primary: 'main', managed: false, blocked: null, revision: REV,
  rows: [{ provider: 'ollama', origin: 'http://127.0.0.1:11434', model: 'one' },
    { provider: 'lm-studio', origin: 'http://127.0.0.1:1234', model: 'elsewhere' }] };
const response = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const calls: { url: string; method: string; body: any; headers: any }[] = [];

function hub(get: () => any = () => base, put: (body: any) => any = body => ({ ...base, revision: NEXT, rows: body.rows })) {
  global.fetch = vi.fn(async (url, init: RequestInit = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url: String(url), method, body, headers: init.headers });
    if (String(url).includes('?include_models=true')) return response({ ...base, models: ['one', 'two'] });
    if (String(url).includes('/api/admin/local-fallbacks')) {
      const value = await (method === 'PUT' ? put(body) : get());
      return value?.ok === undefined ? response(value) : value;
    }
    return response({});
  });
}

beforeEach(() => { calls.length = 0; localStorage.clear(); vi.restoreAllMocks(); document.documentElement.lang = 'en'; });

describe('local conversation fallbacks', () => {
  it('loads on mount, lists exact current-route models only on demand, and saves after consent', async () => {
    hub(() => base, body => ({ ...base, revision: NEXT,
      rows: body.rows.map(({ model, origin, provider }: typeof base.rows[number]) => ({ model, origin, provider })) }));
    localStorage.setItem('hud.admin_token', 'owner-token');
    render(<LocalFallbacks />);
    expect(await screen.findByText('elsewhere')).toBeTruthy();
    expect(calls.some(c => c.url.includes('?include_models=true'))).toBe(false);
    expect(screen.getByText(/different local route/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'List available local models' }));
    const picker = await screen.findByRole('combobox', { name: 'Available local models' });
    expect(picker.textContent).toContain('two');
    expect(picker.textContent).not.toMatch(/main|one|offline|other/);
    fireEvent.change(picker, { target: { value: 'two' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add fallback' }));
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(0);
    fireEvent.click(screen.getByRole('checkbox', { name: /conversation and earlier tool results/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find(c => c.method === 'PUT')!;
    expect(put.body).toEqual({ revision: REV, acknowledge_context: true,
      rows: [...base.rows, { provider: 'ollama', origin: base.origin, model: 'two' }] });
    expect(put.headers['X-Admin-Token']).toBe('owner-token');
    expect(await screen.findByText('Fallback order saved.')).toBeTruthy();
  });

  it('allows clearing a blocked list without consent, but prevents adding', async () => {
    hub(() => ({ ...base, blocked: 'pinned_primary' }));
    render(<LocalFallbacks />);
    expect(await screen.findByText(/primary model is pinned/i)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'List available local models' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ revision: REV, rows: [], acknowledge_context: false }));
  });

  it('locks managed profiles and requires explicit reload after a conflict', async () => {
    hub(() => ({ ...base, managed: true }));
    const managed = render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    expect(screen.queryByRole('button', { name: 'Clear all fallbacks' })).toBeNull();
    managed.unmount();
    hub(() => base, () => response({ detail: 'revision_changed' }, 409));
    render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/reload and review/i));
    expect((screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
  });

  it('fails closed on an uncertain save result', async () => {
    hub(() => base, body => ({ ...base, rows: body.rows, revision: 'bad' }));
    render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/reload/i));
    expect((screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('resets consent after each edit and preserves the exact reordered rows', async () => {
    hub(); render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Move elsewhere up' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /conversation and earlier tool results/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body.rows).toEqual([...base.rows].reverse()));
    await screen.findByText('Fallback order saved.');
    fireEvent.click(screen.getByRole('button', { name: 'Remove one' }));
    expect((screen.getByRole('checkbox', { name: /conversation and earlier tool results/i }) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByRole('button', { name: 'Save fallback order' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('treats a 422 as a reviewed failure and does not retry', async () => {
    hub(() => base, () => response({ error: 'invalid_local_fallbacks' }, 422));
    render(<LocalFallbacks />);
    await screen.findByText('elsewhere');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all fallbacks' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save fallback order' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', expect.stringMatching(/invalid fallback order/i));
    expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1);
  });

  it('ignores a stale read after unmount and uses Romanian labels', async () => {
    document.documentElement.lang = 'ro';
    let release!: (value: any) => void;
    let reads = 0;
    hub(() => ++reads === 1 ? new Promise(resolve => { release = resolve; }) : response({ ...base, profile: 'nou' }));
    const first = render(<LocalFallbacks />);
    first.unmount();
    render(<LocalFallbacks />);
    expect(await screen.findByRole('region', { name: 'Modele locale de rezervă pentru conversație' })).toHaveProperty('textContent', expect.stringMatching(/Profil nou/));
    release(response(base));
    await waitFor(() => expect(screen.getByRole('region', { name: 'Modele locale de rezervă pentru conversație' }).textContent).toContain('Profil nou'));
  });
});
