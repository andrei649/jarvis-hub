/* H346 — every recorded change to an installed skill, and undoing one of them.
   `GET /api/skills/ledger` (admin) lists who changed which skill and how, newest first, and
   says whether the ledger file still matches the audit log. Choosing an entry reads what undoing it would do to
   the skill as it is now (`GET /api/skills/ledger/{id}`): which files come back, go or
   change, which later changes go with it, and whether the old bytes wait for review again.
   The restore sends back the state that was read, so a skill that changed meanwhile is
   refused by the hub and read again here. The ledger has no off switch. */
import React, { useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Row, State, Tag, arr, inpS, mono, note, refusalReason, useApi } from '../panel-kit';
import { showStamp } from '../clock';

export const LEDGER_PATH = '/api/skills/ledger';

const REASONS: Record<string, string> = {
  already_restored: 'the skill already is as it was before this change',
  bytes_damaged: 'the stored copy is damaged',
  bytes_missing: 'the stored copy is gone',
  busy: 'another change to this skill is running',
  changed_since_review: 'the skill changed since this was read; it was read again',
  kernel_denied: 'the action kernel refused it',
  linked_folder: "the skill's folder is a link now",
  name_taken: 'another installed skill has this name now',
  root_changed: 'its skills folder is not one this hub uses now',
};

const subject = (entry: any) => (entry.type === 'snapshot' ? `whole folder · ${entry.skills} skills` : String(entry.skill || entry.folder));

export function SkillLedger() {
  const [name, setName] = useState('');
  const [asked, setAsked] = useState('');
  const path = `${LEDGER_PATH}?limit=30${asked ? `&name=${encodeURIComponent(asked)}` : ''}`;
  const { d, e, loading, reload } = useApi(path, true, true);
  const [open, setOpen] = useState<any>(null);
  const [msg, setMsg] = useState('');
  const entries = arr(d, 'entries');
  const chain = d && (d as any).chain;

  const read = async (id: string) => {
    setOpen({ id });
    const reply: any = await apiGet(`${LEDGER_PATH}/${id}`, { admin: true }).catch(() => null);
    const detail = reply && Array.isArray(reply.skills) ? reply : null;
    setOpen((now: any) => (now && now.id === id ? { id, detail, failed: !detail } : now));
  };
  const undo = async () => {
    const { id, detail } = open;
    try {
      const out: any = await apiPost(`${LEDGER_PATH}/${id}/restore`, { expected_current: detail.current }, { admin: true });
      if (!out || out.ok !== true) throw new Error('the hub did not confirm it');
    } catch (err: any) {
      const why = err?.body?.reason;
      setMsg(`Not undone: ${REASONS[why] || why || refusalReason(err)}.`);
      await read(id);
      return false;
    }
    setMsg('Undone. The undo is listed above and can be undone the same way.');
    setOpen(null);
    reload();
    return true;
  };

  return (
    <section aria-label="Skill changes">
      <form style={{ display: 'flex', gap: 6, margin: '8px 0' }} onSubmit={(ev) => { ev.preventDefault(); setAsked(name.trim()); setOpen(null); }}>
        <input aria-label="Skill name" placeholder="every skill" maxLength={128} style={inpS} value={name} onChange={(ev) => setName(ev.target.value)} />
        <button type="submit" className="tool-btn">show changes</button>
      </form>
      <State e={e} loading={loading} n={entries.length} />
      {chain && chain.ok === false && <div role="alert" style={note}>This record is not the one Nerva wrote: {chain.missing} lines the audit log knows are changed or missing, {chain.broken} do not follow the one before, {chain.unreadable} are unreadable or contradict an earlier one, and {chain.unconfirmed} have no row in the audit log. The file was changed outside Nerva, or an older backup was restored.</div>}
      {chain && chain.ok === true && chain.audit_read === false && <div style={note}>The audit log could not be read, so nothing confirms this record.</div>}
      {chain && chain.ok === true && chain.audit_read !== false && chain.unconfirmed > 0 && <div style={note}>The audit log has no row for {chain.unconfirmed} lines written to this record. They were added outside Nerva, or their audit rows were not written or have been removed.</div>}
      {entries.map((entry: any) => (
        <Row key={entry.id}>
          <span style={{ minWidth: 0 }}>
            <span style={{ ...mono, color: 'var(--accent-light)' }}>{subject(entry)}</span>
            <span style={{ ...note, display: 'block' }}>{String(entry.operation).replace(/_/g, ' ')} · {entry.actor} · {showStamp(entry.at)}</span>
          </span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {entry.status !== 'applied' && <Tag>{entry.status}</Tag>}
            {entry.confirmed === false && chain && chain.audit_read !== false && <Tag>unconfirmed</Tag>}
            <button type="button" className="tool-btn" aria-expanded={open?.id === entry.id}
              aria-label={`review undoing ${String(entry.operation).replace(/_/g, ' ')} of ${subject(entry)}`}
              onClick={() => (open?.id === entry.id ? setOpen(null) : (setMsg(''), read(entry.id)))}>undo…</button>
          </span>
        </Row>
      ))}
      {open && (
        <div data-testid="skill-ledger-review" style={{ marginTop: 8 }}>
          {!open.detail && <div style={note}>{open.failed ? 'This entry could not be read.' : 'Reading…'}</div>}
          {open.detail && open.detail.entry && open.detail.entry.confirmed === false && <div role="alert" style={note}>The audit log does not confirm this entry, or the earlier line it starts from, so what it brings back may not be Nerva's. Check the files.</div>}
          {open.detail && open.detail.skills.map((skill: any) => (
            <div key={skill.folder} style={{ marginBottom: 6 }}>
              <strong>{skill.folder}</strong>
              {skill.removes_skill && <span style={note}> · the whole folder goes</span>}
              {skill.needs_review && <span style={note}> · comes back waiting for your review</span>}
              <ul style={{ margin: '4px 0', paddingLeft: 18 }}>
                {arr(skill.changes).slice(0, 40).map((row: any) => <li key={row.path} style={mono}>{row.change} {row.path}</li>)}
              </ul>
              {arr(skill.changes).length > 40 && <span style={note}>and {arr(skill.changes).length - 40} more files</span>}
            </div>
          ))}
          {open.detail && open.detail.later_changes > 0 && <div style={note}>{open.detail.later_changes} later change(s) are undone with it.</div>}
          {open.detail && (open.detail.restorable
            ? <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="undo this change" armedLabel="undo it" onConfirm={undo} />
            : <div style={note}>Cannot be undone now: {REASONS[open.detail.reason] || open.detail.reason}.</div>)}
        </div>
      )}
      {msg && <div role="status" style={{ ...note, marginTop: 6 }}>{msg}</div>}
    </section>
  );
}
