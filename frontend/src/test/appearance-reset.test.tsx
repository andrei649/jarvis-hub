/* H617 — "Reset the look" on the Personalisation page, through the one appearance instance. The hub's side
   is tests/test_h617_appearance_reset.py; the journey over two browsers is e2e/appearance.spec.ts. */
import React, { useLayoutEffect } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useAppearance } from '../appearance';
import { AppearancePanel } from '../panels/appearance';
import { AppearanceProvider, type AppearanceApi } from '../theme/appearance-context';
import { askToReset } from '../theme/own-theme';

const ENDPOINT = '/api/preferences/appearance';
const DEFAULT_LOOK = { font: 'theme', accent: 'cyan', look: 'ledger', scheme: 'dark', density: 'normal', layout: 'standard',
  motion: 'system', scanline: 'on', dotgrid: 'off', own_theme: 'off' };
const CHANGED = { ...DEFAULT_LOOK, look: 'graphite', font: 'system-mono', density: 'compact', accent: 'violet', scanline: 'off', lang: 'en' };

/** A hub that keeps one appearance, refuses what an administrator pinned, and can be out of reach. */
function hub(preferences: Record<string, string>, pins: Record<string, string> = {}) {
  const state = { preferences, pins, sent: [] as Record<string, string>[], away: false, sequence: 1 };
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    if (state.away) throw new TypeError('offline');
    if (path !== ENDPOINT) return new Response('{}');
    if (init?.method === 'PUT') {
      const { _revision, ...patch } = JSON.parse(String(init.body));
      state.sent.push(patch);
      if (Object.keys(patch).some((key) => key in state.pins && patch[key] !== state.pins[key])) return new Response('{"error":"managed"}', { status: 409 });
      state.preferences = { ...state.preferences, ...patch };
      state.sequence++;
    }
    return new Response(JSON.stringify({ revision: String(state.sequence), sequence: state.sequence, configured: true,
      preferences: { ...state.preferences, ...state.pins }, pinned: Object.keys(state.pins) }));
  }));
  return state;
}
function Page() {
  const api = useAppearance();
  return <AppearanceProvider value={api as unknown as AppearanceApi}><AppearancePanel /></AppearanceProvider>;
}
const part = () => within(document.querySelector('[data-look-reset]') as HTMLElement);
const button = (name: string) => part().getByRole('button', { name }) as HTMLButtonElement;
async function open(preferences: Record<string, string>, pins?: Record<string, string>) {
  const state = hub(preferences, pins);
  render(<Page />);
  await screen.findByText(preferences.lang === 'ro' ? 'Salvat și sincronizat cu hubul.' : 'Saved and synced to your hub.');
  return state;
}

beforeEach(() => { localStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); });

it('names what changes, and on yes sends every look choice once, never the language', async () => {
  const state = await open({ ...CHANGED, lang: 'ro' });
  fireEvent.click(button('Resetează aspectul'));
  expect(part().getByText('Se schimbă: Temă, Densitate, Font, Accent, Linii de scanare.')).toBeTruthy();
  expect(state.sent).toEqual([]);
  fireEvent.click(button('Resetează'));
  await waitFor(() => expect(state.sent).toEqual([DEFAULT_LOOK]));
  expect(document.activeElement).toBe(part().getByText('Resetat. Nerva arată ca la început.'));
  expect(state.preferences).toEqual({ ...DEFAULT_LOOK, lang: 'ro' });
});

it('sends nothing on Cancel, and gives the focus back', async () => {
  const state = await open(CHANGED);
  fireEvent.click(button('Reset the look'));
  expect(document.activeElement).toBe(button('Cancel'));       // the harmless one
  fireEvent.click(button('Cancel'));
  expect(document.activeElement).toBe(button('Reset the look'));
  fireEvent.click(button('Reset the look'));
  fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
  expect(document.activeElement).toBe(button('Reset the look'));
  expect(state.sent).toEqual([]);
});

it('puts the focus on Cancel also when the press comes right behind a change of the page', async () => {
  hub(CHANGED);
  // Presses in the very commit that redraws the page, before the effects of that commit have run.
  const Press = ({ now }: { now: boolean }) => { useLayoutEffect(() => { if (now) button('Reset the look').click(); }, [now]); return null; };
  const page = (now: boolean) => <><Page key="page" /><Press now={now} /></>;
  const view = render(page(false));
  await screen.findByText('Saved and synced to your hub.');
  view.rerender(page(true));
  expect(document.activeElement).toBe(button('Cancel'));
});

it('has nothing to do when every choice is the default, whatever the language', async () => {
  await open({ ...DEFAULT_LOOK, lang: 'en' });
  expect(button('Reset the look').disabled).toBe(true);
  expect(part().getByText('Every choice is Nerva’s default already.')).toBeTruthy();
});

it('leaves what an administrator set, says so, and is not refused for it', async () => {
  const state = await open(CHANGED, { font: 'system-serif' });
  expect(part().getByText('Set by your administrator, so it stays: Typeface.')).toBeTruthy();
  fireEvent.click(button('Reset the look'));
  expect(part().getByText('This changes: Theme, Density, Accent, Scan lines.')).toBeTruthy();
  fireEvent.click(button('Reset'));
  const { font: _pinned, ...rest } = DEFAULT_LOOK;
  await waitFor(() => expect(state.sent).toEqual([rest]));
  await screen.findByText('Saved and synced to your hub.');
  const faces = within(screen.getByRole('radiogroup', { name: 'Typeface' }));
  expect((faces.getByRole('radio', { name: 'System serif' }) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(faces.getByRole('radio', { name: 'System mono' }));      // and no later choice is stuck behind a refusal
  expect(state.sent).toHaveLength(1);
});

it('is kept on this browser without the hub, and arrives when it is back, past a choice pinned meanwhile', async () => {
  const state = await open(CHANGED);
  state.away = true;
  fireEvent.click(button('Reset the look'));
  fireEvent.click(button('Reset'));
  await screen.findByText('Appearance saved on this browser only. Sync failed.');
  expect((screen.getByRole('button', { name: 'Ledger' })).getAttribute('aria-pressed')).toBe('true');
  state.away = false;
  state.pins = { density: 'comfy' };
  act(() => { window.dispatchEvent(new Event('online')); });
  await screen.findByText('Saved and synced to your hub.');
  await waitFor(() => expect(state.preferences.look).toBe('ledger'));
  expect(state.preferences.density).toBe('compact');            // the pin is over it, not written into it
  expect(Object.keys(localStorage).filter((key) => key.includes(':edit:'))).toEqual([]);
  expect((within(screen.getByRole('radiogroup', { name: 'Density' })).getByRole('radio', { name: 'Comfortable' }) as HTMLInputElement).checked).toBe(true);
});

it('opens at the question when the command sheet asked for it', async () => {
  const state = await open(CHANGED);
  act(() => askToReset());
  await waitFor(() => expect(document.activeElement).toBe(button('Cancel')));
  expect(part().getByText(/^This changes: Theme/)).toBeTruthy();
  expect(state.sent).toEqual([]);
});
