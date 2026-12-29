/**
 * The owner's own theme on the page, and the look the page starts in (H134).
 *
 * The hub judges a theme and builds its CSS (agents/core/owner_theme.py); here it is one style
 * element, `nerva-own-theme`, whose rules select on `data-own-theme`, the theme's id on <html>. A
 * theme lays colours, typefaces and corners over one of the looks: `data-look` is that look's, so
 * every rule written for it keeps working.
 */
import { themeById, type Scheme, type ThemeId, type ThemeInfo } from './registry';

/** `schemes`: those the theme is drawn in; a theme made for an editor (H212) has one. */
export interface OwnTheme { id: string; base: ThemeId; css: string; name: string; schemes?: readonly Scheme[] }

export interface KeptTheme { id: string; name: string; made: boolean }

/** What a first frame is drawn from, with nothing left to look up: index.html reads it from the
 *  hub's page or from the browser's copy. The hub writes the same shape (appearance_bootstrap.py). */
export interface Paint {
  look: ThemeId; own: string; schemes: readonly Scheme[]; fallback: Scheme;
  scheme: string; font: string; density: string; layout: string; motion: string;
}
type Preferences = Readonly<Partial<Record<string, string>>>;

// The hub's rules as sent, and this page's: a later theme, or the browser's newer copy of one.
const SENT = 'nerva-own-theme-sent';
const STYLE = 'nerva-own-theme';
const ID = /^[0-9a-f]{12}$/;

export function readOwnTheme(value: unknown): OwnTheme | null {
  const theme = value as Partial<OwnTheme> | null | undefined;
  if (!theme || typeof theme !== 'object' || typeof theme.id !== 'string' || !ID.test(theme.id) || typeof theme.css !== 'string') return null;
  const base = themeById(theme.base);
  if (base.id !== theme.base || base.family !== 'nerva') return null;
  const schemes = base.schemes.filter((scheme) => !Array.isArray(theme.schemes) || theme.schemes.includes(scheme));
  return { id: theme.id, base: base.id, css: theme.css, name: typeof theme.name === 'string' ? theme.name : '', schemes: schemes.length ? schemes : base.schemes };
}

/** The themes the hub keeps, from its answer; an older hub names only the one it shows. */
export function readKeptThemes(value: unknown, theme: OwnTheme | null): KeptTheme[] {
  if (!Array.isArray(value)) return theme ? [{ id: theme.id, name: theme.name, made: true }] : [];
  return value.filter((one) => one && typeof one.id === 'string' && ID.test(one.id))
    .map((one) => ({ id: one.id, name: typeof one.name === 'string' ? one.name : '', made: one.made === true }));
}

/** The owner's theme while it is chosen; null when a look is shown as it is. */
export function ownThemeInUse(preferences: Preferences, theme: OwnTheme | null | undefined): OwnTheme | null {
  return theme && preferences.own_theme === 'on' ? theme : null;
}

/** The look on screen: a shipped one, or the one under the owner's theme with that theme's own name and schemes. */
export function lookInUse(preferences: Preferences, theme: OwnTheme | null | undefined): ThemeInfo {
  const own = ownThemeInUse(preferences, theme);
  return own ? lookOf(own) : themeById(preferences.look);
}

export function lookOf(own: OwnTheme): ThemeInfo {
  const base = themeById(own.base), schemes = own.schemes ?? base.schemes;
  return { ...base, schemes, defaultScheme: schemes.includes(base.defaultScheme) ? base.defaultScheme : schemes[0], name: own.name ? { en: own.name, ro: own.name } : base.name };
}

export function paintOf(preferences: Preferences, theme: OwnTheme | null | undefined): Paint {
  const own = ownThemeInUse(preferences, theme);
  const look = lookInUse(preferences, theme);
  return {
    look: look.id, own: own?.id ?? '', schemes: look.schemes, fallback: look.defaultScheme,
    scheme: preferences.scheme || 'dark', font: preferences.font || 'theme', density: preferences.density || 'normal',
    layout: preferences.layout || 'standard', motion: preferences.motion || 'system',
  };
}

// "Install a theme…" of the command sheet asks here, because the page it opens may not be there yet, or may be open already.
export const INSTALL_ASKED = 'nerva:install-theme';
let installAsked = false;
export function askToInstallTheme(): void { installAsked = true; window.dispatchEvent(new Event(INSTALL_ASKED)); }
export function takeInstallAsked(): boolean { const was = installAsked; installAsked = false; return was; }

// "Reset the look…" of the sheet, in the same way: the page asks before anything changes (H617).
export const RESET_ASKED = 'nerva:reset-look';
let resetAsked = false;
export function askToReset(): void { resetAsked = true; window.dispatchEvent(new Event(RESET_ASKED)); }
export function takeResetAsked(): boolean { const was = resetAsked; resetAsked = false; return was; }

const rulesIn = (id: string): string | null => document.getElementById(id)?.textContent ?? null;

/** Puts the theme's rules in the page, before the attribute that turns them on. Rules of a theme
 *  that is not in use are left: they select on its id, so they change nothing. */
export function showOwnTheme(own: OwnTheme | null): void {
  if (!own || typeof document === 'undefined' || rulesIn(SENT) === own.css || rulesIn(STYLE) === own.css) return;
  let style = document.getElementById(STYLE);
  if (!style) {
    style = document.createElement('style');
    style.id = STYLE;
    document.head.prepend(style);   // under the stylesheets, like the hub's: the owner's Typeface choice stays above it
  }
  style.textContent = own.css;
}

/** The choices the hub wrote into this page; null for a page without them. */
export function firstLook(): { configured: boolean; sequence: unknown; preferences: unknown; theme: OwnTheme | null } | null {
  try {
    const sent = JSON.parse(document.querySelector<HTMLMetaElement>('meta[name="nerva-appearance"]')!.content);
    return { configured: sent.configured === true, sequence: sent.sequence, preferences: sent.preferences,
      theme: sent.theme ? readOwnTheme({ ...sent.theme, css: rulesIn(SENT) }) : null };
  } catch { return null; }
}
