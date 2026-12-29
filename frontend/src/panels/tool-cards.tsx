/* H487 — the requests that wait as tool cards, in the Decision Inbox.

   A queued task (a terminal command, a kernel-gated tool) always had its card there. An MCP
   server's question, an older browser step or a client's request waited in a second queue that
   only a notification or the API showed. GET /autonomy/approvals (admin) lists both; this draws
   the second kind: what is asked, line by line, by whom, what silence does, and the answer.
   The arguments come from the hub with secrets masked. A request it could not send whole that
   way has no approve button until the owner asks to see it whole: it is then read from the
   action feed exactly as it is stored, secrets included, every character that would not be
   seen escaped. A request that was made several times over has one card for each, and the first
   of them can deny all of them at once; there is no such yes. A request with a form or a panel of its own is approved there. Approving takes the card's risk tier, like the queue's own cards. Below, how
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
import { defineStrings, pick } from '../frame/strings';
import { inTwo, pageIsRomanian, useRomanian } from '../page-lang';

export const TOOL_CARDS_PATH = '/autonomy/approvals';
export const WHOLE_CARDS_PATH = '/api/actions/pending';
const SHOWN = 10;

type Answer = { answer?: string; reason?: string | null; surface?: string | null; at?: string | null };
type Card = {
  ref?: string; source?: string; tool?: string; agent?: string; title?: string; tier?: number;
  expires_at?: string | null; scope?: string[]; scope_partial?: string | null;
  review_elsewhere?: string | null; response?: Answer | null;
};

type Alike = { id: string; leader_id: string; member_ids: string[]; snapshot: string };

/** The requests that are one request asked again, by the card that stands for them. Only what is
    all in the list: a card the owner cannot see is never answered with the others. */
export function alikeCards(reply: any): Record<string, Alike> {
  const listed = new Set(toolCards(reply).map((c) => c.ref));
  const found: Record<string, Alike> = {};
  for (const group of arr(reply, 'tool_card_groups')) {
    const ids = group?.member_ids;
    if (typeof group?.id !== 'string' || typeof group.snapshot !== 'string' || !Array.isArray(ids)
      || ids.length < 2 || !ids.includes(group.leader_id) || !ids.every((id: unknown) => listed.has(id as string))) continue;
    found[group.leader_id] = group;
  }
  return found;
}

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
export function expiryLine(expiresAt: unknown, ro = pageIsRomanian()): string {
  const t = inTwo(ro);
  const at = typeof expiresAt === 'string' ? new Date(expiresAt) : null;
  if (!at || Number.isNaN(at.getTime())) return t('no time limit · it does not run until you answer', 'fără limită de timp · nu rulează până nu răspunzi');
  return t(`expires ${showDateTime(at)} · unanswered, it does not run`, `expiră ${showDateTime(at)} · fără răspuns, nu rulează`);
}

const ANSWERS = defineStrings({
  en: { approved: 'approved', rejected: 'denied', deferred: 'deferred', other: 'answered',
    expired: 'expired without an answer · it did not run', withdrawn: 'withdrawn · it did not run' },
  ro: { approved: 'aprobată', rejected: 'refuzată', deferred: 'amânată', other: 'a primit răspuns',
    expired: 'a expirat fără răspuns · nu a rulat', withdrawn: 'retrasă · nu a rulat' },
});

/** An answer in words. Silence is never worded as a refusal. */
export function answerLine(answer: Answer | null | undefined, ro = pageIsRomanian()): string {
  const words: Record<string, string> = pick(ANSWERS, ro ? 'ro' : 'en');
  const said = words[String(answer?.answer)] || words.other;
  const where = answer?.surface ? ` · ${ro ? 'din' : 'from'} ${answer.surface}` : '';
  return said + where + (answer?.reason ? ` · “${answer.reason}”` : '');
}

export function ToolCardsInbox({ reply, error, onDecided, demo = false }:
  { reply: any; error?: string | null; onDecided?: () => void; demo?: boolean }) {
  const ro = useRomanian();
  const t = inTwo(ro);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [whole, setWhole] = useState<Record<string, string>>({});
  const [alikeSaid, setAlikeSaid] = useState('');   // the cards it speaks of are gone from the list
  if (error) {
    return <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 8 }}>
      {t('tool requests could not be read', 'cererile de instrumente nu au putut fi citite')} · {error}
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
      (r: any) => settle(answerLine(r?.action?.response, ro)),
      (err: any) => settle(t('refused', 'refuzat') + ' · ' + refusalReason(err)));
  };
  const denyAlike = (ref: string, group: Alike) => {
    if (demo || busy[ref]) return;
    const reason = (reasons[ref] || '').trim();
    setBusy((b) => ({ ...b, [ref]: true }));
    const settle = (text: string) => {
      setBusy((b) => ({ ...b, [ref]: false }));
      setAlikeSaid(text);
      if (onDecided) onDecided();
    };
    // The snapshot and the exact cards: one more that came meanwhile is not denied unseen.
    actA(`/api/actions/groups/${encodeURIComponent(group.id)}/reject`,
      { snapshot: group.snapshot, member_ids: group.member_ids, ...(reason ? { reason } : {}) },
      (r: any) => settle(t(`${arr(r, 'actions').length} requests denied`, `${arr(r, 'actions').length} cereri refuzate`)),
      (err: any) => settle(err?.status === 409
        ? t('none denied · these requests changed meanwhile, look at them again', 'niciuna refuzată · cererile s-au schimbat între timp, uită-te din nou la ele')
        : t('refused', 'refuzat') + ' · ' + refusalReason(err)));
  };
  const showWhole = (ref: string) => {
    if (demo || busy[ref]) return;
    setBusy((b) => ({ ...b, [ref]: true }));
    apiGet(WHOLE_CARDS_PATH, { admin: true }).then((feed) => {
      const found = arr(feed, 'actions').find((a: any) => a && a.id === ref);
      if (found) setWhole((w) => ({ ...w, [ref]: wholeText({ tool: found.tool, agent: found.agent, args: found.args }) }));
      setOutcome((o) => ({ ...o, [ref]: found ? '' : t('it no longer waits', 'nu mai așteaptă') }));
      if (!found && onDecided) onDecided();
    }).catch((err: any) => setOutcome((o) => ({ ...o, [ref]: t('it could not be read', 'nu a putut fi citită') + ' · ' + refusalReason(err, t('offline', 'hub-ul nu răspunde')) })))
      .finally(() => setBusy((b) => ({ ...b, [ref]: false })));
  };
  const alike = alikeCards(reply);
  if (!rows.length && !answered.length && !alikeSaid) return null;
  return (
    <div style={{ marginTop: 10 }}>
      {rows.length > 0 && <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
        {t('TOOL REQUESTS', 'CERERI DE INSTRUMENTE')} · {rows.length} {t('awaiting you', 'te așteaptă')}
      </div>}
      {alikeSaid && <div role="status" style={{ ...note, fontSize: 'var(--n-fs-meta)' }}>{alikeSaid}</div>}
      {rows.slice(0, SHOWN).map((c) => {
        const ref = String(c.ref);
        const same = alike[ref];
        const shownWhole = whole[ref] !== undefined;
        const unread = !c.review_elsewhere && c.scope_partial && !shownWhole;
        const blocked = c.review_elsewhere || unread;
        return <div key={ref} data-testid="tool-card">
          <Row>
            <span style={{ ...note, color: 'var(--ink-2)', overflowWrap: 'anywhere' }}>{c.title || c.tool}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
              <Tag>{c.tool}</Tag>
              <Tag>{c.agent || t('unknown', 'necunoscut')}</Tag>
              {!blocked && <ConfirmAction tier={typeof c.tier === 'number' ? c.tier : Number.NaN} label={t('approve once', 'aprobă o dată')} phrase="APPROVE"
                enterConfirms={false} repeatConfirms={false} ariaLabel={`${t('approve', 'aprobă')} ${ref}`} inputLabel={t(`type APPROVE to approve ${ref}`, `scrie APPROVE ca să aprobi ${ref}`)}
                armedLabel={t('confirm approve', 'confirmă aprobarea')}
                groupLabel={ro ? `confirmarea aprobării ${ref}` : undefined} disabled={demo || !!busy[ref]} onConfirm={() => decide(ref, true)} />}
              <button className="tool-btn" aria-label={`${t('deny', 'refuză')} ${ref}`} disabled={demo || !!busy[ref]}
                onClick={(ev) => { if (ev.detail <= 1) decide(ref, false); }}>{t('deny', 'refuză')}</button>
              {same && <button className="tool-btn" disabled={demo || !!busy[ref]}
                onClick={(ev) => { if (ev.detail <= 1) denyAlike(ref, same); }}>{t(`deny all ${same.member_ids.length} alike`, `refuză toate cele ${same.member_ids.length} la fel`)}</button>}
            </span>
          </Row>
          <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflow: 'auto' }}>
            {shownWhole ? <div data-testid="whole-request">{whole[ref]}</div>
              : (c.scope || []).map((line, i) => <div key={i}>{line}</div>)}
          </div>
          <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{expiryLine(c.expires_at, ro)}</div>
          {same && <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            {t(`the same request waits ${same.member_ids.length} times · a yes counts for this one only`, `aceeași cerere așteaptă de ${same.member_ids.length} ori · un da este doar pentru aceasta`)}
          </div>}
          {blocked && <div role="note" style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
            {c.review_elsewhere ? `${t('to approve it,', 'ca s-o aprobi,')} ${c.review_elsewhere}` : <>
              {t('not all of it is shown', 'nu este arătată toată')}: {c.scope_partial} · {t('read it whole to approve it', 'citește-o întreagă ca s-o aprobi')}{' '}
              <button className="tool-btn" aria-label={t(`show ${ref} whole`, `arată ${ref} întreagă`)} disabled={demo || !!busy[ref]}
                onClick={() => showWhole(ref)}>{t('show it whole', 'arat-o întreagă')}</button>
            </>}
          </div>}
          {shownWhole && <div role="note" style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            {t('the whole request, exactly as stored', 'cererea întreagă, exact cum este păstrată')} · {whole[ref].length} {t('characters', 'caractere')}
          </div>}
          <input value={reasons[ref] || ''} maxLength={280} aria-label={`${t('reason for', 'motivul pentru')} ${ref}`} disabled={demo}
            placeholder={t('Your decision reason (optional)', 'Motivul hotărârii tale (opțional)')} style={{ ...inpS, width: '100%' }}
            onChange={(ev) => { const text = ev.target.value; setReasons((r) => ({ ...r, [ref]: text })); }} />
          {outcome[ref] && <div role="status" style={{ ...note, fontSize: 'var(--n-fs-meta)' }}>{outcome[ref]}</div>}
        </div>;
      })}
      {rows.length > SHOWN && <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
        {t(`${rows.length - SHOWN} more after these are decided`, `încă ${rows.length - SHOWN}, după ce le hotărăști pe acestea`)}
      </div>}
      {answered.length > 0 && <details style={{ marginTop: 6 }}>
        <summary style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{t('LAST ANSWERS', 'ULTIMELE RĂSPUNSURI')} · {answered.length}</summary>
        {answered.map((c) => <div key={String(c.ref)} style={{ ...note, fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>
          <span style={mono}>{c.ref}</span> {c.title || c.tool} — {answerLine(c.response, ro)}
        </div>)}
      </details>}
    </div>
  );
}
