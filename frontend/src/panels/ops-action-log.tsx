/* H160 — what a restart, an update, a rollback or an upstream check is doing, live and to the
   end. The hub streams the log of the action under way (GET /api/admin/ops/actions/stream).
   A restart ends that connection: the page keeps the lines it has, connects again until the
   hub answers, and the hub that started goes on with the same action. So "done" is what the
   new process says, never what the old one hoped. Owner only: for anyone else the hub refuses
   the stream and nothing is shown. */
import React, { useEffect, useRef, useState } from 'react';
import { apiFollow } from '../api/client';
import { Card, Tag, mono } from '../panel-kit';

export const OPS_STREAM_PATH = '/api/admin/ops/actions/stream';

export type OpsAction = { id: string; kind: string; status: 'running' | 'ok' | 'failed'; phase?: string | null;
  dropped?: number; ended_at?: number | null;
  /** how an update or a rollback ended, once the hub that started last has said so */
  result?: { result?: string | null } | null;
  /** taken up after a restart: it only tells how that went, and another action may start */
  reporting?: boolean };
type Frame = { type?: string; action: OpsAction | null; from: number; lines: string[] };
export type OpsLog = { action: OpsAction | null; lines: string[];
  /** live: connected · away: the hub is not answering · refused: not the owner, or an older hub */
  link: 'connecting' | 'live' | 'away' | 'refused' };

const EMPTY: OpsLog = { action: null, lines: [], link: 'connecting' };

/** The log after one frame: new lines are appended; a frame that does not follow the lines
    already shown (another action, a new connection, lines the hub dropped) replaces them. */
export function applyFrame(log: OpsLog, next: number, frame: Frame): [OpsLog, number] {
  const lines = Array.isArray(frame.lines) ? frame.lines : [];
  if (!frame.action) return [{ ...EMPTY, link: 'live' }, 0];
  const follows = log.action?.id === frame.action.id && frame.from === next;
  return [{ action: frame.action, lines: follows ? [...log.lines, ...lines] : lines, link: 'live' }, frame.from + lines.length];
}

const useVisible = () => {
  const [visible, setVisible] = useState(() => !document.hidden);
  useEffect(() => {
    const changed = () => setVisible(!document.hidden);
    document.addEventListener('visibilitychange', changed);
    return () => document.removeEventListener('visibilitychange', changed);
  }, []);
  return visible;
};

/** Follow the hub's actions while the component is mounted and `on`. A tab in the background
    lets its connection go (a browser keeps few of them) and gets the whole log on return. */
export function useOpsAction(retryMs = 1500, on = true): OpsLog {
  const [log, setLog] = useState<OpsLog>(EMPTY);
  const last = useRef<OpsLog>(EMPTY);
  const follow = useVisible() && on;
  useEffect(() => {
    if (!follow) return undefined;
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let shown = last.current;
    let next = 0;
    const show = (value: OpsLog) => { if (stop.signal.aborted) return; shown = value; last.current = value; setLog(value); };
    const connect = async () => {
      next = -1;                       // a new connection sends the whole log first
      let refused = false;
      try {
        await apiFollow(OPS_STREAM_PATH, (frame: Frame) => {
          if (frame?.type !== 'ops_action') return;
          const [value, upTo] = applyFrame(shown, next, frame);
          next = upTo;
          show(value);
        }, { admin: true, signal: stop.signal });
      } catch (err: any) {
        refused = [401, 403, 404, 422].includes(err?.status);
      }
      if (stop.signal.aborted) return;
      show({ ...shown, link: refused ? 'refused' : 'away' });
      if (!refused) timer = setTimeout(connect, retryMs);
    };
    void connect();
    return () => { stop.abort(); if (timer) clearTimeout(timer); };
  }, [retryMs, follow]);
  return log;
}

const NAMES: Record<string, string> = { restart: 'Restart', update: 'Update', rollback: 'Rollback', fetch: 'Update check', uninstall: 'Uninstall' };
export const actionName = (kind: string) => NAMES[kind] || kind;

/** H173: how an update that went through its restart ended, for the person who was watching it. */
const OUTCOMES: Record<string, string> = {
  'update:verified': 'Update finished: Nerva runs the new version',
  'update:rolled_back': 'Update did not go through: Nerva is back on the version before it. The log says why',
  'update:rollback_incomplete': 'Update did not go through, and going back is not complete: see "action needed" in Settings, Restart and update',
  'rollback:rolled_back': 'Rollback finished: Nerva runs the version before the update',
  'rollback:rollback_incomplete': 'Rollback is not complete: see "action needed" in Settings, Restart and update',
};
/** The hub that answers now may serve other pages than the ones this tab has loaded. */
const newPages = (a: OpsAction) => a.status !== 'running' && `${a.kind}:${a.result?.result || ''}` in OUTCOMES;

/** One sentence: what is happening, or how it ended. */
export function actionState(log: OpsLog): string {
  const a = log.action;
  if (!a) return '';
  if (a.status !== 'running' && a.phase === 'restart_needed') return `${actionName(a.kind)}: restart Nerva to finish it`;
  const said = OUTCOMES[`${a.kind}:${a.result?.result || ''}`];
  if (a.status !== 'running' && said) return said;
  if (a.status === 'ok') return `${actionName(a.kind)} finished`;
  if (a.status === 'failed') return `${actionName(a.kind)} did not succeed: the last lines say why`;
  if (log.link === 'refused') return `${actionName(a.kind)}: this page may no longer follow it; reload the page and sign in again`;
  if (log.link === 'away' && a.kind === 'uninstall') return 'Uninstall: Nerva has stopped. The receipt named in the log says what was removed';
  if (log.link === 'away') return `${actionName(a.kind)}: Nerva is not answering right now; this log goes on when it is back`;
  return `${actionName(a.kind)} in progress${a.phase ? ` · ${a.phase.replace(/_/g, ' ')}` : ''}`;
}

export function OpsLogView({ log }: { log: OpsLog }) {
  const box = useRef<HTMLPreElement>(null);
  const atEnd = useRef(true);
  useEffect(() => {
    if (box.current && atEnd.current) box.current.scrollTop = box.current.scrollHeight;
  }, [log.lines]);
  if (!log.action) return null;
  const { status, dropped } = log.action;
  return <div>
    <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
      <Tag c={status === 'ok' ? 'var(--green)' : status === 'failed' ? 'var(--red)' : 'var(--amber)'}>{status}</Tag> {actionState(log)}
      {newPages(log.action) && <> <button className="tool-btn" type="button" onClick={() => window.location.reload()}>reload this page</button></>}
    </div>
    {!!dropped && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{dropped} earlier line(s) are no longer kept</div>}
    <pre ref={box} role="log" aria-label="action log" tabIndex={0}
      onScroll={(ev) => { const el = ev.currentTarget; atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}
      style={{ ...mono, fontSize: 'var(--n-fs-meta)', maxHeight: 220, overflow: 'auto', background: 'var(--surface)', padding: 6, marginTop: 6 }}>{log.lines.join('\n')}</pre>
  </div>;
}

/** The action the owner put away last; it stays away when the page is left and opened again. */
let putAway: string | null = null;

/** The log as a card on a page that is not about the hub itself: only while there is an action
    to show, and the owner can put it away. The next action brings it back. */
export function OpsActionLog({ retryMs }: { retryMs?: number }) {
  const log = useOpsAction(retryMs);
  const [hidden, setHidden] = useState<string | null>(putAway);
  if (!log.action || hidden === log.action.id) return null;
  const { id, kind } = log.action;
  return <Card title={actionName(kind).toUpperCase()} live={log.link === 'live' ? 'live' : undefined}>
    <OpsLogView log={log} />
    <button className="tool-btn" type="button" style={{ marginTop: 6 }} onClick={() => { putAway = id; setHidden(id); }}>dismiss</button>
  </Card>;
}
