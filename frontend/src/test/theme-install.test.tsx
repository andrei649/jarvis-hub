/* H212 — a theme from elsewhere on the Personalisation page and in the one appearance instance.
   What the hub makes of a theme is tests/test_h212_owner_themes.py; the page in a real browser is
   e2e/appearance.spec.ts. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useAppearance } from '../appearance';
import { AppearancePanel } from '../panels/appearance';
import { AppearanceProvider, type AppearanceApi } from '../theme/appearance-context';
import { applyAppearanceToDocument } from '../theme/apply';
import { askToInstallTheme, paintOf, readOwnTheme } from '../theme/own-theme';

const LOOK = '/api/preferences/appearance', THEMES = `${LOOK}/themes`;
const FJORD = '0123456789ab', LINEN = 'ba9876543210', MINE = 'aaaaaaaaaaaa';
const css = (id: string) => `/* ${id} */`;
const FROM = { source: 'marketplace', extension: 'northern.fjord-theme', version: '1.4.0', licence: 'MIT' };
const FOUND = { ...FROM, terms: 'MIT. Copyright.', terms_cut: false, more: 0, left: [{ name: 'Old', why: 'not_a_theme' }], themes: [
  { id: FJORD, name: 'Fjord', scheme: 'dark', base: 'ledger', css: css(FJORD), changed: [{ role: 'text-3', from: '#515670', to: '#7f85a0' }], unused: 178, unread: [] },
  { id: LINEN, name: 'Linen', scheme: 'light', base: 'ledger', css: css(LINEN), changed: [], unused: 0, unread: [] }] };

type Row = { id: string; name: string; made: boolean; schemes: string[] };
/** A hub that keeps themes; `answers` replaces what one address says. */
function hub(first: Row[] = [], shown = '') {
  const state = { rows: first, shown, on: !!shown, look: 'atlas', scheme: 'light', sequence: 1, sent: [] as string[], bodies: [] as unknown[], answers: {} as Record<string, [number, object]> };
  const theme = (row?: Row) => row && { id: row.id, name: row.name, base: 'ledger', css: css(row.id), schemes: row.schemes };
  const answer = () => ({ revision: String(state.sequence), sequence: state.sequence, configured: true,
    preferences: { look: state.look, scheme: state.scheme, own_theme: state.on ? 'on' : 'off' },
    theme: theme(state.rows.find((row) => row.id === state.shown) ?? state.rows.find((row) => row.made)) ?? null, themes: state.rows.map(({ id, name, made }) => ({ id, name, made })) });
  const json = (body: object, status = 200) => new Response(JSON.stringify(body), { status });
  vi.stubGlobal('fetch', vi.fn(async (address: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET', path = address.split('?')[0], key = `${method} ${path}`;
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body;
    if (method !== 'GET') { state.sent.push(`${method} ${address}`); state.bodies.push(body); }
    if (state.answers[key]) return json(state.answers[key][1], state.answers[key][0]);
    if (key === `GET ${THEMES}`) return json({ limit: 32, themes: state.rows.map((row) => ({ ...theme(row), usable: true, from: row.made ? null : FROM })) });
    if (key === `POST ${THEMES}/fetch` || key === `PUT ${THEMES}/file`) return json({ ...FOUND, source: key.includes('file') ? 'file' : 'marketplace' });
    if (key === `POST ${THEMES}/search`) return json({ found: [{ extension: 'northern.fjord-theme', name: 'Fjord Theme', about: 'Cold and calm' }] });
    if (key === `POST ${THEMES}`) { const one = FOUND.themes.find((entry) => entry.id === body.id)!; state.rows = [...state.rows, { id: one.id, name: one.name, made: false, schemes: [one.scheme] }]; }
    else if (key === `PUT ${THEMES}/use`) { state.shown = body.id; state.on = true; }
    else if (key === `DELETE ${THEMES}`) { const id = address.split('id=')[1]; state.rows = state.rows.filter((row) => row.id !== id); if (state.shown === id) { state.shown = ''; state.on = false; } }
    else if (key === `PUT ${LOOK}`) { if (body.own_theme) state.on = body.own_theme === 'on'; if (body.look) state.look = body.look; }
    else if (path !== LOOK) return json({});
    if (method !== 'GET') state.sequence++;
    return json(answer());
  }));
  return state;
}
function Page() {
  const api = useAppearance();
  React.useEffect(() => { applyAppearanceToDocument(api.preferences, null, api.theme); });
  return <AppearanceProvider value={api as unknown as AppearanceApi}><AppearancePanel /></AppearanceProvider>;
}
const section = () => within(document.querySelector('[data-theme-install]') as HTMLElement);
const ask = (words: string) => {
  fireEvent.change(section().getByRole('textbox'), { target: { value: words } });
  fireEvent.click(section().getByRole('button', { name: 'Find' }));
};
const root = document.documentElement;
const card = (name: string) => screen.getByRole('button', { name });

beforeEach(() => { localStorage.clear(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); document.head.querySelectorAll('style').forEach((e) => e.remove()); for (const { name } of [...root.attributes]) root.removeAttribute(name); });

it('finds a theme, shows what it is before keeping it, then installs, uses and removes it', async () => {
  const state = hub();
  render(<Page />);
  await waitFor(() => expect(root.dataset.look).toBe('atlas'));
  expect(section().getByText(/sent to the VS Code Marketplace, a service of Microsoft/)).toBeTruthy();
  ask('fjord');
  fireEvent.click(await section().findByRole('button', { name: 'Look at Fjord Theme' }));
  await section().findByText('From the VS Code Marketplace: northern.fjord-theme 1.4.0. Licence: MIT.');
  expect(state.bodies).toEqual([{ text: 'fjord' }, { extension: 'northern.fjord-theme' }]);
  expect(section().getByText('MIT. Copyright.')).toBeTruthy();
  expect(section().getByText('One of its colours was adjusted for Nerva').closest('details')!.textContent).toContain('Labels: #515670 → #7f85a0');
  expect(section().getByText('178 other colours of the theme are not used.')).toBeTruthy();
  expect(section().getByText('Not readable for Nerva: Old.')).toBeTruthy();
  expect(document.querySelector('[data-theme-found] .n-theme-scope')!.getAttribute('data-own-theme')).toBe(FJORD);
  expect(root.dataset.ownTheme).toBeUndefined();

  fireEvent.click(section().getByRole('button', { name: 'Install' }));
  await section().findByText('Installed. The page stays as it is until you use it.');
  expect(root.dataset.look).toBe('atlas');
  fireEvent.click(section().getByRole('button', { name: 'Use it' }));
  await waitFor(() => expect(card('Fjord').getAttribute('aria-pressed')).toBe('true'));
  // a theme for the dark is dark, also where the scheme chosen is light, and the page says why
  await waitFor(() => expect([root.dataset.ownTheme, root.dataset.look, root.dataset.scheme]).toEqual([FJORD, 'ledger', 'dark']));   // the page is restyled after the card says so
  expect(screen.getByText(/Fjord is designed in one scheme only\. The light scheme stays your choice/)).toBeTruthy();

  fireEvent.click(section().getByRole('button', { name: 'Remove Fjord' }));
  expect(state.sent.some((one) => one.startsWith('DELETE'))).toBe(false);
  fireEvent.click(section().getByRole('button', { name: 'Remove it' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Fjord' })).toBeNull());
  expect(state.sent[state.sent.length - 1]).toBe(`DELETE ${THEMES}?id=${FJORD}`);
  await waitFor(() => expect([root.dataset.ownTheme, root.dataset.look, root.dataset.scheme]).toEqual([undefined, 'atlas', 'light']));   // the page is restyled after the card says so
  expect(localStorage.getItem('hud.appearance.v1:/')).not.toContain(FJORD);
});

it('reads a file without asking the Marketplace, and lets the owner choose among its themes', async () => {
  const state = hub();
  render(<Page />);
  const file = new File(['{}'], 'fjord.vsix');
  fireEvent.change(await waitFor(() => document.querySelector('[data-theme-install] input[type="file"]')!), { target: { files: [file] } });
  await section().findByText('From a file: northern.fjord-theme 1.4.0. Licence: MIT.');
  expect(state.sent).toEqual([`PUT ${THEMES}/file`]);
  expect(state.bodies[0]).toBe(file);
  fireEvent.change(section().getByRole('combobox', { name: 'Theme' }), { target: { value: LINEN } });
  expect(section().getByText('None of its colours had to be adjusted.')).toBeTruthy();
  expect(document.querySelector('[data-theme-found] .n-theme-scope')!.getAttribute('data-scheme')).toBe('light');
  fireEvent.click(section().getByRole('button', { name: 'Install' }));
  await waitFor(() => expect(state.rows.map((row) => row.id)).toEqual([LINEN]));
});

it.each([
  [`POST ${THEMES}/fetch`, 'publisher.x', 403, { error: 'egress_denied' }, /may not go to the VS Code Marketplace now/],
  [`POST ${THEMES}/fetch`, 'https://example.com/x', 422, { error: 'bad_reference' }, /looks like publisher\.name/],
  [`POST ${THEMES}/fetch`, 'publisher.x@1.0', 502, { error: 'no_answer' }, /download the \.vsix yourself/],
  [`POST ${THEMES}/search`, 'two words', 502, { error: 'no_answer' }, /download the \.vsix yourself/],
  [`POST ${THEMES}/search`, 'constructor', 500, { error: 'constructor' }, /The hub did not do it/]])('says in words why %s was refused for %s', async (address, words, status, body, says) => {
  const state = hub();
  state.answers[address] = [status, body];
  render(<Page />);
  await waitFor(() => expect(root.dataset.look).toBe('atlas'));
  ask(words);
  await section().findByText(says);
  expect(section().queryByRole('button', { name: 'Install' })).toBeNull();
});

it('says when no more themes fit, and when a theme was removed in another window', async () => {
  const state = hub([{ id: LINEN, name: 'Linen', made: false, schemes: ['light'] }]);
  render(<Page />);
  await screen.findByRole('button', { name: 'Linen' });
  state.answers[`POST ${THEMES}`] = [409, { error: 'full', limit: 32 }];
  ask('northern.fjord-theme');
  fireEvent.click(await section().findByRole('button', { name: 'Install' }));
  await section().findByText('32 themes are installed, and no more fit. Remove one first.');
  state.answers[`PUT ${THEMES}/use`] = [404, { error: 'no such theme' }];
  fireEvent.click(card('Linen'));
  expect((await screen.findByRole('alert')).textContent).toContain('the theme was removed in another window');
  expect(root.dataset.ownTheme).toBeUndefined();
});

it('keeps the owner\'s own theme beside the installed ones, each with a card that shows it', async () => {
  const state = hub([{ id: MINE, name: 'Harbour', made: true, schemes: ['dark', 'light'] }, { id: FJORD, name: 'Fjord', made: false, schemes: ['dark'] }], FJORD);
  render(<Page />);
  await waitFor(() => expect(card('Fjord').getAttribute('aria-pressed')).toBe('true'));
  await screen.findByRole('button', { name: 'Harbour' });
  expect(card('Harbour').querySelector('.n-theme-scope')!.getAttribute('data-own-theme')).toBe(MINE);
  expect(card('Harbour').parentElement!.querySelector('style')!.textContent).toBe(css(MINE));
  expect(screen.getByRole('button', { name: 'Edit your theme' })).toBeTruthy();
  fireEvent.click(card('Harbour'));
  await waitFor(() => expect(root.dataset.ownTheme).toBe(MINE));
  expect(root.dataset.scheme).toBe('light');
  fireEvent.click(card('Ledger'));
  await waitFor(() => expect(state.on).toBe(false));
  fireEvent.click(card('Harbour'));       // the one shown last comes back without a round trip for its rules
  await waitFor(() => expect(state.sent[state.sent.length - 1]).toBe(`PUT ${LOOK}`));
  expect(root.dataset.ownTheme).toBe(MINE);
});

it('starts the next page in the one scheme the theme has', () => {
  const theme = readOwnTheme({ id: FJORD, base: 'briefing', css: '', name: '', schemes: ['dark', 'sepia'] });
  expect(paintOf({ look: 'atlas', scheme: 'light', own_theme: 'on' }, theme)).toMatchObject({ look: 'briefing', own: FJORD, schemes: ['dark'], fallback: 'dark' });
  expect(readOwnTheme({ id: FJORD, base: 'briefing', css: '' })!.schemes).toEqual(['light', 'dark']);
});

it('goes to the field when the command sheet asks to install a theme, on a new page and on an open one', async () => {
  hub();
  askToInstallTheme();
  render(<Page />);
  await waitFor(() => expect(document.activeElement).toBe(section().getByRole('textbox')));
  (document.activeElement as HTMLElement).blur();
  askToInstallTheme();
  expect(document.activeElement).toBe(section().getByRole('textbox'));
});
