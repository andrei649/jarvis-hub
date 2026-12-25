/* H347 / H604 — the skill curator, for the owner: what the nightly pass did and why, and the
   controls over it. Everything here is the admin `/api/curator` domain that `nerva curator`
   uses.

   Nothing changes on one click. A control asks the hub for a preview (what would change,
   what is left alone, and the reason for each); the owner asks for that exact preview; the
   hub answers with an approval card; approving the card applies it. A preview that no longer
   matches the library is refused, never applied to something else. The card is the same one
   the Decision Inbox shows, so it can be decided there instead.

   A pass saves the managed skills before its first change. Undo goes through the same steps
   and is whole or refused. The hub says which history entries can be undone: a pass that was
   cut short can, the undo of a retirement cannot (retire the skill again instead). */
import React, { useState } from 'react';
import { Card, Row, State, Tag, actA, arr, asLive, codeS, inpS, mono, note, refusalReason, useApi } from '../panel-kit';
import { apiGet } from '../api/client';
import { LABEL } from '../theme/type';
import { showStamp } from '../clock';

const SHOWN = 8;
const meta = { ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

const REFUSED: Record<string, string> = {
  stale_preview: 'the library changed since this preview: preview it again',
  already_rolled_back: 'this pass is already rolled back',
  rollback_conflict: 'a skill changed since: nothing was overwritten',
  rollback_superseded: 'a later change of the same setting stands',
  rollback_failed: 'one skill could not be put back, so all of it was taken back: nothing changed',
  hub_stopped: 'the hub stopped half way, so the library was put back as it was',
  archive_drifted: 'the archive is damaged: a file in it changed',
  archive_unavailable: 'the archive is damaged: its folder is missing',
  rollback_target_unavailable: 'what it needs to be undone is no longer kept',
  folder_in_use: 'its folder could not be moved, so nothing was changed: close what has it open and check that its parent folder can be written',
  folder_in_the_way: "a folder of the skill's name that is not a skill is in the skills folder: move it away first",
  destination_occupied: 'a skill of that name is in use again: retire it first',
  already_installed: 'the skill is installed again: there is nothing to bring back',
  nothing_to_undo: 'the skill is no longer in that archive: there is nothing to undo',
  undo_is_final: 'an undo of a retirement is not undone: retire the skill again instead',
  pinned: 'it is pinned: unpin it first',
  in_progress: 'cut short',
  partial_recovery: 'cut short',
  snapshot_scope_changed: 'skills were added or moved since this snapshot: undo the pass from its report instead',
  snapshot_failed: 'the library could not be saved first, so nothing was changed',
  source_referenced: 'another skill, bundle, job or setting still uses it',
  source_protected: 'it ships with Nerva, was imported or awaits your review',
  purge_disabled: 'give a minimum age in days',
  no_targets: 'nothing matches',
  authorization_denied: 'the action kernel refused it',
  mutation_incomplete: 'it did not finish: a pass that was cut short can be undone from the history',
};
const words = (reason: any) => REFUSED[String(reason)] || String(reason || 'refused').replace(/_/g, ' ');
const when = (at: any) => (typeof at === 'string' ? showStamp(at) : '');
const named = (h: any) => [...new Set([...arr(h, 'targets'), ...(h.operation === 'rollback' ? arr(h, 'reasons').map((r: any) => r.name) : [])].filter(Boolean))].join(', ');

type Review = { operation: string; args: any; label: string; preview: any; card?: string };

export function SkillCuratorPanel() {
  const status = useApi('/api/curator/status', true, true);
  const usage = useApi('/api/curator/usage?limit=200', true, true);
  const archived = useApi('/api/curator/list-archived?limit=50', true, true);
  const reports = useApi('/api/curator/reports?limit=20', true, true);
  const ledger = useApi('/api/curator/ledger?limit=20', true, true);
  const backups = useApi('/api/curator/backups?limit=20', true, true);
  const [review, setReview] = useState<Review | null>(null);
  const [open, setOpen] = useState<{ id: string; text: string } | null>(null);
  const [days, setDays] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const s: any = status.d || {};
  const reload = () => [status, usage, archived, reports, ledger, backups].forEach((read) => read.reload());
  const failed = (label: string) => (err: any) => {
    setMsg(`${label} · not done · ${words(refusalReason(err, String(err?.status || 'error')))}`);
    setReview(null); setBusy(false); reload();
  };

  const preview = (operation: string, args: any, label: string) => {
    setBusy(true); setMsg(null); setReview(null);
    actA('/api/curator/preview', { operation, args },
      (r: any) => { setReview({ operation, args, label, preview: r }); setBusy(false); }, failed(label));
  };
  const request = () => {
    if (!review) return;
    setBusy(true);
    actA('/api/curator/request', { operation: review.operation, args: review.args,
      preview_fingerprint: review.preview.preview_fingerprint },
      (r: any) => { setReview({ ...review, card: String(r.card_id) }); setBusy(false); }, failed(review.label));
  };
  const decide = (approved: boolean) => {
    if (!review?.card) return;
    setBusy(true);
    actA(`/api/actions/${encodeURIComponent(review.card)}/decide`, { approved },
      (r: any) => {
        const done = r?.action?.applied;
        setMsg(!approved ? `${review.label} · rejected, nothing changed`
          : done?.ok ? `${review.label} · done${arr(done, 'kept').map((k: any) => ` · ${k.name} left alone: ${k.reason}`).join('')}${
            done.audited === false ? ' · not recorded in the intent log' : ''}`
          : `${review.label} · not done · ${words(done?.reason)}`);
        setReview(null); setBusy(false); reload();
      }, failed(review.label));
  };
  const read = (id: string) => {
    if (open?.id === id) { setOpen(null); return; }
    apiGet(`/api/curator/reports/${encodeURIComponent(id)}`, { admin: true })
      .then((r: any) => setOpen({ id, text: String(r?.markdown || '') }))
      .catch((err: any) => setMsg(`report · ${words(refusalReason(err, String(err?.status || 'error')))}`));
  };

  const skills = arr(usage.d, 'items').filter((row: any) => row.origin !== 'bundled' && row.state !== 'archived');
  const shelf = arr(archived.d, 'items');
  const purgeDays = /^[1-9][0-9]{0,4}$/.test(days.trim()) ? Number(days.trim()) : 0;
  const button = (label: string, operation: string, args: any, text: string, disabled = false) => (
    <button className="tool-btn" disabled={busy || disabled} aria-label={label}
      onClick={() => preview(operation, args, label)}>{text}</button>);
  const heading = (text: string) => <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 10 }}>{text}</div>;

  return (
    <Card title="SKILL CURATOR" live={asLive(status.d)} onReload={reload}
      sub={status.d ? `${s.managed ?? 0} managed · ${s.archives ?? 0} archived` : null}>
      <State e={status.e} loading={status.loading && !status.d} n={status.d ? 1 : 0} />
      {status.d && <>
        <Row>
          <span style={note}>nightly pass</span>
          <Tag c={s.scheduled ? 'var(--green)' : 'var(--amber)'}>
            {s.paused ? 'paused' : s.scheduled ? 'on' : 'off · the learning loop is off'}</Tag>
          <span style={meta}>{s.last_run ? `last ran ${when(s.last_run)}` : 'never ran'}
            {s.last_skipped && !s.paused ? ` · last night's did not: ${words(s.last_skipped.reason)}` : ''}</span>
        </Row>
        {s.cut_short && <Row>
          <Tag c="var(--red)">cut short</Tag>
          <span style={meta}>the pass of {when(s.cut_short.at)} did not finish; undo gives back what it had retired</span>
          <span style={{ marginLeft: 'auto' }}>
            {button('undo the pass that was cut short', 'rollback', { ledger_id: s.cut_short.id }, 'undo')}</span>
        </Row>}
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', margin: '6px 0' }}>
          {button('run a pass', 'run', {}, 'Preview a pass')}
          {s.paused ? button('resume the nightly pass', 'resume', {}, 'Resume')
            : button('pause the nightly pass', 'pause', {}, 'Pause')}
          {button('save a backup', 'backup', { reason: 'asked for in the console' }, 'Save a backup')}
        </div>
      </>}

      {review && (
        <div data-testid="curator-review" style={{ border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, margin: '6px 0' }}>
          <div style={note}>{review.label}
            {review.preview.snapshot_first ? ' · the managed skills are saved first' : ''}</div>
          {arr(review.preview, 'targets').flatMap((t: any) => (t.changes ? arr(t, 'changes') : [t])).map((t: any, i: number) => (
            <Row key={i}>
              <span style={mono}>{t.name || t.id}</span>
              {t.action && <Tag c="var(--amber)">{t.action === 'stale' ? 'mark stale' : 'retire'}</Tag>}
              {t.reason && <span style={meta}>{t.reason}</span>}
            </Row>
          ))}
          {review.operation === 'run' && !arr(review.preview, 'targets').length && <div style={meta}>nothing to retire</div>}
          {arr(review.preview, 'targets').some((t: any) => t.changes && !arr(t, 'changes').length)
            && <div style={meta}>every skill is already as it was</div>}
          {arr(review.preview, 'kept').length > 0 && <details>
            <summary style={meta}>left alone · {arr(review.preview, 'kept').length}</summary>
            {arr(review.preview, 'kept').map((k: any) => (
              <Row key={k.name}><span style={mono}>{k.name}</span><span style={meta}>{k.reason}</span></Row>))}
          </details>}
          <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            {review.card
              ? <><button className="tool-btn" disabled={busy} onClick={() => decide(true)}>Approve</button>
                <button className="tool-btn" disabled={busy} onClick={() => decide(false)}>Reject</button>
                <span style={meta}>card {review.card} also waits in the Decision Inbox</span></>
              : <><button className="tool-btn" disabled={busy} onClick={request}>Ask for approval</button>
                <button className="tool-btn" disabled={busy} onClick={() => setReview(null)}>Cancel</button></>}
          </div>
        </div>
      )}
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', margin: '6px 0' }}>{msg}</div>}

      {heading('PASSES')}
      <State e={reports.e} loading={reports.loading && !reports.d} n={arr(reports.d, 'items').length} />
      {arr(reports.d, 'items').slice(0, SHOWN).map((r: any) => (
        <div key={r.id}>
          <Row>
            <span style={mono}>{when(r.at)}</span>
            <span style={meta}>{r.actor === 'curator' ? 'nightly' : 'yours'} · {r.retired} retired · {r.stale} stale · {r.kept} left alone</span>
            {r.status !== 'applied' && <Tag c="var(--red)">{words(r.status)}</Tag>}
            {r.rolled_back && <Tag>rolled back</Tag>}
            <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-label={`report ${r.id}`} aria-expanded={open?.id === r.id}
              onClick={() => read(r.id)}>{open?.id === r.id ? 'close' : 'report'}</button>
            {r.undoable && button(`undo pass ${r.id}`, 'rollback', { ledger_id: r.id }, 'undo')}
          </Row>
          {open?.id === r.id && <pre data-testid="curator-report" style={{ ...codeS, whiteSpace: 'pre-wrap' }}>{open?.text}</pre>}
        </div>
      ))}

      {heading('SKILLS')}
      <State e={usage.e} loading={usage.loading && !usage.d} n={skills.length} />
      {skills.map((k: any) => (
        <Row key={k.name}>
          <span style={mono}>{k.name}</span>
          {k.state === 'stale' && <Tag c="var(--amber)">stale</Tag>}
          {k.pinned && <Tag c="var(--accent-light)">pinned</Tag>}
          <span style={meta}>used {k.use_count}× · viewed {k.view_count}×{k.managed ? '' : ' · not managed'}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
            {button(`${k.pinned ? 'unpin' : 'pin'} ${k.name}`, k.pinned ? 'unpin' : 'pin', { name: k.name }, k.pinned ? 'unpin' : 'pin')}
            {k.managed ? button(`retire ${k.name}`, 'archive', { name: k.name }, 'retire', k.pinned)
              : k.origin === 'unknown' && button(`adopt ${k.name}`, 'adopt', { name: k.name }, 'let the curator manage it')}
          </span>
        </Row>
      ))}

      {heading('ARCHIVED')}
      <State e={archived.e} loading={archived.loading && !archived.d} n={shelf.length} />
      {shelf.map((a: any) => (
        <Row key={a.id}>
          <span style={mono}>{a.name}</span>
          {a.damaged && <Tag c="var(--red)">damaged</Tag>}
          <span style={meta}>{when(a.at)}{a.reason ? ` · ${a.reason}` : ''}
            {a.damaged ? ' · a file in it changed or its folder is missing; undoing its pass can still bring the skill back' : ''}</span>
          <span style={{ marginLeft: 'auto' }}>{a.damaged
            ? button(`delete the damaged archive of ${a.name}`, 'purge', { archive_ids: [a.id], days: 1 }, 'delete')
            : button(`restore ${a.name}`, 'restore', { archive_id: a.id }, 'restore')}</span>
        </Row>
      ))}
      {shelf.length > 0 && (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4 }}>
          <input style={{ ...inpS, width: 170 }} aria-label="purge age in days" placeholder="archived at least … days"
            value={days} onChange={(ev) => setDays(ev.target.value)} />
          {button('purge old archives', 'purge', { days: purgeDays }, 'Preview a purge', !purgeDays)}
          <span style={meta}>never automatic; the bytes are saved first</span>
        </div>
      )}

      {heading('HISTORY')}
      <State e={ledger.e} loading={ledger.loading && !ledger.d} n={arr(ledger.d, 'items').length} />
      {arr(ledger.d, 'items').slice(0, SHOWN).map((h: any) => (
        <Row key={h.id}>
          <span style={mono}>{when(h.at)}</span>
          <span style={note}>{words(h.operation)}</span>
          <span style={meta}>{named(h)}</span>
          {h.status !== 'applied' && <Tag c="var(--red)">{words(h.status)}</Tag>}
          {h.reason === 'hub_stopped' && <span style={meta}>{words(h.reason)}</span>}
          {h.undoable && <span style={{ marginLeft: 'auto' }}>
            {button(`undo ${h.operation} ${h.id}`, 'rollback', { ledger_id: h.id }, 'undo')}</span>}
        </Row>
      ))}

      {heading('SNAPSHOTS')}
      <State e={backups.e} loading={backups.loading && !backups.d} n={arr(backups.d, 'items').length} />
      {arr(backups.d, 'items').slice(0, SHOWN).map((b: any) => (
        <Row key={b.id}>
          <span style={mono}>{when(b.at)}</span>
          <span style={meta}>{b.skills} skills{b.reason ? ` · ${b.reason}` : ''}</span>
          <span style={{ marginLeft: 'auto' }}>{button(`restore snapshot ${b.id}`, 'rollback', { backup_id: b.id }, 'restore')}</span>
        </Row>
      ))}
    </Card>
  );
}
