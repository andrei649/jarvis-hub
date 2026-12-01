import React, { useEffect, useState } from 'react';
import { fmt, pick, type Lang } from '../frame/strings';
import { fetchWorkshopCardDiff } from './api';
import { WORKSHOP_STRINGS } from './strings';
import type { DiffRow, WorkshopCard, WorkshopDiff } from './types';

function computeLocalDiff(fromText: string, toText: string, fromV: number, toV: number): WorkshopDiff {
  const a = (fromText || '').split(/\r?\n/);
  const b = (toText || '').split(/\r?\n/);
  const maxLen = Math.max(a.length, b.length);
  const rows: DiffRow[] = [];
  let added = 0;
  let removed = 0;
  let unchanged = 0;
  for (let i = 0; i < maxLen; i += 1) {
    const l = a[i];
    const r = b[i];
    if (l === r) {
      unchanged += 1;
      rows.push({ kind: 'equal', left_line: i + 1, right_line: i + 1, left_text: l ?? '', right_text: r ?? '' });
    } else if (l === undefined) {
      added += 1;
      rows.push({ kind: 'add', left_line: null, right_line: i + 1, left_text: '', right_text: r ?? '' });
    } else if (r === undefined) {
      removed += 1;
      rows.push({ kind: 'del', left_line: i + 1, right_line: null, left_text: l, right_text: '' });
    } else {
      added += 1;
      removed += 1;
      rows.push({ kind: 'change', left_line: i + 1, right_line: i + 1, left_text: l, right_text: r });
    }
  }
  return {
    card_id: 'local',
    from_version: fromV,
    to_version: toV,
    from_label: `v${fromV}`,
    to_label: `v${toV}`,
    unified: '',
    rows,
    stats: { added, removed, unchanged },
  };
}

export interface VersionDiffViewProps {
  boardId: string;
  card: WorkshopCard;
  lang: Lang | string;
  demo?: boolean;
  initialAnchor?: string;
  onRollback: (version: number) => void;
  onAddComment: (anchor: string, text: string) => void;
  onToggleResolveComment: (commentId: string, resolved: boolean) => void;
  onRefineWithComments: () => void;
}

export function VersionDiffView({
  boardId,
  card,
  lang,
  demo,
  initialAnchor = '',
  onRollback,
  onAddComment,
  onToggleResolveComment,
  onRefineWithComments,
}: VersionDiffViewProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const versions = card.versions || [];
  const latestV = versions.length > 0 ? versions[versions.length - 1].version : 1;
  const prevV = versions.length >= 2 ? versions[versions.length - 2].version : latestV;

  const [fromV, setFromV] = useState<number>(prevV);
  const [toV, setToV] = useState<number>(latestV);
  const [diff, setDiff] = useState<WorkshopDiff | null>(null);
  const [anchor, setAnchor] = useState<string>(initialAnchor);
  const [commentText, setCommentText] = useState<string>('');

  useEffect(() => {
    if (initialAnchor) setAnchor(initialAnchor);
  }, [initialAnchor]);

  useEffect(() => {
    setToV(latestV);
    setFromV(versions.length >= 2 ? versions[versions.length - 2].version : latestV);
  }, [card.id, latestV, versions.length]);

  useEffect(() => {
    const vFromObj = versions.find((v) => v.version === fromV) || versions[0];
    const vToObj = versions.find((v) => v.version === toV) || versions[versions.length - 1];
    if (!vFromObj || !vToObj) return;
    if (demo) {
      setDiff(computeLocalDiff(vFromObj.content, vToObj.content, vFromObj.version, vToObj.version));
      return;
    }
    let cancelled = false;
    fetchWorkshopCardDiff(boardId, card.id, vFromObj.version, vToObj.version)
      .then((res) => { if (!cancelled && res?.diff) setDiff(res.diff); })
      .catch(() => {
        if (!cancelled) {
          setDiff(computeLocalDiff(vFromObj.content, vToObj.content, vFromObj.version, vToObj.version));
        }
      });
    return () => { cancelled = true; };
  }, [boardId, card.id, fromV, toV, demo, versions]);

  const openCommentsCount = (card.comments || []).filter((c) => !c.resolved).length;

  return (
    <div className="n-ws-review" data-card-review={card.id}>
      <div className="n-ws-review__col">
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
              <button
                type="button"
                className="n-btn"
                onClick={() => onRollback(fromV)}
              >
                {fmt(s.rollbackBtn, { ver: `v${fromV}` })}
              </button>
            )}
          </div>
        </div>

        {diff && (
          <div className="n-ws-diffmeta">
            {fmt(s.diffStats, diff.stats)}
          </div>
        )}

        {diff && diff.stats.added === 0 && diff.stats.removed === 0 ? (
          <p className="n-ws-empty">{s.noChanges}</p>
        ) : (
          <div className="n-ws-difftable" role="region" aria-label="Side by side version diff">
            {(diff?.rows || []).slice(0, 120).map((row, idx) => (
              <div key={idx} className={`n-ws-diffrow n-ws-diffrow--${row.kind}`}>
                <span className="n-ws-diffnum">{row.left_line ?? ''}</span>
                <code className="n-ws-diffcell">{row.left_text}</code>
                <span className="n-ws-diffnum">{row.right_line ?? ''}</span>
                <code className="n-ws-diffcell">{row.right_text}</code>
              </div>
            ))}
          </div>
        )}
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
            aria-label="Comment anchor"
            onChange={(e) => setAnchor(e.target.value)}
          />
          <div className="n-ws-commentform__row">
            <input
              className="n-field"
              style={{ flex: 1 }}
              placeholder={s.commentTextPlaceholder}
              value={commentText}
              aria-label="Comment text"
              onChange={(e) => setCommentText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && commentText.trim()) {
                  onAddComment(anchor.trim() || 'general', commentText.trim());
                  setCommentText('');
                }
              }}
            />
            <button
              type="button"
              className="n-btn"
              onClick={() => {
                if (!commentText.trim()) return;
                onAddComment(anchor.trim() || 'general', commentText.trim());
                setCommentText('');
              }}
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
