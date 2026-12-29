/* TurnEvents: what a reply did, as one ordered list (H194): each tool call with its state, what the
   model said it thought, and each approval it asked for, where in the work it was asked.

   An approval that waits is the docket's own entry, drawn here from the docket's own feed
   (docket/useDocket.ts useDocketEntry): the same words, risk, undo and signature, sent through the
   same decision route (useDecisions), with the same typed phrase or second step where the docket
   asks for one. Nothing is decided by a key held down, and one decided here leaves the docket too. A
   request the feed no longer holds says what became of it, as the hub's record of the turn has it.
   The floating desktop window signs nothing: there the slip sends the owner to the main window.

   While the reply is written the list is open; under a finished reply it is folded, and open while a
   request of it waits. Thinking is the model's own words, shown as text and marked as such. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet } from '../../api/client';
import { useDecisions } from '../../docket/Docket';
import { DocketEntryView } from '../../docket/DocketEntry';
import { OutcomeLine } from '../../docket/Outcome';
import { kindWords } from '../../docket/kinds';
import { useDocketEntry } from '../../docket/links';
import { DOCKET_FEED_PATH } from '../../docket/types';
import { isFloatingDesktop } from '../../desktop';
import { Mark } from '../../frame/kit';
import type { MarkKind } from '../../frame/kit/marks';
import { fmt, langOf, plural } from '../../frame/strings';
import { refreshPolled } from '../../signals/poll';
import { ApprovalSlip } from './ApprovalSlip';
import { talkStrings } from './strings';
import { SETTLED, STATUS_WORDS, savedTurnEvents, turnEventWords, type ApprovalEvent, type ThoughtEvent, type ToolEvent, type TurnEvent } from './turn-events';

const TOOL_MARK: Record<ToolEvent['state'], MarkKind> = {
  requested: 'idle', running: 'work', done: 'done', failed: 'problem', waiting: 'seal-open', stopped: 'held',
};
const STATUS_MARK: Record<string, MarkKind> = {
  blocked: 'seal-open', deferred: 'held', approved: 'seal', running: 'work', done: 'done', failed: 'problem',
  rejected: 'blocked', cancelled: 'held', quarantined: 'held', expired: 'held',
};
const PREVIEW = 90;

/** Where the hub keeps the record these rows come from; null until the reply is saved. */
export interface TurnPlace { readonly session: string; readonly exchange: string }

function ToolRow({ row, lang }: { row: ToolEvent; lang: string }) {
  const s = talkStrings(lang), e = turnEventWords(lang);
  const word = { requested: s.toolRequested, running: s.toolRunning, done: s.toolDone, failed: s.toolFailed,
    waiting: e.waiting, stopped: s.toolStopped }[row.state];
  return <>
    <Mark kind={TOOL_MARK[row.state]} size="sm" lang={lang} />
    <code>{row.tool}</code>
    <span>{word}</span>
    {row.reason && row.state === 'failed' && <span className="n-tevents__why">{`(${row.reason.replace(/_/g, ' ')})`}</span>}
    {row.subAgent && <span className="n-tevents__why">{e.bySubAgent}</span>}
  </>;
}

function ThoughtRow({ row, lang }: { row: ThoughtEvent; lang: string }) {
  const e = turnEventWords(lang);
  const line = row.text.replace(/\s+/g, ' ').trim();
  if (!line) return <span className="n-tevents__why">{`${e.thought}. ${e.cut}`}</span>;
  return (
    <details className="n-tevents__thought">
      <summary><span className="n-tevents__label">{e.thought}</span> {line.length > PREVIEW ? `${line.slice(0, PREVIEW).trimEnd()}…` : line}</summary>
      <p className="n-tevents__why">{e.thoughtNote}{row.cut ? ` ${e.cut}` : ''}</p>
      <pre>{row.text}</pre>
    </details>
  );
}

function ApprovalRow({ row, place, lang, demo }: { row: ApprovalEvent; place: TurnPlace | null; lang: string; demo: boolean }) {
  const e = turnEventWords(lang), known = langOf(lang);
  const feed = useDocketEntry(row.taskId, { demo, lang: known });
  const entry = feed.state === 'live' ? feed.value : null;
  const decisions = useDecisions(feed.state === 'live');
  const [open, setOpen] = useState(false);
  // Another request can take this place (a group's next one). What was opened, typed or armed for
  // the one before is not for it, as on the docket.
  const [armed, setArmed] = useState<number | null>(null);
  const [focus, setFocus] = useState<{ id: number; on: 'sign' | 'title' | null } | null>(null);
  const [now] = useState(() => Date.now());
  const [read, setRead] = useState<{ row?: ApprovalEvent; state: 'reading' | 'failed' | 'read' } | null>(null);
  const asks = useRef(0);       // only the newest check may answer, and none once this is gone
  useEffect(() => () => { asks.current += 1; }, []);
  // The newest word on it: the docket again, whose last reading can be older than the request, and
  // the hub's record of this turn, once there is one.
  const shown = read?.row ?? row;
  const status = shown.status ?? '';
  const session = place?.session, exchange = place?.exchange;
  const check = useCallback(async () => {
    if (demo) return;
    const mine = asks.current += 1;
    const say = (next: { row?: ApprovalEvent; state: 'failed' | 'read' }) => { if (asks.current === mine) setRead(next); };
    setRead(previous => ({ row: previous?.row, state: 'reading' }));
    try {
      await refreshPolled(DOCKET_FEED_PATH, { admin: true });
      if (!session || !exchange) { say({ state: 'failed' }); return; }
      const got = await apiGet<{ events?: unknown }>(`/sessions/${encodeURIComponent(session)}/turns/${exchange}/events`, { admin: true });
      const found = savedTurnEvents(got?.events).find((one): one is ApprovalEvent => one.kind === 'approval' && one.taskId === row.taskId);
      say(found ? { row: found, state: 'read' } : { state: 'failed' });
    } catch {
      say({ state: 'failed' });
    }
  }, [session, exchange, demo, row.taskId]);
  const gone = feed.state === 'empty';
  const waits = !status || status === 'blocked' || status === 'proposed';
  // Each time the docket lets it go, not only the first: it may have been held in between.
  useEffect(() => { if (gone && waits) void check(); }, [gone, check]); // eslint-disable-line react-hooks/exhaustive-deps

  if (entry) {
    return (
      <div className="n-tevents__card" data-approval-card={row.taskId}>
        <div className="n-docket__table"><ol className="n-docket__list" data-mode="live">
          <DocketEntryView key={entry.taskId} entry={entry} open={open} lang={known} mode="live" armed={armed === entry.taskId} anchored={false} now={now}
            busy={entry.memberIds.some(id => decisions.pending.has(id))} outcome={decisions.records.get(entry.taskId) ?? null}
            onOpen={(how = {}) => { setOpen(true); setArmed(how.arm ? entry.taskId : null); setFocus({ id: entry.taskId, on: how.focus ?? null }); }}
            onArm={on => setArmed(on ? entry.taskId : null)}
            onDecide={decision => decisions.decideEntry(entry, decision)} focus={focus?.id === entry.taskId ? focus.on : null} onFocused={() => setFocus(null)} />
        </ol></div>
      </div>
    );
  }
  const word = STATUS_WORDS[status];
  // "Waits for your decision" is said while the docket holds it or cannot be read, or on the hub's word of now.
  const state = gone && waits && read?.state !== 'read' ? (read?.state === 'failed' ? e.checkFailed : e.checking)
    : status === 'unknown' ? e.unknown : word ? String(e[word]) : status || e.checkFailed;
  return <>
    <Mark kind={STATUS_MARK[status] ?? 'unknown'} size="sm" lang={lang} />
    <span className="n-tevents__title">{shown.title || (shown.action ? kindWords(shown.action, known) : fmt(e.request, { id: row.taskId }))}</span>
    <span data-approval-state={status || 'unread'}>{state}</span>
    <span className="n-tevents__why">{[fmt(e.request, { id: row.taskId }), ...(shown.title && shown.action ? [kindWords(shown.action, known)] : []),
      ...(shown.reversible === undefined ? [] : [shown.reversible ? e.reversible : e.irreversible]),
      ...(row.subAgent ? [e.bySubAgent] : [])].join(' · ')}</span>
    {place && !SETTLED.has(status) && read?.state !== 'reading' && (gone || status !== '') &&
      <button type="button" className="n-link" onClick={() => { void check(); }}>{e.again}</button>}
    {[...decisions.records.values()].map(record => <OutcomeLine key={record.seq} lang={known} record={record} className="n-entry__outcome" />)}
  </>;
}

export interface TurnEventsProps {
  events: readonly TurnEvent[];
  /** Steps the hub did not list, past its limit. */
  leftOut?: number;
  /** The reply is being written: the list is open and is not announced word by word. */
  live?: boolean;
  /** The list stands under a message that has no reply. */
  unanswered?: boolean;
  place?: TurnPlace | null;
  floating?: boolean;
  demo?: boolean;
  lang: string;
}

export function TurnEvents({ events, leftOut = 0, live = false, unanswered = false, place = null, floating = false, demo = false, lang }: TurnEventsProps) {
  const e = turnEventWords(lang);
  const waiting = events.some(row => row.kind === 'approval' && (!row.status || row.status === 'blocked'));
  const [open, setOpen] = useState<boolean | null>(null);
  if (!events.length) return null;
  const away = floating || isFloatingDesktop();
  const count = (kind: TurnEvent['kind']) => events.filter(row => row.kind === kind).length;
  const label = live ? e.live : unanswered ? e.unanswered : e.done;
  const list = (
    <ol className="n-tevents__list" aria-label={label}>
      {events.map(row => (
        <li key={row.seq} data-turn-event={row.kind} data-state={row.kind === 'tool' ? row.state : undefined}>
          {row.kind === 'tool' ? <ToolRow row={row} lang={lang} />
            : row.kind === 'thought' ? <ThoughtRow row={row} lang={lang} />
            : away ? <ApprovalSlip ids={[row.taskId]} lang={lang} floating={floating} />
            : <ApprovalRow row={row} place={place} lang={lang} demo={demo} />}
        </li>
      ))}
    </ol>
  );
  const more = leftOut > 0 && <p className="n-tevents__why">{plural(lang, e.leftOut, leftOut)}</p>;
  if (live) return <div className="n-tevents" data-turn-events="live">{list}{more}</div>;
  const parts = ([['thought', e.thoughts], ['tool', e.tools], ['approval', e.approvals]] as const)
    .flatMap(([kind, form]) => count(kind) ? [plural(lang, form, count(kind))] : []);
  const shown = open ?? waiting;
  return (
    <details className="n-tevents" data-turn-events="saved" open={shown}
      onToggle={event => { const next = event.currentTarget.open; if (next !== shown) setOpen(next); }}>
      <summary>{label}: {parts.join(' · ')}</summary>
      {shown && <>{list}{more}</>}
    </details>
  );
}
