/**
 * The owner's own theme on the page, and the look the page starts in (H134).
 *
 * The hub judges a theme and builds its CSS (agents/core/owner_theme.py); here it is one style
 * element, `nerva-own-theme`, whose rules select on `data-own-theme`, the theme's id on <html>. A
 * theme lays colours, typefaces and corners over one of the looks: `data-look` is that look's, so
 * every rule written for it keeps working.
 */
import { themeById, type Scheme, type ThemeId } from './registry';

export interface OwnTheme { id: string; base: ThemeId; css: string; name: string }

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
  return { id: theme.id, base: base.id, css: theme.css, name: typeof theme.name === 'string' ? theme.name : '' };
}

/** The owner's theme while it is chosen; null when a look is shown as it is. */
export function ownThemeInUse(preferences: Preferences, theme: OwnTheme | null | undefined): OwnTheme | null {
  return theme && preferences.own_theme === 'on' ? theme : null;
}

export function paintOf(preferences: Preferences, theme: OwnTheme | null | undefined): Paint {
  const own = ownThemeInUse(preferences, theme);
  const look = themeById(own?.base ?? preferences.look);
  return {
    look: look.id, own: own?.id ?? '', schemes: look.schemes, fallback: look.defaultScheme,
    scheme: preferences.scheme || 'dark', font: preferences.font || 'theme', density: preferences.density || 'normal',
    layout: preferences.layout || 'standard', motion: preferences.motion || 'system',
  };
}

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
