/* H134 — the owner's own theme on the Personalisation page and in the one appearance instance.
   What the hub accepts is tests/test_h134_owner_theme.py; the page in a real browser is
   e2e/appearance.spec.ts. */
import React from 'react';
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useAppearance } from '../appearance';
import { AppearancePanel } from '../panels/appearance';
import { AppearanceProvider, type AppearanceApi } from '../theme/appearance-context';

const ENDPOINT = '/api/preferences/appearance', THEME = `${ENDPOINT}/theme`;
const LOOK = { bg: '#0e1210', sheet: '#131a17', text: '#dde4db', emph: '=text', 'field-bg': '=sheet' };
const CATALOGUE = {
  name_limit: 40, roles: ['bg', 'sheet', 'text', 'emph', 'field-bg'],
  bases: { ledger: { dark: LOOK, light: { ...LOOK, bg: '#f5f9f6' } }, atlas: { dark: { ...LOOK, bg: '#070a09' }, light: LOOK } },
  fonts: [{ id: 'barlow', category: 'sans', name: 'Barlow', stack: '"Barlow", sans-serif' }], font_uses: { ui: ['ui', 'label'] },
  shapes: { round: { 'r-1': '8px' } },
};
type Kept = { id: string; name: string; base: string; colours: object; fonts: object; shape: string };
type Body = { theme: Omit<Kept, 'id'>; replaces: string | null };

/** A hub that keeps one appearance; `refuse` answers the next theme instead of keeping it. */
function hub(first: Kept | null = null) {
  const state = { theme: first, preferences: { look: 'ledger', own_theme: first ? 'on' : 'off' } as Record<string, string>, sequence: 1,
    sent: [] as [string, string, unknown][], refuse: null as null | { status: number; body: object }, problems: [] as object[] };
  const answer = () => ({ revision: String(state.sequence), sequence: state.sequence, configured: true, preferences: state.preferences,
    theme: state.theme && { id: state.theme.id, name: state.theme.name, base: state.theme.base, css: `/* ${state.theme.id} */` } });
  const json = (body: object, status = 200) => new Response(JSON.stringify(body), { status });
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET', body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (method !== 'GET') state.sent.push([method, path, body]);
    if (path.startsWith(THEME)) {
      if (method === 'GET') return json({ theme: state.theme, problems: state.problems, catalogue: CATALOGUE });
      if (state.refuse) return json(state.refuse.body, state.refuse.status);
      state.sequence++;
      if (method === 'DELETE') { state.theme = null; state.preferences = { ...state.preferences, own_theme: 'off' }; }
      else { state.theme = { id: `00000000000${state.sequence}`, ...(body as Body).theme }; state.preferences = { ...state.preferences, own_theme: 'on' }; }
      return json(answer());
    }
    if (path === ENDPOINT && method === 'PUT') { const { _revision, ...patch } = body; state.preferences = { ...state.preferences, ...patch }; state.sequence++; }
    return path === ENDPOINT ? json(answer()) : json({});
  }));
  return state;
}
function Page() {
  const api = useAppearance();
  return <AppearanceProvider value={api as unknown as AppearanceApi}><AppearancePanel /></AppearanceProvider>;
}
const HARBOUR: Kept = { id: '0123456789ab', name: 'Harbour', base: 'ledger', colours: { dark: { bg: '#101820' } }, fonts: {}, shape: 'theme' };
const editor = () => within(document.querySelector('[data-own-theme-editor]') as HTMLElement);
async function openEditor(name: string) {
  fireEvent.click(await screen.findByRole('button', { name }));
  await editor().findByRole('textbox', { name: 'Name' });
}
const choose = (text: string) => fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [new File([text], 'theme.json')] } });
const save = () => fireEvent.click(editor().getByRole('button', { name: 'Save and use' }));

beforeEach(() => { localStorage.clear(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); document.head.querySelectorAll('style#nerva-own-theme').forEach((e) => e.remove()); });

it('saves only what the owner changed, then edits from what the hub kept', async () => {
  const state = hub();
  render(<Page />);
  await openEditor('Make a theme');
  const page = () => editor().getByLabelText('Page', { selector: 'input' }) as HTMLInputElement;
  expect(page().value).toBe('#0e1210');
  fireEvent.change(page(), { target: { value: '#101820' } });
  expect((document.querySelector('.ap-own .n-theme-scope') as HTMLElement).style.getPropertyValue('--n-bg')).toBe('#101820');
  save();
  await editor().findByText('Saved. Your theme is in use.');
  expect(state.sent[state.sent.length - 1]).toEqual(['PUT', THEME, { replaces: null, theme: { name: 'Your theme', base: 'ledger', colours: { dark: { bg: '#101820' } }, fonts: {}, shape: 'theme' } }]);
  fireEvent.change(editor().getByRole('textbox', { name: 'Name' }), { target: { value: 'Harbour' } });
  save();
  await waitFor(() => expect((state.sent[state.sent.length - 1][2] as Body).replaces).toBe('000000000002'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Harbour' }).getAttribute('aria-pressed')).toBe('true'));
  expect(screen.getByRole('button', { name: 'Ledger' }).getAttribute('aria-pressed')).toBe('false');
});

it('says which colours the hub refused and keeps the draft, also when another window was first or the hub is silent', async () => {
  const state = hub(HARBOUR);
  render(<Page />);
  await openEditor('Edit your theme');
  fireEvent.change(editor().getByLabelText('Words', { selector: 'input' }), { target: { value: '#1a2230' } });
  state.refuse = { status: 422, body: { error: 'x', problems: [{ kind: 'contrast', scheme: 'dark', role: 'text', on: 'bg', ratio: 1.1, needs: 4.5 }, { kind: 'alike', scheme: 'dark', role: 'primary', on: 'accent' }] } };
  save();
  const alert = await editor().findByRole('alert');
  expect(alert.textContent).toContain('Dark · Words on Page: contrast 1.10, at least 4.5 is needed.');
  expect(alert.textContent).toContain('Dark · Button looks too much like the signature colour.');
  state.refuse = { status: 409, body: { error: 'x' } };
  save();
  await editor().findByText(/changed in another window/);
  state.refuse = { status: 503, body: { error: 'x' } };
  save();
  await editor().findByText(/the hub did not answer/);
  expect((editor().getByLabelText('Words', { selector: 'input' }) as HTMLInputElement).value).toBe('#1a2230');
  expect(state.theme).toEqual(HARBOUR);
});

it('does not say that a theme was not saved when only reading it back failed', async () => {
  const state = hub();
  render(<Page />);
  await openEditor('Make a theme');
  const answered = fetch;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) =>
    path === THEME && (init?.method ?? 'GET') === 'GET' ? new Response('{}', { status: 503 }) : answered(path, init)));
  save();
  await editor().findByText(/cannot be edited now/);
  expect(state.theme).not.toBeNull();
  expect(editor().queryByText(/Not saved/)).toBeNull();
});

it('opens a theme file, names what it leaves out, and refuses another file', async () => {
  const state = hub();
  render(<Page />);
  await openEditor('Make a theme');
  for (const other of ['not json', '[]', '{"name":"x","base":"obsidian"}', '{"name":"x","base":"constructor"}', '"' + 'x'.repeat(70_000) + '"']) {
    choose(other);
    await editor().findByText('This file holds no Nerva theme.');
    fireEvent.change(editor().getByRole('textbox', { name: 'Name' }), { target: { value: 'Mine' } });
  }
  choose(JSON.stringify({ name: 'Fjord', base: 'atlas', css: 'body{}', shape: 'round', fonts: { ui: 'barlow', mono: 'barlow' },
    colours: { dark: { bg: '#0A1018', stop: '#ffffff', text: 'url(x)' }, sepia: { bg: '#ffffff' } } }));
  await editor().findByText('Left out, because this Nerva does not know it: css, dark.stop, dark.text, sepia.bg, fonts.mono.');
  save();
  await waitFor(() => expect((state.sent[state.sent.length - 1]?.[2] as Body | undefined)?.theme).toEqual({ name: 'Fjord', base: 'atlas', shape: 'round', fonts: { ui: 'barlow' }, colours: { dark: { bg: '#0a1018' } } }));
});

it('deletes the theme only after a second click', async () => {
  const state = hub(HARBOUR);
  render(<Page />);
  await openEditor('Edit your theme');
  fireEvent.click(editor().getByRole('button', { name: 'Delete this theme' }));
  expect(state.sent).toEqual([]);
  fireEvent.click(editor().getByRole('button', { name: 'Delete it' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Harbour' })).toBeNull());
  expect(state.sent).toEqual([['DELETE', `${THEME}?id=${HARBOUR.id}`, undefined]]);
});

it('a kept theme that is no longer readable says why it is not in use', async () => {
  const state = hub(HARBOUR);
  state.problems = [{ kind: 'contrast', scheme: 'light', role: 'text', on: 'sheet', ratio: 3.2, needs: 4.5 }];
  render(<Page />);
  await openEditor('Edit your theme');
  expect(editor().getByRole('alert').textContent).toContain('Light · Words on Sheet: contrast 3.20');
});

it('goes back from the owner\'s theme to the look it lies over, and a choice made before a theme does not undo it', async () => {
  const state = hub(HARBOUR);
  const { result } = renderHook(() => useAppearance());
  await waitFor(() => expect(result.current.status).toBe('synced'));
  act(() => result.current.setPreference('look', 'ledger'));
  await waitFor(() => expect(state.preferences.own_theme).toBe('off'));
  act(() => result.current.setPreference('own_theme', 'on'));
  await waitFor(() => expect(state.preferences.own_theme).toBe('on'));
  let shown = false;
  await act(async () => {
    result.current.setPreference('look', 'atlas');
    shown = await result.current.saveTheme({ ...HARBOUR, id: undefined }, HARBOUR.id);
  });
  expect(shown).toBe(true);
  expect(state.sent.slice(-2).map(([method, path]) => [method, path])).toEqual([['PUT', ENDPOINT], ['PUT', THEME]]);
  expect(result.current.preferences).toMatchObject({ look: 'atlas', own_theme: 'on' });
  // the copy the next page starts from, should it open without the hub
  expect(JSON.parse(localStorage.getItem('hud.appearance.v1:/')!)).toMatchObject({ sequence: state.sequence, unsent: false, paint: { look: 'ledger', own: result.current.theme!.id } });
});
