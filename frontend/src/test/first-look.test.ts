/* H134 — the first frame. The script `nerva-first-look` in index.html runs before anything is drawn;
   theme/apply.ts comes to the same page once the bundle runs. If the two ever disagree, the page
   changes colour while it starts, which is what these tests are for. The script runs here as it is
   written in the page. */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { applyInitialAppearance } from '../theme/apply';
import { paintOf, showOwnTheme, type OwnTheme } from '../theme/own-theme';
import { THEMES } from '../theme/registry';

const SCRIPT = /<script id="nerva-first-look">([\s\S]*?)<\/script>/.exec(readFileSync(join(process.cwd(), 'index.html'), 'utf8'))![1];
const KEY = 'hud.appearance.v1:/';
const css = (id: string, bg: string) => `:is(:root,.n-theme-scope)[data-look][data-own-theme="${id}"][data-scheme="dark"]{--n-bg:${bg};}`;
const OWN: OwnTheme = { id: '0123456789ab', base: 'atlas', name: 'Harbour', css: css('0123456789ab', '#0a1018') };
const NEWER: OwnTheme = { ...OWN, id: 'ba9876543210', css: css('ba9876543210', '#141008') };
const BASE = { font: 'theme', accent: 'cyan', look: 'ledger', scheme: 'dark', density: 'normal', layout: 'standard', motion: 'lively', scanline: 'on', dotgrid: 'off', lang: 'en', own_theme: 'off' };
const root = () => document.documentElement;
const shown = () => ({
  ...Object.fromEntries([...root().attributes].filter((a) => a.name.startsWith('data-')).map((a) => [a.name.slice(5), a.value])),
  colours: root().style.colorScheme, ground: getComputedStyle(root()).getPropertyValue('--n-bg').trim(),
});

/** The page as the hub sends it (agents/core/appearance_bootstrap.py). */
function sent(preferences: Record<string, string>, { sequence = 5, theme = null as OwnTheme | null, configured = true } = {}) {
  const all = { ...BASE, ...preferences }, paint = paintOf(all, theme);
  const meta = document.createElement('meta');
  meta.name = 'nerva-appearance';
  meta.content = JSON.stringify({ sequence, configured, preferences: all, paint, theme: paint.own ? { id: theme!.id, base: theme!.base } : null });
  const style = document.createElement('style');
  style.id = 'nerva-own-theme-sent';
  style.textContent = paint.own ? theme!.css : '';
  document.head.append(meta, style);
}
const kept = (preferences: Record<string, string>, { sequence = 5, theme = null as OwnTheme | null, unsent = false } = {}) => JSON.stringify({
  version: 2, sequence, unsent, preferences: { ...BASE, ...preferences }, theme, paint: paintOf({ ...BASE, ...preferences }, theme) });
const system = (dark: boolean | null, still = false) => vi.stubGlobal('matchMedia', (query: string) => ({
  matches: query.includes('reduced-motion') ? still : dark !== null && query.includes(dark ? ': dark' : ': light') }));
const runScript = () => { new Function(SCRIPT)(); return shown(); };
/** The script's page, and that the program leaves it exactly so. */
function firstFrame() {
  const first = runScript();
  applyInitialAppearance();
  expect(shown(), 'the program must not change what the first frame showed').toEqual(first);
  return first;
}

beforeEach(() => { system(true); });
afterEach(() => {
  vi.unstubAllGlobals(); localStorage.clear(); sessionStorage.clear();
  document.head.querySelectorAll('meta, style').forEach((e) => e.remove());
  for (const { name } of [...root().attributes]) root().removeAttribute(name);
});

describe('the first frame is the last one', () => {
  for (const look of THEMES) for (const scheme of ['dark', 'light', 'system']) for (const dark of [true, false, null]) {
    it(`${look.id}, ${scheme}, with a system that asks for ${dark === null ? 'nothing' : dark ? 'dark' : 'light'}`, () => {
      system(dark, dark === true);
      sent({ look: look.id, scheme, density: 'compact', layout: 'wide', font: 'system-serif', motion: 'system' });
      expect(firstFrame()).toMatchObject({ look: look.id, density: 'compact', layout: 'wide', font: 'system-serif', motion: dark === true ? 'calm' : 'lively' });
    });
  }

  it('shows the owner\'s theme in a browser that was never here', () => {
    sent({ own_theme: 'on', layout: 'centred' }, { theme: OWN });
    expect(firstFrame()).toMatchObject({ look: 'atlas', 'own-theme': OWN.id, layout: 'centred', ground: '#0a1018' });
  });

  it('lays a theme saved on this page under the stylesheets, where the next page has it', () => {
    const sheet = document.head.appendChild(document.createElement('style'));
    showOwnTheme(OWN);
    const own = document.getElementById('nerva-own-theme')!;
    expect(own.textContent).toBe(OWN.css);
    expect(own.compareDocumentPosition(sheet) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('takes a theme changed on another device over this browser\'s older copy', () => {
    localStorage.setItem(KEY, kept({ own_theme: 'on' }, { sequence: 4, theme: OWN }));
    sent({ own_theme: 'on' }, { sequence: 5, theme: NEWER });
    expect(firstFrame()).toMatchObject({ 'own-theme': NEWER.id, ground: '#141008' });
  });

  it('takes this browser\'s copy over an older page, as one opened without the hub is', () => {
    localStorage.setItem(KEY, kept({ own_theme: 'on', layout: 'wide' }, { sequence: 9, theme: NEWER }));
    sent({ own_theme: 'on' }, { sequence: 5, theme: OWN });
    expect(firstFrame()).toMatchObject({ 'own-theme': NEWER.id, layout: 'wide', ground: '#141008' });
  });

  it('takes a choice that was not sent yet over the page', () => {
    localStorage.setItem(KEY, kept({ look: 'console' }, { sequence: 5, unsent: true }));
    localStorage.setItem(`${KEY}:edit:1`, JSON.stringify({ time: 1, patch: { look: 'console' } }));
    sent({ look: 'briefing', scheme: 'light' });
    expect(runScript()).toMatchObject({ look: 'console' });
  });

  it('uses this browser\'s copy when the page carries nothing, or a hub without saved choices', () => {
    localStorage.setItem(KEY, kept({ look: 'threshold', scheme: 'light' }));
    expect(firstFrame()).toMatchObject({ look: 'threshold', scheme: 'light' });
    sent({}, { sequence: 0, configured: false });
    expect(firstFrame()).toMatchObject({ look: 'threshold', scheme: 'light' });
  });

  it('on a gateway follows that hub\'s copy, not the hub that sent the page', () => {
    sessionStorage.setItem('nerva.gateway', JSON.stringify({ id: 'gw_0123456789abcdef', label: 'Office' }));
    localStorage.setItem(`gw:gw_0123456789abcdef:${KEY}`, kept({ look: 'presence' }, { sequence: 1 }));
    sent({ look: 'briefing' }, { sequence: 40 });
    expect(runScript()).toMatchObject({ look: 'presence' });
  });

  it('leaves the page as it came when what it reads is damaged', () => {
    root().setAttribute('data-look', 'ledger');
    localStorage.setItem(KEY, '{"version":2,"paint":7');
    expect(runScript()).toMatchObject({ look: 'ledger' });
    localStorage.setItem(KEY, JSON.stringify({ version: 2, paint: { look: 'x" onload="alert(1)', scheme: 'dark', schemes: ['dark'], fallback: 'dark' } }));
    expect(runScript()).toMatchObject({ look: 'ledger' });
    vi.stubGlobal('matchMedia', undefined);
    sent({ look: 'briefing', scheme: 'system' });
    localStorage.clear();
    expect(firstFrame()).toMatchObject({ look: 'briefing', scheme: 'light' });
  });
});
