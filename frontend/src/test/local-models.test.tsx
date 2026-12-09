import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import { mapLocalModelsForAdmin, localModelStatus, useLiveModes } from '../api/live';
import { V2 } from '../data';
import { LMStudioPanel } from '../gap';

const controls = (can_configure = false, can_load = false, can_unload = false) => ({
  can_configure, can_load, can_unload,
});

const INVENTORY = {
  models: [
    { id: 'resident', provider: 'lm-studio', available: true, configured: false, resident: true, controls: controls(true, false, true) },
    { id: 'unknown', provider: 'lm-studio', available: true, configured: true, resident: null, controls: controls(false, false, false) },
    { id: 'loadable', provider: 'lm-studio', available: true, configured: false, resident: false, controls: controls(true, true, false) },
    { id: 'catalog-unknown', provider: 'lm-studio', available: null, configured: false, resident: false, controls: controls(false, false, false) },
    { id: 'missing', provider: 'lm-studio', available: false, configured: false, active: true, resident: false, controls: controls(false, false, false) },
    // Deliberately malformed capabilities: the frontend must still never route an
    // Ollama id through LM Studio lifecycle endpoints.
    { id: 'ollama-ready', provider: 'ollama', available: true, configured: false, resident: false, controls: controls(true, true, true) },
  ],
};

function mockInventory() {
  const fetchMock = vi.fn((url: string, _init?: RequestInit) => Promise.resolve({
    ok: true,
    status: 200,
    json: async () => url === '/api/models/local' ? INVENTORY : { ok: true, status: 'ok' },
  }));
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  return fetchMock;
}

function LiveModesHarness() {
  const state = useLiveModes();
  return <div data-testid="model-evidence" data-admin-settled={state.adminSettled}>models:{String(state.live.ADMIN_MODELS === true)}</div>;
}

function installLiveModesFetch(modelResponses: Array<{ ok: boolean; status: number; payload?: unknown }>) {
  let modelCall = 0;
  const fetchMock = vi.fn((url: string) => {
    if (url === '/plugins') return Promise.resolve({
      ok: true, status: 200,
      json: async () => ({ plugins: [{ id: 'calendar', name: 'Calendar', enabled: true, configured: true }] }),
    });
    if (url === '/api/models/local') {
      const response = modelResponses[Math.min(modelCall, modelResponses.length - 1)];
      modelCall += 1;
      return Promise.resolve({
        ok: response.ok,
        status: response.status,
        json: async () => response.payload ?? {},
      });
    }
    return unavailableResponse();
  });
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  return fetchMock;
}

const unavailableResponse = () => Promise.resolve({
  ok: false, status: 503, json: async () => ({}),
});

beforeEach(() => {
  try { localStorage.clear(); } catch { /* ignore */ }
});

describe('local model truth adapter', () => {
  it('uses resident/available precedence and preserves configured plus controls', () => {
    expect(INVENTORY.models.map(localModelStatus)).toEqual([
      'loaded',
      'residency unknown',
      'ready',
      'availability unknown',
      'unavailable',
      'ready',
    ]);

    const mapped = mapLocalModelsForAdmin(INVENTORY.models);
    expect(mapped.map((row) => row.status)).toEqual([
      'loaded',
      'residency unknown',
      'ready',
      'availability unknown',
      'unavailable',
      'ready',
    ]);
    expect(mapped[1]).toMatchObject({
      id: 'unknown', provider: 'lm-studio', configured: true, resident: null,
      controls: controls(false, false, false),
    });
  });
});

describe('LMStudioPanel truthful controls', () => {
  it('shows catalog and runtime facts without turning missing values into guesses', async () => {
    const inventory = { models: [{
      id: 'vision/large', name: 'Vision Large', provider: 'lm-studio', available: true,
      resident: true, controls: controls(false, false, true), details: {
        context_tokens: 8192, max_context_tokens: 131072, size_bytes: 3 * 1073741824,
        vram_bytes: 0, parameters: '7B', quantization: 'Q4_K_M', vision: true,
      },
    }] };
    globalThis.fetch = vi.fn((url: string) => Promise.resolve({
      ok: true, status: 200, json: async () => url === '/api/models/local' ? inventory : {},
    })) as unknown as typeof fetch;
    render(<LMStudioPanel />);
    await waitFor(() => expect(screen.getByText('vision/large')).toBeTruthy());
    fireEvent.click(screen.getByText('Details'));
    expect(screen.getByText('Exact model ID: vision/large')).toBeTruthy();
    expect(screen.getByText(/Loaded context.*8,192/)).toBeTruthy();
    expect(screen.getByText(/Catalog maximum context.*131,072/)).toBeTruthy();
    expect(screen.getByText(/Catalog size.*3 GiB \(3,221,225,472 bytes\)/)).toBeTruthy();
    expect(screen.getByText(/Resident VRAM.*0 bytes/)).toBeTruthy();
    expect(screen.getByText(/Parameters.*7B/)).toBeTruthy();
    expect(screen.getByText(/Quantization.*Q4_K_M/)).toBeTruthy();
    expect(screen.getByText(/Vision.*yes/)).toBeTruthy();
    expect(screen.getByText(/Tool-use training \(provider-reported\).*unknown/)).toBeTruthy();
  });

  it('reaches models beyond 20 and filters by provider and name without losing the provider ID pair', async () => {
    const inventory = { models: Array.from({ length: 25 }, (_, i) => ({
      id: `model-${i}`, name: `Model ${i}`, provider: i === 24 ? 'ollama' : 'lm-studio',
      available: true, resident: false, controls: controls(true, false, false),
    })) };
    const fetchMock = vi.fn((url: string, _init?: RequestInit) => Promise.resolve({
      ok: true, status: 200, json: async () => url === '/api/models/local' ? inventory : { ok: true },
    }));
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    render(<LMStudioPanel />);
    await waitFor(() => expect(screen.getByText('model-24')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'ollama' } });
    expect(screen.queryByText('model-0')).toBeNull();
    fireEvent.change(screen.getByLabelText('Search models'), { target: { value: 'model 24' } });
    fireEvent.click(screen.getByTitle('configure ollama:model-24'));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => url === '/api/models/local/switch'
      && init?.method === 'POST' && JSON.parse(String(init.body)).provider === 'ollama'
      && JSON.parse(String(init.body)).model === 'model-24')).toBe(true));
  });

  it('uses Romanian labels while keeping unreported details unknown', async () => {
    document.documentElement.lang = 'ro';
    mockInventory();
    const view = render(<LMStudioPanel />);
    try {
      await waitFor(() => expect(screen.getByLabelText('Furnizor')).toBeTruthy());
      expect(screen.getAllByRole('button', { name: 'Alege ca implicit' }).length).toBeGreaterThan(0);
      expect(screen.getAllByText('încărcat').length).toBeGreaterThan(0);
      fireEvent.click(screen.getAllByText('Detalii')[0]);
      expect(screen.getAllByText(/Context încărcat.*necunoscut/).length).toBeGreaterThan(0);
    } finally {
      view.unmount();
      document.documentElement.lang = 'en';
    }
  });

  it('renders residency independently from configured state and removes free-form lifecycle', async () => {
    mockInventory();
    render(<LMStudioPanel />);

    await waitFor(() => expect(screen.getByText('resident')).toBeTruthy());
    expect(screen.getByText('loaded')).toBeTruthy();
    expect(screen.getByText('residency unknown')).toBeTruthy();
    expect(screen.getAllByText('ready').length).toBe(2);
    expect(screen.getByText('availability unknown')).toBeTruthy();
    expect(screen.getByText('unavailable')).toBeTruthy();
    expect(screen.getByText('configured')).toBeTruthy();
    expect(screen.queryByPlaceholderText('model id')).toBeNull();
  });

  it('offers only capability-declared actions and never sends Ollama to LM Studio lifecycle', async () => {
    const fetchMock = mockInventory();
    render(<LMStudioPanel />);
    await waitFor(() => expect(screen.getByText('resident')).toBeTruthy());

    expect(screen.getByTitle('unload lm-studio:resident')).toBeTruthy();
    expect(screen.getByTitle('load lm-studio:loadable')).toBeTruthy();
    expect(screen.getByTitle('configure ollama:ollama-ready')).toBeTruthy();
    expect(screen.queryByTitle('load ollama:ollama-ready')).toBeNull();
    expect(screen.queryByTitle('unload ollama:ollama-ready')).toBeNull();

    fireEvent.click(screen.getByTitle('configure ollama:ollama-ready'));
    fireEvent.click(screen.getByTitle('load lm-studio:loadable'));
    fireEvent.click(screen.getByTitle('unload lm-studio:resident'));

    await waitFor(() => {
      const posts = fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST');
      expect(posts.some(([url, init]) => url === '/api/models/local/switch'
        && JSON.parse(String(init?.body)).model === 'ollama-ready'
        && JSON.parse(String(init?.body)).provider === 'ollama')).toBe(true);
      expect(posts.some(([url, init]) => url === '/api/llm/load'
        && JSON.parse(String(init?.body)).model === 'loadable')).toBe(true);
      expect(posts.some(([url, init]) => url === '/api/llm/unload'
        && JSON.parse(String(init?.body)).model === 'resident')).toBe(true);
      expect(posts.some(([url, init]) => String(url).startsWith('/api/llm/')
        && JSON.parse(String(init?.body || '{}')).model === 'ollama-ready')).toBe(false);
    });
  });

  it('configures duplicate ids using each visible provider pair', async () => {
    const duplicateInventory = {
      models: [
        { id: 'shared', provider: 'lm-studio', available: true, configured: false, resident: false, controls: controls(true, true, false) },
        { id: 'shared', provider: 'ollama', available: true, configured: false, resident: false, controls: controls(true, false, false) },
      ],
    };
    const fetchMock = vi.fn((url: string, init?: RequestInit) => Promise.resolve({
      ok: true,
      status: 200,
      json: async () => url === '/api/models/local' && (!init || init.method === 'GET')
        ? duplicateInventory
        : { ok: true, active: 'shared' },
    }));
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    render(<LMStudioPanel />);
    await waitFor(() => expect(screen.getAllByText('shared')).toHaveLength(2));

    fireEvent.click(screen.getByTitle('configure lm-studio:shared'));
    fireEvent.click(screen.getByTitle('configure ollama:shared'));

    await waitFor(() => {
      const payloads = fetchMock.mock.calls
        .filter(([url, init]) => url === '/api/models/local/switch' && init?.method === 'POST')
        .map(([, init]) => JSON.parse(String(init?.body)));
      expect(payloads).toEqual(expect.arrayContaining([
        { model: 'shared', provider: 'lm-studio' },
        { model: 'shared', provider: 'ollama' },
      ]));
    });
  });

  it.each([
    ['configure', '/api/models/local/switch', 'configure ollama:ollama-ready', 409],
    ['load', '/api/llm/load', 'load lm-studio:loadable', 503],
  ])('surfaces a bounded %s failure and refreshes inventory', async (label, failedPath, title, status) => {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url === '/api/models/local' && (!init || init.method === 'GET')) {
        return Promise.resolve({ ok: true, status: 200, json: async () => INVENTORY });
      }
      if (url === failedPath && init?.method === 'POST') {
        return Promise.resolve({ ok: false, status, json: async () => ({ error: 'sensitive backend detail' }) });
      }
      return unavailableResponse();
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    render(<LMStudioPanel />);
    await waitFor(() => expect(screen.getByText('resident')).toBeTruthy());

    fireEvent.click(screen.getByTitle(title));

    await waitFor(() => expect(screen.getByText(`${label} failed · HTTP ${status}`)).toBeTruthy());
    expect(screen.queryByText(/sensitive backend detail/)).toBeNull();
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/models/local').length).toBeGreaterThan(1);
  });
});

describe('Admin local-model evidence', () => {
  it('settles the Admin page only after both environment requests finish, including a refusal', async () => {
    let finishSources!: (response: Response) => void;
    const sources = new Promise<Response>(resolve => { finishSources = resolve; });
    const fetchMock = vi.fn((url: string) => url === '/api/admin/env/sources' ? sources : unavailableResponse());
    vi.stubGlobal('fetch', fetchMock);
    const view = render(<LiveModesHarness />);
    try {
      await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url === '/api/admin/env/sources')).toBe(true));
      const evidence = screen.getByTestId('model-evidence');
      expect(evidence.getAttribute('data-admin-settled')).toBe('false');
      await act(async () => finishSources(new Response(null, { status: 403 })));
      await waitFor(() => expect(evidence.getAttribute('data-admin-settled')).toBe('true'));
    } finally {
      view.unmount();
      vi.unstubAllGlobals();
    }
  });

  it('clears seeded models when plugins succeed but the model payload is malformed', async () => {
    const savedModels = V2.ADMIN.models;
    V2.ADMIN.models = [{ name: 'seeded-gemma', type: 'local', backend: 'seed', ctx: '—', status: 'loaded', use: '' }];
    installLiveModesFetch([{ ok: true, status: 200, payload: { models: 'malformed' } }]);
    const view = render(<LiveModesHarness />);
    try {
      await waitFor(() => expect(V2.ADMIN.models).toEqual([]));
      expect(screen.getByTestId('model-evidence').textContent).toBe('models:false');
    } finally {
      view.unmount();
      V2.ADMIN.models = savedModels;
    }
  });

  it('clears a previous successful inventory and its evidence when the next cycle fails', async () => {
    const savedModels = V2.ADMIN.models;
    let poll: TimerHandler | undefined;
    const nativeSetInterval = window.setInterval.bind(window);
    const intervalSpy = vi.spyOn(window, 'setInterval').mockImplementation((handler: TimerHandler, timeout?: number, ...args: any[]) => {
      if (timeout === 30000) {
        poll = handler;
        return 1;
      }
      return nativeSetInterval(handler, timeout, ...args);
    });
    installLiveModesFetch([
      { ok: true, status: 200, payload: { models: [INVENTORY.models[0]] } },
      { ok: false, status: 503 },
    ]);
    const view = render(<LiveModesHarness />);
    try {
      await waitFor(() => expect(V2.ADMIN.models[0]?.name).toBe('resident'));
      expect(screen.getByTestId('model-evidence').textContent).toBe('models:true');
      expect(typeof poll).toBe('function');

      act(() => { if (typeof poll === 'function') poll(); });

      await waitFor(() => expect(V2.ADMIN.models).toEqual([]));
      expect(screen.getByTestId('model-evidence').textContent).toBe('models:false');
    } finally {
      view.unmount();
      intervalSpy.mockRestore();
      V2.ADMIN.models = savedModels;
    }
  });
});
