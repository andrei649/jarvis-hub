/* H602 — which microphone is open, on every page, with the button that closes it.

   The hub keeps one lease per microphone (GET /api/voice/mic): its own listener for the wake word, a page that
   talks or waits for the wake word, a phone. The hub's listening state (listening.ts) says when to look again, and
   a slow poll finds the pages and phones it does not know. This window's own microphone is closed here and at once;
   any other is stopped on the hub (POST /api/voice/mic/stop): the hub's closes at once and stays closed, a page's
   when it renews its lease (within 20 s). A phone's is a push to talk that ends when it is let go: it is named, and only
   the phone can close it. A satellite's microphone has no lease and is not here. The hub's lease says that it may open
   the microphone, not that it has: while it waits for a lost device it is trying. Nothing is drawn without a lease. */
import React, { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import type { Listening } from '../listening';
import { micClientId, MIC_STOP } from '../mic-lease';
import { MIC_STATUS } from '../mic-leases';
import { defineStrings, pick, type Lang } from './strings';
import './frame.css';

export const LOOK_MS = 15_000;

const STRINGS = defineStrings({
  en: {
    region: 'Open microphones', stop: 'Stop', stopping: 'Stopping…',
    armed: 'Nerva’s computer is listening for the wake word', listening: 'Nerva’s computer is recording what is said',
    busy: 'The microphone of Nerva’s computer is open', trying: 'Nerva’s computer is trying to listen for the wake word',
    own: 'The microphone of this page is open', ownWaiting: 'This page is listening for the wake word',
    page: 'Another Nerva page has its microphone open', phone: 'Somebody talks to Nerva on a phone. Its microphone closes when they let go',
    failed: 'It could not be stopped. Try again, or unplug the microphone.',
    ownHelp: 'Closes it, and switches the wake word off in this browser',
    hubHelp: 'Closes it until somebody starts it again in Settings, or Nerva starts again',
    pageHelp: 'Closes it within 20 seconds',
  },
  ro: {
    region: 'Microfoane deschise', stop: 'Oprește', stopping: 'Se oprește…',
    armed: 'Calculatorul Nervei ascultă după cuvântul de trezire', listening: 'Calculatorul Nervei înregistrează ce se spune',
    busy: 'Microfonul calculatorului Nervei este deschis', trying: 'Calculatorul Nervei încearcă să asculte după cuvântul de trezire',
    own: 'Microfonul acestei pagini este deschis', ownWaiting: 'Această pagină ascultă după cuvântul de trezire',
    page: 'Altă pagină Nerva are microfonul deschis', phone: 'Cineva vorbește cu Nerva pe un telefon. Microfonul lui se închide când dă drumul butonului',
    failed: 'Nu a putut fi oprit. Încearcă din nou sau scoate microfonul.',
    ownHelp: 'Îl închide și oprește cuvântul de trezire în acest browser',
    hubHelp: 'Îl închide până când cineva îl pornește din nou din Setări sau Nerva repornește',
    pageHelp: 'Îl închide în cel mult 20 de secunde',
  },
});

export interface OwnMicrophone { open: boolean; waiting: boolean; stop: () => void }

export function MicrophoneBar({ lang, demo = false, state, own, over = false }: {
  lang: Lang; demo?: boolean; state: Listening; own: OwnMicrophone;
  /** Over a full-screen view that has no frame. */
  over?: boolean;
}) {
  const s = pick(STRINGS, lang);
  const [held, setHeld] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const look = useCallback(async () => {
    try {
      const body = await apiGet<any>(MIC_STATUS);
      const rows = Array.isArray(body?.devices) ? body.devices : [];
      setHeld(rows.map((row: any) => row?.holder?.surface).filter((name: unknown): name is string => typeof name === 'string'));
    } catch { /* the hub is down or refuses: what is drawn stays */ }
  }, []);
  useEffect(() => {
    if (demo) { setHeld([]); return undefined; }
    void look();
    const timer = setInterval(() => { if (!document.hidden) void look(); }, LOOK_MS);
    return () => clearInterval(timer);
  }, [demo, look, state]);

  if (demo) return null;
  const mine = `hud:${micClientId()}`;
  const others = held.filter((surface) => surface !== mine);
  const ownOpen = own.open || own.waiting;
  if (!others.length && !ownOpen) return null;
  const stop = async (surface: string) => {
    setBusy(surface); setFailed(false);
    try { await apiPost(MIC_STOP, { surface }); } catch { setFailed(true); }
    await look();
    setBusy(null);
  };
  const words = (surface: string): [string, string | null] => {
    if (surface.startsWith('host:')) return [ownOpen ? s.busy : state === 'listening' ? s.listening : state === 'armed' ? s.armed : s.trying, s.hubHelp];
    return surface.startsWith('mobile:') ? [s.phone, null] : [s.page, s.pageHelp];
  };
  return (
    <div className={over ? 'n-mic n-mic--over' : 'n-mic'} role="region" aria-label={s.region} data-microphone="open">
      {ownOpen && <p className="n-mic__one"><span className="n-mic__dot" aria-hidden="true" /><span role="status">{own.open ? s.own : s.ownWaiting}</span>
        <button type="button" className="n-btn" title={s.ownHelp} aria-label={`${s.stop}: ${own.open ? s.own : s.ownWaiting}`} onClick={own.stop}>{s.stop}</button></p>}
      {others.map((surface) => {
        const [text, help] = words(surface);
        return <p key={surface} className="n-mic__one"><span className="n-mic__dot" aria-hidden="true" /><span role="status">{text}</span>
          {help !== null && <button type="button" className="n-btn" title={help} aria-label={`${s.stop}: ${text}`} disabled={busy === surface}
            onClick={() => { void stop(surface); }}>{busy === surface ? s.stopping : s.stop}</button>}</p>;
      })}
      {failed && <p className="n-mic__one" role="alert">{s.failed}</p>}
    </div>
  );
}
