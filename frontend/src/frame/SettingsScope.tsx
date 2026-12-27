/* H203 — "Applies to": the profile an edit changes, above everything on the page that edits.
   The frame draws it once for every page, so there is no list of pages to keep; Glance and the
   floating window, which have no frame, draw it themselves, since the command sheet, an agent's
   file and a slash command change settings there too. It is hidden while this installation has
   one profile. While the name is being read it says that, and the writes wait (api/client.ts).
   When it cannot be read it says so: silence would read as "one". A page that is not signed in
   can change nothing and shows no line; it asks again once it has a token.
   The other profiles link to the same page of their own hub when they run; an edit never
   crosses from one hub to another. What it shows is also what every write names to the hub. */
import React, { useEffect, useState } from 'react';
import { TOKEN_CHANGED, apiFetchOnce, readingEditedProfile, setEditedProfile } from '../api/client';
import { titleProfile } from '../hud-routing';
import type { FrameProps } from './types';
import { PROFILE_NAME, profileOrigin } from './ProfilePicker';
import { defineStrings, pick, type Lang } from './strings';

const TTL_MS = 30_000;
/** Set while the last answer was "one profile": the next load does not flash the reading line. */
const ALONE_KEY = 'hud.one_profile';
function wasAlone(): boolean { try { return localStorage.getItem(ALONE_KEY) === '1'; } catch { return false; } }
function keepAlone(alone: boolean): void {
  try { alone ? localStorage.setItem(ALONE_KEY, '1') : localStorage.removeItem(ALONE_KEY); } catch { /* ignore */ }
}

const STRINGS = defineStrings({
  en: { applies: 'Applies to', reading: 'reading which profile this is…', unknown: 'could not read which profile this hub runs. Reload the page.',
    others: 'Not changed here', open: 'Open this page in profile {name}', stopped: 'not running',
    unlisted: 'The other profiles could not be listed.',
    update: 'A restart is this profile\'s own. An update changes the program for every profile.',
    chosen: 'On this page, changes go to the profile you choose below.' },
  ro: { applies: 'Se aplică la', reading: 'se citește ce profil este…', unknown: 'nu s-a putut citi ce profil rulează. Reîncarcă pagina.',
    others: 'Nu se schimbă aici', open: 'Deschide această pagină în profilul {name}', stopped: 'oprit',
    unlisted: 'Celelalte profiluri nu au putut fi listate.',
    update: 'Repornirea este doar a acestui profil. O actualizare schimbă programul pentru toate profilurile.',
    chosen: 'Pe această pagină, modificările se fac în profilul ales mai jos.' },
});

/** `several`: null when the hub could not list them. `others` is for the owner only. */
type Scope = { profile: string; several: boolean | null; others: string[]; origins: Record<string, string> };
type Known = Scope | 'unknown' | 'signed out';

let cached: { at: number; value: Promise<Known> } | null = null;
/** For tests: the next page asks again. */
export function forgetScope(): void { cached = null; setEditedProfile(''); titleProfile(''); }

async function readJson(path: string): Promise<any> {
  const response = await apiFetchOnce(path, { admin: true, signal: AbortSignal.timeout(10_000) });
  if (!response.ok) throw Object.assign(new Error('scope unavailable'), { status: response.status });
  return response.json();
}

async function readScope(): Promise<Known> {
  let body: any;
  try { body = await readJson('/api/profile-scope'); } catch (error) {
    return [401, 403].includes((error as { status?: number }).status ?? 0) ? 'signed out' : 'unknown';
  }
  if (typeof body?.profile !== 'string' || !PROFILE_NAME.test(body.profile)) return 'unknown';
  const profile: string = body.profile;
  const several = typeof body.others === 'boolean' ? body.others : null;
  const names: string[] = Array.isArray(body.profiles)
    ? body.profiles.filter((n: unknown) => typeof n === 'string' && PROFILE_NAME.test(n)) : [];
  setEditedProfile(profile);
  keepAlone(several === false);
  titleProfile(several === false ? '' : profile);
  return { profile, several, others: names.filter((n) => n !== profile), origins: {} };
}

/** The last answer, or a new question once it is old or said nothing. */
function askScope(): Promise<Known> {
  if (!cached || Date.now() - cached.at > TTL_MS) {
    const entry = { at: Date.now(), value: readScope() };
    cached = entry;
    readingEditedProfile(entry.value);
    // an answer that says nothing is not kept: the next page asks again
    void entry.value.then((value) => { if (typeof value === 'string' && cached === entry) cached = null; });
  }
  return cached.value;
}

/** The addresses of the profiles that run now. Best effort: a remote browser may not ask. */
async function readOrigins(): Promise<Record<string, string>> {
  try {
    const body = await readJson('/api/admin/local-profiles');
    const rows = Array.isArray(body?.profiles) ? body.profiles : [];
    return Object.fromEntries(rows.filter((r: any) => typeof r?.name === 'string' && profileOrigin(r.origin))
      .map((r: any) => [r.name, r.origin]));
  } catch { return {}; }
}

export function SettingsScope({ lang, demo = false, route }: { lang: Lang; demo?: boolean; route: FrameProps['route'] }) {
  const s = pick(STRINGS, lang);
  const [known, setKnown] = useState<Known | null>(null);
  const [asked, askAgain] = useState(0);
  useEffect(() => {
    if (demo) return undefined;
    // Asked at once: the write that prompted for the token is sent again right after this.
    const changed = () => { cached = null; void askScope(); askAgain((n) => n + 1); };
    window.addEventListener(TOKEN_CHANGED, changed);
    return () => window.removeEventListener(TOKEN_CHANGED, changed);
  }, [demo]);
  useEffect(() => {
    if (demo) return undefined;
    let active = true;
    void askScope().then(async (value) => {
      if (!active) return;
      setKnown(value);
      if (typeof value === 'string' || !value.others.length) return;
      const origins = await readOrigins();
      if (active) setKnown({ ...value, origins });
    });
    return () => { active = false; };
  }, [demo, route.path, asked]);
  if (demo) return null;
  if (!known) return wasAlone() ? null : <p className="n-scope" role="status" data-scope="reading"><strong>{s.applies}:</strong> {s.reading}</p>;
  if (known === 'signed out') return null;
  if (known === 'unknown') return <p className="n-scope" role="status" data-scope="unknown"><strong>{s.applies}:</strong> {s.unknown}</p>;
  if (known.several === false) return null;
  const page = window.location.pathname;
  // The Profiles screen changes the others too (panels/profiles.tsx): "not changed here" would be false.
  const chooses = route.panel === 'profiles';
  return (
    <div className="n-scope" role="group" aria-label={`${s.applies}: ${known.profile}`} data-scope={known.profile}>
      <span>{s.applies}</span> <strong className="n-scope__chip n-scope__chip--current">{known.profile}</strong>
      {chooses && <span className="n-scope__others">{s.chosen}</span>}
      {!chooses && known.others.length > 0 && <>
        <span className="n-scope__others">{s.others}</span>
        {known.others.map((name) => known.origins[name]
          ? <a key={name} className="n-scope__chip" href={`${known.origins[name]}${page}`} target="_blank" rel="noopener noreferrer"
              title={s.open.replace('{name}', name)}>{name}</a>
          : <span key={name} className="n-scope__chip" title={s.stopped}>{name}</span>)}
      </>}
      {known.several === null && <span className="n-scope__others">{s.unlisted}</span>}
      {route.panel === 'restart-update' && <span className="n-scope__others">{s.update}</span>}
    </div>
  );
}
