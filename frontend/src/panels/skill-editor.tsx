/* H147 — read, change, add and remove one skill with forms, never JSON.

   Every write is one atomic batch (POST /api/skills/batch, H665): a check first (a dry run
   that shows each file's diff and changes nothing), then an apply that sends the same
   operations back with the fingerprints the check judged. A skill that changed in between, a
   bundle the write would change, or, for an uninstall, another list of what still names the
   skill refuses the whole write (409), so what was read is what is replaced. The hub keeps a copy
   of what a write replaced or removed. */
import React, { useEffect, useRef, useState } from 'react';
import { Row, Tag, actA, arr, codeS, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { appUrl } from '../base-path';
import { LABEL } from '../theme/type';
import { BatchDiffs, BatchLesson, BatchReferences, SKILL_BATCH_PATH } from './skill-batches';
import { CodeWarnings, SkillFiles, fileState } from './skill-files';
import { SkillSetup } from './skills-import';

export const INSTALLED_PATH = '/api/skills/installed';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const HEAD: React.CSSProperties = { ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 8 };
const NAME_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const FILE_RE = /^(references|templates|scripts|assets)\/[^\\]+$/;
const NOT_OFFERED: Record<string, string> = {
  disabled: 'switched off', sandboxed: 'set aside until you approve it', untrusted: 'its signature does not verify here',
  unsupported: 'made for another operating system', environment: 'not offered in this environment',
  channel: 'not offered on this channel', tools: 'the tools it needs are not available', unknown: 'could not be read',
};

type Op = Record<string, unknown>;

/** One batch: check, read the diff, apply exactly that. `opened` maps each skill to the
    fingerprint its text was read at; a check of other bytes is not offered for applying. */
export function CheckedBatch({ ops, opened, onApplied, onStale, disabled = false, checkLabel = 'check', applyLabel = 'apply', danger = false }: {
  ops: Op[]; opened?: Record<string, string>; onApplied: (reply: any) => void; onStale?: () => void;
  disabled?: boolean; checkLabel?: string; applyLabel?: string; danger?: boolean;
}) {
  const key = JSON.stringify([ops, opened || null]);
  const [checked, setChecked] = useState<{ key: string; ops: Op[]; reply: any } | null>(null);
  const [lesson, setLesson] = useState<any>(null);
  const [status, setStatus] = useState('');
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const latest = useRef(key);
  latest.current = key;
  // Another edit: what was checked is no longer what would be written.
  useEffect(() => { setChecked(null); setLesson(null); setStatus(''); setStale(false); }, [key]);

  const refuse = (err: any) => {
    setBusy(false); setChecked(null); setLesson(err?.body);
    setStale(err?.body?.reason === 'skill_batch_drifted');
    setStatus('refused · ' + refusalReason(err, String(err?.status || 'the hub did not answer')));
  };
  const check = () => {
    const mine = key;
    setBusy(true); setLesson(null); setStale(false); setStatus('checking…');
    actA(SKILL_BATCH_PATH, { operations: ops, dry_run: true }, (r: any) => {
      setBusy(false);
      if (latest.current !== mine) return;      // edited while the hub was checking
      const moved = Object.keys(opened || {}).filter((name) => r?.fingerprints?.[name] !== opened![name]);
      if (moved.length) {
        setStale(true);
        setStatus(`${moved.join(', ')} changed since you opened it; nothing was written`);
        return;
      }
      setChecked({ key: mine, ops, reply: r });
      setStatus('checked · nothing is written yet');
    }, (err: any) => { if (latest.current === mine) refuse(err); else setBusy(false); });
  };
  const apply = () => new Promise<boolean>((resolve) => {
    if (!checked || checked.key !== latest.current) { resolve(false); return; }
    setBusy(true); setStatus('applying…');
    actA(SKILL_BATCH_PATH, {
      operations: checked.ops, dry_run: false,
      expect_fingerprints: checked.reply?.fingerprints || {}, expect_bundles: checked.reply?.bundle_pins || {},
      ...(checked.reply?.references_pin ? { expect_references: checked.reply.references_pin } : {}),
    }, (r: any) => {
      setBusy(false); setChecked(null); setStatus('done'); resolve(true); onApplied(r);
    }, (err: any) => { refuse(err); resolve(false); });
  });
  const ready = !!checked && checked.key === key;
  return (
    <div style={{ marginTop: 6 }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <button type="button" className="tool-btn" disabled={disabled || busy || !ops.length} onClick={check}>{checkLabel}</button>
        {ready && (danger
          ? <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={applyLabel} disabled={disabled || busy} onConfirm={apply} />
          : <button type="button" className="tool-btn" disabled={disabled || busy} onClick={() => void apply()}>{applyLabel}</button>)}
        {stale && onStale && <button type="button" className="tool-btn" onClick={onStale}>open it as it is now</button>}
        {status && <span role="status" style={{ ...META, color: stale || lesson ? 'var(--amber)' : 'var(--ink-2)' }}>{status}</span>}
      </div>
      {ready && <BatchDiffs skills={arr(checked!.reply, 'skills')} />}
      {ready && arr(checked!.reply, 'skills').flatMap((s: any) => arr(s, 'lint')).map((l: any, i: number) => (
        <div key={i} style={{ ...META, color: 'var(--amber)' }}>{l.field ? `${l.field} · ` : ''}{l.message}</div>
      ))}
      {ready && <BatchReferences refs={arr(checked!.reply, 'references')} />}
      <BatchLesson body={lesson} />
    </div>
  );
}

/** The SKILL.md the new-skill form stands for. A JSON string is a YAML double-quoted one, so
    whatever is typed as the description stays text and never adds a field. */
export function skillText(name: string, description: string, body: string): string {
  return `---\nname: ${JSON.stringify(name)}\ndescription: ${JSON.stringify(description.trim())}\n---\n\n${body.replace(/\s+$/, '')}\n`;
}

export function NewSkill({ onCreated, onCancel, demo }: { onCreated: (name: string) => void; onCancel: () => void; demo: boolean }) {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [body, setBody] = useState('# When to use it\n\n\n# Steps\n\n1. ');
  const nameOk = NAME_RE.test(name);
  const ready = nameOk && !!description.trim() && !!body.trim();
  return (
    <section aria-label="new skill" style={{ marginTop: 8, padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4, display: 'grid', gap: 6 }}>
      <label style={META}>Name
        <input value={name} onChange={(ev) => setName(ev.target.value)} placeholder="tidy-notes" style={{ ...inpS, display: 'block', width: '100%' }} />
      </label>
      {name && !nameOk && <div role="alert" style={{ ...META, color: 'var(--red)' }}>a name is lower-case letters, digits, . _ -, at most 64</div>}
      <label style={META}>Description: when should it be used?
        <input value={description} onChange={(ev) => setDescription(ev.target.value)} style={{ ...inpS, display: 'block', width: '100%' }} />
      </label>
      <label style={META}>Instructions
        <textarea value={body} rows={12} onChange={(ev) => setBody(ev.target.value)}
          style={{ ...codeS, display: 'block', width: '100%', boxSizing: 'border-box' }} />
      </label>
      <CheckedBatch disabled={demo || !ready} ops={ready ? [{ name, action: 'create', content: skillText(name, description, body) }] : []}
        applyLabel="create the skill" onApplied={() => onCreated(name)} />
      <div><button type="button" className="tool-btn" onClick={onCancel}>cancel</button></div>
    </section>
  );
}

function SkillEditor({ view, onSaved, onStale, demo }: { view: any; onSaved: () => void; onStale: () => void; demo: boolean }) {
  const files = arr(view, 'files');
  const whole = new Map<string, string>(files.filter((f) => typeof f.text === 'string' && !fileState(f)).map((f) => [f.path, f.text]));
  const [path, setPath] = useState('SKILL.md');
  // Only what the owner touched: the new text of a file, or null for one to remove.
  const [edits, setEdits] = useState<Record<string, string | null>>({});
  const [adding, setAdding] = useState('');
  const paths = [...new Set([...files.map((f) => f.path as string), ...Object.keys(edits)])];
  const file = files.find((f) => f.path === path);
  const text = path in edits ? edits[path] : whole.get(path);
  const set = (value: string | null) => setEdits((cur) => ({ ...cur, [path]: value }));
  const undo = (p: string) => {
    setEdits(({ [p]: _, ...rest }) => rest);
    if (!files.some((f) => f.path === p)) setPath('SKILL.md');
  };
  const ops: Op[] = Object.entries(edits).filter(([p, value]) => value !== whole.get(p)).map(([p, value]) => (
    value === null ? { name: view.name, action: 'remove_file', file_path: p }
      : p === 'SKILL.md' ? { name: view.name, action: 'patch', content: value }
        : { name: view.name, action: 'write_file', file_path: p, file_content: value }));
  const addable = FILE_RE.test(adding.trim()) && !paths.includes(adding.trim());
  return (
    <section aria-label={`edit ${view.name}`} style={{ marginTop: 6 }}>
      <div role="group" aria-label="files" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        {paths.map((p) => (
          <button type="button" key={p} className="tool-btn" aria-pressed={p === path} onClick={() => setPath(p)}>
            <span style={mono}>{p}</span>{edits[p] === null ? ' · removed' : ops.some((o) => (o.file_path || 'SKILL.md') === p) ? ' · edited' : ''}
          </button>
        ))}
      </div>
      {text == null
        ? <div style={{ ...META, color: 'var(--amber)', marginTop: 6 }}>
            {edits[path] === null ? `${path} will be removed` : `${path}: ${file ? fileState(file) || 'no text' : 'no text'}, so it is not edited here`}
          </div>
        : <textarea aria-label={`text of ${path}`} value={text} rows={18} spellCheck={false} disabled={demo}
            onChange={(ev) => set(ev.target.value)}
            style={{ ...codeS, width: '100%', marginTop: 6, boxSizing: 'border-box' }} />}
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginTop: 4 }}>
        {path in edits && <button type="button" className="tool-btn" onClick={() => undo(path)}>undo my change to this file</button>}
        {path !== 'SKILL.md' && file && edits[path] !== null && (
          <button type="button" className="tool-btn" disabled={demo} onClick={() => set(null)}>remove this file</button>)}
        <input aria-label="new file" placeholder="references/example.md" value={adding} onChange={(ev) => setAdding(ev.target.value)}
          style={{ ...inpS, width: 190 }} />
        <button type="button" className="tool-btn" disabled={demo || !addable}
          onClick={() => { const p = adding.trim(); setEdits((cur) => ({ ...cur, [p]: '' })); setPath(p); setAdding(''); }}>add file</button>
      </div>
      {adding.trim() && !addable && <div style={META}>a file goes in references/, templates/, scripts/ or assets/, under a name not used yet</div>}
      <CheckedBatch disabled={demo} ops={ops} opened={{ [view.name]: view.fingerprint }} applyLabel="save"
        onApplied={() => { setEdits({}); setPath('SKILL.md'); onSaved(); }} onStale={onStale} />
      {!ops.length && <div style={META}>nothing changed yet</div>}
    </section>
  );
}

/** One installed skill: its text, what it needs, and its edits. */
export function SkillDetail({ name, demo, onChanged, onRemoved, children }: {
  name: string; demo: boolean; onChanged: () => void; onRemoved: (reply: any) => void; children?: (view: any) => React.ReactNode;
}) {
  const { d, e, status, loading, reload } = useApi(`${INSTALLED_PATH}?name=${encodeURIComponent(name)}`, true, true);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const view: any = d;
  if (e && !view) return <div role="alert" style={{ ...META, color: 'var(--red)' }}>{status === 404 ? 'this skill is no longer installed' : `not opened · ${String(e)}`}</div>;
  if (!view) return <div style={META}>{loading ? 'opening…' : ''}</div>;
  const why = view.not_editable;
  return (
    <section aria-label={`skill ${name}`} style={{ padding: '6px 0 8px 10px', borderLeft: '2px solid var(--panel-line)', marginBottom: 6 }}>
      {e && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>not read again · {String(e)}; this is the last text read</div>}
      <Row>
        {view.version && <Tag>v{view.version}</Tag>}
        <Tag c={view.offered ? 'var(--green)' : 'var(--amber)'}>
          {view.offered ? 'offered to the model' : `not offered · ${NOT_OFFERED[view.not_offered] || view.not_offered}`}
        </Tag>
        {arr(view, 'agents').length > 0 && <span style={META}>for {arr(view, 'agents').join(', ')}</span>}
      </Row>
      {children?.(view)}
      <div style={HEAD}>WHAT IT NEEDS</div>
      <SkillSetup skill={name} />
      <div style={HEAD}>FILES</div>
      {arr(view, 'warnings').length > 0 && <CodeWarnings rows={arr(view, 'warnings')} />}
      {why && <div style={{ ...META, color: 'var(--amber)' }}>
        not editable here: {String(why.detail || why.reason)}
        {why.reason === 'skill_batch_pending_review' && <>{' '}
          <a href={`${appUrl('/v2/console/pending-skills')}#skill=${encodeURIComponent(view.folder)}`}>review it</a></>}
      </div>}
      {view.removable && <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
        {view.editable && <button type="button" className="tool-btn" aria-pressed={editing} onClick={() => { setEditing(!editing); setRemoving(false); }}>{editing ? 'stop editing' : 'edit'}</button>}
        <button type="button" className="tool-btn" aria-pressed={removing} onClick={() => { setRemoving(!removing); setEditing(false); }}>{removing ? 'keep it' : 'uninstall'}</button>
      </div>}
      {removing && view.removable && <div style={{ marginTop: 6 }}>
        <div style={META}>Its folder leaves the skills folder and a copy is kept on the hub. The values stored for it are cleared.
          Check first what still names it.</div>
        <CheckedBatch danger disabled={demo} ops={[{ name, action: 'delete' }]} opened={{ [name]: view.fingerprint }}
          checkLabel="check what names it" applyLabel="uninstall" onApplied={onRemoved} onStale={reload} />
      </div>}
      {editing && view.editable
        ? <SkillEditor view={view} demo={demo} onStale={reload} onSaved={() => { setEditing(false); reload(); onChanged(); }} />
        : <SkillFiles files={arr(view, 'files')} more={Number(view.more_files) || 0} />}
    </section>
  );
}
