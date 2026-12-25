/* T-0.65 — one shortcut from any HUD page: the browser's screen picker, one picture to the vision
   model on the Nerva server, the answer over the page. The Screen Reflex panel takes its capture
   and its refusals from here, so both say and send the same.

   The hub is asked first whether that model is there and local; without a yes no picker opens.
   Nothing of this file is drawn while a picture is taken: the person may choose this very page.
   A picture is sent once and not kept. A key that works while another program has the focus, and
   a grab without the browser's picker, need the desktop shell and are not here. */
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { apiGet, apiPost } from './api/client';
import { appUrl } from './base-path';
import { defineStrings, pick, type Lang } from './frame/strings';
import { note, notDone } from './panel-kit';
import { isSvg, rasterizeSvg } from './picture';
import { LABEL } from './theme/type';

const PANEL_PATH = '/v2/console/screen-reflex';
/** What the hub takes (screen_reflex.py, _MAX_IMAGE_BYTES). */
const MAX_IMAGE_BYTES = 8 << 20;
/** A browser opens its picker only for a few seconds after a key press; a hub slower than this
    would cost the person the picker anyway. */
const STATUS_TIMEOUT_MS = 4000;
/** A source closed right after it was chosen never plays, and would hold the shortcut. */
const FIRST_FRAME_MS = 10_000;

export const SCREEN_ASK_STRINGS = defineStrings({
  en: {
    title: 'Answer about the screen', heading: 'SCREEN', close: 'Close',
    reading: 'Reading the picture…', noAnswer: 'no answer', askFailed: 'No answer',
    statusUnknown: 'The hub did not say which vision model it has. Nothing was captured.',
    cancelled: 'Nothing was sent: no screen was captured', demo: 'This is the demo sample: no screen is captured. Exit the demo to ask about yours.',
    noPicker: 'This browser has no screen picker here (it needs HTTPS or localhost). Paste or choose a screenshot in Screen Reflex.',
    needsClick: 'The browser wants a click before it opens the screen picker.', choose: 'Choose what to capture',
    panel: 'Open Screen Reflex', local: 'Read by the vision model on the Nerva server',
  },
  ro: {
    title: 'Răspuns despre ecran', heading: 'ECRAN', close: 'Închide',
    reading: 'Citesc imaginea…', noAnswer: 'niciun răspuns', askFailed: 'Niciun răspuns',
    statusUnknown: 'Hubul nu a spus ce model de vedere are. Nu s-a capturat nimic.',
    cancelled: 'Nu s-a trimis nimic: niciun ecran capturat', demo: 'Acesta este exemplul demo: nu se capturează niciun ecran. Ieși din demo ca să întrebi despre al tău.',
    noPicker: 'Browserul nu oferă aici alegerea ecranului (cere HTTPS sau localhost). Lipește sau alege o captură în Screen Reflex.',
    needsClick: 'Browserul cere un clic înainte să deschidă alegerea ecranului.', choose: 'Alege ce se capturează',
    panel: 'Deschide Screen Reflex', local: 'Citit de modelul de vedere de pe serverul Nerva',
  },
});

/** Absent in jsdom and on a non-secure-context LAN load. */
export const canCaptureScreen = () => typeof navigator !== 'undefined' && !!(navigator as any).mediaDevices?.getDisplayMedia;

/** Why the hub's vision model may not see a screen, from GET /api/vlm/status; null when it may. */
export function visionRefusal(status: any): string | null {
  if (status?.configured !== true) return `no VLM configured · ${status?.reason || 'set JARVIS_VLM_BACKEND'} — the reflex will refuse rather than guess`;
  if (status.local !== true) return `${status.base_url} is not loopback — the route refuses it (a local VLM on the Nerva server is required)`;
  return null;
}

/** The hub's data-handling and retry notices in *answers*, each once. */
export const policyNotices = (...answers: any[]): string[] => [...new Set(answers
  .flatMap((a) => [a?.data_policy_note, a?.warning, a?.retry_notice, a?.size_notice])
  .filter((value) => typeof value === 'string' && value.trim()).map((value) => value.trim().slice(0, 500)))];

/** A picture's bytes as base64, without the data: prefix. */
export function imageBase64(blob: Blob): Promise<string> {
  if (isSvg(blob)) return rasterizeSvg(blob).then((url) => url.slice(url.indexOf(',') + 1));
  return new Promise((done, fail) => {
    const reader = new FileReader();
    reader.onload = () => { const url = String(reader.result || ''); done(url.slice(url.indexOf(',') + 1)); };
    reader.onerror = () => fail(reader.error || new Error('unreadable picture'));
    reader.readAsDataURL(blob);
  });
}

/** One frame of what the person chooses in the browser's picker, as base64 PNG. Rejects when they
    cancel it. The sharing ends before this returns. */
export async function captureScreen(): Promise<string> {
  let stream: MediaStream | null = null;
  try {
    const options: any = { video: true };
    // Chrome jumps to a captured tab or window by default; the answer is shown here.
    try {
      const controller = new (globalThis as any).CaptureController();
      controller.setFocusBehavior('no-focus-change');
      options.controller = controller;
    } catch { /* a browser without it does not jump */ }
    stream = await (navigator as any).mediaDevices.getDisplayMedia(options);
    const video = document.createElement('video');
    video.muted = true;
    video.srcObject = stream;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([video.play(), new Promise((_, fail) => {
        timer = setTimeout(() => fail(new Error('the chosen screen gave no picture')), FIRST_FRAME_MS);
      })]);
    } finally { clearTimeout(timer); }
    const canvas = document.createElement('canvas');
    let width = video.videoWidth || 1280;
    let height = video.videoHeight || 720;
    for (;;) {
      canvas.width = width;
      canvas.height = height;
      canvas.getContext('2d')!.drawImage(video, 0, 0, width, height);
      const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, 'image/png'));
      if (!blob) throw new Error('the browser gave no picture');
      if (blob.size <= MAX_IMAGE_BYTES || width < 2 || height < 2) return await imageBase64(blob);
      width = Math.floor(width / 2);
      height = Math.floor(height / 2);
    }
  } finally {
    try { (stream?.getTracks() || []).forEach((track) => track.stop()); } catch { /* already stopped */ }
  }
}

type Ask =
  | { step: 'reading' | 'answer'; text: string; notices: string[] }
  | { step: 'refused'; text: string; panel?: boolean }
  | { step: 'click'; status: any };

export interface ScreenAsk {
  shown: Ask | null;
  /** The shortcut. Ignored while a picture is being chosen or read. */
  ask: () => void;
  /** The click a browser asked for, on the status just read. */
  choose: (status: any) => void;
  close: () => void;
}

export function useScreenAsk({ demo, lang }: { demo: boolean; lang: Lang }): ScreenAsk {
  const s = pick(SCREEN_ASK_STRINGS, lang);
  const [shown, setShown] = useState<Ask | null>(null);
  const run = useRef(0);          // the ask in progress; a newer number drops what an older one brings
  const busy = useRef(false);

  const begin = () => { busy.current = true; setShown(null); return ++run.current; };
  const end = (mine: number, result: Ask) => {
    if (mine !== run.current) return;
    busy.current = false;
    setShown(result);
  };
  const close = useCallback(() => { run.current += 1; busy.current = false; setShown(null); }, []);
  // Another hub (the demo sample, or none once the page is gone): nothing in progress is sent.
  useEffect(() => close, [demo, close]);

  const capture = async (mine: number, status: any) => {
    let picture: string;
    try {
      picture = await captureScreen();
    } catch (err: any) {
      const wantsClick = err?.name === 'InvalidStateError' || err?.name === 'InvalidAccessError';
      end(mine, wantsClick ? { step: 'click', status }
        : { step: 'refused', text: `${s.cancelled} (${err?.message || 'denied'})` });
      return;
    }
    if (mine !== run.current) return;
    setShown({ step: 'reading', text: s.reading, notices: policyNotices(status) });
    try {
      const out = await apiPost<any>('/api/screen/reflex', { image_base64: picture, question: '', mode: 'answer' });
      const answered = out?.ok === true && out.generated === true && typeof out.answer === 'string';
      end(mine, answered ? { step: 'answer', text: out.answer, notices: policyNotices(status, out) }
        : { step: 'refused', text: typeof out?.reason === 'string' && out.reason.trim() ? out.reason.slice(0, 500) : s.noAnswer });
    } catch (err) {
      end(mine, { step: 'refused', text: notDone(s.askFailed, err, { read: true }) });
    }
  };

  const ask = async () => {
    if (busy.current) return;
    const mine = begin();
    if (demo) { end(mine, { step: 'refused', text: s.demo }); return; }
    let status: any;
    try {
      status = await apiGet<any>('/api/vlm/status', { timeoutMs: STATUS_TIMEOUT_MS });
    } catch { end(mine, { step: 'refused', text: s.statusUnknown }); return; }
    if (mine !== run.current) return;
    const refusal = visionRefusal(status);
    if (refusal) end(mine, { step: 'refused', text: refusal, panel: true });
    else if (!canCaptureScreen()) end(mine, { step: 'refused', text: s.noPicker, panel: true });
    else await capture(mine, status);
  };

  // One function for the page's life: the key handler holds it.
  const latest = useRef(ask);
  latest.current = ask;
  const press = useCallback(() => { void latest.current(); }, []);
  const choose = (status: any) => {
    let mine = 0;
    flushSync(() => { mine = begin(); });   // the box is gone before the picker opens
    void capture(mine, status);
  };
  return { shown, ask: press, choose, close };
}

/** The answer over the page (Cinema and the briefing wall included). The page beneath stays in
    use and keeps the focus; Escape closes this box first. */
export function ScreenAskBox({ screen, lang, onPanel }: { screen: ScreenAsk; lang: Lang; onPanel: (path: string) => void }) {
  const { shown, close, choose } = screen;
  const s = pick(SCREEN_ASK_STRINGS, lang);
  const open = !!shown;
  const box = useRef<HTMLDivElement>(null);
  // A modal dialog paints above every z-index; only the browser's top layer paints above it.
  useLayoutEffect(() => {
    const el = box.current;
    if (!open || typeof el?.showPopover !== 'function') return;
    el.setAttribute('popover', 'manual');
    el.showPopover();
  }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const h = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    };
    window.addEventListener('keydown', h, true);
    return () => window.removeEventListener('keydown', h, true);
  }, [open, close]);
  if (!shown) return null;
  const small: React.CSSProperties = { ...note, fontSize: 'var(--n-fs-meta)', marginTop: 8, overflowWrap: 'anywhere' };
  return (
    <div ref={box} role="dialog" aria-label={s.title} data-screen-ask={shown.step}
      style={{ position: 'fixed', zIndex: 95, inset: 'auto 24px 24px auto', margin: 0, width: 'min(520px, calc(100vw - 48px))', maxHeight: '60vh',
        display: 'flex', flexDirection: 'column', boxSizing: 'border-box', padding: '12px 16px', background: 'var(--void-2)', color: 'var(--ink)',
        border: '1px solid var(--accent-light)', borderRadius: 'var(--radius)', boxShadow: 'var(--n-shadow-2)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6 }}>
        <span style={{ ...LABEL, color: 'var(--accent-light)' }}>{s.heading}</span>
        <button type="button" aria-label={s.close} onClick={close} style={{ marginLeft: 'auto' }}><span aria-hidden="true">✕</span></button>
      </div>
      <div tabIndex={0} role="group" aria-label={s.title} style={{ overflow: 'auto', minHeight: 0 }}>
        {shown.step === 'click' ? <>
          <div role="status" style={note}>{s.needsClick}</div>
          <button type="button" className="n-btn" style={{ marginTop: 8 }} onClick={() => choose(shown.status)}>{s.choose}</button>
        </> : shown.step === 'refused' ? <>
          <div role="alert" style={{ ...note, color: 'var(--amber)', overflowWrap: 'anywhere' }}>{shown.text}</div>
          {shown.panel && <a href={appUrl(PANEL_PATH)} style={{ ...small, display: 'inline-block' }}
            onClick={(e) => { if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); close(); onPanel(PANEL_PATH); }}>{s.panel}</a>}
        </> : <>
          <div role="status" style={{ ...note, color: 'var(--ink)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{shown.text}</div>
          {shown.notices.map((text) => <div key={text} style={{ ...small, color: 'var(--amber)' }}>{text}</div>)}
          {shown.step === 'answer' && <div style={{ ...small, color: 'var(--ink-2)' }}>{s.local}</div>}
        </>}
      </div>
    </div>
  );
}
