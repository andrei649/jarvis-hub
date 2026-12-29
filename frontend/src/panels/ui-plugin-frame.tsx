/* H211 — the box a UI plugin is shown in, and everything that is said through its wall.

   The hub seals the frame (agents/core/ui_plugins/frame.py): an origin that is nobody's, no network, no
   storage, no way out of its own page. What is left is one MessageChannel, and this module is its other
   end. A plugin may say two things: "read" a fact and "navigate" to a page. The answer to a read is a
   value of the closed list the owner approved; a navigate only draws a question here, outside the frame.
   There is no other message, so no plugin can reach a decision, a chat, a file, a setting or a route.

   The bar above the frame is drawn here and says whose box it is. A plugin can draw anything inside, so
   the bar also says that nothing in it is a decision of Nerva. The keyboard stays with the owner: the
   frame is inert until they turn to it, and a plugin that takes the focus by itself is stopped. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { appUrl, basePath, goesToGateway } from '../base-path';
import { navigatePage } from '../hud-routing';
import { pageLabel } from '../nav/contents-model';
import { pageForPanel, type PageEntry } from '../nav/areas';
import { pathOf } from '../nav/routes';
import { inTwo, pageIsRomanian, useRomanian } from '../page-lang';
import { refusalReason } from '../panel-kit';

export type Plugin = {
  id: string; name: string; version: string; description?: string; package_sha256: string; source: { kind: string; repo?: string; commit?: string; folder?: string };
  source_url: string; enabled: boolean; permissions: { id: string; what: string; on: boolean; kind: string }[];
};
type Port = Pick<MessagePort, 'postMessage'>;

export const FLOOD = { messages: 120, ms: 10_000 };
const COLORS = { background: '--n-bg', panel: '--n-sheet', text: '--n-text', muted: '--n-text-2', line: '--n-rule-field', accent: '--n-accent-text' };
const PAGE = /^[a-z][a-z0-9-]{0,63}$/;

export function pageLook(): { scheme: 'light' | 'dark'; colors: Record<string, string> } {
  const root = document.documentElement, style = getComputedStyle(root), colors: Record<string, string> = {};
  for (const [name, variable] of Object.entries(COLORS)) colors[name] = style.getPropertyValue(variable).trim().slice(0, 200);
  return { scheme: root.getAttribute('data-scheme') === 'light' ? 'light' : 'dark', colors };
}

const LOCAL: Record<string, () => unknown> = { theme: pageLook, language: () => (pageIsRomanian() ? 'ro' : 'en') };

/** Nerva's end of the channel. A message that is not one of the two is answered with a refusal; too many
 *  of them, whatever they say, stop the frame. */
export class PluginHost {
  private times: number[] = [];
  private ended = false;
  constructor(private port: Port, private plugin: string, private granted: ReadonlySet<string>,
    private navigate: (page: PageEntry) => Promise<boolean>, private stop: (reason: 'flood') => void) {}

  end(): void { this.ended = true; }

  /** The look or the language changed (and once at the start), for a plugin that may read it. */
  tell(name: 'theme' | 'language'): void {
    if (!this.ended && this.granted.has(name)) this.port.postMessage({ changed: name, value: LOCAL[name]() });
  }

  async hear(data: unknown): Promise<void> {
    if (this.ended) return;
    const now = Date.now();
    this.times = [...this.times.filter((at) => now - at < FLOOD.ms), now];
    if (this.times.length > FLOOD.messages) { this.end(); this.stop('flood'); return; }
    const message = data !== null && typeof data === 'object' && Object.getPrototypeOf(data) === Object.prototype
      ? data as Record<string, unknown> : null;
    const id = message?.id;
    if (!message || !Number.isSafeInteger(id)) return;
    let answer: { ok: true; value: unknown } | { ok: false; error: string };
    try {
      answer = { ok: true, value: await this.answer(message) };
    } catch (error) {
      answer = { ok: false, error: error instanceof Refusal ? error.message : 'no answer' };
    }
    if (!this.ended) this.port.postMessage({ id, ...answer });
  }

  private async answer(message: Record<string, unknown>): Promise<unknown> {
    const { call, name, page } = message;
    if (call === 'read') {
      if (typeof name !== 'string' || !this.granted.has(name)) throw new Refusal('not allowed');
      if (name === 'theme' || name === 'language') return LOCAL[name]();
      const said = await apiGet<{ value: unknown }>(`/api/ui-plugins/${this.plugin}/read/${encodeURIComponent(name)}`, { admin: true });
      return said.value;
    }
    if (call === 'navigate') {
      if (!this.granted.has('navigate')) throw new Refusal('not allowed');
      const entry = typeof page === 'string' && PAGE.test(page) ? pageForPanel(page) : null;
      if (!entry) throw new Refusal('no such page');
      return this.navigate(entry);
    }
    throw new Refusal('not a call of this version');
  }
}
class Refusal extends Error {}

/** Who has the keyboard. The frame is inert, so no click or Tab gets into it, until the owner clicks the box
 *  or presses the button for it; it is inert again as soon as they turn to anything else on the page. The
 *  browser lets a script in a frame that was used before take the focus even so: that gives the focus
 *  back at once, and `stolen` ends the plugin. */
export function guardFocus(frame: HTMLIFrameElement, box: HTMLElement, tell: (inside: boolean) => void,
  stolen: () => void): { enter: () => void; release: () => void } {
  let before: Element | null = document.activeElement;
  const set = (inside: boolean) => { if (frame.inert === inside) { frame.inert = !inside; tell(inside); } };
  const enter = () => { set(true); frame.focus(); };
  const pressed = (event: Event) => {
    if (!(event.target instanceof Node && box.contains(event.target))) set(false);
    else if (frame.inert) { event.preventDefault(); enter(); }
  };
  // Focus on anything else, or a key that this page gets, means that the owner is here and not in the frame.
  const here = (event: Event) => {
    if (event.target === frame) return;
    if (event.type === 'focusin' && event.target instanceof Element) before = event.target;
    set(false);
  };
  const check = () => {
    if (!frame.inert || document.activeElement !== frame) return;
    const back = () => { window.focus(); if (before instanceof HTMLElement && before.isConnected) before.focus(); };
    frame.blur();
    back();
    stolen();
    setTimeout(back, 0);   // once more when the frame is gone: another process may still have held the focus
  };
  const left = () => { check(); setTimeout(check, 0); };
  frame.inert = true;
  document.addEventListener('pointerdown', pressed, true);
  document.addEventListener('focusin', here, true);
  document.addEventListener('keydown', here, true);
  window.addEventListener('blur', left);
  return { enter, release: () => {
    document.removeEventListener('pointerdown', pressed, true);
    document.removeEventListener('focusin', here, true);
    document.removeEventListener('keydown', here, true);
    window.removeEventListener('blur', left);
  } };
}

export const sourceWords = (source: Plugin['source']): string => source.kind === 'github'
  ? `${source.repo} @${String(source.commit).slice(0, 12)}` : `folder ${source.folder}`;

/** Why a frame has to end, from the newest list of the hub (`null` = the hub did not answer). */
export function endReason(plugin: Plugin, listed: { plugins?: Plugin[]; halted?: string | null } | null): string {
  if (!listed) return 'offline';
  if (listed.halted) return listed.halted;
  const now = (listed.plugins || []).find((row) => row.id === plugin.id);
  if (!now) return 'removed';
  if (!now.enabled) return 'turned_off';
  if (now.package_sha256 !== plugin.package_sha256) return 'updated';
  const on = (row: Plugin) => row.permissions.filter((one) => one.on).map((one) => one.id).join();
  return on(now) === on(plugin) ? '' : 'permissions';
}

export const CHECK_MS = 5000;

export function PluginFrame({ plugin, onClose }: { plugin: Plugin; onClose: (why?: string) => void }) {
  const ro = useRomanian(), t = inTwo(ro);
  const [opened, setOpened] = useState<{ path: string; granted: string[] } | null>(null);
  const [asked, setAsked] = useState<{ page: PageEntry; answer: (yes: boolean) => void } | null>(null);
  const frame = useRef<HTMLIFrameElement>(null), box = useRef<HTMLDivElement>(null);
  const guard = useRef<{ enter: () => void } | null>(null);
  const [inside, setInside] = useState(false);
  const waiting = useRef(false);
  const close = useRef(onClose);
  close.current = onClose;
  const words: Record<string, string> = {
    flood: t('It was stopped: it sent messages without a pause.', 'A fost oprit: trimitea mesaje fără pauză.'),
    focus: t('It was stopped: it tried to take the keyboard while you were elsewhere on the page.', 'A fost oprit: a încercat să ia tastatura cât timp erați în altă parte a paginii.'),
    left: t('It was stopped: it tried to leave its own page.', 'A fost oprit: a încercat să iasă din propria pagină.'),
    offline: t('It was closed: the hub does not answer.', 'A fost închis: hubul nu răspunde.'),
    emergency_stop: t('It was closed: the emergency stop is on.', 'A fost închis: oprirea de urgență este activă.'),
    safe_mode: t('It was closed: the hub runs in safe mode.', 'A fost închis: hubul rulează în modul sigur.'),
    removed: t('It was closed: the plugin was removed.', 'A fost închis: pluginul a fost eliminat.'),
    turned_off: t('It was closed: the plugin was turned off.', 'A fost închis: pluginul a fost oprit.'),
    updated: t('It was closed: another version was installed.', 'A fost închis: s-a instalat altă versiune.'),
    permissions: t('It was closed: what it may do was changed.', 'A fost închis: s-a schimbat ce are voie să facă.'),
  };
  const said = useRef(words);
  said.current = words;

  useEffect(() => {
    let live = true;
    if (goesToGateway(appUrl('/ui-plugins/frame/'))) {
      close.current(t('This window shows another hub. Open the plugin in a window of that hub itself.',
        'Această fereastră arată alt hub. Deschideți pluginul într-o fereastră a acelui hub.'));
      return undefined;
    }
    apiPost<{ path: string; granted: string[] }>(`/api/ui-plugins/${plugin.id}/open`, { base: location.origin + basePath() }, { admin: true })
      .then((answer) => { if (live) setOpened(answer); })
      .catch((error) => { if (live) close.current(`${t('Not opened', 'Nedeschis')}: ${error?.body?.detail || refusalReason(error, t('no answer', 'niciun răspuns'))}`); });
    return () => { live = false; };
  }, [plugin.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // The hub is asked again while the frame is open: what ends a plugin there ends it here too.
  useEffect(() => {
    let live = true;
    const timer = setInterval(() => {
      apiGet<{ plugins?: Plugin[]; halted?: string | null }>('/api/ui-plugins', { admin: true }).catch(() => null).then((listed) => {
        const reason = live ? endReason(plugin, listed) : '';
        if (reason) close.current(said.current[reason]);
      });
    }, CHECK_MS);
    return () => { live = false; clearInterval(timer); };
  }, [plugin]);

  useEffect(() => {
    const element = frame.current;
    if (!opened || !element || !box.current) return undefined;
    const channel = new MessageChannel();
    const ask = (page: PageEntry) => new Promise<boolean>((resolve) => {
      if (waiting.current) { resolve(false); return; }
      waiting.current = true;
      setAsked({ page, answer: (yes) => { waiting.current = false; setAsked(null); resolve(yes); if (yes) navigatePage(pathOf(page.ref)); } });
    });
    const host = new PluginHost(channel.port1, plugin.id, new Set(opened.granted), ask, () => close.current(said.current.flood));
    channel.port1.onmessage = (event) => { void host.hear(event.data); };
    const loaded = () => {
      element.contentWindow?.postMessage('nerva', location.origin, [channel.port2]);
      host.tell('theme');
      host.tell('language');
    };
    const left = (event: MessageEvent) => {
      if (event.source === element.contentWindow && event.origin === location.origin && event.data === 'nerva-plugin-left') close.current(said.current.left);
    };
    const look = new MutationObserver((changes) => {
      if (changes.some((one) => one.attributeName === 'lang')) host.tell('language');
      if (changes.some((one) => one.attributeName !== 'lang')) host.tell('theme');
    });
    look.observe(document.documentElement, { attributes: true, attributeFilter: ['lang', 'data-look', 'data-scheme', 'data-own-theme'] });
    element.addEventListener('load', loaded, { once: true });
    window.addEventListener('message', left);
    const keyboard = guardFocus(element, box.current, setInside, () => close.current(said.current.focus));
    guard.current = keyboard;
    // Only the hub's own frames: `path` is where its answer said the plugin is.
    if (opened.path.startsWith('/ui-plugins/frame/')) element.src = basePath() + opened.path;
    return () => {
      host.end(); look.disconnect(); keyboard.release(); channel.port1.close();
      element.removeEventListener('load', loaded);
      window.removeEventListener('message', left);
      waiting.current = false;
    };
  }, [opened, plugin.id]);

  const label = `${t('Plugin', 'Plugin')} ${plugin.name}`;
  return <section aria-label={label} data-plugin-frame={plugin.id} style={{ border: '2px solid var(--n-rule-field)', margin: '10px 0' }}>
    <div className="n-row" style={{ padding: '6px 10px', borderBottom: '2px solid var(--n-rule-field)', flexWrap: 'wrap' }}>
      <strong>{label}</strong>
      <span style={{ color: 'var(--n-text-2)', overflowWrap: 'anywhere' }}>{plugin.version} · {sourceWords(plugin.source)}</span>
      <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => onClose()}>{t('close plugin', 'închide pluginul')}</button>
      <div style={{ flexBasis: '100%' }}>{t(
        'Everything in this box is drawn by the plugin, not by Nerva. Nothing in it is a decision or a sign-in of Nerva. Type no password in it.',
        'Tot ce este în această casetă este desenat de plugin, nu de Nerva. Nimic din ea nu este o decizie sau o conectare Nerva. Nu scrieți nicio parolă în ea.')}</div>
      {opened && (inside
        ? <span role="status">{t('You are in the plugin: it gets what you type. Click outside it to leave.', 'Sunteți în plugin: el primește ce scrieți. Apăsați în afara lui ca să ieșiți.')}</span>
        : <button type="button" className="tool-btn" onClick={() => guard.current?.enter()}>{t('click here or in the box to use it', 'apăsați aici sau în casetă ca să îl folosiți')}</button>)}
      {asked && <div role="alertdialog" aria-label={t('The plugin asks to open a page', 'Pluginul cere să deschidă o pagină')} style={{ flexBasis: '100%' }}>
        {t('The plugin asks to open this page of Nerva', 'Pluginul cere să deschidă această pagină Nerva')}: <strong>{pageLabel(asked.page, ro ? 'ro' : 'en')}</strong>{' '}
        <button type="button" className="tool-btn" onClick={() => asked.answer(true)}>{t('open it', 'deschide')}</button>{' '}
        <button type="button" className="tool-btn" onClick={() => asked.answer(false)}>{t('stay here', 'rămâi aici')}</button>
      </div>}
    </div>
    {opened ? <div ref={box} style={{ cursor: inside ? undefined : 'pointer' }}>
      <iframe ref={frame} title={label} referrerPolicy="no-referrer"
        style={{ display: 'block', width: '100%', height: 'min(70vh, 720px)', border: 0, background: 'var(--n-bg)' }} />
    </div>
      : <div role="status" style={{ padding: 10 }}>{t('Opening…', 'Se deschide…')}</div>}
  </section>;
}
