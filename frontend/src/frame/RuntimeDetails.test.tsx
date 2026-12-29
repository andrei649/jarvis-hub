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

it('names the button with the words it shows, in every state the footer can be in', async () => {
  // WCAG 2.5.3: what a sighted owner reads on the button must be part of its accessible name.
  const said = (text: string | null | undefined) => (text || '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim().toLowerCase();
  const named = () => {
    const button = document.querySelector('.n-runfoot__runtime-button') as HTMLElement;
    expect(said(button.textContent)).not.toBe('');
    expect(said(button.getAttribute('aria-label')).startsWith(said(button.textContent))).toBe(true);
    return button;
  };
  apiGet.mockResolvedValue(runtime);
  const view = render(<RuntimeDetails hub={hub()} lang="en" demo={false} />);
  expect(named().textContent).toBe('Nerva');                                   // before the first reading
  await screen.findByRole('status', { name: 'Versions differ' });
  expect(named().textContent).toBe('work · Nerva ⚠ Versions differ');          // profile and drift shown
  expect(named().getAttribute('aria-label')).toMatch(/Runtime details, Data profile work$/);
  view.rerender(<RuntimeDetails hub={{ ...hub(), chrome: { ...hub().chrome, version: '1.1.0' } }} lang="ro" demo={false} />);
  expect(named().textContent).toBe('work · Nerva 1.1.0 ⚠ Versiuni diferite');  // the hub's own version, Romanian
  view.rerender(<RuntimeDetails hub={initialHubSnapshot(true)} lang="en" demo />);
  expect(named().textContent).toBe('Nerva');                                   // the demo sample
});

it('keeps absent or malformed facts unknown and refreshes once after focus without a request storm', async () => {
  const now = vi.spyOn(Date, 'now').mockReturnValue(100_000);
  apiGet.mockResolvedValue({ startup_revision: 'C:/secret', checkout_revision: null,
    hud_entry: 'C:/secret/index-private.js', profile: '../private', scope: 'surprise' });
  render(<RuntimeDetails hub={hub()} lang="en" demo={false} />);
  const panel = document.querySelector('.n-runfoot__runtime-panel') as HTMLElement;
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(1));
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

it('reads again when the panel is opened, however recent the last reading is, and not when it is closed', async () => {
  vi.spyOn(Date, 'now').mockReturnValue(100_000);              // no time passes between the readings
  apiGet.mockResolvedValue({ ...runtime, checkout_revision: runtime.startup_revision });
  render(<RuntimeDetails hub={hub()} lang="en" demo={false} />);
  await waitFor(() => expect(document.querySelector('.n-runfoot__runtime-panel')?.textContent).toContain('aaaaaaaaaaaa'));
  expect(screen.queryByRole('status', { name: 'Versions differ' })).toBeNull();
  apiGet.mockResolvedValue(runtime);                           // the checkout was updated a moment ago
  const button = document.querySelector('.n-runfoot__runtime-button') as HTMLElement;
  fireEvent.click(button);
  await screen.findByRole('status', { name: 'Versions differ' });
  expect(document.querySelector('.n-runfoot__runtime-panel')?.textContent).toMatch(/Restart the backend when ready/);
  expect(apiGet).toHaveBeenCalledTimes(2);
  fireEvent.click(button);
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
  const asked = apiGet.mock.calls.length;
  view.rerender(<RuntimeDetails hub={initialHubSnapshot(true)} lang="ro" demo />);
  const button = screen.getByRole('button', { name: /detalii.*rulare/i });
  fireEvent.click(button);   // closed
  fireEvent.click(button);   // and opened again
  expect(button.getAttribute('aria-expanded')).toBe('true');
  expect(apiGet).toHaveBeenCalledTimes(asked);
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

it.each([
  ['en', { started_by: 'desktop', service_manager: null }, 'Port8137', 'Process4242', 'Started byDesktop app'],
  ['ro', { started_by: 'service', service_manager: 'systemd' }, 'Port8137', 'Proces4242', 'Pornit deServiciu (systemd)'],
  ['ro', { started_by: 'service', service_manager: 'task-scheduler' }, 'Port8137', 'Proces4242', 'Pornit deServiciu (task-scheduler)'],
  ['en', { started_by: '<b>root</b>', service_manager: 'C:/secret', port: 70000, pid: '4242' }, 'PortUnknown', 'ProcessUnknown', 'Started byUnknown'],
] as const)('shows which process answers and who started it (%s)', async (lang, owner, ...shown) => {
  apiGet.mockResolvedValue({ ...runtime, port: 8137, pid: 4242, ...owner });
  render(<RuntimeDetails hub={hub()} lang={lang} demo={false} />);
  fireEvent.click(document.querySelector('.n-runfoot__runtime-button') as HTMLElement);
  const panel = document.querySelector('.n-runfoot__runtime-panel') as HTMLElement;
  await waitFor(() => expect(panel.textContent).toContain('aaaaaaaaaaaa'));
  for (const text of shown) expect(panel.textContent).toContain(text);
  expect(panel.textContent).not.toMatch(/root|secret/);
});
