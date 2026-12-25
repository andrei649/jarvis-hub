/* H487 — the requests that wait as tool cards, in the Decision Inbox.

   A queued task (a terminal command, a kernel-gated tool) always had its card there. An MCP
   server's question, an older browser step or a client's request waited in a second queue that
   only a notification or the API showed. GET /autonomy/approvals (admin) lists both; this draws
   the second kind: what is asked, line by line, by whom, what silence does, and the answer.
   The arguments come from the hub with secrets masked. A request it could not send whole that
   way has no approve button until the owner asks to see it whole: it is then read from the
   action feed exactly as it is stored, secrets included, every character that would not be
   seen escaped. A request with a form or a panel of its own is approved there. Approving takes the card's risk tier, like the queue's own cards. Below, how
   the last requests of either kind were answered: a no, a time that ran out and a withdrawn
   request are three different things.

   Cards with a review of their own (skill changes, skill batches, held memory writes) are left
   to it. */
import React, { useState } from 'react';
import { Row, Tag, actA, arr, inpS, mono, note, refusalReason } from '../panel-kit';
import { LABEL } from '../theme/type';
import { ConfirmAction } from '../confirm';
import { apiGet } from '../api/client';
import { showDateTime } from '../clock';

export const TOOL_CARDS_PATH = '/autonomy/approvals';
export const WHOLE_CARDS_PATH = '/api/actions/pending';
const SHOWN = 10;

type Answer = { answer?: string; reason?: string | null; surface?: string | null; at?: string | null };
type Card = {
  ref?: string; source?: string; tool?: string; agent?: string; title?: string; tier?: number;
  expires_at?: string | null; scope?: string[]; scope_partial?: string | null;
  review_elsewhere?: string | null; response?: Answer | null;
};

/** The cards this list decides: those no other review owns. */
export function toolCards(reply: any): Card[] {
  return arr(reply, 'tool_cards').filter((c: any) => c && typeof c.ref === 'string' && c.source !== 'review');
}

// Controls, format, private and unassigned characters, separators other than a space, and the
// fillers and selectors a screen draws as nothing or as a blank.
const UNSEEN = /[\p{C}\p{Zl}\p{Zp}\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\u{e0100}-\u{e01ef}]/gu;

/** A stored request as exact text: JSON, one per line, nothing masked or cut, and
    every character that would not be seen written as its escape. */
export function wholeText(args: unknown): string {
  return JSON.stringify(args ?? {}, null, 2).split('\n').map((line) => line.replace(UNSEEN, (ch) =>
    Array.from({ length: ch.length }, (_, i) => '\\u' + ch.charCodeAt(i).toString(16).padStart(4, '0')).join(''))).join('\n');
}

/** What silence does to a request, on its card. */
export function expiryLine(expiresAt: unknown): string {
  const at = typeof expiresAt === 'string' ? new Date(expiresAt) : null;
  if (!at || Number.isNaN(at.getTime())) return 'no time limit · it does not run until you answer';
  return `expires ${showDateTime(at)} · unanswered, it does not run`;
}

/** An answer in words. Silence is never worded as a refusal. */
export function answerLine(answer: Answer | null | undefined): string {
  const words: Record<string, string> = { approved: 'approved', rejected: 'denied', deferred: 'deferred',
    expired: 'expired without an answer · it did not run', withdrawn: 'withdrawn · it did not run' };
  const said = words[String(answer?.answer)] || 'answered';
  const where = answer?.surface ? ` · from ${answer.surface}` : '';
  return said + where + (answer?.reason ? ` · “${answer.reason}”` : '');
}

export function ToolCardsInbox({ reply, error, onDecided, demo = false }:
  { reply: any; error?: string | null; onDecided?: () => void; demo?: boolean }) {
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [whole, setWhole] = useState<Record<string, string>>({});
  if (error) {
    return <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 8 }}>
      tool requests could not be read · {error}
    </div>;
  }
  const rows = toolCards(reply);
  const answered: Card[] = arr(reply, 'answered').filter((c: any) => c && c.response);
  const decide = (ref: string, approved: boolean) => {
    if (demo || busy[ref]) return;
    const reason = (reasons[ref] || '').trim();
    setBusy((b) => ({ ...b, [ref]: true }));
    const settle = (text: string) => {
      setBusy((b) => ({ ...b, [ref]: false }));
      setOutcome((o) => ({ ...o, [ref]: text }));
      if (onDecided) onDecided();
    };
    // The hub's answer is what is shown: a card that expired meanwhile was not approved.
    actA(`/api/actions/${encodeURIComponent(ref)}/decide`, { approved, ...(reason ? { reason } : {}) },
      (r: any) => settle(answerLine(r?.action?.response)),
      (err: any) => settle('refused · ' + refusalReason(err)));
  };
  const showWhole = (ref: string) => {
    if (demo || busy[ref]) return;
    setBusy((b) => ({ ...b, [ref]: true }));
    apiGet(WHOLE_CARDS_PATH, { admin: true }).then((feed) => {
      const found = arr(feed, 'actions').find((a: any) => a && a.id === ref);
      if (found) setWhole((w) => ({ ...w, [ref]: wholeText({ tool: found.tool, agent: found.agent, args: found.args }) }));
      setOutcome((o) => ({ ...o, [ref]: found ? '' : 'it no longer waits' }));
      if (!found && onDecided) onDecided();
    }).catch((err: any) => setOutcome((o) => ({ ...o, [ref]: 'it could not be read · ' + refusalReason(err, 'offline') })))
      .finally(() => setBusy((b) => ({ ...b, [ref]: false })));
  };
  if (!rows.length && !answered.length) return null;
  return (
    <div style={{ marginTop: 10 }}>
      {rows.length > 0 && <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
        TOOL REQUESTS · {rows.length} awaiting you
      </div>}
      {rows.slice(0, SHOWN).map((c) => {
        const ref = String(c.ref);
        const shownWhole = whole[ref] !== undefined;
        const unread = !c.review_elsewhere && c.scope_partial && !shownWhole;
        const blocked = c.review_elsewhere || unread;
        return <div key={ref} data-testid="tool-card">
          <Row>
            <span style={{ ...note, color: 'var(--ink-2)', overflowWrap: 'anywhere' }}>{c.title || c.tool}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
              <Tag>{c.tool}</Tag>
              <Tag>{c.agent || 'unknown'}</Tag>
              {!blocked && <ConfirmAction tier={typeof c.tier === 'number' ? c.tier : Number.NaN} label="approve once" phrase="APPROVE"
                enterConfirms={false} repeatConfirms={false} ariaLabel={`approve ${ref}`} inputLabel={`type APPROVE to approve ${ref}`}
                armedLabel="confirm approve" disabled={demo || !!busy[ref]} onConfirm={() => decide(ref, true)} />}
              <button className="tool-btn" aria-label={`deny ${ref}`} disabled={demo || !!busy[ref]}
                onClick={(ev) => { if (ev.detail <= 1) decide(ref, false); }}>deny</button>
            </span>
          </Row>
          <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflow: 'auto' }}>
            {shownWhole ? <div data-testid="whole-request">{whole[ref]}</div>
              : (c.scope || []).map((line, i) => <div key={i}>{line}</div>)}
          </div>
          <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{expiryLine(c.expires_at)}</div>
          {blocked && <div role="note" style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
            {c.review_elsewhere ? `to approve it, ${c.review_elsewhere}` : <>
              not all of it is shown: {c.scope_partial} · read it whole to approve it{' '}
              <button className="tool-btn" aria-label={`show ${ref} whole`} disabled={demo || !!busy[ref]}
                onClick={() => showWhole(ref)}>show it whole</button>
            </>}
          </div>}
          {shownWhole && <div role="note" style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            the whole request, exactly as stored · {whole[ref].length} characters
          </div>}
          <input value={reasons[ref] || ''} maxLength={280} aria-label={`reason for ${ref}`} disabled={demo}
            placeholder="Your decision reason (optional)" style={{ ...inpS, width: '100%' }}
            onChange={(ev) => { const text = ev.target.value; setReasons((r) => ({ ...r, [ref]: text })); }} />
          {outcome[ref] && <div role="status" style={{ ...note, fontSize: 'var(--n-fs-meta)' }}>{outcome[ref]}</div>}
        </div>;
      })}
      {rows.length > SHOWN && <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
        {rows.length - SHOWN} more after these are decided
      </div>}
      {answered.length > 0 && <details style={{ marginTop: 6 }}>
        <summary style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>LAST ANSWERS · {answered.length}</summary>
        {answered.map((c) => <div key={String(c.ref)} style={{ ...note, fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>
          <span style={mono}>{c.ref}</span> {c.title || c.tool} — {answerLine(c.response)}
        </div>)}
      </details>}
    </div>
  );
}
