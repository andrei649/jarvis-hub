/* A background review that finished (H403), in the frame of every page: what it did, in the hub's
   own line, until the owner reads it. No message has to be sent for it to show, and what is
   dismissed here is not said again beside a chat reply. The hub decides what the line may say
   (display.memory_notifications); nothing is drawn in demo mode, for a reader who is not the
   owner, or when nothing waits. */
import React, { useState } from 'react';
import { apiPost } from '../api/client';
import { routeHref } from '../hud-routing';
import { useReviewNotices } from '../signals/hooks';
import { Mark, clockTime } from './kit';
import { REVIEW_NOTICE_STRINGS } from './frame-strings';
import { fmt, pick, plural, type Lang } from './strings';
import './frame.css';

const SHOWN = 3;
const BUTTON = 'n-btn n-btn--sm n-btn--quiet';

export function ReviewNotices({ lang, demo = false }: { lang: Lang; demo?: boolean }) {
  const s = pick(REVIEW_NOTICE_STRINGS, lang);
  const { value, refresh } = useReviewNotices({ demo });
  const [read, setRead] = useState<readonly string[]>([]);
  const waiting = (value ?? []).filter((notice) => !read.includes(notice.id));
  if (demo || !waiting.length) return null;

  const dismiss = async () => {
    const ids = waiting.slice(0, SHOWN).map((notice) => notice.id);
    setRead((before) => [...before, ...ids]);
    try {
      for (const id of ids) await apiPost(`/api/learning/review-notices/${id}/read`, {}, { admin: true });
    } catch {
      setRead((before) => before.filter((id) => !ids.includes(id)));      // the hub still holds them: say so by showing them
    }
    void refresh();
  };

  return (
    <div className="n-notice" role="status" data-notice="review">
      <Mark kind="here" size="sm" lang={lang} />
      <div className="n-notice__text">
        <p className="n-notice__lead">{plural(lang, s.finished, waiting.length)}</p>
        <ul className="n-notice__list">
          {waiting.slice(0, SHOWN).map((notice) => (
            <li key={notice.id} style={{ whiteSpace: 'pre-line' }}>
              {notice.finishedAt > 0 && <time dateTime={new Date(notice.finishedAt * 1000).toISOString()}>{clockTime(notice.finishedAt * 1000)} · </time>}
              {notice.line}
            </li>
          ))}
        </ul>
        {waiting.length > SHOWN && <p className="n-notice__why">{fmt(s.more, { count: waiting.length - SHOWN })}</p>}
      </div>
      <span className="n-notice__acts">
        <a className={BUTTON} href={routeHref('/v2/console/long-term-memory')}>{s.open}</a>
        <button type="button" className={BUTTON} onClick={() => { void dismiss(); }}>{s.dismiss}</button>
      </span>
    </div>
  );
}
