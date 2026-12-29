import React, { useEffect, useRef, useState } from 'react';
import type { components } from '../api/schema.gen';
import { apiFetchOnce } from '../api/client';
import type { HubSnapshot } from '../signals/types';
import { Disclosure } from './kit/Disclosure';
import { RUNFOOT_STRINGS } from './frame-strings';
import { defineCatalog, fmt, pick, type Lang } from './strings';
import { hubReading } from './types';

type Starter = 'desktop' | 'service' | 'container' | 'terminal';
type Runtime = Pick<components['schemas']['RuntimeIdentity'],
  'startup_revision' | 'checkout_revision' | 'hud_entry' | 'profile' | 'scope'> &
  { port: number | null; pid: number | null; startedBy: Starter | null; manager: string | null };

const revision = (value: unknown) => typeof value === 'string' && /^[a-f0-9]{12}$/.test(value) ? value : null;
const entry = (value: unknown) => typeof value === 'string' && /^index-[a-zA-Z0-9_-]+\.js$/.test(value) ? value : null;
const profile = (value: unknown) => typeof value === 'string' &&
  /^[a-z0-9][a-z0-9_-]{0,31}$/.test(value) ? value : null;
const model = (value: unknown) => typeof value === 'string' &&
  /^[a-zA-Z0-9_.@:-]+(?:\/[a-zA-Z0-9_.@:-]+)?$/.test(value) && !/^[a-zA-Z]:\//.test(value) && value.length <= 120 ? value : null;

const positive = (value: unknown, most: number) => typeof value === 'number' && Number.isInteger(value) &&
  value > 0 && value <= most ? value : null;
const STARTERS: readonly unknown[] = ['desktop', 'service', 'container', 'terminal'];
const MANAGERS: readonly unknown[] = ['systemd', 'launchd', 's6', 'nssm', 'task-scheduler'];

function readRuntime(value: unknown): Runtime {
  const d = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return { startup_revision: revision(d.startup_revision), checkout_revision: revision(d.checkout_revision),
    hud_entry: entry(d.hud_entry), profile: profile(d.profile),
    scope: d.scope === 'named' || d.scope === 'custom' || d.scope === 'default' ? d.scope : null,
    port: positive(d.port, 65535), pid: positive(d.pid, 2 ** 32),
    startedBy: STARTERS.includes(d.started_by) ? d.started_by as Starter : null,
    manager: MANAGERS.includes(d.service_manager) ? d.service_manager as string : null };
}

/** The entry file this page runs (its version of the interface); null outside a built page. */
export function loadedEntry(): string | null {
  for (const script of document.querySelectorAll<HTMLScriptElement>('script[type="module"][src]')) {
    const url = URL.parse(script.src, document.baseURI);
    if (!url || url.origin !== window.location.origin) continue;
    const name = url.pathname.match(/\/assets\/(index-[a-zA-Z0-9_-]+\.js)$/)?.[1];
    if (name) return name;
  }
  return null;
}

export const RUNTIME_STRINGS = defineCatalog({
  en: {
    title: 'Runtime details', checking: 'Checking versions…', unavailable: 'Runtime details unavailable. Check sign-in or connection, then return here. Keep this tab and your draft.',
    offline: 'Backend offline. Start or reconnect the backend, then return here. Keep this tab and your draft.',
    loaded: 'Loaded UI', served: 'Served UI', startup: 'Backend startup revision', checkout: 'On-disk revision',
    profile: 'Data profile', scope: 'Profile scope', backend: 'Configured backend', configured: 'Configured model',
    model: 'Loaded model', trust: 'Trust posture', strict: 'Strict local mode on', flexible: 'Strict local mode not reported enabled',
    trustUnknown: 'Unknown', caveat: 'Each turn may select a provider. Cloud use depends on consent and routing policy.',
    restart: 'On-disk code differs from the running backend. Restart the backend when ready.',
    reload: 'The served UI differs from the loaded UI. Finish or copy your draft, then reload this tab when ready.',
    demo: 'Demo sample — live runtime details are not read.', unknown: 'Unknown',
    port: 'Port', process: 'Process', owner: 'Started by',
    owners: { desktop: 'Desktop app', service: 'Service', container: 'Container', terminal: 'Terminal' },
    scopes: { named: 'Named profile', custom: 'Custom profile', default: 'Default profile' }, mismatch: 'Versions differ',
  },
  ro: {
    title: 'Detalii despre rulare', checking: 'Se verifică versiunea…', unavailable: 'Detaliile rulării sunt indisponibile. Verifică autentificarea sau conexiunea, apoi revino aici. Păstrează această filă și ciorna.',
    offline: 'Backend deconectat. Pornește sau reconectează backendul, apoi revino aici. Păstrează această filă și ciorna.',
    loaded: 'Interfață încărcată', served: 'Interfață disponibilă', startup: 'Versiune la pornire', checkout: 'Cod pe disc',
    profile: 'Profil de date', scope: 'Tip de profil', backend: 'Furnizor configurat', configured: 'Model configurat',
    model: 'Model încărcat', trust: 'Trimiterea datelor', strict: 'Mod strict local activ', flexible: 'Modul strict local nu este raportat ca activ',
    trustUnknown: 'Necunoscută', caveat: 'Verifică furnizorul ales pentru fiecare mesaj. Trimiterea în cloud depinde de permisiuni și de regulile de rutare.',
    restart: 'Codul de pe disc diferă de cel pornit. Repornește backendul când ești pregătit.',
    reload: 'Interfața disponibilă diferă de cea încărcată. Termină sau copiază ciorna, apoi reîncarcă fila când ești pregătit.',
    demo: 'Exemplu demo — detaliile live nu sunt citite.', unknown: 'Necunoscut',
    port: 'Port', process: 'Proces', owner: 'Pornit de',
    owners: { desktop: 'Aplicația desktop', service: 'Serviciu', container: 'Container', terminal: 'Terminal' },
    scopes: { named: 'Profil separat', custom: 'Profil personalizat', default: 'Profil implicit' }, mismatch: 'Versiuni diferite',
  },
});

export function RuntimeDetails({ hub, lang, demo }: { hub: HubSnapshot; lang: Lang; demo: boolean }) {
  const [runtime, setRuntime] = useState<Runtime | null>(null);
  const [state, setState] = useState<'checking' | 'ready' | 'unavailable'>('checking');
  // A person who opens the panel asks about now: a reading of up to a minute ago would still say
  // that nothing differs right after an update. Only the reads nobody asked for are held apart.
  const readNow = useRef<() => void>(() => undefined);
  const words = pick(RUNTIME_STRINGS, lang);

  useEffect(() => {
    if (demo || !hub.serverUp) { setRuntime(null); setState('checking'); return; }
    let active = true;
    let busy = false;
    let last = -Infinity;
    const read = async (apart: number) => {
      if (!active || busy || Date.now() - last < apart || document.visibilityState === 'hidden') return;
      busy = true;
      last = Date.now();
      try {
        const response = await apiFetchOnce('/api/status/runtime', { signal: AbortSignal.timeout(10_000) });
        if (!response.ok) throw new Error('Runtime unavailable');
        const answer = await response.json();
        if (active) { setRuntime(readRuntime(answer)); setState('ready'); }
      } catch {
        if (active) { setRuntime(null); setState('unavailable'); }
      } finally { busy = false; }
    };
    const refresh = () => void read(30_000);
    readNow.current = () => void read(0);
    refresh();
    const timer = window.setInterval(refresh, 60_000);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => { active = false; readNow.current = () => undefined; window.clearInterval(timer); window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh); };
  }, [demo, hub.serverUp]);

  const loaded = demo ? null : loadedEntry();
  const statusCurrent = hubReading(hub).state === 'live' && hub.serverUp;
  const uiMismatch = hub.serverUp && state === 'ready' && loaded && runtime?.hud_entry && loaded !== runtime.hud_entry;
  const backendMismatch = hub.serverUp && state === 'ready' && runtime?.startup_revision && runtime.checkout_revision &&
    runtime.startup_revision !== runtime.checkout_revision;
  const label = demo || !hub.chrome.version ? pick(RUNFOOT_STRINGS, lang).product
    : fmt(pick(RUNFOOT_STRINGS, lang).version, { version: hub.chrome.version });
  const known = (value: string | null | undefined) => value || words.unknown;
  const active = !demo && hub.serverUp && state === 'ready' ? runtime?.profile : null;
  const differs = !!(uiMismatch || backendMismatch);
  // The accessible name starts with the words the button shows (WCAG 2.5.3 Label in Name), so a
  // voice command that reads the footer finds it; what the button opens follows.
  const shown = `${active ? `${active} · ` : ''}${label}${differs ? ` ⚠ ${words.mismatch}` : ''}`;
  return <Disclosure align="end" contain onOpenChange={open => { if (open) readNow.current(); }} className="n-runfoot__runtime" buttonClassName="n-runfoot__runtime-button"
    panelClassName="n-runfoot__runtime-panel" ariaLabel={`${shown}, ${words.title}${active ? `, ${words.profile} ${active}` : ''}`} label={<span>
      {active && <><strong className="n-runfoot__profile" title={active}>{active}</strong> · </>}
      {demo || !hub.chrome.version ? label : <span data-chrome="version">{label}</span>}
      {differs && <span className="n-runfoot__runtime-alert" role="status" aria-label={words.mismatch}> ⚠ {words.mismatch}</span>}
    </span>}>
    <strong>{words.title}</strong>
    {demo ? <p>{words.demo}</p> : <>
      {hub.state === 'offline' || !hub.serverUp ? <p>{words.offline}</p> : state === 'unavailable' ? <p>{words.unavailable}</p>
        : state === 'checking' ? <p>{words.checking}</p> : null}
      <dl>
        <dt>{words.loaded}</dt><dd>{known(loaded)}</dd>
        <dt>{words.served}</dt><dd>{known(state === 'ready' ? runtime?.hud_entry : null)}</dd>
        <dt>{words.startup}</dt><dd>{known(state === 'ready' ? runtime?.startup_revision : null)}</dd>
        <dt>{words.checkout}</dt><dd>{known(state === 'ready' ? runtime?.checkout_revision : null)}</dd>
        <dt>{words.profile}</dt><dd>{known(state === 'ready' ? runtime?.profile : null)}</dd>
        <dt>{words.scope}</dt><dd>{state === 'ready' && runtime?.scope ? words.scopes[runtime.scope] : words.unknown}</dd>
        <dt>{words.port}</dt><dd>{known(state === 'ready' && runtime?.port ? String(runtime.port) : null)}</dd>
        <dt>{words.process}</dt><dd>{known(state === 'ready' && runtime?.pid ? String(runtime.pid) : null)}</dd>
        <dt>{words.owner}</dt><dd>{state === 'ready' && runtime?.startedBy
          ? words.owners[runtime.startedBy] + (runtime.manager ? ` (${runtime.manager})` : '') : words.unknown}</dd>
        <dt>{words.backend}</dt><dd>{known(statusCurrent ? model(hub.backend) : null)}</dd>
        <dt>{words.configured}</dt><dd>{known(statusCurrent ? model(hub.configuredModel) : null)}</dd>
        <dt>{words.model}</dt><dd>{known(statusCurrent && hub.llm.state === 'ready' ? model(hub.llm.model) : null)}</dd>
        <dt>{words.trust}</dt><dd>{statusCurrent && hub.trust ? (hub.trust.strictLocal ? words.strict : words.flexible) : words.trustUnknown}</dd>
      </dl>
      {backendMismatch && <p className="n-runfoot__runtime-alert-text">{words.restart}</p>}
      {uiMismatch && <p className="n-runfoot__runtime-alert-text">{words.reload}</p>}
      <p className="n-runfoot__detail">{words.caveat}</p>
    </>}
  </Disclosure>;
}
