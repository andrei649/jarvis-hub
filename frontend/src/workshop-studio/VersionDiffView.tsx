import React, { useEffect, useState } from 'react';
import { fmt, pick, type Lang } from '../frame/strings';
import { fetchWorkshopCardDiff } from './api';
import { InteractivePreview, parseInteractivePreview } from './InteractivePreview';
import { WORKSHOP_STRINGS } from './strings';
import type { WorkshopCard, WorkshopDiff, WorkshopProposal } from './types';

export interface VersionDiffViewProps {
  boardId: string;
  card: WorkshopCard;
  lang: Lang | string;
  initialAnchor?: string;
  onRollback: (version: number) => void;
  onAddComment: (anchor: string, text: string) => Promise<boolean>;
  onToggleResolveComment: (commentId: string, resolved: boolean) => void;
  onRefineWithComments: () => void;
  proposal?: WorkshopProposal | null;
  proposalStale?: boolean;
  acceptedHunkIds?: string[];
  onToggleHunk?: (id: string) => void;
  onApplyProposal?: () => void;
  onRejectProposal?: () => void;
  onUndoAccepted?: () => void;
  busy?: boolean;
}

export function VersionDiffView({
  boardId,
  card,
  lang,
  initialAnchor = '',
  onRollback,
  onAddComment,
  onToggleResolveComment,
  onRefineWithComments,
  proposal,
  proposalStale = false,
  acceptedHunkIds = [],
  onToggleHunk,
  onApplyProposal,
  onRejectProposal,
  onUndoAccepted,
  busy = false,
}: VersionDiffViewProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const candidate = card.kind === 'code' && proposal?.hunks.length === 1 ? proposal.hunks[0] : undefined;
  const preview = candidate && parseInteractivePreview(candidate.old_text).ok
    && parseInteractivePreview(candidate.new_text).ok ? candidate : null;
  const versions = card.versions || [];
  const latestV = versions.length > 0 ? versions[versions.length - 1].version : 1;
  const prevV = versions.length >= 2 ? versions[versions.length - 2].version : latestV;

  const [fromV, setFromV] = useState<number>(prevV);
  const [toV, setToV] = useState<number>(latestV);
  const [diff, setDiff] = useState<WorkshopDiff | null>(null);
  const [diffError, setDiffError] = useState(false);
  const [anchor, setAnchor] = useState<string>(initialAnchor);
  const [commentText, setCommentText] = useState<string>('');
  const [commentBusy, setCommentBusy] = useState(false);

  const submitComment = async () => {
    if (!commentText.trim() || commentBusy) return;
    setCommentBusy(true);
    try { if (await onAddComment(anchor.trim() || 'general', commentText.trim())) setCommentText(''); }
    finally { setCommentBusy(false); }
  };

  useEffect(() => {
    if (initialAnchor) setAnchor(initialAnchor);
  }, [initialAnchor]);

  useEffect(() => {
    setToV(latestV);
    setFromV(versions.length >= 2 ? versions[versions.length - 2].version : latestV);
  }, [card.id, latestV, versions.length]);

  useEffect(() => {
    let cancelled = false;
    setDiff(null);
    setDiffError(false);
    fetchWorkshopCardDiff(boardId, card.id, fromV, toV)
      .then((res) => { if (!cancelled) setDiff(res.diff); })
      .catch(() => { if (!cancelled) setDiffError(true); });
    return () => { cancelled = true; };
  }, [boardId, card.id, fromV, toV]);

  const openCommentsCount = (card.comments || []).filter((c) => !c.resolved).length;

  return (
    <div className="n-ws-review" data-card-review={card.id}>
      <div className="n-ws-review__col">
        {proposal && <section className="n-ws-proposal" aria-label={s.proposalHeading}>
          <div className="n-ws-review__head"><strong>{s.proposalHeading}</strong>
            <button type="button" className="n-btn" onClick={onRejectProposal}>{s.rejectProposal}</button>
          </div>
          {proposalStale && <p role="alert">{s.staleProposal}</p>}
          {preview ? <>
            <p>{lang === 'ro'
              ? 'Testează propunerea înainte să o accepți. Valorile introduse aici sunt temporare. Se salvează doar definiția propusă.'
              : 'Try the proposed version before accepting it. Test inputs here are temporary. Only the proposed definition will be saved.'}</p>
            <InteractivePreview key={proposal.id} source={preview.new_text} lang={lang} initiallyOpen />
          </> : <p>{s.proposalNote}</p>}
          <div className="n-ws-proposal__hunks">
            {proposal.hunks.map((hunk) => <label key={hunk.id} className="n-ws-proposal__hunk">
              <input type="checkbox" checked={acceptedHunkIds.includes(hunk.id)} onChange={() => onToggleHunk?.(hunk.id)} />
              {preview ? <span>{lang === 'ro' ? 'Înlocuiește versiunea curentă cu propunerea' : 'Replace the current version with this proposal'}</span> : <>
                <span>{fmt(s.proposalLines, { from: hunk.start_line, to: hunk.end_line })}</span>
                <del>{hunk.old_text || '∅'}</del><ins>{hunk.new_text || '∅'}</ins>
              </>}
            </label>)}
          </div>
          {preview && <details className="n-ws-source"><summary>{lang === 'ro' ? 'Compară definițiile' : 'Compare definitions'}</summary>
            <pre className="n-ws-pre"><del>{preview.old_text}</del></pre>
            <pre className="n-ws-pre"><ins>{preview.new_text}</ins></pre>
          </details>}
          <button type="button" className="n-btn n-btn--primary" disabled={busy || proposalStale || !acceptedHunkIds.length}
            onClick={onApplyProposal}>{s.acceptSelected} ({acceptedHunkIds.length})</button>
        </section>}
        {onUndoAccepted && <button type="button" className="n-btn" disabled={busy} onClick={onUndoAccepted}>{s.undoAccepted}</button>}
        <div className="n-ws-review__head">
          <strong>{s.diffHeading}</strong>
          <div className="n-ws-review__controls">
            <label>
              {s.fromVersion}{' '}
              <select
                className="n-field n-ws-select"
                value={fromV}
                onChange={(e) => setFromV(Number(e.target.value))}
              >
                {versions.map((v) => (
                  <option key={v.version} value={v.version}>v{v.version} · {v.author}</option>
                ))}
              </select>
            </label>
            <label>
              {s.toVersion}{' '}
              <select
                className="n-field n-ws-select"
                value={toV}
                onChange={(e) => setToV(Number(e.target.value))}
              >
                {versions.map((v) => (
                  <option key={v.version} value={v.version}>v{v.version} · {v.author}</option>
                ))}
              </select>
            </label>
            {fromV !== latestV && (
              <>
                <button
                  type="button"
                  className="n-btn"
                  disabled={busy}
                  onClick={() => onRollback(fromV)}
                >
                  {fmt(s.rollbackBtn, { ver: `v${fromV}` })}
                </button>
                <span className="n-ws-diffmeta">
                  {fmt(s.rollbackTargetMeta, { from: `v${fromV}`, next: latestV + 1 })}
                </span>
              </>
            )}
          </div>
        </div>

        {diffError && <p role="alert">{lang === 'ro' ? 'Diferențele dintre versiuni sunt indisponibile.' : 'Version comparison is unavailable.'}</p>}
        {diff && (
          <div className="n-ws-diffmeta">
            {fmt(s.diffStats, diff.stats)}
          </div>
        )}

        {diff && (diff.stats.added === 0 && diff.stats.removed === 0 ? (
          <p className="n-ws-empty">{s.noChanges}</p>
        ) : (
          <div className="n-ws-difftable" role="region" tabIndex={0} aria-label={s.diffRegionAria}>
            {(diff?.rows || []).slice(0, 120).map((row, idx) => (
              <div key={idx} className={`n-ws-diffrow n-ws-diffrow--${row.kind}`}>
                <span className="n-ws-diffnum">{row.left_line ?? ''}</span>
                <code className="n-ws-diffcell">{row.left_text}</code>
                <span className="n-ws-diffnum">{row.right_line ?? ''}</span>
                <code className="n-ws-diffcell">{row.right_text}</code>
              </div>
            ))}
          </div>
        ))}
      </div>

      <div className="n-ws-review__col">
        <div className="n-ws-review__head">
          <strong>{s.commentsHeading}</strong>
          {openCommentsCount > 0 && (
            <button type="button" className="n-btn n-btn--primary" onClick={onRefineWithComments}>
              {s.refineWithCommentsBtn} ({openCommentsCount})
            </button>
          )}
        </div>

        <div className="n-ws-commentform">
          <input
            className="n-field"
            placeholder={s.commentAnchorPlaceholder}
            value={anchor}
            aria-label={s.commentAnchorAria}
            onChange={(e) => setAnchor(e.target.value)}
          />
          <div className="n-ws-commentform__row">
            <input
              className="n-field"
              style={{ flex: 1 }}
              placeholder={s.commentTextPlaceholder}
              value={commentText}
              aria-label={s.commentTextAria}
              onChange={(e) => setCommentText(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void submitComment(); }}
            />
            <button
              type="button"
              className="n-btn"
              disabled={commentBusy || !commentText.trim()}
              onClick={() => void submitComment()}
            >
              {s.addCommentBtn}
            </button>
          </div>
        </div>

        {(card.comments || []).length === 0 ? (
          <p className="n-ws-empty">{s.noComments}</p>
        ) : (
          <div className="n-ws-commentlist">
            {(card.comments || []).map((cmt) => (
              <div key={cmt.id} className={`n-ws-comment${cmt.resolved ? ' is-resolved' : ''}`}>
                <div className="n-ws-comment__top">
                  <span className="n-tag">@{cmt.anchor}</span>
                  <span className="n-ws-comment__author">{cmt.author}</span>
                  <button
                    type="button"
                    className="n-btn"
                    onClick={() => onToggleResolveComment(cmt.id, !cmt.resolved)}
                  >
                    {cmt.resolved ? s.reopenBtn : s.resolveBtn}
                  </button>
                </div>
                <p className="n-ws-comment__body">{cmt.text}</p>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
