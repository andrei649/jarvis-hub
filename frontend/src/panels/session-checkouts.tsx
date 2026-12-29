/* D05 — the checkouts and branches a conversation really changed, its sub-agents' included.

     · GET /sessions/{session_id}/checkouts   (admin tier)  routers/sessions.py

   One row a checkout and branch: the folders inside it that were changed, what is there now
   (clean, dirty, gone), and the code reviews saved for that very folder and branch. The link
   opens Code Review on that folder; when the folder has moved to another branch since, there
   is no link, because the review would show the other branch. Read only when asked for. */
import React, { useState } from 'react';
import { apiGet } from '../api/client';
import { appUrl } from '../base-path';
import { mono, note, refusalReason } from '../panel-kit';

interface Now {
  state: 'clean' | 'dirty' | 'missing' | 'unreadable' | 'not_read';
  reason?: string | null;
  branch?: string | null;
  head?: string | null;
  changed?: number | null;
  untracked?: number | null;
  unpushed?: number | null;
}

export interface TouchedCheckout {
  path: string;
  repo: string;
  branch: string;
  head: string;
  child: string;
  folders: string[];
  via: string[];
  now: Now;
  on_branch: boolean;
  reviewable: boolean;
  reviews: { review_id: string; title?: string | null; open_comments: number }[];
}

/** Code Review opened on exactly *checkout* (and, when given, on the review saved for it). */
export const reviewHref = (checkout: string, review = '') =>
  `${appUrl('/v2/console/code-review')}#${new URLSearchParams({ checkout, ...(review ? { review } : {}) })}`;

const branchName = (branch: string | null | undefined, head: string | null | undefined) =>
  branch || (head ? `detached at ${head}` : 'no branch');

export function stateLine(row: TouchedCheckout): string {
  const now = row.now;
  if (now.state === 'missing') return 'the folder is gone';
  if (now.state === 'not_read') return 'its state was not read (too many checkouts)';
  if (now.state === 'unreadable') return `its state could not be read (${now.reason || 'unknown'})`;
  const moved = row.on_branch ? '' : `the folder is now on ${branchName(now.branch, now.head)} · `;
  const parts = [now.changed ? `${now.changed} changed` : '', now.untracked ? `${now.untracked} new` : ''].filter(Boolean);
  const commits = now.unpushed ? ` · ${now.unpushed} commit${now.unpushed === 1 ? '' : 's'} held nowhere else` : '';
  return `${moved}${now.state === 'dirty' ? `not committed: ${parts.join(', ')}` : 'clean'}${commits}`;
}

export function SessionCheckouts({ sid }: { sid: string }) {
  const [rows, setRows] = useState<TouchedCheckout[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = async () => {
    setBusy(true); setError('');
    try {
      const answer = await apiGet<{ checkouts: TouchedCheckout[] }>(
        `/sessions/${encodeURIComponent(sid)}/checkouts`, { admin: true });
      setRows(answer.checkouts);
    } catch (e: any) {
      setRows(null);
      setError(refusalReason(e, 'the hub did not answer'));
    } finally { setBusy(false); }
  };
  return <div style={{ marginTop: 6 }}>
    <button className="tool-btn" disabled={busy} aria-label={`changed checkouts of ${sid}`} onClick={() => void load()}>
      {busy ? 'reading…' : rows ? 'read again' : 'changed checkouts'}
    </button>
    {error && <div role="alert" style={{ color: 'var(--red)', fontSize: 'var(--n-fs-meta)' }}>Could not read the checkouts · {error}</div>}
    {rows?.length === 0 && <div role="status" style={{ ...note }}>No approved edit or command of this chat changed a Git checkout.</div>}
    {rows && rows.length > 0 && <ul aria-label={`checkouts changed by ${sid}`} style={{ listStyle: 'none', margin: '4px 0', padding: 0 }}>
      {rows.map(row => <li key={`${row.path}\n${row.branch}\n${row.child}`} style={{ padding: '4px 0', borderBottom: '1px solid var(--panel-line)', overflowWrap: 'anywhere' }}>
        <div style={{ ...mono, fontSize: 'var(--n-fs-label)' }}><strong>{branchName(row.branch, row.head)}</strong> · {row.path}</div>
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          {row.repo !== row.path && <>worktree of {row.repo} · </>}
          {row.child && <>by sub-agent {row.child} · </>}
          {row.folders.length > 0 && <>in {row.folders.map(f => f === '.' ? 'its top folder' : f).join(', ')} · </>}
          {row.via.includes('unsure') && <>a command ran here and the tree is too large to tell what it changed · </>}
          {stateLine(row)}
        </div>
        {row.reviewable && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', fontSize: 'var(--n-fs-meta)' }}>
          <a className="console-link" href={reviewHref(row.path)}>review this checkout →</a>
          {row.reviews.map(r => <a key={r.review_id} className="console-link" href={reviewHref(row.path, r.review_id)}>
            {r.title || r.review_id} ({r.open_comments} open)</a>)}
        </div>}
      </li>)}
    </ul>}
  </div>;
}
