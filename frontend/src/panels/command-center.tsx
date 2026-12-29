/* H190 — the Command Center: one page for the sessions, the system, the usage and the upkeep of
   this hub. Each section shows the panels that own those things (they keep their own pages too),
   so there is one of each and nothing is copied. Only the open section is mounted and only it
   reads from the hub; what is looked at rarely stays closed until it is asked for.

   The address names the section (#section=usage), so a link, a reload and Back return to it.
   The page opens on System, whose first card is the first-run one: whether Nerva is installed,
   has a model and what is left to set up. */
import React, { useId, useRef, useState } from 'react';
import { openHudHref, pageHref, navigatePage, useNamedValue } from '../hud-routing';
import { inTwo, useRomanian } from '../page-lang';
import { MaintenanceSection, type ToolId } from './maintenance';

type Two = { en: string; ro: string };
export const SECTIONS = [
  { id: 'sessions', en: 'Sessions', ro: 'Sesiuni' },
  { id: 'system', en: 'System', ro: 'Sistem' },
  { id: 'usage', en: 'Usage', ro: 'Utilizare' },
  { id: 'maintenance', en: 'Maintenance', ro: 'Întreținere' },
] as const;
type SectionId = typeof SECTIONS[number]['id'];
/** A part of a section that is read only when opened. `page` is where it also lives by itself. */
export type Part = { name: Two; page: string; Panel: React.ComponentType };
export type Contents = { sessions: Section; system: Section; usage: Section; tools: Record<ToolId, React.ComponentType> };
type Section = { first: React.ComponentType[]; more: Part[] };

function More({ part }: { part: Part }) {
  const t = inTwo(useRomanian());
  const id = useId();
  const [open, setOpen] = useState(false);
  const path = `/v2/console/${part.page}`;
  const name = t(part.name.en, part.name.ro);
  return <section aria-label={name} style={{ marginBottom: 'var(--gap)' }}>
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: open ? 'var(--n-s-2)' : 0 }}>
      <button className="tool-btn" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}>
        <span aria-hidden="true">{open ? '▾' : '▸'}</span> {name}</button>
      <a className="n-link" style={{ marginLeft: 'auto' }} href={pageHref(path)} aria-label={t(`${name}: own page`, `${name}: pagina proprie`)}
        onClick={(ev) => { if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return; ev.preventDefault(); navigatePage(path); }}>{t('own page', 'pagina proprie')} →</a>
    </div>
    {open && <div id={id}><part.Panel /></div>}
  </section>;
}

export function CommandCenterSections({ contents }: { contents: Contents }) {
  const t = inTwo(useRomanian());
  const base = useId();
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const asked = useNamedValue('section');
  const at = Math.max(0, SECTIONS.findIndex((s) => s.id === (SECTIONS.some((x) => x.id === asked) ? asked : 'system')));
  const here: SectionId = SECTIONS[at].id;
  const go = (i: number) => openHudHref(`${window.location.pathname}${window.location.search}#section=${SECTIONS[i].id}`);
  const onKey = (ev: React.KeyboardEvent) => {
    const to = ({ ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: SECTIONS.length - 1 } as Record<string, number>)[ev.key];
    if (to === undefined) return;
    ev.preventDefault();
    const next = (to + SECTIONS.length) % SECTIONS.length;
    go(next);
    tabs.current[next]?.focus();
  };
  const section = here === 'maintenance' ? null : contents[here];
  return <>
    <div className="n-seg" role="tablist" aria-label={t('Command Center sections', 'Secțiunile centrului de comandă')} onKeyDown={onKey}
      style={{ marginBottom: 'var(--gap)', maxWidth: '100%', overflowX: 'auto' }}>
      {SECTIONS.map((s, i) => <button key={s.id} type="button" role="tab" id={`${base}-${s.id}`} ref={(el) => { tabs.current[i] = el; }}
        aria-selected={i === at} aria-controls={i === at ? `${base}-panel` : undefined} tabIndex={i === at ? 0 : -1} onClick={() => go(i)}>{t(s.en, s.ro)}</button>)}
    </div>
    <div role="tabpanel" id={`${base}-panel`} key={here} aria-labelledby={`${base}-${here}`} data-section={here}>
      {section ? <>
        {section.first.map((Panel, i) => <Panel key={i} />)}
        {section.more.map((part) => <More key={part.page} part={part} />)}
      </> : <MaintenanceSection tools={contents.tools} />}
    </div>
  </>;
}
