import React, { useEffect, useRef, useState } from 'react';
import { apiFetchOnce } from '../api/client';
import { navigatePage } from '../hud-routing';
import { defineStrings, pick, type Lang } from './strings';

export type Profile = { name: string; origin: string | null };
export type Profiles = { active: string; profiles: Profile[]; truncated: boolean };

export const PROFILE_NAME = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const ORIGIN = /^http:\/\/nerva-[0-9a-f]{32}\.localhost:([1-9][0-9]{0,4})$/;
const DESTINATIONS = [
  { path: '/v2/chat', en: 'Chat', ro: 'Chat' },
  { path: '/v2/console/sessions', en: 'Sessions', ro: 'Sesiuni' },
  { path: '/v2/console/skills', en: 'Skills', ro: 'Abilități' },
  { path: '/v2/jobs', en: 'Jobs', ro: 'Sarcini' },
] as const;

const STRINGS = defineStrings({
  en: { open: 'Profiles', close: 'Close profiles', title: 'Local profiles', current: 'Current',
    unavailable: 'Unavailable', refresh: 'Refresh profiles', loading: 'Loading profiles…',
    denied: 'Profile list denied. Sign in as owner or check the admin token.',
    error: 'Could not load profiles. Refresh to try again.', empty: 'No profiles reported.',
    demo: 'Profiles are unavailable in demo mode.',
    truncated: 'Only some profiles were returned.', separate: 'Each link opens that profile in a separate tab. Sign in there separately if asked.',
    start: 'If this named profile is stopped, run this from the Nerva checkout:',
    port: 'Choose a free port. Normal startup can resume scheduled jobs. For recovery, add --safe-mode to skip owner jobs and customizations.',
    addresses: 'Selectable addresses', manage: 'Manage jobs, skills and sessions of every profile',
  },
  ro: { open: 'Profiluri', close: 'Închide profilurile', title: 'Profiluri locale', current: 'Curent',
    unavailable: 'Indisponibil', refresh: 'Actualizează profilurile', loading: 'Se încarcă profilurile…',
    denied: 'Lista profilurilor a fost refuzată. Autentifică-te ca proprietar sau verifică tokenul de administrator.',
    error: 'Profilurile nu au putut fi încărcate. Încearcă din nou.', empty: 'Nu au fost raportate profiluri.',
    demo: 'Profilurile nu sunt disponibile în modul demonstrativ.',
    truncated: 'Au fost returnate doar unele profiluri.', separate: 'Fiecare legătură deschide profilul într-o filă separată. Autentifică-te acolo separat dacă ți se cere.',
    start: 'Dacă acest profil este oprit, rulează din directorul Nerva:',
    port: 'Alege un port liber. Pornirea normală poate relua sarcinile programate. Pentru recuperare, adaugă --safe-mode ca să pornești fără sarcinile și personalizările tale.',
    addresses: 'Adrese selectabile', manage: 'Gestionează sarcinile, abilitățile și sesiunile fiecărui profil',
  },
});

export function profileOrigin(origin: unknown): origin is string {
  if (typeof origin !== 'string') return false;
  const match = ORIGIN.exec(origin);
  return !!match && Number(match[1]) <= 65535;
}

export function validProfiles(value: unknown): value is Profiles {
  if (!value || typeof value !== 'object') return false;
  const body = value as Partial<Profiles>;
  return typeof body.active === 'string' && PROFILE_NAME.test(body.active) && typeof body.truncated === 'boolean'
    && Array.isArray(body.profiles) && body.profiles.every((p) => p && typeof p.name === 'string'
      && PROFILE_NAME.test(p.name) && (p.origin === null || profileOrigin(p.origin)));
}

export function ProfilePicker({ lang, demo }: { lang: Lang; demo: boolean }) {
  const s = pick(STRINGS, lang);
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Profiles | null>(null);
  const [state, setState] = useState<'idle' | 'loading' | 'denied' | 'error'>('idle');
  const sequence = useRef(0);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  const refresh = async () => {
    const request = ++sequence.current;
    setData(null);
    setState('loading');
    try {
      const response = await apiFetchOnce('/api/admin/local-profiles', { admin: true });
      if (!response.ok) throw Object.assign(new Error('Profile list denied'), { status: response.status });
      const body: unknown = await response.json();
      if (!validProfiles(body)) throw new Error('Invalid profile list');
      if (request === sequence.current) { setData(body); setState('idle'); }
    } catch (error) {
      if (request === sequence.current) {
        setData(null);
        setState([401, 403].includes((error as { status?: number }).status ?? 0) ? 'denied' : 'error');
      }
    }
  };
  const close = () => { sequence.current++; setOpen(false); setData(null); setState('idle'); };
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) close(); };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [open]);

  return <div ref={root} className="n-profile-picker" onKeyDown={(event) => { if (event.key === 'Escape' && open) { close(); trigger.current?.focus(); } }}>
    <button ref={trigger} type="button" className="n-masthead__tool n-profile-picker__trigger" aria-expanded={open}
      aria-controls="n-profile-picker-panel" onClick={() => { if (open) close(); else { setOpen(true); if (!demo) void refresh(); } }}>
      {s.open}
    </button>
    {open && <section id="n-profile-picker-panel" className="n-profile-picker__panel" aria-label={s.title}>
      <div className="n-profile-picker__heading"><strong>{s.title}</strong>
        <button type="button" onClick={() => { close(); trigger.current?.focus(); }} aria-label={s.close}>×</button></div>
      <button type="button" onClick={() => { close(); navigatePage('/v2/console/profiles'); }}>{s.manage}</button>
      {demo ? <p>{s.demo}</p> : <>
        <button type="button" onClick={() => void refresh()} disabled={state === 'loading'}>{s.refresh}</button>
        {state === 'loading' && <p role="status">{s.loading}</p>}
        {state === 'denied' && <p role="alert">{s.denied}</p>}
        {state === 'error' && <p role="alert">{s.error}</p>}
        {data && <>
          {data.profiles.length === 0 && <p>{s.empty}</p>}
          {data.profiles.map((profile) => <div className="n-profile-picker__row" key={profile.name}>
            <strong>{profile.name}</strong> <span>{profile.name === data.active ? s.current : profile.origin === null ? s.unavailable : ''}</span>
            {profile.origin && <nav aria-label={`${profile.name} ${s.title}`}>
              {DESTINATIONS.map((destination) => <a key={destination.path} href={`${profile.origin}${destination.path}`}
                target="_blank" rel="noopener noreferrer">{lang === 'ro' ? destination.ro : destination.en}</a>)}
            </nav>}
            {profile.origin && <details><summary>{s.addresses}</summary>
              {DESTINATIONS.map((destination) => <code key={destination.path}>{profile.origin}{destination.path}</code>)}
            </details>}
            {profile.origin === null && profile.name !== 'default' && <p>{s.start}<br />
              <code>python scripts/nerva.py profile start {profile.name} --port 8123</code><br />{s.port}</p>}
          </div>)}
          {data.truncated && <p>{s.truncated}</p>}
          <p>{s.separate}</p>
        </>}
      </>}
    </section>}
  </div>;
}
