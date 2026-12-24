/* H246 — the browsers the owner attached with `nerva browser attach`: what runs or waits in each,
   and the owner's hand on it. Part of the Browser broker page, which reloads it. */
import React, { useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { showTime } from '../clock';
import { defineStrings, fmt, pick, type Lang } from '../frame/strings';
import { LABEL } from '../theme/type';

export interface AttachedBrowser {
  session_id: string;
  label: string;
  live: boolean;
  detached?: boolean;
  runs_plans?: boolean;
  current_url?: string;
  takeover_active?: boolean;
  takeover_expires_at?: number | null;
  plan?: { task_id: number; step: number; steps: number; state: string } | null;
}

export const ATTACHED_STRINGS = defineStrings({
  en: {
    title: 'YOUR ATTACHED BROWSERS',
    how: 'An approved plan can use a browser you are signed in to. On the computer with that browser run:',
    howMore: 'Sign in once in its window. Every plan waits for your approval, and its card names the browser.',
    gone: 'does not answer',
    ready: 'ready',
    yours: 'you have it until {time}',
    running: 'plan #{task} runs: step {step} of {steps}',
    waits: 'plan #{task} waits for you at step {step} of {steps}, until {time}',
    takeOver: 'Take over {name}',
    handBack: 'Hand back {name}',
    stop: 'Stop the plan in {name}',
    detach: 'Detach {name}',
    note: 'Note for the agent (optional)',
    failed: 'That did not work.',
  },
  ro: {
    title: 'BROWSERELE TALE ATAȘATE',
    how: 'Un plan aprobat poate folosi un browser în care ești autentificat. Pe calculatorul cu acel browser rulează:',
    howMore: 'Autentifică-te o dată în fereastra lui. Fiecare plan așteaptă aprobarea ta, iar cardul numește browserul.',
    gone: 'nu răspunde',
    ready: 'pregătit',
    yours: 'îl ai tu până la {time}',
    running: 'planul #{task} rulează: pasul {step} din {steps}',
    waits: 'planul #{task} te așteaptă la pasul {step} din {steps}, până la {time}',
    takeOver: 'Preia {name}',
    handBack: 'Predă înapoi {name}',
    stop: 'Oprește planul din {name}',
    detach: 'Detașează {name}',
    note: 'Notă pentru agent (opțional)',
    failed: 'Nu a reușit.',
  },
});

/** What runs or waits in *browser*, in one line. */
export function browserState(browser: AttachedBrowser, lang: Lang): string {
  const s = pick(ATTACHED_STRINGS, lang);
  if (!browser.live) return s.gone;
  const time = browser.takeover_expires_at ? showTime(browser.takeover_expires_at * 1000) : '';
  const plan = browser.plan && { task: browser.plan.task_id, step: browser.plan.step, steps: browser.plan.steps };
  if (browser.takeover_active) return plan ? fmt(s.waits, { ...plan, time }) : fmt(s.yours, { time });
  return plan ? fmt(s.running, plan) : s.ready;
}

export function AttachedBrowsers({ browsers, lang, reload }: {
  browsers: AttachedBrowser[]; lang: Lang; reload: () => void;
}) {
  const s = pick(ATTACHED_STRINGS, lang);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState('');

  const act = async (what: () => Promise<unknown>) => {
    setProblem('');
    try {
      await what();
    } catch (err) {
      const said = (err as { body?: { detail?: unknown } }).body?.detail;
      setProblem(typeof said === 'string' && said ? `${s.failed} ${said}` : s.failed);
    }
    reload();
  };
  const handBack = async (id: string) => {
    await apiPost(`/api/browser/broker/sessions/${encodeURIComponent(id)}/handback`,
      { note: (notes[id] || '').trim() }, { admin: true });
    setNotes((all) => ({ ...all, [id]: '' }));
  };

  return (
    <section aria-label={s.title} style={{ marginBottom: 12, fontSize: 'var(--n-fs-meta)' }}>
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>{s.title}</div>
      {browsers.map((browser) => {
        const id = encodeURIComponent(browser.session_id);
        const name = browser.label;
        return (
          <div key={browser.session_id} role="group" aria-label={name}
            style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, padding: '4px 0', borderBottom: '1px solid var(--panel-line)' }}>
            <strong>{name}</strong>
            <span role="status">{browserState(browser, lang)}</span>
            {browser.current_url && <span style={{ color: 'var(--ink-2)' }}>{browser.current_url}</span>}
            {browser.live && !browser.takeover_active && (
              <button type="button" className="tool-btn" onClick={() => void act(() => apiPost(
                `/api/browser/broker/sessions/${id}/takeover`, { ttl_s: 600 }, { admin: true }))}>
                {fmt(s.takeOver, { name })}
              </button>
            )}
            {browser.live && browser.takeover_active && (
              <>
                <input aria-label={s.note} placeholder={s.note} maxLength={500} value={notes[browser.session_id] || ''}
                  onChange={(ev) => { const note = ev.target.value; setNotes((all) => ({ ...all, [browser.session_id]: note })); }}
                  style={{ flex: '1 1 160px', padding: '4px 6px' }} />
                <button type="button" className="tool-btn" onClick={() => void act(() => handBack(browser.session_id))}>
                  {fmt(s.handBack, { name })}
                </button>
              </>
            )}
            {browser.plan && (
              <button type="button" className="tool-btn" onClick={() => void act(() => apiPost(
                `/api/browser/broker/sessions/${id}/plan/stop`, {}, { admin: true }))}>
                {fmt(s.stop, { name })}
              </button>
            )}
            <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => void act(() => apiDelete(
              `/api/browser/broker/sessions/${id}`, { admin: true }))}>
              {fmt(s.detach, { name })}
            </button>
          </div>
        );
      })}
      <p style={{ margin: '6px 0 0', color: 'var(--ink-2)' }}>
        {s.how} <code>nerva browser attach --name work</code> {s.howMore}
      </p>
      {problem && <div role="alert" style={{ marginTop: 4, color: 'var(--red)' }}>{problem}</div>}
    </section>
  );
}
