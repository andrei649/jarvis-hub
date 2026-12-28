/* H665 — several skills edited in one atomic batch, in the Decision Inbox.

   Two halves. The batches the agent proposed (skill_propose with operations) wait here,
   each with the diff of every file it would touch, read from the hub's ledger; approving
   decides the batch's own card, and the hub applies it whole or not at all. Below them,
   the owner's own batch editor: paste an ordered operations list (create, patch,
   write_file, remove_file, delete), check it (a dry run that shows every diff and changes
   nothing), then apply exactly what was checked. A refused batch shows the failing
   operation, the hub's hints and the file as the batch had it at that point.

   H330 — a delete shares the batch with the edits that update what named it, and can name
   the skill that absorbs it (absorbed_into). Beside the diffs, each delete shows what moves
   to that skill (other skills' related_skills, bundle members) and what still names the
   deleted skill (prose, jobs, the load set, the switches, pending proposals and batches).

   H332 — above each skill's diffs stands what the package check found in the skill as the
   batch would leave it; a batch it refuses shows the lines that refuse it. */
import React, { useState } from 'react';
/* The kit's words style is imported as noteS: BatchFileDiff has its own `note`. */
import { Row, Tag, actA, arr, codeS, mono, note as noteS, refusalReason } from '../panel-kit';
import { ChangeDiff, originLabel } from './skill-changes';
import { PackageScan, type Scan } from './package-scan';
import { LABEL } from '../theme/type';

export const SKILL_BATCHES_PATH = '/api/skills/batches';
export const SKILL_BATCH_PATH = '/api/skills/batch';

type FileChange = { file?: string; change?: string; diff?: string; diff_truncated?: boolean; added_truncated?: boolean };
type SkillChange = { name?: string; change?: string; files?: FileChange[]; lint?: { field?: string; message?: string }[]; scan?: Scan };

/** What a decision on a batch's card did, from the decide route's answer. */
export function batchOutcome(reply: any, approved: boolean): string {
  const action = reply && reply.action;
  if (action && typeof action.note === 'string' && action.note) return action.note;
  const applied = action && action.applied;
  if (!approved) return applied && applied.ok === false ? `not rejected · ${applied.reason}` : 'rejected · no skill changed';
  if (!applied) return 'approved · not applied yet';
  if (applied.ok) return `applied · ${arr(applied, 'skills').map((s: any) => `${s.name} ${s.change}`).join(', ')}`;
  return `not applied · ${applied.detail || applied.reason || 'refused'}`;
}

/** The operations the editor's text holds: a list, or {operations: [...]}; null when not. */
export function parseOperations(text: string): any[] | null {
  try {
    const value = JSON.parse(text);
    const ops = Array.isArray(value) ? value : value && Array.isArray(value.operations) ? value.operations : null;
    return ops && ops.length ? ops : null;
  } catch {
    return null;
  }
}

/** The hub's lesson for a refused batch: the failing operation, hints, the file preview. */
export function BatchLesson({ body }: { body: any }) {
  if (!body || typeof body !== 'object') return null;
  const op = body.failed_op;
  const preview = body.file_preview;
  return (
    <div data-testid="skill-batch-lesson" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 6, color: 'var(--amber)' }}>
      <div>{body.detail || body.reason}</div>
      {op && <div style={{ color: 'var(--ink-2)' }}>
        operation {op.index} · {op.action} · {op.name}{op.file_path ? ` · ${op.file_path}` : ''}
      </div>}
      {arr(body, 'hints').map((h: string, i: number) => <div key={i} style={{ color: 'var(--ink-2)' }}>· {h}</div>)}
      <PackageScan scan={body.scan} />
      {arr(body, 'rolled_back').length > 0 && <div style={{ color: 'var(--ink-2)' }}>
        put back as they were: {arr(body, 'rolled_back').join(', ')}
      </div>}
      {preview && <pre style={{ ...mono, fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', margin: '4px 0 0', padding: 6,
        maxHeight: 240, overflow: 'auto', color: 'var(--ink-2)', background: 'var(--surface)',
        border: '1px solid var(--panel-line)', borderRadius: 4 }}>
        {`${preview.skill}/${preview.path}\n${preview.content}`}
      </pre>}
    </div>
  );
}

/** A diff this long opens on request, whole: the hub's ledger keeps every line. */
export const LONG_DIFF_CHARS = 8000;

/** One file's diff. A long one folds behind its line count and opens whole; a diff the hub
    cut short (only past what any allowed file needs) says so. */
export function BatchFileDiff({ f }: { f: FileChange }) {
  // review-H665 r4: a folded diff (up to MBs) builds its lines only once the owner opens it.
  const [opened, setOpened] = useState(false);
  const text = f.diff || `${f.change} ${f.file}`;
  const note = f.diff_truncated && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 2 }}>
    {f.added_truncated ? 'cut short · text this change adds is not all shown' : 'cut short · only removed or unchanged lines omitted'}
  </div>;
  if (text.length <= LONG_DIFF_CHARS) return <><ChangeDiff text={text} />{note}</>;
  return (
    <details data-testid="skill-batch-long-diff" style={{ marginTop: 6 }}
      onToggle={(e) => { if ((e.currentTarget as HTMLDetailsElement).open) setOpened(true); }}>
      <summary style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', cursor: 'pointer' }}>
        {f.change} {f.file} · {text.split('\n').length.toLocaleString()} lines · show the whole diff
      </summary>
      {opened && <ChangeDiff text={text} />}
      {note}
    </details>
  );
}

/** H330 — one reference a delete leaves where it is, in the owner's words. */
export function referenceLine(e: any): string {
  if (!e || typeof e !== 'object') return '';
  // A skipped bundle file names its file (the owner's view) and why the folder read skipped it.
  if (e.unreadable) return `${String(e.holder || '').replace(/_/g, ' ')}${e.file || e.name ? ` ${e.file || e.name}` : ''} · could not be read${e.why ? ` · ${e.why}` : ''}`;
  switch (e.holder) {
    case 'skill':
      return e.field === 'related_skills'
        ? `skill ${e.name} · related_skills${e.why ? ` · ${e.why}` : ''}`
        : `skill ${e.name} · ${e.file} line ${arr(e, 'lines').join(', ')}`;
    case 'bundle': return `bundle ${e.name} · lists ${e.member}${e.why ? ` · ${e.why}` : ''}`;
    case 'job': return `job ${e.name} (${e.id}) · ${e.field}`;
    case 'load_set': return `${e.setting}${e.warning ? ` · ${e.warning}` : ''}`;
    case 'switch': return `${e.setting}${e.channel || e.agent ? ` · ${e.channel || e.agent}` : ''}`;
    case 'proposal': return `pending proposal ${e.id}`;
    case 'batch': return `pending batch ${e.id}`;
    case 'quick_command': return `quick command /${e.name}${e.command ? ` · runs it with "${e.command}"` : ''}`;
    case 'pin': return 'your pin';
    // Text kept for a model (a webhook's prompt, a channel's instructions, a persona…).
    default: return [String(e.holder || '').replace(/_/g, ' '), e.name].filter(Boolean).join(' ')
      + (e.field && e.field !== 'text' ? ` · ${e.field}` : '') + (e.command ? ` · runs it with "${e.command}"` : '');
  }
}

/** H330 — what each delete moves to the skill that absorbs it, and what still names it. */
export function BatchReferences({ refs }: { refs: any[] }) {
  if (!Array.isArray(refs) || !refs.length) return null;
  return <>{refs.map((r: any, i: number) => (
    <div key={`${r.skill}-${i}`} data-testid="skill-batch-references"
      style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4, color: 'var(--ink-2)' }}>
      <div>{r.skill} deleted · {r.absorbed_into ? `absorbed into ${r.absorbed_into}` : 'no absorbing skill'}</div>
      {arr(r, 'migrated').map((m: any, j: number) => <div key={`m${j}`}>
        → {m.holder === 'job' ? <>job {m.name} ({m.id}) is reworded{arr(m, 'changes').map((c: any, k: number) => <span key={k}
          style={{ display: 'block', paddingLeft: 12 }}>
          {c.field}: <span style={mono}>{String(c.before)}</span> → <span style={mono}>{String(c.after)}</span>
        </span>)}</> : m.holder === 'bundle'
          ? `bundle ${m.name}: ${arr(m, 'before').join(', ')} → ${arr(m, 'after').join(', ')}`
            + (m.hidden_members > 0 ? ` (and ${m.hidden_members} member(s) the agent cannot see, kept)` : '')
          : m.dropped ? `skill ${m.name} · related_skills no longer lists ${r.skill}`
            : `skill ${m.name} · related_skills now names ${r.absorbed_into}`}
      </div>)}
      {arr(r, 'left').map((e: any, j: number) => <div key={`l${j}`} style={{ color: 'var(--amber)' }}>
        · still names it: {referenceLine(e)}
      </div>)}
      {r.more > 0 && <div style={{ color: 'var(--amber)' }}>· and {r.more} more</div>}
      {r.hidden > 0 && <div>· {r.hidden} skill(s) the agent cannot see name it too</div>}
    </div>
  ))}</>;
}

/** H348 — the skills an agent's batch replaces that something still names: the hub does not apply
   the batch while it does. The absorbing skill's own text does not count. */
export function waitsFor(b: any): string[] {
  const origin = String((b && b.origin) || '');
  if (!origin.startsWith('agent:') || origin === 'agent:consolidation') return [];
  return arr(b, 'references').filter((r: any) => r.absorbed_into && (r.hidden > 0
    || arr(r, 'left').some((e: any) => !(e.holder === 'skill' && e.name === r.absorbed_into && e.field === 'text'))))
    .map((r: any) => String(r.skill));
}

/** H348 — the skills a consolidation leaves active, each with what still names it. */
export function HeldSkills({ held }: { held: any[] }) {
  if (!Array.isArray(held) || !held.length) return null;
  return <>{held.map((h: any, i: number) => (
    <div key={`${h.skill}-${i}`} data-testid="skill-held"
      style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4, color: 'var(--ink-2)' }}>
      <div>{h.skill} stays active</div>
      {arr(h, 'left').map((e: any, j: number) => <div key={j} style={{ color: 'var(--amber)' }}>
        · {e.unreadable ? `may still be named there: ${referenceLine(e)}` : e.field === 'text' && e.why ? e.why : `named by ${referenceLine(e)}`}
      </div>)}
    </div>
  ))}</>;
}

export function BatchDiffs({ skills }: { skills: SkillChange[] }) {
  return <>{skills.map((s, i) => (
    <div key={`${s.name}-${i}`} data-testid="skill-batch-skill" style={{ marginTop: 4 }}>
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{s.name} · {s.change}
        {(s as any).pinned === true && <span style={{ color: 'var(--amber)' }}> · pinned by you</span>}</div>
      <PackageScan scan={s.scan} />
      {(s.files || []).map((f, j) => <BatchFileDiff key={`${f.file}-${j}`} f={f} />)}
    </div>
  ))}</>;
}

/* `demo` (PHASE_B_PLAN.md §1.4): while the demo sample is on, every decision control is disabled,
   as the Decision Inbox's own requests are; the batches are still shown with their diffs. */
export function SkillBatchesInbox({ reply, error, onDecided, demo = false }:
  { reply: any; error?: string | null; onDecided?: () => void; demo?: boolean }) {
  const [outcome, setOutcome] = useState<Record<string, string>>({});
  if (error) {
    return <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 8 }}>
      skill batches could not be read · {error}
    </div>;
  }
  const rows = arr(reply, 'batches');
  if (!rows.length) return null;
  const decide = (b: any, approved: boolean) => {
    if (demo) return;
    const id = String(b.id || '');
    setOutcome((o) => ({ ...o, [id]: approved ? 'applying…' : 'rejecting…' }));
    actA(`/api/actions/${encodeURIComponent(String(b.card))}/decide`, { approved },
      (r: any) => { setOutcome((o) => ({ ...o, [id]: batchOutcome(r, approved) })); if (onDecided) onDecided(); },
      (err: any) => setOutcome((o) => ({ ...o, [id]: 'refused · ' + refusalReason(err) })));
  };
  return (
    <div style={{ marginTop: 10 }}>
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
        SKILL BATCHES · {rows.length} awaiting you
      </div>
      {demo && <p role="note" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '4px 0 0' }}>
        The demo sample is on: these skill batches cannot be decided here. Exit the demo to decide them.
      </p>}
      {rows.map((b: any, i: number) => (
        <div key={b.id || i} data-testid="skill-batch">
          <Row>
            <span style={{ ...noteS, color: 'var(--ink-2)' }}>
              {arr(b, 'operations').length} operation(s) on {arr(b, 'skills').join(', ')}
            </span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag>{originLabel(b.origin)}</Tag>
              <Tag>all or nothing</Tag>
              <button className="tool-btn" title="approve skill batch" disabled={demo || !b.card}
                onClick={() => decide(b, true)}>✓</button>
              <button className="tool-btn" title="reject skill batch" disabled={demo || !b.card}
                onClick={() => decide(b, false)}>✕</button>
            </span>
          </Row>
          <BatchDiffs skills={arr(b, 'preview')} />
          <BatchReferences refs={arr(b, 'references')} />
          {waitsFor(b).length > 0 && <div data-testid="skill-batch-waits" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4, color: 'var(--amber)' }}>
            approving this changes nothing while something still names {waitsFor(b).join(', ')}: change what names it first
          </div>}
          <HeldSkills held={arr(b, 'held')} />
          {outcome[String(b.id || '')] && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
            {outcome[String(b.id || '')]}
          </div>}
        </div>
      ))}
    </div>
  );
}

export function SkillBatchEditor({ onApplied }: { onApplied?: () => void }) {
  const [text, setText] = useState('');
  const [checked, setChecked] = useState<{ text: string; reply: any } | null>(null);
  const [refusal, setRefusal] = useState<any>(null);
  const [status, setStatus] = useState('');
  const ops = parseOperations(text);
  const send = (dryRun: boolean) => {
    if (!ops) return;
    setRefusal(null);
    setStatus(dryRun ? 'checking…' : 'applying…');
    actA(SKILL_BATCH_PATH, { operations: ops, dry_run: dryRun }, (r: any) => {
      if (dryRun) {
        setChecked({ text, reply: r });
        setStatus(`checked · ${arr(r, 'skills').length} skill(s) would change; nothing changed yet`);
      } else {
        setChecked(null);
        setStatus(`applied · ${arr(r, 'skills').map((s: any) => `${s.name} ${s.change}`).join(', ')}`);
        if (onApplied) onApplied();
      }
    }, (err: any) => {
      setChecked(null);
      setRefusal(err && err.body);
      setStatus('refused · ' + refusalReason(err));
    });
  };
  return (
    <details style={{ marginTop: 10 }}>
      <summary style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', cursor: 'pointer' }}>
        EDIT SEVERAL SKILLS · one atomic batch
      </summary>
      <textarea aria-label="skill batch operations" value={text} rows={8}
        placeholder='[{"name": "my-skill", "action": "patch", "old_string": "…", "new_string": "…"}]'
        onChange={(ev) => { setText(ev.target.value); setChecked(null); }}
        style={{ ...codeS, width: '100%', marginTop: 6, boxSizing: 'border-box' }} />
      <div style={{ display: 'flex', gap: 6, marginTop: 4, alignItems: 'center' }}>
        <button className="tool-btn" disabled={!ops} onClick={() => send(true)}>check</button>
        <button className="tool-btn" title="apply exactly the checked batch"
          disabled={!checked || checked.text !== text} onClick={() => send(false)}>apply</button>
        {!ops && text.trim() && <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
          not a list of operations
        </span>}
      </div>
      {status && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>{status}</div>}
      {checked && <BatchDiffs skills={arr(checked.reply, 'skills')} />}
      {checked && <BatchReferences refs={arr(checked.reply, 'references')} />}
      <BatchLesson body={refusal} />
    </details>
  );
}

export const SKILL_CONSOLIDATION_PATH = '/api/skills/consolidation/analyze';

/* H348 — the owner asks which skills overlap. "find overlaps" only measures (local
   similarity, no model); "draft umbrellas" has the local model draft one umbrella skill per
   group, each proposed as a batch above — nothing changes until its card is approved, and
   the absorbed skills are archived, not deleted. A skill something still names, that the
   batch cannot move, stays active. Never runs on its own. */
export function SkillConsolidation({ onProposed }: { onProposed?: () => void }) {
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<any>(null);
  const [error, setError] = useState('');
  const run = (draft: boolean) => {
    setBusy(true);
    setError('');
    actA(SKILL_CONSOLIDATION_PATH, { draft }, (r: any) => {
      setReply(r);
      setBusy(false);
      if (draft && onProposed) onProposed();
    }, (err: any) => { setError(refusalReason(err, 'the analysis failed')); setBusy(false); });
  };
  const groups = arr(reply, 'groups');
  return (
    <div style={{ marginTop: 10 }} data-testid="skill-consolidation">
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>OVERLAPPING SKILLS</div>
      <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
        <button className="tool-btn" disabled={busy} onClick={() => run(false)}>find overlaps</button>
        <button className="tool-btn" disabled={busy} onClick={() => run(true)}>draft umbrellas (local model)</button>
      </div>
      {reply && groups.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>no overlapping skills</div>}
      {groups.map((g: any, i: number) => (
        <Row key={i}>
          <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{arr(g, 'members').join(' + ')}{g.umbrella ? ` → ${g.umbrella}` : ''}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
            <Tag>{Number(g.score || 0).toFixed(2)}</Tag>
            <Tag c={g.status === 'proposed' ? 'var(--green)' : 'var(--ink-2)'}>
              {g.status === 'proposed' ? 'awaiting your approval' : g.reason ? `${g.status} · ${g.reason}` : g.status}
            </Tag>
          </span>
        </Row>
      ))}
      {error && <div role="alert" style={{ color: 'var(--red)', fontSize: 'var(--n-fs-meta)' }}>{error}</div>}
    </div>
  );
}

export const SKILL_CONSOLIDATIONS_PATH = '/api/skills/consolidation';

/** What an undo would do, or did, in the owner's words. */
export function undoLines(r: any): string[] {
  const out: string[] = [];
  const back = arr(r, 'restores');
  if (back.length) out.push(`comes back: ${back.join(', ')}`);
  if (arr(r, 'already_back').length) out.push(`already back: ${arr(r, 'already_back').join(', ')}`);
  if (arr(r, 'puts_back').length) {
    out.push(`put back as before: ${arr(r, 'puts_back').map((p: any) => `${p.holder} ${p.name}`).join(', ')}`);
  }
  arr(r, 'left').forEach((e: any) => out.push(`left as it is: ${e.holder} ${e.name} · ${e.why}`));
  const u = r && r.umbrella;
  if (u) {
    out.push(u.archived
      ? `${u.name} goes to the archive${u.edited ? ', with the changes made to it since' : ''}`
      : `${u.name} stays active: ${arr(u, 'stays_because').map((e: any) => (e.why ? `${referenceLine(e)} (${e.why})` : referenceLine(e))).join('; ')}`);
  }
  return out;
}

/* H348 — the consolidations that were applied. Undo first shows what it would do; the second
   click does it. A skill that stayed active can be proposed for retirement once nothing the
   batch cannot move names it: that queues a new card above. */
export function SkillConsolidations({ reply, error, onChanged, demo = false }:
  { reply: any; error?: string | null; onChanged?: () => void; demo?: boolean }) {
  const [plans, setPlans] = useState<Record<string, any>>({});
  const [said, setSaid] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState('');
  if (error) {
    return <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 8 }}>
      skill consolidations could not be read · {error}
    </div>;
  }
  const rows = arr(reply, 'consolidations');
  if (!rows.length) return null;
  const say = (id: string, text: string) => setSaid((o) => ({ ...o, [id]: text }));
  const plan = (id: string, value: any) => setPlans((o) => ({ ...o, [id]: value }));
  const send = (id: string, what: 'undo' | 'retire', body: any, done: (r: any) => void) => {
    if (demo || busy) return;
    setBusy(id);
    say(id, '');
    actA(`${SKILL_CONSOLIDATIONS_PATH}/${encodeURIComponent(id)}/${what}`, body, (r: any) => { setBusy(''); done(r); },
      (err: any) => {
        setBusy('');
        plan(id, null);
        const detail = err && err.body && err.body.detail;
        say(id, 'refused · ' + (typeof detail === 'string' && detail ? detail : refusalReason(err)));
      });
  };
  return (
    <div style={{ marginTop: 10 }} data-testid="skill-consolidations">
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>UMBRELLA SKILLS</div>
      {rows.map((c: any) => {
        const id = String(c.id || '');
        const ready = plans[id];
        const active = arr(c, 'active');
        return (
          <div key={id} data-testid="skill-consolidation-row">
            <Row>
              <span style={{ ...noteS, color: 'var(--ink-2)' }}>
                {c.umbrella}{arr(c, 'retired').length ? ` replaced ${arr(c, 'retired').join(', ')}` : ' replaced nothing yet'}
              </span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
                <Tag>{c.status === 'applying' ? 'cut short · undo it' : c.status === 'undoing' ? 'undo cut short · ask again to finish it' : c.status}</Tag>
                {active.length > 0 && <button className="tool-btn" disabled={demo || !!busy}
                  onClick={() => send(id, 'retire', {}, (r) => {
                    say(id, r.status === 'proposed' ? `retiring ${arr(r, 'retires').join(', ')} awaits your approval above`
                      : 'still named · nothing to retire yet');
                    if (onChanged) onChanged();
                  })}>retire the rest</button>}
                {c.can_undo && !ready && <button className="tool-btn" disabled={demo || !!busy}
                  onClick={() => send(id, 'undo', { dry_run: true }, (r) => plan(id, r))}>undo…</button>}
              </span>
            </Row>
            <HeldSkills held={active} />
            {ready && <div role="group" aria-label={`undo ${c.umbrella}`} style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
              {undoLines(ready).map((line, i) => <div key={i}>· {line}</div>)}
              <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
                <button className="tool-btn" disabled={demo || !!busy} onClick={() => send(id, 'undo', { dry_run: false }, (r) => {
                  plan(id, null);
                  say(id, ['undone', ...undoLines(r)].join(' · '));
                  if (onChanged) onChanged();
                })}>undo it</button>
                <button className="tool-btn" onClick={() => plan(id, null)}>keep it</button>
              </div>
            </div>}
            {said[id] && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>{said[id]}</div>}
          </div>
        );
      })}
    </div>
  );
}
