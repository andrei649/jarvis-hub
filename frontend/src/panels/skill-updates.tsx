/* H147 — installed skills whose source moved on (GET /api/skills/updates), updated one by one
   or together. Each update keeps its own route and refusals: a skill the owner changed (a
   file edited, added or deleted) is never replaced without being asked, a held one is left alone, and an updated skill from
   outside waits for review again. "Update all" never forces anything. */
import React, { useState } from 'react';
import { Row, Tag, arr, inpS, mono, note as noteS, refusalReason } from '../panel-kit';
import { apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';

export const UPDATES_PATH = '/api/skills/updates';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
type Outcome = { ok: boolean; text: string; edited?: string[]; unsure?: boolean };

const UNCHECKED: Record<string, (r: any) => string> = {
  no_repository: () => 'its install record names no repository, so there is nothing to compare it with',
  source_unavailable: (r) => `the built-in source ${r.source} cannot be read`,
  no_source: (r) => (r.address ? `its source ${r.address} is not on your list: add it below to see whether it moved on`
    : `no active source follows ${r.repository}: add it below, or name the commit to move to`),
};

async function updateOne(row: any, force = false): Promise<Outcome> {
  try {
    if (row.kind === 'tap' && row.read_source_first) {
      await apiPost(`/api/skills/taps/${encodeURIComponent(row.source)}/refresh`, {}, { admin: true });
    }
    const reply: any = row.kind === 'catalog'
      ? await apiPost('/api/skills/catalog/install', { skill: row.identifier, repair: true, update: true, force }, { admin: true })
      : row.commit
        ? await apiPost('/api/skills/imported/update', { skill: row.skill, commit: row.commit, expected_commit: row.installed_commit, force }, { admin: true })
        : await apiPost('/api/skills/taps/install', { tap: row.source, skill: row.skill, update: true, expected_commit: row.installed_commit, force }, { admin: true });
    if (reply?.ok !== true) return { ok: false, text: 'the hub did not confirm the update' };
    if (reply.status === 'current') return { ok: true, text: 'already at that commit' };
    return { ok: true, text: reply.quarantined ? 'updated · waiting for your review' : 'updated' };
  } catch (err: any) {
    const edited = err?.body?.reason === 'local_edits' ? arr(err.body, 'files').map(String) : undefined;
    return edited
      ? { ok: false, edited, text: `not updated · you changed, added or deleted ${edited.join(', ') || 'its files'}` }
      // H335: the hub cannot vouch for where the skill came from, and the owner may.
      : { ok: false, unsure: ['not_locked', 'unconfirmed'].includes(err?.body?.reason),
        text: `not updated · ${refusalReason(err, String(err?.status || 'the hub did not answer'))}` };
  }
}

/** `api` is the page's own read of UPDATES_PATH: the page also needs which skills are held. */
export function SkillUpdates({ demo, api, onChanged }: { demo: boolean; api: { d: any; e: any }; onChanged: () => void }) {
  const { d, e } = api;
  const [busy, setBusy] = useState('');
  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({});
  const [last, setLast] = useState<Record<string, any>>({});
  const [commits, setCommits] = useState<Record<string, string>>({});
  const behind = arr(d, 'behind');
  const unchecked = arr(d, 'unchecked');
  const free = behind.filter((r) => !r.opted_out);
  const listed = new Set([...behind, ...unchecked].map((r) => r.skill));
  const run = async (rows: any[], force = false) => {
    if (busy) return;
    for (const row of rows) {
      setBusy(row.skill);
      const outcome = await updateOne(row, force);
      setOutcomes((cur) => ({ ...cur, [row.skill]: outcome }));
      setLast((cur) => ({ ...cur, [row.skill]: row }));
    }
    setBusy('');
    onChanged();
  };
  const said = (skill: string) => {
    const o = outcomes[skill];
    return o && <div role="status" style={{ ...META, color: o.ok ? 'var(--green)' : 'var(--amber)' }}>
      <span style={mono}>{skill}</span> · {o.text}
      {o.edited && <>{' '}<ConfirmAction tier={RISK_TIER.REVERSIBLE} label="replace my changes (a copy is kept)" disabled={demo || !!busy}
        ariaLabel={`replace my changes to ${skill}`} onConfirm={() => run([last[skill]], true)} /></>}
      {o.unsure && <>{' '}<ConfirmAction tier={RISK_TIER.REVERSIBLE} label="it is right, update it (a copy is kept)" disabled={demo || !!busy}
        ariaLabel={`update ${skill} from the source it names`} onConfirm={() => run([last[skill]], true)} /></>}
    </div>;
  };
  if (e) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>the update list could not be read · {String(e)}</div>;
  if (!d) return null;
  return <>
    <Row>
      <span style={{ fontSize: 'var(--n-fs-meta)' }}>
        {behind.length ? `${behind.length} of ${d.pinned} skills from a source are behind it` : `${d.pinned || 0} skills from a source · none is known to be behind`}
      </span>
      <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} disabled={demo || !!busy || !free.length}
        onClick={() => void run(free)}>{busy ? `updating ${busy}…` : `update all (${free.length})`}</button>
    </Row>
    {behind.map((r) => (
      <div key={r.skill}>
        <Row>
          <span style={mono}>{r.skill}</span>
          <Tag>{r.source}</Tag>
          <span style={{ ...META, ...mono }} title={`${r.installed_commit} → ${r.source_commit}`}>{r.installed_commit.slice(0, 8)} → {r.source_commit.slice(0, 8)}</span>
          {r.opted_out
            ? <Tag c="var(--amber)">held by you</Tag>
            : <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} disabled={demo || !!busy} aria-label={`update ${r.skill}`}
                onClick={() => void run([r])}>update</button>}
        </Row>
        {said(r.skill)}
      </div>
    ))}
    {unchecked.map((r) => {
      const commit = (commits[r.skill] || '').trim();
      return (
        <div key={r.skill}>
          <Row>
            <span style={mono}>{r.skill}</span>
            <span style={{ ...META, flex: 1 }}>{(UNCHECKED[r.reason] || (() => String(r.reason)))(r)}</span>
            {r.repository && !r.opted_out && r.reason === 'no_source' && <>
              <input aria-label={`commit for ${r.skill}`} placeholder="40-character commit" value={commits[r.skill] || ''}
                onChange={(ev) => setCommits((cur) => ({ ...cur, [r.skill]: ev.target.value }))} style={{ ...inpS, width: 180 }} />
              <button type="button" className="tool-btn" disabled={demo || !!busy || !/^[0-9a-f]{40}$/.test(commit)} aria-label={`move ${r.skill} to that commit`}
                onClick={() => void run([{ ...r, kind: 'commit', commit }])}>move</button>
            </>}
          </Row>
          {said(r.skill)}
        </div>
      );
    })}
    {Object.keys(outcomes).filter((s) => !listed.has(s)).map((s) => <React.Fragment key={s}>{said(s)}</React.Fragment>)}
    <div style={META}>A source is as new as the last time it was read. The built-in sources move with Nerva’s own updates.</div>
  </>;
}
