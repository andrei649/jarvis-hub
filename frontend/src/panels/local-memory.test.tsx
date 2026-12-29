/* H382 — a load that does not fit is explained, and models go only when the owner says so; a local
   server's key is typed beside its address and never shown again. */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { LMStudioPanel } from '../gap';
import { LocalEndpoints, type LocalServer } from './local-endpoints';

const GIB = 1024 ** 3;
const WHY = 'large needs 15.0 GiB (the size of its file); free now: 11.5 GiB on the graphics card. Unload small (8.0 GiB) first';
let calls: Array<{ url: string; method: string; body: any }>;

function hub(answer: (url: string, body: any) => { status?: number; body: unknown }) {
  calls = [];
  globalThis.fetch = vi.fn(async (input: any, init: any = {}) => {
    const url = String(input), body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method: init.method || 'GET', body });
    const { status = 200, body: said } = answer(url, body);
    return { ok: status < 400, status, json: async () => said };
  }) as unknown as typeof fetch;
}

beforeEach(() => { localStorage.clear(); document.documentElement.lang = 'en'; });

describe('the memory for local models', () => {
  const model = (id: string, can_load: boolean) => ({ id, provider: 'lm-studio', available: true, configured: false, resident: !can_load,
    controls: { can_configure: false, can_load, can_unload: !can_load } });

  it('says what is free, why a load is refused, and unloads only after the owner presses the button', async () => {
    hub((url, body) => url === '/api/models/local'
      ? { body: { models: [model('small', false), model('large', true)], memory: { card: 'nvidia', card_total_bytes: 24 * GIB, card_free_bytes: 11.5 * GIB, memory_free_bytes: 3 * GIB } } }
      : url !== '/api/llm/load' ? { body: {} }
        : body.make_room ? { body: { status: 'ok', detail: 'Unloaded for it: small. Loaded. It takes 15.5 GiB.' } }
          : { status: 409, body: { status: 'no_room', reason: WHY, unload: ['small'] } });
    render(<LMStudioPanel />);
    expect((await screen.findByTestId('free-memory')).textContent).toBe('Free for models now: 11.5 GiB of 24 GiB on the graphics card · 3 GiB of ordinary memory');
    fireEvent.click(screen.getByTitle('load lm-studio:large'));
    expect(await screen.findByText(WHY)).toBeTruthy();
    const loads = () => calls.filter((c) => c.url === '/api/llm/load').map((c) => c.body);
    expect(loads()).toEqual([{ model: 'large' }]);
    fireEvent.click(await screen.findByRole('button', { name: 'unload small and load large' }));
    expect(await screen.findByText('Unloaded for it: small. Loaded. It takes 15.5 GiB.')).toBeTruthy();
    expect(loads()).toEqual([{ model: 'large' }, { model: 'large', make_room: true }]);
    expect(screen.queryByRole('group', { name: 'Make room' })).toBeNull();
  });

  it.each([['en', 'load failed · HTTP 502 · unloaded for it: small, medium'],
    ['ro', 'Încărcare a eșuat · HTTP 502 · eliberat pentru el: small, medium']])('names the models that went when the load itself then fails (%s)', async (lang, words) => {
    document.documentElement.lang = lang;
    hub((url) => url === '/api/models/local' ? { body: { models: [model('large', true)] } }
      : url === '/api/llm/load' ? { status: 502, body: { status: 'failed', reason: 'lms load failed', unloaded: ['small', 'medium'] } } : { body: {} });
    render(<LMStudioPanel />);
    fireEvent.click(await screen.findByTitle(/lm-studio:large/));
    expect(await screen.findByText(words)).toBeTruthy();
  });

  it('says of a refusal for memory only what its own reason says', async () => {
    const reason = 'large needs 15.0 GiB. Unloaded already: small';
    hub((url) => url === '/api/models/local' ? { body: { models: [model('large', true)] } }
      : url === '/api/llm/load' ? { status: 409, body: { status: 'no_room', reason, unload: [], unloaded: ['small'] } } : { body: {} });
    render(<LMStudioPanel />);
    fireEvent.click(await screen.findByTitle('load lm-studio:large'));
    expect(await screen.findByText(reason)).toBeTruthy();
  });

  it('offers nothing when no unload would help, and says when nothing was measured', async () => {
    hub((url) => url === '/api/models/local' ? { body: { models: [model('huge', true)], memory: { card: 'unknown', card_total_bytes: null } } }
      : url === '/api/llm/load' ? { status: 409, body: { status: 'no_room', reason: 'huge needs 80.0 GiB', unload: [] } } : { body: {} });
    render(<LMStudioPanel />);
    fireEvent.click(await screen.findByTitle('load lm-studio:huge'));
    expect(await screen.findByText('huge needs 80.0 GiB')).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Make room' })).toBeNull();
    expect(screen.getByTestId('free-memory').textContent).toBe('The free memory could not be measured');
  });
});

describe('the key of a local server', () => {
  const access = (over = {}) => ({ name: 'JARVIS_LM_STUDIO_API_KEY', set: false, source: null, hint: null, sent: false, why_not: '', ...over });
  const server = (over = {}): LocalServer => ({ key: 'lm_studio_url', name: 'LM Studio', url: 'http://localhost:1234', default: 'http://localhost:1234',
    variable: 'JARVIS_LM_STUDIO_URL', source: 'setting', answers: false, asks_for_key: true, access: access(), ...over });

  it('says that the server asks for one, saves it and forgets what was typed', async () => {
    const saved = server({ answers: true, asks_for_key: false, access: access({ set: true, source: 'hub', hint: '…ABCD', sent: true }) });
    hub(() => ({ body: { ok: true, applied: 'now', local: [saved] } }));
    const { rerender } = render(<LocalEndpoints servers={[server()]} onChanged={() => rerender(<LocalEndpoints servers={[saved]} onChanged={() => undefined} />)} />);
    expect(screen.getByText('asks for a key')).toBeTruthy();
    const input = screen.getByLabelText('LM Studio key') as HTMLInputElement;
    expect(input.type).toBe('password');
    const typed = 'made up, ends in ABCD';
    fireEvent.change(input, { target: { value: typed } });
    fireEvent.click(screen.getByRole('button', { name: 'save key' }));
    expect(await screen.findByText('key saved · LM Studio answers with it')).toBeTruthy();
    expect(calls.map((c) => c.body)).toEqual([{ lm_studio_key: typed }]);
    expect((screen.getByLabelText('LM Studio key') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('LM Studio key') as HTMLInputElement).placeholder).toBe('…ABCD');
    fireEvent.click(screen.getByRole('button', { name: 'remove key' }));
    expect(await screen.findByText('key removed')).toBeTruthy();
    expect(calls[calls.length - 1].body).toEqual({ lm_studio_key: '' });
  });

  it('says why a key is not sent, and leaves one of the environment to the environment', () => {
    const why = 'it was given for http://localhost:9; enter it again for http://localhost:1234';
    const { rerender } = render(<LocalEndpoints servers={[server({ access: access({ set: true, source: 'hub', why_not: why }) })]} onChanged={() => undefined} />);
    expect(screen.getByText(`The key is not sent: ${why}.`)).toBeTruthy();
    rerender(<LocalEndpoints servers={[server({ access: access({ set: true, source: 'env', sent: true }) })]} onChanged={() => undefined} />);
    const row = screen.getByRole('listitem', { name: 'LM Studio' });
    expect(within(row).queryByLabelText('LM Studio key')).toBeNull();
    expect(row.textContent).toContain('JARVIS_LM_STUDIO_API_KEY');
  });
});
