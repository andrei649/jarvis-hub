import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { RuntimeDetails } from './RuntimeDetails';
import { initialHubSnapshot } from './types';

const apiGet = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({ apiFetchOnce: async (path: string) => Response.json(await apiGet(path)) }));

const hub = () => ({ ...initialHubSnapshot(), state: 'live' as const, serverUp: true,
  backend: 'ollama', configuredModel: 'configured-model',
  llm: { state: 'ready' as const, model: 'loaded-model', residents: [] },
  trust: { strictLocal: false, cloudAvailable: true, claudeAvailable: false, mic: 'off' as const },
});
const runtime = { startup_revision: 'aaaaaaaaaaaa', checkout_revision: 'bbbbbbbbbbbb',
  hud_entry: 'index-served.js', profile: 'work', scope: 'named' };

afterEach(() => { apiGet.mockReset(); vi.restoreAllMocks(); document.querySelectorAll('script[data-runtime-test]').forEach(s => s.remove()); });

it('shows loaded and served UI plus backend drift with safe manual recovery and per-turn trust limits', async () => {
  const script = document.createElement('script');
  script.type = 'module'; script.src = '/v2/assets/index-loaded.js'; script.dataset.runtimeTest = '';
  document.head.append(script);
  apiGet.mockResolvedValue(runtime);
  render(<RuntimeDetails hub={hub()} lang="en" demo={false} />);
  await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/status/runtime'));
  expect((await screen.findByRole('button', { name: /runtime details.*work/i })).textContent).toContain('work');
  fireEvent.click(screen.getByRole('button', { name: /runtime details/i }));
  const panel = document.querySelector('.n-runfoot__runtime-panel') as HTMLElement;
  expect(panel.textContent).toContain('index-loaded.js');
  expect(panel.textContent).toContain('index-served.js');
  expect(panel.textContent).toContain('aaaaaaaaaaaa');
  expect(panel.textContent).toContain('bbbbbbbbbbbb');
  expect(panel.textContent).toMatch(/restart.*backend/i);
  expect(panel.textContent).toMatch(/copy.*draft.*reload/i);
  expect(panel.textContent).toContain('work');
  expect(panel.textContent).toContain('Named profile');
  expect(panel.textContent).toContain('ollama');
  expect(panel.textContent).toContain('configured-model');
  expect(panel.textContent).toContain('loaded-model');
  expect(panel.textContent).toMatch(/each turn.*provider.*consent/i);
  expect(screen.getByRole('status', { name: 'Versions differ' }).textContent).toContain('Versions differ');
  expect(within(panel).queryByRole('button', { name: /reload|restart/i })).toBeNull();
});

it('keeps absent or malformed facts unknown and refreshes once after focus without a request storm', async () => {
  const now = vi.spyOn(Date, 'now').mockReturnValue(100_000);
  apiGet.mockResolvedValue({ startup_revision: 'C:/secret', checkout_revision: null,
    hud_entry: 'C:/secret/index-private.js', profile: '../private', scope: 'surprise' });
  render(<RuntimeDetails hub={hub()} lang="en" demo={false} />);
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: /runtime details/i }));
  const panel = document.querySelector('.n-runfoot__runtime-panel') as HTMLElement;
  expect(panel.textContent).not.toContain('secret');
  expect(panel.textContent).not.toContain('private');
  expect(panel.textContent).toContain('Unknown');
  fireEvent.focus(window);
  fireEvent.focus(window);
  expect(apiGet).toHaveBeenCalledTimes(1);
  now.mockReturnValue(131_000);
  fireEvent.focus(window);
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(2));
  fireEvent.focus(window);
  expect(apiGet).toHaveBeenCalledTimes(2);
});

it('shows unavailable and offline recovery without fetching the demo sample', async () => {
  apiGet.mockRejectedValue(new Error('not found'));
  const view = render(<RuntimeDetails hub={hub()} lang="ro" demo={false} />);
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: /detalii.*rulare/i }));
  expect(document.querySelector('.n-runfoot__runtime-panel')?.textContent).toMatch(/indisponibil/i);
  expect(document.querySelector('.n-runfoot__runtime-panel')?.textContent).not.toMatch(/backend deconectat/i);
  view.rerender(<RuntimeDetails hub={{ ...hub(), state: 'offline', serverUp: false }} lang="ro" demo={false} />);
  expect(document.querySelector('.n-runfoot__runtime-panel')?.textContent).toMatch(/offline|deconectat/i);
  view.rerender(<RuntimeDetails hub={initialHubSnapshot(true)} lang="ro" demo />);
  expect(apiGet).toHaveBeenCalledTimes(1);
});

it('does not present stale model or trust readings as current', async () => {
  apiGet.mockResolvedValue(runtime);
  render(<RuntimeDetails hub={{ ...hub(), lastGoodAt: Date.now() - 300_000 }} lang="en" demo={false} />);
  fireEvent.click(screen.getByRole('button', { name: /runtime details/i }));
  const panel = document.querySelector('.n-runfoot__runtime-panel') as HTMLElement;
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(1));
  expect(panel.textContent).not.toContain('configured-model');
  expect(panel.textContent).not.toContain('loaded-model');
  expect(panel.textContent).not.toContain('Strict local mode not reported enabled');
  expect(panel.textContent).toContain('Trust postureUnknown');
});
