/* H157 — the rest of "edit every configuration key from the UI", beside SettingsPanel:
   a search across every category, per-category reset, and moving a configuration to
   another box as JSON.

   - Search matches a setting's category.key and its label, across all categories; the words
     may come in any order and without diacritics.
   - A setting has an address of its own (H207: `#setting=memory.context_engine`), so another
     page can say "this is off" and lead to the field.
   - Reset puts one category back to its declared values. It asks first (a second
     click), since the owner's values in that category are gone once it runs.
   H259 — the reset shows what it would change before its second step (the hub's dry
   run), "reset every category…" does the same for all of them (secrets kept), and the
   latest reset can be undone: the hub puts back what it replaced, leaving a setting
   changed since then as it is and naming it. A reset is REVERSIBLE (tier 1, H168).
   - Export downloads the hub's settings document. The hub leaves out secrets, values
     that look like credentials and settings that hold credentials by design, and this
     panel names what was left out for a full export. A selective export contains only
     checked entries from that same filtered snapshot.
   - Import takes a document (pasted, or a file), asks the hub what would change (a dry
     run: every key validated as a single write is, nothing written), shows each change,
     and applies it only on a second step. The hub writes all of it or none of it; a
     refusal lists every reason. A secret's values are never shown.
   H262 — a retention setting whose default (or imported value) would make retention
   delete deeper than a person approved is not changed by a reset: the preview and the
   result name it as kept (it needs approval). An import that would do it is refused
   whole by the hub; the preview names those settings and offers no apply step. */
import React, { useEffect, useRef, useState } from 'react';
import { opensWith, counted, say } from '../romanian/words';
import { apiGet, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { pageHref } from '../hud-routing';
// `note` is also every component's own status-string state here, so the kit's style is noteS.
import { codeS, inpS, mono, note as noteS, refusalReason } from '../panel-kit';
import { refusedWhy } from './retention';
import { IDENT, LABEL } from '../theme/type';
import { onOwnerClock, showDateTime, two } from '../clock';

export const EXPORT_PATH = '/api/admin/settings/export';
export const IMPORT_PATH = '/api/admin/settings/import';
export const resetPath = (cat: string) => `/api/admin/settings/${encodeURIComponent(cat)}/reset`;
export const RESEED_PATH = '/api/admin/settings/reseed';
export const RESETS_PATH = '/api/admin/settings/resets';
export const UNDO_PATH = '/api/admin/settings/undo';

const folded = (text: string) => text.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

/** Whether a setting matches the search text: each of its words is in the category.key or the label, in the page's
    language or in the hub's. */
export function settingMatches(cat: string, it: any, query: string): boolean {
  const text = folded(`${cat}.${it?.key ?? ''} ${it?.label ?? ''} ${say(String(it?.label ?? ''))}`);
  return folded(query).split(/\s+/).every((word) => text.includes(word));
}

/** The setting a page address names ('#setting=memory.context_engine'), or ''. */
export function linkedSetting(hash: string = window.location.hash): string {
  if (hash === '#daily-cloud-limit') return 'llm.daily_cost_cap_usd';
  const name = new URLSearchParams(hash.slice(1)).get('setting') ?? '';
  return /^\w+\.\w+$/.test(name) ? name : '';
}

/** The address of one setting's field. */
export const settingHref = (name: string): string => `${pageHref('/v2/console/settings')}#setting=${name}`;

/** Of the values a save sent, the ones the hub stored: not those it left out and named. */
export function storedKeys(cat: string, sent: Record<string, any>, answer: any): string[] {
  const left = new Set(['skipped', 'managed', 'unchanged', 'gated'].flatMap((name) =>
    Array.isArray(answer?.[name]) ? answer[name].map(String) : []));
  return Object.keys(sent).map((key) => `${cat}.${key}`).filter((name) => !left.has(name) && !left.has(name.slice(cat.length + 1)));
}

/** The hub's refusal as a list: an import's 422 carries every reason in `details`. */
export function refusalList(err: any): string[] {
  const details = err?.body?.details;
  if (Array.isArray(details) && details.length) return details.map(String);
  return [refusalReason(err, 'refused')];
}

export const shown = (v: any): string => {
  if (typeof v === 'string') return v === '' ? '""' : v;
  try { return JSON.stringify(v); } catch { return String(v); }
};

const PREVIEW_LINES = 8;
/** H262 — " · a, b kept (needs approval)": the retention settings a reset left as stored. */
const retentionKept = (r: any): string =>
  Array.isArray(r?.retention_kept) && r.retention_kept.length ? ` · ${r.retention_kept.join(', ')} kept (needs approval)` : '';

const NAMES_SHOWN = 6;
/** H672 — when the settings just written count, in the hub's own words, one line a moment:
    "in effect now: a, b". What waits for a restart has a line of its own (`restart_required`). */
export function whenItCounts(answers: any[]): string[] {
  const byText = new Map<string, string[]>();
  for (const r of answers) {
    for (const [name, row] of Object.entries<any>(r?.applies && typeof r.applies === 'object' ? r.applies : {})) {
      if (typeof row?.text !== 'string' || row.when === 'restart') continue;
      byText.set(row.text, [...(byText.get(row.text) || []), name]);
    }
  }
  return [...byText].map(([text, names]) => `${names.slice(0, NAMES_SHOWN).join(', ')}${
    names.length > NAMES_SHOWN ? ` and ${names.length - NAMES_SHOWN} more` : ''}: ${text}`);
}

/** H268 — " · restart the hub to apply: a, b": the settings just written that only a start reads. */
const atRestart = (r: any): string => whenItCounts([r]).map((line) => ` · ${line}`).join('')
  + (Array.isArray(r?.restart_required) && r.restart_required.length ? ` · restart the hub to apply: ${r.restart_required.join(', ')}` : '');

/** What a reset would change, from the hub's dry run: one line per setting (the first
    few), and the secrets it keeps and the settings the posture still forces. */
function ResetPreview({ plan }: { plan: any }) {
  if (!plan) return <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>asking the hub what would change…</span>;
  if (plan.error) return <span role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)' }}>no preview · {plan.error}</span>;
  const changes = Array.isArray(plan.changes) ? plan.changes : [];
  const kept = Array.isArray(plan.kept) ? plan.kept.length : 0;
  const forced = Array.isArray(plan.overridden) ? plan.overridden : [];
  /* The sentences take the note size; each `setting: from → to` line is data (a key and its
     JSON values, all case-sensitive), so it takes IDENT: the identifier face, immune to the
     case and tracking of any label it sits in. ResetCategory renders inside the settings
     card's category head, where Classic's label voice would uppercase and track it. */
  return <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '4px 0' }}>
    <div>{changes.length ? `${counted(changes.length, 'setting')} would change` : 'nothing to change: already the defaults'}
      {kept ? ` · ${counted(kept, 'secret')} kept` : ''}</div>
    {changes.slice(0, PREVIEW_LINES).map((c: any) => <div key={c.setting} style={IDENT}>{`${c.setting}: ${shown(c.from)} → ${shown(c.to)}`}</div>)}
    {changes.length > PREVIEW_LINES && <div>…and {changes.length - PREVIEW_LINES} more</div>}
    {forced.length > 0 && <div>{forced.join(', ')} still set by the posture</div>}
    {Array.isArray(plan.retention_kept) && plan.retention_kept.length > 0
      && <div>{plan.retention_kept.join(', ')} kept: retention would delete deeper than approved</div>}
  </div>;
}

function usePreview(path: string) {
  const [plan, setPlan] = useState<any>(null);
  const ask = () => {
    setPlan(null);
    apiPost(path, { dry_run: true }, { admin: true })
      .then((r: any) => setPlan(r || { changes: [] }))
      .catch((err) => setPlan({ error: refusalReason(err, 'refused') }));
  };
  return { plan, ask };
}

export function ResetCategory({ cat, count, onDone }: { cat: string; count?: number; onDone?: (cat: string) => void }) {
  const [note, setNote] = useState('');
  const { plan, ask } = usePreview(resetPath(cat));
  const run = () => apiPost(resetPath(cat), {}, { admin: true })
    .then((r: any) => {
      const moved = Array.isArray(r?.reset) ? r.reset.length : 0;
      const kept = Array.isArray(r?.kept) && r.kept.length ? ` · kept ${r.kept.length} secret${r.kept.length === 1 ? '' : 's'}` : '';
      const forced = Array.isArray(r?.overridden) && r.overridden.length ? ` · ${r.overridden.join(', ')} still set by the posture` : '';
      setNote((moved ? `reset ${moved}${r?.undo != null ? ' · can be undone' : ''}` : 'already the defaults') + kept + forced + retentionKept(r) + atRestart(r));
      if (onDone) onDone(cat);
      return true;
    })
    .catch((err) => { setNote(`not reset · ${refusalReason(err, 'refused')}`); return true; });
  const all = count ? `all ${count} ` : '';
  return <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
    <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="reset" ariaLabel={`reset ${cat}`} style={{ padding: '0 5px', fontSize: 'var(--n-fs-meta)' }}
      onArm={() => { setNote(''); ask(); }} extra={<ResetPreview plan={plan} />} onConfirm={run}
      armedLabel={<>reset {all}{cat} settings to defaults? (secrets kept)</>} confirmAriaLabel={`confirm reset ${cat}`} />
    {note && <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: opensWith(note, 'not') ? 'var(--red)' : 'var(--green)' }}>{note}</span>}
  </span>;
}

/** Every category back to its declared values (the hub's reseed): previewed, secrets kept. */
export function ResetAll({ onDone }: { onDone?: () => void }) {
  const [note, setNote] = useState('');
  const { plan, ask } = usePreview(RESEED_PATH);
  const run = () => apiPost(RESEED_PATH, {}, { admin: true })
    .then((r: any) => {
      const moved = Array.isArray(r?.reset) ? r.reset.length : 0;
      setNote((moved ? `reset ${counted(moved, 'setting')}${r?.undo != null ? ' · can be undone' : ''}` : 'already the defaults') + retentionKept(r) + atRestart(r));
      if (onDone) onDone();
      return true;
    })
    .catch((err) => { setNote(`not reset · ${refusalReason(err, 'refused')}`); return true; });
  return <div style={{ marginTop: 6 }}>
    <ConfirmAction tier={RISK_TIER.REVERSIBLE} block label="reset every category…" onArm={() => { setNote(''); ask(); }}
      extra={<ResetPreview plan={plan} />} armedLabel="reset them to defaults" onConfirm={run} />
    {note && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: opensWith(note, 'not') ? 'var(--red)' : 'var(--green)' }}>{note}</div>}
  </div>;
}

/** The latest reset, and a way back: the hub restores what it replaced and names what it
    left as it was (changed since, or no longer valid). */
export function UndoReset({ refresh = 0, onDone }: { refresh?: number; onDone?: (categories: string[]) => void }) {
  const [last, setLast] = useState<any>(null);
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const load = () => apiGet(RESETS_PATH, { admin: true })
    .then((r: any) => setLast((Array.isArray(r?.resets) ? r.resets : [])[0] || null))
    .catch(() => setLast(null));
  useEffect(() => { load(); }, [refresh]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = () => apiPost(UNDO_PATH, {}, { admin: true })
    .then((r: any) => {
      const skipped = Array.isArray(r?.skipped) ? r.skipped : [];
      const restored = Array.isArray(r?.restored) ? r.restored : [];
      setError('');
      setNote(`restored ${restored.length}` + (skipped.length ? ` · left ${skipped.map((x: any) => `${x.setting} (${x.reason})`).join(', ')}` : '') + atRestart(r));
      load();
      if (onDone) onDone([...new Set([...restored, ...skipped.map((x: any) => x.setting)].map((n: string) => n.split('.')[0]))]);
      return true;
    })
    .catch((err) => { setError(`not undone · ${refusedWhy(err)}`); load(); return true; });
  const open = last && !last.undone;
  if (!open && !note && !error) return null;
  const count = Array.isArray(last?.settings) ? last.settings.length : 0;
  const scope = last?.scope === 'all' ? 'every category' : last?.scope;
  return <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 6, display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
    {open && <>
      <span style={{ color: 'var(--ink-2)' }}>last reset: {scope} · {counted(count, 'setting')}
        {last.at ? ` · ${showDateTime(last.at * 1000)}` : ''}</span>
      <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="undo…" armedLabel="undo the reset" onConfirm={run}
        style={{ padding: '0 5px', fontSize: 'var(--n-fs-meta)' }} />
    </>}
    {note && <span role="status" style={{ color: 'var(--green)' }}>{note}</span>}
    {error && <span role="alert" style={{ color: 'var(--red)' }}>{error}</span>}
  </div>;
}

function download(doc: any) {
  try {
    const blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const { year, month, day } = onOwnerClock(Date.now());
    a.download = `nerva-settings-${year}-${two(month)}-${two(day)}.json`;
    document.body.appendChild(a);
    try { a.click(); } finally {
      a.remove();
      setTimeout(URL.revokeObjectURL.bind(URL), 1000, url); // allow the browser to start reading the file
    }
    return true;
  } catch {
    return false;
  }
}

type SettingsDocument = {
  format: string;
  exported_at?: number;
  settings: Record<string, Record<string, unknown>>;
  excluded?: { setting: string; reason: string }[];
};

type SettingLabels = Record<string, { key: string; label?: string }[]>;

function ExportSelection({ doc, categories, save, cancel }: {
  doc: SettingsDocument; categories: SettingLabels; save: (part: SettingsDocument) => void; cancel: () => void;
}) {
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState(new Set<string>());
  const [onlySelected, setOnlySelected] = useState(false);
  const review = useRef<HTMLInputElement>(null);
  const rows = Object.entries(doc.settings).flatMap(([category, values]) => {
    const labels = new Map((categories[category] || []).map(item => [item.key, item.label && say(item.label)]));
    return Object.entries(values).map(([key, value]) => ({
      category, key, name: `${category}.${key}`, label: labels.get(key), value,
    }));
  });
  const visible = rows.filter(row => onlySelected ? selected.has(row.name) : settingMatches(row.category, row, query));
  const submit = () => {
    // Build only from the hub's exportable snapshot. Omit unrelated keys and exclusion metadata.
    const settings = Object.fromEntries(Object.entries(doc.settings).flatMap(([category, values]) => {
      const entries = Object.entries(values).filter(([key]) => selected.has(`${category}.${key}`));
      return entries.length ? [[category, Object.fromEntries(entries)]] : [];
    }));
    save({ format: doc.format, exported_at: doc.exported_at, settings });
  };
  return <fieldset style={{ minWidth: 0, margin: '8px 0', border: '1px solid var(--panel-line)' }}>
    <legend>Choose saved settings</legend>
    <p style={noteS}>Only checked values go into this file. Review them before sharing. Cancel and reopen to refresh saved values.</p>
    <input type="search" aria-label="Filter export settings" placeholder={onlySelected ? 'Showing selected settings' : 'Search by label or key'}
      style={{ ...inpS, width: '100%', boxSizing: 'border-box' }} value={onlySelected ? '' : query} disabled={onlySelected}
      onChange={e => setQuery(e.target.value)} />
    <label><input ref={review} type="checkbox" checked={onlySelected} onChange={e => setOnlySelected(e.target.checked)} /> Show all selected</label>
    <div style={{ maxHeight: '32vh', overflowY: 'auto', margin: '6px 0' }}>
      {visible.length === 0 && <p style={noteS}>{onlySelected ? 'No settings selected.' : 'No matching settings.'}</p>}
      {visible.map(({ name, label, value }) => <label key={name} style={{ display: 'block', padding: '6px 0', overflowWrap: 'anywhere' }}>
        <input type="checkbox" aria-label={label ? `${label} ${name}` : name} aria-description={`Saved value ${shown(value)}`} checked={selected.has(name)} onChange={e => {
          const next = new Set(selected);
          if (e.target.checked) next.add(name); else next.delete(name);
          if (onlySelected) review.current?.focus();
          setSelected(next);
        }} /> {label || name}
        <span style={{ ...mono, display: 'block', marginLeft: 22 }}>{label && <>{name}<br /></>}Saved value · {shown(value)}</span>
      </label>)}
    </div>
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
      <button className="tool-btn" disabled={!selected.size} onClick={submit}>download {counted(selected.size, 'setting')}</button>
      <button className="tool-btn" onClick={cancel}>cancel selection</button>
    </div>
  </fieldset>;
}

export function SettingsTransfer({ categories = {}, onDone }: { categories?: SettingLabels; onDone?: (categories: string[]) => void }) {
  const [exported, setExported] = useState('');
  const [selection, setSelection] = useState<SettingsDocument | null>(null);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportError, setExportError] = useState('');
  const [text, setText] = useState('');
  const [plan, setPlan] = useState<any>(null);       // { doc, changes }
  const [errors, setErrors] = useState<string[]>([]);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const save = (doc: SettingsDocument) => {
    setExportError('');
    if (!download(doc)) {
      setExportError('Could not start the download. Check your browser and retry.');
      return;
    }
    const count = Object.values(doc.settings).reduce((n, values) => n + Object.keys(values).length, 0);
    const excluded = doc.excluded?.map(x => `${x.setting} (${x.reason})`).join(', ');
    setExported(`Started download of ${counted(count, 'setting')}${excluded ? ' · left out: ' + excluded : ''}`);
    setSelection(null);
  };
  const doExport = async (choose: boolean) => {
    setExported(''); setExportError(''); setExportBusy(true);
    try {
      const doc = await apiGet<SettingsDocument>(EXPORT_PATH, { admin: true });
      if (doc?.format !== 'nerva-settings/1' || !doc.settings || typeof doc.settings !== 'object'
        || Array.isArray(doc.settings) || Object.values(doc.settings).some(v => !v || typeof v !== 'object' || Array.isArray(v))) {
        setExportError('The hub did not return a valid settings document.');
        return;
      }
      if (choose) setSelection(doc); else save(doc);
    } catch (err) {
      setExportError(`export refused · ${refusalReason(err, 'refused')}`);
    } finally { setExportBusy(false); }
  };

  const preview = () => {
    setNote(''); setErrors([]); setPlan(null);
    let doc: any;
    try { doc = JSON.parse(text); } catch { setErrors(['the document is not JSON']); return; }
    if (doc && typeof doc === 'object' && !Array.isArray(doc)) {
      const { dry_run: _ignored, ...rest } = doc;   // the apply step is never a dry run
      doc = rest;
    }
    setBusy(true);
    apiPost(IMPORT_PATH, { ...doc, dry_run: true }, { admin: true })
      .then((r: any) => setPlan({ doc, changes: Array.isArray(r?.changes) ? r.changes : [],
        gated: Array.isArray(r?.retention_needs_approval) ? r.retention_needs_approval.map(String) : [] }))
      .catch((err) => setErrors(refusalList(err)))
      .finally(() => setBusy(false));
  };

  const apply = () => {
    if (!plan) return;
    setBusy(true);
    apiPost(IMPORT_PATH, plan.doc, { admin: true })
      .then((r: any) => {
        setNote(`imported ${r?.updated ?? 0} setting${r?.updated === 1 ? '' : 's'}${atRestart(r)}`);
        const touched = Array.from(new Set((Array.isArray(r?.changes) ? r.changes : [])
          .map((c: any) => String(c.setting || '').split('.')[0]).filter(Boolean))) as string[];
        setPlan(null); setText('');
        if (onDone) onDone(touched);
      })
      .catch((err) => { setErrors(refusalList(err)); setPlan(null); })
      .finally(() => setBusy(false));
  };

  const readFile = (file?: File | null) => {
    if (!file) return;
    file.text().then((t) => { setText(t); setPlan(null); setErrors([]); }).catch(() => setErrors(['the file could not be read']));
  };

  return <div style={{ marginTop: 10, borderTop: '1px solid var(--panel-line)', paddingTop: 8 }}>
    <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>MOVE A CONFIGURATION</div>
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      <button className="tool-btn" disabled={exportBusy || !!selection} onClick={() => doExport(false)}>⬇ export JSON</button>
      <button className="tool-btn" disabled={exportBusy || !!selection} onClick={() => doExport(true)}>choose settings to export</button>
      <button className="tool-btn" onClick={() => fileInput.current && fileInput.current.click()}>⬆ import file</button>
      <input ref={fileInput} type="file" accept="application/json,.json" aria-label="import settings file"
        tabIndex={-1} style={{ position: 'absolute', width: 1, height: 1, opacity: 0, pointerEvents: 'none' }}
        onChange={(e) => readFile(e.target.files && e.target.files[0])} />
    </div>
    {selection && <ExportSelection doc={selection} categories={categories} save={save} cancel={() => { setSelection(null); setExportError(''); }} />}
    {exportError && <p role="alert">{exportError}</p>}
    {exported && <div role="status" style={noteS}>{exported}</div>}
    <textarea aria-label="settings document" value={text} placeholder='{"settings": {"system": {"log_level": "INFO"}}}'
      disabled={busy} onChange={(e) => { setText(e.target.value); setPlan(null); }} style={{ ...codeS, marginTop: 6 }} />
    <div style={{ display: 'flex', gap: 6, marginTop: 4, alignItems: 'center' }}>
      <button className="tool-btn" onClick={preview} disabled={!text.trim() || busy}>preview import</button>
      {plan && plan.changes.length > 0 && !plan.gated.length && <button className="tool-btn" onClick={apply} disabled={busy}>apply {plan.changes.length} change{plan.changes.length === 1 ? '' : 's'}</button>}
      {note && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)' }}>{note}</span>}
    </div>
    {plan && plan.gated.length > 0 && <div data-testid="import-needs-approval" role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>
      needs approval: {plan.gated.join(', ')} would make retention delete deeper than approved, so the hub refuses this
      import. Take them out, or change them in Settings → Retention, which sends them to Approvals.</div>}
    {plan && plan.changes.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>nothing to change: every setting already has that value</div>}
    {plan && plan.changes.map((c: any) => (
      <div key={c.setting} data-testid="import-change" style={{ ...mono, fontSize: 'var(--n-fs-meta)', padding: '2px 0' }}>
        {c.setting}: <span style={{ color: 'var(--ink-2)' }}>{shown(c.from)}</span> → <span style={{ color: 'var(--accent-light)' }}>{shown(c.to)}</span>
      </div>
    ))}
    {errors.map((r, i) => <div key={`${i}:${r}`} role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 3 }}>{r}</div>)}
  </div>;
}

export function SettingsSearch({ value, onChange, matches }: { value: string; onChange: (v: string) => void; matches: number }) {
  return <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6 }}>
    <input aria-label="search settings" value={value} placeholder="search every setting (key or label)"
      onChange={(e) => onChange(e.target.value)} style={{ ...inpS, flex: 1 }} />
    {value.trim() && <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{matches} match{matches === 1 ? '' : 'es'}</span>}
  </div>;
}
