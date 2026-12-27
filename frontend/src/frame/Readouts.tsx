/* H191 — the readouts the owner can add to the running foot, and the list that adds and removes them.

   The two that follow a running reply take their figures from this tab's own stream (App's turns
   and the live outcome), so they change with each frame and ask the hub for nothing. Only the
   elapsed time has a clock, and it ticks only while a reply runs. What the hub did not report is
   said to be unknown; it is never a 0. Nothing here decides, starts or changes anything on the hub. */
import React, { useRef } from 'react';
import { sameDay, showDateTime, showHour } from '../clock';
import { routeHref } from '../hud-routing';
import { elapsedWords, useSecondClock } from '../home/talk/WorkingReply';
import { usePolled } from '../signals/poll';
import type { Reading, TabTurn } from '../signals/types';
import type { TurnOutcome } from '../turn-outcome';
import { inAppClick } from './AreaNav';
import { Disclosure, Mark, SourceLabel } from './kit';
import { READOUT_STRINGS } from './frame-strings';
import { READOUTS, chooseReadout, isShown, useReadoutChoices, type ReadoutId } from './readout-choices';
import { loadedEntry } from './RuntimeDetails';
import { fmt, pick, type Lang } from './strings';

const S60 = 60_000;
const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);

function Item({ id, label, title, children, state }: {
  id: ReadoutId; label: string; title?: string; children: React.ReactNode; state?: string;
}) {
  return <span className="n-runfoot__item" data-readout={id} data-state={state} title={title}>
    <span className="n-runfoot__key">{label}</span>{children}
  </span>;
}

const NOT_LIVE = new Set(['refused', 'offline', 'unknown', 'demo', 'disabled']);
/** A reading that has nothing to show says why (no answer, no owner sign-in, a sample). */
function Why({ reading, lang }: { reading: Reading<unknown>; lang: Lang }) {
  return <SourceLabel reading={reading} lang={lang} showTime={false} />;
}

/** "Reply 42 s · ~310 tokens": the oldest reply this tab waits for. The hub writes a conversation's
 *  replies one after the other, so that is the one being written. */
function ReplyReadout({ turns, outcome, lang }: { turns: readonly TabTurn[]; outcome: TurnOutcome | null; lang: Lang }) {
  const s = pick(READOUT_STRINGS, lang);
  const turn = turns.reduce<TabTurn | null>((oldest, item) => (!oldest || item.turnId < oldest.turnId ? item : oldest), null);
  const now = useSecondClock(!!turn);
  if (!turn) return <Item id="reply" label={s.reply} state="idle"><span>{s.replyNone}</span></Item>;
  const output = outcome?.output;
  const tools = outcome?.tools?.executed;
  return <Item id="reply" label={s.reply} state="running" title={s.replyTitle}>
    <Mark kind="work" size="sm" lang={lang} />
    <b className="n-runfoot__figure" data-readout-value="elapsed">{elapsedWords(now - turn.askedAt, lang)}</b>
    {output && output.tokens !== null && <span data-readout-value="output">{fmt(output.basis === 'provider_complete' ? s.tokens : s.tokensAbout, { n: output.tokens })}</span>}
    {!!tools && <span data-readout-value="tools">{fmt(s.tools, { n: tools })}</span>}
    {turns.length > 1 && <span>{fmt(s.replies, { n: turns.length - 1 })}</span>}
  </Item>;
}

type Fill = { readonly pct: number; readonly detail: TurnOutcome['context_detail'] | null };
const fillOf = (outcome: TurnOutcome | null): Fill | null => {
  const detail = outcome?.context_detail ?? null;
  const pct = detail ? 100 * detail.prompt_tokens / detail.window_tokens : outcome?.context_pct;
  return pct === undefined ? null : { pct, detail };
};

/** How full the model's window was at the last model call this chat reported. Before the running
 *  reply reports its own, the one before it stays, said as such. */
function ContextReadout({ running, outcome, sessionId, lang }: {
  running: boolean; outcome: TurnOutcome | null; sessionId: string | null; lang: Lang;
}) {
  const s = pick(READOUT_STRINGS, lang);
  const before = useRef<{ session: string | null; fill: Fill } | null>(null);
  const now = fillOf(outcome);
  if (now) before.current = { session: sessionId, fill: now };
  // A new chat gets its name while its first reply ends: the figure is still that chat's.
  else if (before.current && before.current.session !== sessionId) before.current = null;
  const fill = now ?? before.current?.fill ?? null;
  if (!fill) return <Item id="context" label={s.context} state="unknown" title={s.contextHow}>
    <Mark kind="unknown" size="sm" lang={lang} /><span>{s.notReported}</span>
  </Item>;
  const shown = Math.round(fill.pct);
  const numbers = fill.detail ? fmt(s.contextOf, { used: fill.detail.prompt_tokens, window: fill.detail.window_tokens }) : null;
  return <Item id="context" label={s.context} state={now ? 'live' : 'before'} title={numbers ?? s.contextHow}>
    <b className="n-runfoot__figure" data-readout-value="context">{shown === 0 && fill.pct > 0 ? '<1' : shown}%</b>
    <span className="n-runfoot__meter" aria-hidden="true"><i style={{ width: `${fill.pct}%` }} /></span>
    {numbers && <span className="n-runfoot__detail">{numbers}</span>}
    {!now && running && <span className="n-runfoot__detail">{s.contextBefore}</span>}
  </Item>;
}

// When this window opened the chat it shows; kept here so hiding the readout does not reset it.
let opened: { session: string | null; at: number } = { session: null, at: 0 };
/** Notes the chat on screen (Frame calls it on every page). */
export function noteOpenChat(session: string | null, now = Date.now()): void {
  if (session !== opened.session) opened = { session, at: now };
}

function ChatTimeReadout({ sessionId, lang }: { sessionId: string | null; lang: Lang }) {
  const s = pick(READOUT_STRINGS, lang);
  const now = useSecondClock(!!sessionId);
  const at = opened.session === sessionId ? opened.at : now;
  return <Item id="chat-time" label={s.chatTime} title={s.chatTimeTitle}>
    {sessionId ? <b className="n-runfoot__figure">{elapsedWords(now - at, lang)}</b> : <span>{s.chatNone}</span>}
  </Item>;
}

interface NextJob { readonly alive: boolean; readonly next: { readonly name: string; readonly at: number } | null }
/** The soonest run the hub's scheduler has registered; never one worked out from a schedule here. */
export function parseNextJob(raw: unknown): NextJob {
  if (!isRecord(raw) || !Array.isArray(raw.jobs) || !isRecord(raw.scheduler) || typeof raw.scheduler.alive !== 'boolean') throw new Error('not a job list');
  const runs = isRecord(raw.scheduler.next_runs) ? raw.scheduler.next_runs : {};
  const names = new Map(raw.jobs.filter(isRecord).map((job) => [String(job.id), typeof job.name === 'string' ? job.name : String(job.id)]));
  const due = Object.entries(runs).flatMap(([id, when]) => {
    const at = typeof when === 'string' ? Date.parse(when) : NaN;
    return Number.isNaN(at) || !names.has(id) ? [] : [{ name: names.get(id)!, at }];
  }).sort((a, b) => a.at - b.at);
  return { alive: raw.scheduler.alive, next: due[0] ?? null };
}

function NextJobReadout({ demo, lang }: { demo: boolean; lang: Lang }) {
  const s = pick(READOUT_STRINGS, lang);
  const reading = usePolled<NextJob>('/api/jobs', { admin: true, intervalMs: S60, parse: parseNextJob, demo });
  const value = reading.value;
  if (!value || NOT_LIVE.has(reading.state)) return <Item id="next-job" label={s.nextJob} state={reading.state}><Why reading={reading} lang={lang} /></Item>;
  if (!value.alive) return <Item id="next-job" label={s.nextJob} state="stopped"><Mark kind="problem" size="sm" lang={lang} /><span>{s.schedulerStopped}</span></Item>;
  if (!value.next) return <Item id="next-job" label={s.nextJob} state="none"><span>{s.jobNone}</span></Item>;
  const { name, at } = value.next;
  return <Item id="next-job" label={s.nextJob} state={reading.state} title={`${name} · ${showDateTime(at, lang)}`}>
    <b className="n-runfoot__figure">{sameDay(at, Date.now()) ? showHour(at) : showDateTime(at, lang)}</b>
    <span className="n-runfoot__cut">{name}</span>
    {reading.state === 'stale' && <Why reading={reading} lang={lang} />}
  </Item>;
}

/** `[on, all]` of the hub's incoming webhooks. */
export function parseWebhooks(raw: unknown): readonly [number, number] {
  if (!isRecord(raw) || !Array.isArray(raw.webhooks)) throw new Error('not a webhook list');
  return [raw.webhooks.filter((hook) => isRecord(hook) && hook.enabled === true).length, raw.webhooks.length];
}
/** Whether the hub takes deliveries at all; true when the setting was never written (its default). */
export function parseReceiver(raw: unknown): boolean {
  const rows = isRecord(raw) && Array.isArray(raw.webhooks) ? raw.webhooks : null;
  if (!rows) throw new Error('not the webhook settings');
  const row = rows.find((item) => isRecord(item) && item.key === 'receiver_enabled');
  if (isRecord(row) && typeof row.value !== 'boolean') throw new Error('not the webhook settings');
  return isRecord(row) ? row.value as boolean : true;
}

function WebhooksReadout({ demo, lang }: { demo: boolean; lang: Lang }) {
  const s = pick(READOUT_STRINGS, lang);
  const hooks = usePolled('/api/webhooks', { admin: true, intervalMs: S60, parse: parseWebhooks, demo });
  const receiver = usePolled('/api/admin/settings/webhooks', { admin: true, intervalMs: S60, parse: parseReceiver, demo });
  if (!hooks.value || NOT_LIVE.has(hooks.state)) return <Item id="webhooks" label={s.webhooks} state={hooks.state}><Why reading={hooks} lang={lang} /></Item>;
  const [on, all] = hooks.value;
  const known = !NOT_LIVE.has(receiver.state) || receiver.status === 404;     // 404: the setting was never written
  const off = known && receiver.value === false;
  return <Item id="webhooks" label={s.webhooks} state={off ? 'off' : hooks.state} title={known ? undefined : s.receiverUnknown}>
    {off ? <><Mark kind="held" size="sm" lang={lang} /><span>{s.receiverOff}</span></> : <>
      <b className="n-runfoot__figure">{all ? fmt(s.webhooksOn, { on, all }) : s.webhooksNone}</b>
      {!known && <Mark kind="unknown" size="sm" lang={lang} />}
    </>}
  </Item>;
}

function InterfaceReadout({ lang }: { lang: Lang }) {
  const s = pick(READOUT_STRINGS, lang);
  const loaded = loadedEntry();
  return <Item id="interface" label={s.interface} title={loaded ?? undefined}>
    {loaded ? <span className="n-runfoot__figure">{loaded.replace(/^index-|\.js$/g, '')}</span>
      : <><Mark kind="unknown" size="sm" lang={lang} /><span>{s.interfaceUnknown}</span></>}
  </Item>;
}

export interface ExtraReadoutsProps {
  readonly lang: Lang; readonly demo: boolean; readonly turns: readonly TabTurn[];
  readonly outcome: TurnOutcome | null; readonly sessionId: string | null;
  readonly shown: (id: ReadoutId) => boolean;
}

/** The readouts the owner added, on a line of their own when the foot has no room beside the rest. */
export function ExtraReadouts({ lang, demo, turns, outcome, sessionId, shown }: ExtraReadoutsProps) {
  const s = pick(READOUT_STRINGS, lang);
  const drawn = [
    shown('reply') && <ReplyReadout key="reply" turns={turns} outcome={outcome} lang={lang} />,
    shown('context') && <ContextReadout key="context" running={turns.length > 0} outcome={outcome} sessionId={sessionId} lang={lang} />,
    shown('chat-time') && <ChatTimeReadout key="chat-time" sessionId={sessionId} lang={lang} />,
    shown('next-job') && <NextJobReadout key="next-job" demo={demo} lang={lang} />,
    shown('webhooks') && <WebhooksReadout key="webhooks" demo={demo} lang={lang} />,
    shown('interface') && <InterfaceReadout key="interface" lang={lang} />,
  ].filter(Boolean);
  return drawn.length ? <div className="n-runfoot__group n-runfoot__extra" role="group" aria-label={s.group} data-runfoot="extra">{drawn}</div> : null;
}

/** The list behind "Readouts": one switch for each, its page, and back to the first choice. A
 *  right click on a readout opens it at that readout (RunningFoot). */
export function ReadoutMenu({ lang, navigate }: { lang: Lang; navigate?: (path: string) => void }) {
  const s = pick(READOUT_STRINGS, lang);
  const choices = useReadoutChoices();
  return <Disclosure align="end" contain className="n-runfoot__readouts" panelClassName="n-runfoot__readouts-panel"
    label={s.menu} title={s.menuTitle}>
    <strong>{s.menuTitle}</strong>
    <ul className="n-runfoot__choices">
      {READOUTS.map((item) => {
        const name = s[`name_${item.id}`];
        return <li key={item.id}>
          <label><input type="checkbox" data-readout-choice={item.id} checked={isShown(item, choices)} disabled={item.fixed}
            onChange={(event) => chooseReadout(item.id, event.target.checked)} />{' '}{name}</label>
          {item.page && navigate && <a className="n-link" href={routeHref(item.page)} aria-label={fmt(s.openPage, { name })} onClick={(event) => {
            if (!inAppClick(event)) return;
            event.preventDefault();
            navigate(item.page!);
          }}>{s.open}</a>}
        </li>;
      })}
    </ul>
    <button type="button" className="n-btn" disabled={!Object.keys(choices).length} onClick={() => chooseReadout(null)}>{s.reset}</button>
    <p className="n-runfoot__detail">{s.kept}</p>
  </Disclosure>;
}
